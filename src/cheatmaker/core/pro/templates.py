"""Editable NASM templates and inline snippets for the Pro Cave editor (spec PR-10 R2).

Every template avoids the x86-64 System V red zone (``lea rsp, [rsp-128]``), preserves
caller registers and flags, uses global labels cleanly (compatible with ``asm.wrap``), and
adapts register/offset/type to the hooked instruction when possible.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import iced_x86 as ix

from cheatmaker.core import cave as cv
from cheatmaker.core.pro.compare import condition_snippet, mem_expr

_FLOAT_MNEMONICS = {
    ix.Mnemonic.MOVSS,
    ix.Mnemonic.VMOVSS,
    ix.Mnemonic.ADDSS,
    ix.Mnemonic.SUBSS,
    ix.Mnemonic.MULSS,
    ix.Mnemonic.DIVSS,
    ix.Mnemonic.VADDSS,
    ix.Mnemonic.VSUBSS,
    ix.Mnemonic.VMULSS,
    ix.Mnemonic.VDIVSS,
    ix.Mnemonic.UCOMISS,
    ix.Mnemonic.VUCOMISS,
}


@dataclass(frozen=True)
class HookTarget:
    """Memory operand details inferred from a cave entry's original hooked instruction."""

    base_reg: str = "rax"
    disp: int = 0
    size: int = 4
    is_float: bool = False
    has_memory: bool = False

    @property
    def mem(self) -> str:
        return mem_expr(self.base_reg, self.disp)

    @property
    def scratch64(self) -> str:
        return "rbx" if self.base_reg == "rax" else "rax"

    @property
    def scratch32(self) -> str:
        return "ebx" if self.base_reg == "rax" else "eax"

    @property
    def scratch(self) -> str:
        return self.scratch64 if self.size == 8 else self.scratch32

    @property
    def mem_size(self) -> str:
        return "qword" if self.size == 8 else "dword"


@dataclass(frozen=True)
class CaveTemplate:
    """One insertable template or snippet shown in the Cave editor's Insert menu."""

    id: str
    name: str
    description: str
    full_cave: bool
    render: Callable[[HookTarget, str | None], str]


def detect_hook_target(off_bytes: bytes, ip: int = 0) -> HookTarget:
    """Inspect the first instruction in ``off_bytes`` to tailor generated templates."""
    if not off_bytes:
        return HookTarget()
    insn = ix.Decoder(64, off_bytes, ip=ip).decode()
    if insn.code == ix.Code.INVALID:
        return HookTarget()
    has_mem = any(insn.op_kind(i) == ix.OpKind.MEMORY for i in range(insn.op_count))
    base = insn.memory_base
    if not has_mem or base in (ix.Register.NONE, ix.Register.RIP, ix.Register.RSP):
        base_reg, disp = "rax", 0
        has_mem = False
    else:
        raw_disp = insn.memory_displacement
        disp = raw_disp - (1 << 64) if raw_disp >= (1 << 63) else raw_disp
        base_reg = cv.Target(base, disp).base_name
    raw_size = ix.MemorySizeInfo(insn.memory_size).size if has_mem else 4
    size = 8 if raw_size == 8 else 4
    uses_xmm = any(
        insn.op_kind(i) == ix.OpKind.REGISTER and ix.RegisterExt.is_xmm(insn.op_register(i))
        for i in range(insn.op_count)
    )
    is_float = size == 4 and (insn.mnemonic in _FLOAT_MNEMONICS or uses_xmm)
    return HookTarget(
        base_reg=base_reg,
        disp=disp,
        size=size,
        is_float=is_float,
        has_memory=has_mem,
    )


def _push_old(t: HookTarget) -> list[str]:
    if t.size == 8:
        return [f"    push qword {t.mem}"]
    return [
        f"    push {t.scratch64}",
        f"    push {t.scratch64}",
        f"    mov {t.scratch32}, dword {t.mem}",
        f"    mov qword [rsp+8], {t.scratch64}",
        f"    pop {t.scratch64}",
    ]


