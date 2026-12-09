"""Static safety checks and inline instruction patching for Pro mode (no Qt).

Reuses ``core.locker`` (atomic/rep/branch/register-write/bare-pointer/flags checks)
and ``iced_x86`` to assess NOPs and inline byte patches before they touch the game, and
provides NASM, hex, and 1-click branch transformations that always pad cleanly to
instruction boundaries.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

import iced_x86 as ix

from cheatmaker.core import locker
from cheatmaker.core.locker import NOP, Read
from cheatmaker.core.pro import code_page as cp
from cheatmaker.core.pro import compile as pro_compile
from cheatmaker.core.pro.asm import Assembler, CaveContext, insn_text
from cheatmaker.core.session import Session
from cheatmaker.errors import ReadFailed

SafetyLevel = Literal["safe", "risky", "dangerous"]
_RANK: dict[SafetyLevel, int] = {"safe": 0, "risky": 1, "dangerous": 2}
_INFO = ix.InstructionInfoFactory()
_REG_NAMES: dict[int, str] = {
    getattr(ix.Register, name): name.lower()
    for name in dir(ix.Register)
    if not name.startswith("_") and isinstance(getattr(ix.Register, name), int)
}
_FLAG_NAMES = (
    (ix.RflagsBits.CF, "CF"),
    (ix.RflagsBits.PF, "PF"),
    (ix.RflagsBits.AF, "AF"),
    (ix.RflagsBits.ZF, "ZF"),
    (ix.RflagsBits.SF, "SF"),
    (ix.RflagsBits.OF, "OF"),
)


@dataclass(frozen=True)
class SafetyIssue:
    level: SafetyLevel
    code: str
    message: str


@dataclass(frozen=True)
class SafetyReport:
    level: SafetyLevel
    issues: tuple[SafetyIssue, ...] = ()

    @property
    def safe(self) -> bool:
        return self.level == "safe"

    @property
    def badge(self) -> str:
        return {"safe": "Safe", "risky": "Risky", "dangerous": "Dangerous"}[self.level]

    @property
    def summary(self) -> str:
        if not self.issues:
            return "Safe: no side effects detected."
        return self.issues[0].message

    @property
    def detail(self) -> str:
        if not self.issues:
            return self.summary
        return "\n".join(f"[{i.level.upper()}] {i.message}" for i in self.issues)


def _build_report(issues: Sequence[SafetyIssue]) -> SafetyReport:
    seen: set[tuple[str, str]] = set()
    unique: list[SafetyIssue] = []
    worst: SafetyLevel = "safe"
    for issue in issues:
        key = (issue.code, issue.message)
        if key in seen:
            continue
        seen.add(key)
        unique.append(issue)
        if _RANK[issue.level] > _RANK[worst]:
            worst = issue.level
    return SafetyReport(worst, tuple(unique))


def page_reader(page: cp.Page) -> Read:
    """In-memory ``Read`` callback backed by a loaded ``code_page.Page``."""

    def read(addr: int, size: int) -> bytes:
        end = page.start + len(page.code)
        if addr < page.start or addr + size > end or size < 0:
            raise ReadFailed(f"{addr:#x} is outside the loaded code page")
        off = addr - page.start
        return page.code[off : off + size]

    return read


def session_reader(session: Session) -> Read:
    """``Read`` callback backed by a connected ``Session``."""
    game = session.require_game()
    client = session.require_client()
    return lambda addr, size: client.read(game.pid, addr, size)


def branch_targets_of(lines: Sequence[cp.Line]) -> frozenset[int]:
    """Every near branch/call target visible on a code page."""
    return frozenset(ln.target for ln in lines if ln.target is not None)


def _decode_exact(code: bytes, ip: int) -> list[ix.Instruction] | None:
    if not code:
        return None
    insns = list(ix.Decoder(64, code, ip=ip))
    if not insns or any(i.code == ix.Code.INVALID for i in insns):
        return None
    if sum(i.len for i in insns) != len(code):
        return None
    return insns


def _written_reg_names(insn: ix.Instruction) -> list[str]:
    names: list[str] = []
    for reg in _INFO.info(insn).used_registers():
        if reg.access in locker._REG_WRITE:
            name = _REG_NAMES.get(reg.register, str(reg.register))
            if name not in names:
                names.append(name)
    return names


def _flags_set_names(bits: int) -> frozenset[str]:
    return frozenset(name for bit, name in _FLAG_NAMES if bits & bit)


def assess_nop(
    code: bytes,
    ip: int,
    read: Read | None = None,
    *,
    branch_targets: Iterable[int] = (),
) -> SafetyReport:
    """Assess whether replacing ``code`` at ``ip`` with NOPs is safe."""
    issues: list[SafetyIssue] = []
    insns = _decode_exact(code, ip)
    if insns is None:
        return _build_report(
            [
                SafetyIssue(
                    "dangerous",
                    "invalid",
                    "Selection does not end cleanly on an instruction boundary.",
                )
            ]
        )

    for insn in insns:
        raw = code[insn.ip - ip : insn.ip - ip + insn.len]
        if insn.has_lock_prefix or insn.mnemonic in locker._ATOMIC:
            issues.append(
                SafetyIssue(
                    "dangerous",
                    "atomic",
                    "Atomic instruction: NOPing it can hang a retry loop.",
                )
            )
        elif insn.has_rep_prefix or insn.has_repe_prefix or insn.has_repne_prefix:
            issues.append(
                SafetyIssue(
                    "dangerous",
                    "rep",
                    "Block copy/fill: following code expects updated registers.",
                )
            )
        elif insn.flow_control != ix.FlowControl.NEXT:
            issues.append(
                SafetyIssue(
                    "dangerous",
                    "flow",
                    "Jump, call, or return: NOPing it alters control flow.",
                )
            )
        else:
            regs = _written_reg_names(insn)
            if regs:
                issues.append(
                    SafetyIssue(
                        "risky",
                        "reg_write",
                        f"Modifies register(s) {', '.join(regs)} that later code may read.",
                    )
                )

        if locker.writes_memory(insn) and locker.bare_pointer(insn):
            issues.append(
                SafetyIssue(
                    "dangerous",
                    "bare_pointer",
                    "Writes through a bare pointer ([reg]); often shared by many values "
                    "and may crash the game.",
                )
            )

        if read is not None and (insn.rflags_modified & locker._STATUS_FLAGS):
            writer = locker.Writer(insn.ip, raw, insn_text(insn), 1)
            flags = locker.flags_use(read, writer)
            if flags.read:
                names = ", ".join(sorted(flags.read))
                issues.append(
                    SafetyIssue(
                        "risky",
                        "flags",
                        f"Following code reads flags ({names}) set by this instruction.",
                    )
                )
            elif flags.unknown:
                issues.append(
                    SafetyIssue(
                        "risky",
                        "flags_unknown",
                        "Modifies CPU flags and following code could not be traced far enough "
                        "to prove they are unused.",
                    )
                )

    end = ip + len(code)
    if any(ip < target < end for target in branch_targets):
        issues.append(
            SafetyIssue(
                "dangerous",
                "branch_into_span",
                "Another branch jumps into the middle of these instructions.",
            )
        )
    if pro_compile.crosses_ff(ip, len(code)):
        issues.append(
            SafetyIssue(
                "risky",
                "crosses_ff",
                "Crosses a 0xFF byte boundary; PS5Debug-NG may write it in two steps.",
            )
        )
    return _build_report(issues)


def assess_patch(
    ip: int,
    original: bytes,
    replacement: bytes,
    read: Read | None = None,
    *,
    branch_targets: Iterable[int] = (),
) -> SafetyReport:
    """Assess whether writing ``replacement`` over ``original`` at ``ip`` is safe."""
    if len(original) != len(replacement) or not original:
        return _build_report(
            [
                SafetyIssue(
                    "dangerous",
                    "length",
                    "Patched bytes must be the same length as original bytes.",
                )
            ]
        )
    if replacement == bytes([NOP]) * len(original):
        return assess_nop(original, ip, read, branch_targets=branch_targets)

    issues: list[SafetyIssue] = []
    repl_insns = _decode_exact(replacement, ip)
    if repl_insns is None:
        return _build_report(
            [
                SafetyIssue(
                    "dangerous",
                    "invalid",
                    "Patched bytes do not decode as valid x86-64 instructions.",
                )
            ]
        )

    end = ip + len(original)
    if any(ip < target < end for target in branch_targets):
        issues.append(
            SafetyIssue(
                "dangerous",
                "branch_into_span",
                "Another branch jumps into the middle of these instructions.",
            )
        )

    orig_insns = _decode_exact(original, ip)
    if read is not None and orig_insns is not None:
        orig_mod = 0
        for insn in orig_insns:
            orig_mod |= insn.rflags_modified & locker._STATUS_FLAGS
        if orig_mod:
            flags = locker.flags_read_after(
                read,
                locker.Writer(ip, original, "", 1),
                pending=orig_mod,
            )
            repl_mod = 0
            for insn in repl_insns:
                repl_mod |= insn.rflags_modified & locker._STATUS_FLAGS
            repl_names = _flags_set_names(repl_mod)
            missing = flags.read - repl_names
            if missing:
                names = ", ".join(sorted(missing))
                issues.append(
                    SafetyIssue(
                        "risky",
                        "flags",
                        f"Following code reads flags ({names}) that the patch does not update.",
                    )
                )
            elif flags.unknown and (orig_mod & ~repl_mod):
                issues.append(
                    SafetyIssue(
                        "risky",
                        "flags_unknown",
                        "Original code updates CPU flags whose downstream use is unknown.",
                    )
                )

    if pro_compile.crosses_ff(ip, len(replacement)):
        issues.append(
            SafetyIssue(
                "risky",
                "crosses_ff",
                "Crosses a 0xFF byte boundary; PS5Debug-NG may write it in two steps.",
            )
        )
    return _build_report(issues)


def disassemble_bytes(code: bytes, ip: int) -> list[str]:
    """Decode ``code`` at ``ip`` into NASM lines (``db`` for invalid bytes)."""
    out: list[str] = []
    for insn in ix.Decoder(64, code, ip=ip):
        if insn.code == ix.Code.INVALID:
            at = insn.ip - ip
            raw = code[at : at + insn.len]
            out.append("db " + ", ".join(f"{b:#04x}" for b in raw))
        else:
            out.append(insn_text(insn))
    return out


def assemble_inline_patch(
    assembler: Assembler,
    source: str,
    offset: int,
    off_bytes: bytes,
    *,
    module_size: int | None = None,
) -> tuple[bytes, list[str], int]:
    """Assemble ``source`` to fit inside ``len(off_bytes)``, auto-padding with NOPs."""
    result = assembler.assemble(
        source,
        CaveContext(org=offset, hook=None, module_size=module_size),
    )
    if not result.ok:
        line, message = result.error  # type: ignore[misc]
        raise ValueError(f"Line {line}: {message}" if line else message)
    if not result.code:
        raise ValueError("Type an instruction or bytes to patch.")
    if len(result.code) > len(off_bytes):
        raise ValueError(
            f"Patch needs {len(result.code)} bytes, but only {len(off_bytes)} bytes are selected. "
            "Select more instructions or use a cave."
        )
    pad = len(off_bytes) - len(result.code)
    padded = result.code + bytes([NOP]) * pad
    return padded, disassemble_bytes(padded, offset), pad


def parse_hex_patch(
    hex_text: str, expected_len: int, offset: int = 0
) -> tuple[bytes, list[str], int]:
    """Parse hex bytes and NOP-pad up to ``expected_len``."""
    cleaned = hex_text.strip()
    if not cleaned:
        raise ValueError("Type hex bytes (e.g. 90 90) to patch.")
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError:
        raise ValueError("Type bytes as hex pairs (e.g. 90 90 or B8 01 00 00 00).") from None
    if not raw:
        raise ValueError("Type hex bytes (e.g. 90 90) to patch.")
    if len(raw) > expected_len:
        raise ValueError(
            f"Patch needs {len(raw)} bytes, but only {expected_len} bytes are selected. "
            "Select more instructions or use a cave."
        )
    pad = expected_len - len(raw)
    padded = raw + bytes([NOP]) * pad
    return padded, disassemble_bytes(padded, offset), pad


def invert_branch(code: bytes, ip: int) -> tuple[bytes, str] | None:
    """Invert a single conditional branch instruction, NOP-padded to ``len(code)``."""
    insns = _decode_exact(code, ip)
    if insns is None or len(insns) != 1:
        return None
    insn = insns[0]
    if (
        insn.flow_control != ix.FlowControl.CONDITIONAL_BRANCH
        or insn.condition_code == ix.ConditionCode.NONE
    ):
        return None
    neg = insn.copy()
    neg.negate_condition_code()
    if neg == insn:
        return None
    enc = ix.BlockEncoder(64)
    enc.add(neg)
    encoded = bytes(enc.encode(ip))
    if not encoded or len(encoded) > len(code):
        return None
    padded = encoded + bytes([NOP]) * (len(code) - len(encoded))
    decoded = ix.Decoder(64, padded, ip=ip).decode()
    return padded, insn_text(decoded)


def force_jump(code: bytes, ip: int) -> tuple[bytes, str] | None:
    """Convert a single conditional branch into an unconditional ``jmp`` to its target."""
    insns = _decode_exact(code, ip)
    if insns is None or len(insns) != 1:
        return None
    insn = insns[0]
    if insn.flow_control != ix.FlowControl.CONDITIONAL_BRANCH:
        return None
    target = insn.near_branch_target
    rel8 = target - (ip + 2)
    branch_code = ix.Code.JMP_REL8_64 if -128 <= rel8 <= 127 else ix.Code.JMP_REL32_64
    jmp = ix.Instruction.create_branch(branch_code, target)
    enc = ix.BlockEncoder(64)
    enc.add(jmp)
    encoded = bytes(enc.encode(ip))
    if not encoded or len(encoded) > len(code):
        return None
    padded = encoded + bytes([NOP]) * (len(code) - len(encoded))
    decoded = ix.Decoder(64, padded, ip=ip).decode()
    return padded, insn_text(decoded)


__all__ = [
    "SafetyIssue",
    "SafetyLevel",
    "SafetyReport",
    "assemble_inline_patch",
    "assess_nop",
    "assess_patch",
    "branch_targets_of",
    "disassemble_bytes",
    "force_jump",
    "invert_branch",
    "page_reader",
    "parse_hex_patch",
    "session_reader",
]