def _render_never_down(t: HookTarget, _var: str | None) -> str:
    if t.is_float:
        return "\n".join(
            [
                f"; Never goes down (float at {t.mem})",
                "    lea rsp, [rsp-128]",
                *_push_old(t),
                "    original",
                "    pushfq",
                f"    push {t.scratch64}",
                "    lea rsp, [rsp-32]",
                "    movups [rsp], xmm0",
                "    movups [rsp+16], xmm1",
                f"    movss xmm0, dword {t.mem}",
                "    ucomiss xmm0, dword [rsp+48]",
                "    jp keep_game",
                "    jae keep_game",
                f"    mov {t.scratch32}, dword [rsp+48]",
                f"    mov dword {t.mem}, {t.scratch32}",
                "keep_game:",
                "    movups xmm1, [rsp+16]",
                "    movups xmm0, [rsp]",
                "    lea rsp, [rsp+32]",
                f"    pop {t.scratch64}",
                "    popfq",
                "    lea rsp, [rsp+136]",
                "    jmp return",
                "",
            ]
        )
    s = t.scratch
    return "\n".join(
        [
            f"; Never goes down ({t.mem_size} at {t.mem})",
            "    lea rsp, [rsp-128]",
            *_push_old(t),
            "    original",
            "    pushfq",
            f"    push {t.scratch64}",
            f"    mov {s}, {t.mem_size} {t.mem}",
            f"    cmp {s}, {t.mem_size} [rsp+16]",
            "    jge keep_game",
            f"    mov {s}, {t.mem_size} [rsp+16]",
            f"    mov {t.mem_size} {t.mem}, {s}",
            "keep_game:",
            f"    pop {t.scratch64}",
            "    popfq",
            "    lea rsp, [rsp+136]",
            "    jmp return",
            "",
        ]
    )


def _render_always_full(t: HookTarget, _var: str | None) -> str:
    if t.size == 8:
        return "\n".join(
            [
                f"; Always full (qword at {t.mem})",
                "    lea rsp, [rsp-128]",
                "    original",
                f"    push {t.scratch64}",
                f"    mov {t.scratch64}, 999",
                f"    mov qword {t.mem}, {t.scratch64}",
                f"    pop {t.scratch64}",
                "    lea rsp, [rsp+128]",
                "    jmp return",
                "",
            ]
        )
    imm = "0x42c80000" if t.is_float else "999"
    note = "100.0f" if t.is_float else "999"
    return "\n".join(
        [
            f"; Always full ({note} at {t.mem})",
            "    original",
            f"    mov dword {t.mem}, {imm}",
            "    jmp return",
            "",
        ]
    )


def _render_half_damage(t: HookTarget, _var: str | None) -> str:
    if t.is_float:
        return "\n".join(
            [
                f"; Half damage (float at {t.mem})",
                "    lea rsp, [rsp-128]",
                *_push_old(t),
                "    original",
                "    pushfq",
                f"    push {t.scratch64}",
                "    lea rsp, [rsp-32]",
                "    movups [rsp], xmm0",
                "    movups [rsp+16], xmm1",
                f"    movss xmm0, dword {t.mem}",
                "    ucomiss xmm0, dword [rsp+48]",
                "    jp keep_game",
                "    jae keep_game",
                f"    mov {t.scratch32}, 0x3f000000 ; 0.5f",
                f"    movd xmm1, {t.scratch32}",
                "    mulss xmm0, xmm1",
                "    mulss xmm1, dword [rsp+48]",
                "    addss xmm0, xmm1",
                f"    movss dword {t.mem}, xmm0",
                "keep_game:",
                "    movups xmm1, [rsp+16]",
                "    movups xmm0, [rsp]",
                "    lea rsp, [rsp+32]",
                f"    pop {t.scratch64}",
                "    popfq",
                "    lea rsp, [rsp+136]",
                "    jmp return",
                "",
            ]
        )
    s = t.scratch
    return "\n".join(
        [
            f"; Half damage ({t.mem_size} at {t.mem})",
            "    lea rsp, [rsp-128]",
            *_push_old(t),
            "    original",
            "    pushfq",
            f"    push {t.scratch64}",
            f"    mov {s}, {t.mem_size} [rsp+16]",
            f"    sub {s}, {t.mem_size} {t.mem}",
            "    jo keep_game",
            "    jle keep_game",
            f"    inc {s}",
            f"    shr {s}, 1",
            f"    neg {s}",
            f"    add {s}, {t.mem_size} [rsp+16]",
            f"    mov {t.mem_size} {t.mem}, {s}",
            "keep_game:",
            f"    pop {t.scratch64}",
            "    popfq",
            "    lea rsp, [rsp+136]",
            "    jmp return",
            "",
        ]
    )


def _render_compare_field(t: HookTarget, _var: str | None) -> str:
    return condition_snippet(t.base_reg, 0x8, 1)


def _render_compare_register(t: HookTarget, _var: str | None) -> str:
    return "\n".join(
        [
            f"; Compare register {t.base_reg}",
            "    pushfq",
            f"    cmp {t.base_reg}, 0x0",
            "    jne skip_custom",
            "    popfq",
            "    ; --- custom code here ---",
            "    original",
            "    jmp return",
            "skip_custom:",
            "    popfq",
            "    original",
            "    jmp return",
            "",
        ]
    )


def _render_multiply_float(t: HookTarget, var_name: str | None) -> str:
    if var_name:
        factor_lines = [f"    movss xmm1, dword [rel {var_name}]"]
    else:
        factor_lines = [
            f"    mov {t.scratch32}, 0x40000000 ; 2.0f",
            f"    movd xmm1, {t.scratch32}",
        ]
    return "\n".join(
        [
            f"; Multiply float at {t.mem}",
            "    lea rsp, [rsp-128]",
            "    original",
            "    pushfq",
            f"    push {t.scratch64}",
            "    lea rsp, [rsp-32]",
            "    movups [rsp], xmm0",
            "    movups [rsp+16], xmm1",
            f"    movss xmm0, dword {t.mem}",
            *factor_lines,
            "    mulss xmm0, xmm1",
            f"    movss dword {t.mem}, xmm0",
            "    movups xmm1, [rsp+16]",
            "    movups xmm0, [rsp]",
            "    lea rsp, [rsp+32]",
            f"    pop {t.scratch64}",
            "    popfq",
            "    lea rsp, [rsp+128]",
            "    jmp return",
            "",
        ]
    )


def _render_keep_variable(t: HookTarget, var_name: str | None) -> str:
    label = var_name or "kept_value"
    s = t.scratch
    lines = [
        f"; Keep value from {label} at {t.mem}",
        "    lea rsp, [rsp-128]",
        "    original",
        f"    push {t.scratch64}",
        f"    mov {s}, {t.mem_size} [rel {label}]",
        f"    mov {t.mem_size} {t.mem}, {s}",
        f"    pop {t.scratch64}",
        "    lea rsp, [rsp+128]",
        "    jmp return",
    ]
    if not var_name:
        directive = "dq" if t.size == 8 else "dd"
        init = "0x42c80000" if t.is_float and t.size == 4 else "999"
        lines.append(f"kept_value: {directive} {init}")
    lines.append("")
    return "\n".join(lines)


def _render_safe_frame(t: HookTarget, _var: str | None) -> str:
    return "\n".join(
        [
            f"    ; Red-zone-safe scratch frame (using {t.scratch64})",
            "    lea rsp, [rsp-128]",
            "    pushfq",
            f"    push {t.scratch64}",
            f"    ; --- use {t.scratch64} here ---",
            f"    pop {t.scratch64}",
            "    popfq",
            "    lea rsp, [rsp+128]",
            "",
        ]
    )


TEMPLATES: tuple[CaveTemplate, ...] = (
    CaveTemplate(
        "never_down",
        "Never goes down",
        "Keep old value whenever the game lowers it.",
        True,
        _render_never_down,
    ),
    CaveTemplate(
        "always_full",
        "Always full (set constant)",
        "Overwrite the target field with a fixed constant.",
        True,
        _render_always_full,
    ),
    CaveTemplate(
        "half_damage",
        "Half damage",
        "Halve every drop while leaving gains untouched.",
        True,
        _render_half_damage,
    ),
    CaveTemplate(
        "compare_field",
        "Compare field (player-only check)",
        "Only run custom code when a dword object field matches.",
        True,
        _render_compare_field,
    ),
    CaveTemplate(
        "compare_register",
        "Compare register",
        "Branch on the hook's base register.",
        True,
        _render_compare_register,
    ),
    CaveTemplate(
        "multiply_float",
        "Multiply value (float)",
        "Scale the written 32-bit float by a constant or variable.",
        True,
        _render_multiply_float,
    ),
    CaveTemplate(
        "keep_variable",
        "Keep value (variable / constant)",
        "Store a variable (or inline constant) into the target field.",
        True,
        _render_keep_variable,
    ),
    CaveTemplate(
        "safe_frame",
        "Safe stack frame (red zone + scratch)",
        "Insert a red-zone-safe pushfq + scratch register wrapper at the cursor.",
        False,
        _render_safe_frame,
    ),
)

_BY_ID = {t.id: t for t in TEMPLATES}


def template_by_id(template_id: str) -> CaveTemplate:
    if template_id not in _BY_ID:
        raise KeyError(f"Unknown cave template {template_id!r}")
    return _BY_ID[template_id]


def render_template(
    template_id: str,
    off_bytes: bytes = b"",
    ip: int = 0,
    *,
    var_name: str | None = None,
    float_var_name: str | None = None,
) -> str:
    """Render ``template_id`` tailored to the instruction in ``off_bytes``."""
    tpl = template_by_id(template_id)
    target = detect_hook_target(off_bytes, ip)
    chosen_var = float_var_name if template_id == "multiply_float" else var_name
    return tpl.render(target, chosen_var)


__all__ = [
    "TEMPLATES",
    "CaveTemplate",
    "HookTarget",
    "detect_hook_target",
    "render_template",
    "template_by_id",
]
