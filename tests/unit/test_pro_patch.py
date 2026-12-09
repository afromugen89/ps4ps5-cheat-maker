"""Unit tests for static safety analysis and inline instruction patching (Tier 2)."""

from __future__ import annotations

import pytest

from cheatmaker.core.pro import code_page as cp
from cheatmaker.core.pro import patch
from cheatmaker.core.pro.asm import AsmResult, AssemblerNotFound, CaveContext, default_assembler
from cheatmaker.core.pro.model import Variable
from cheatmaker.errors import ReadFailed


class _FailRead:
    def __call__(self, addr: int, size: int) -> bytes:
        raise ReadFailed(f"{addr:#x}")


class _MapRead:
    def __init__(self, base: int, data: bytes) -> None:
        self.base = base
        self.data = data

    def __call__(self, addr: int, size: int) -> bytes:
        if addr < self.base or addr + size > self.base + len(self.data):
            raise ReadFailed(f"{addr:#x}")
        off = addr - self.base
        return self.data[off : off + size]


class _FakeAsm:
    def __init__(self, code: bytes = b"\x90\x90", error: tuple[int, str] | None = None) -> None:
        self.code = code
        self.error = error
        self.calls: list[tuple[str, CaveContext]] = []

    def assemble(
        self, source: str, ctx: CaveContext, variables: tuple[Variable, ...] = ()
    ) -> AsmResult:
        self.calls.append((source, ctx))
        if self.error is not None:
            return AsmResult(b"", error=self.error)
        return AsmResult(self.code)


# -- assess_nop ---------------------------------------------------------------------------------
def test_assess_nop_safe_memory_store_without_flag_consumers() -> None:
    # mov [rax+0x10], ecx  ;  mov eax, 1  ;  ret
    ip = 0x400100
    code = bytes.fromhex("89 48 10 B8 01 00 00 00 C3") + b"\x90" * 256
    report = patch.assess_nop(code[:3], ip, read=_MapRead(ip, code))
    assert report.level == "safe"
    assert report.safe is True
    assert report.issues == ()


def test_assess_nop_flags_sub_before_conditional_jump_as_risky() -> None:
    # sub [rax+0x10], ecx  ;  jle +0x10
    ip = 0x400100
    code = bytes.fromhex("29 48 10 7E 10") + b"\x90" * 256
    report = patch.assess_nop(code[:3], ip, read=_MapRead(ip, code))
    assert report.level == "risky"
    assert any(i.code == "flags" for i in report.issues)


def test_assess_nop_flags_unknown_when_follow_unreadable() -> None:
    ip = 0x400100
    raw = bytes.fromhex("29 48 10")
    report = patch.assess_nop(raw, ip, read=_FailRead())
    assert report.level == "risky"
    assert any(i.code == "flags_unknown" for i in report.issues)


def test_assess_nop_bare_pointer_flagged_dangerous() -> None:
    # mov [rax], ecx  ;  nop
    ip = 0x400100
    code = bytes.fromhex("89 08 90") + b"\x90" * 256
    report = patch.assess_nop(code[:2], ip, read=_MapRead(ip, code))
    assert report.level == "dangerous"
    assert any(i.code == "bare_pointer" for i in report.issues)


@pytest.mark.parametrize(
    ("hex_bytes", "expected_level", "expected_code"),
    [
        ("74 05", "dangerous", "flow"),  # je +5
        ("E9 10 00 00 00", "dangerous", "flow"),  # jmp +0x10
        ("E8 10 00 00 00", "dangerous", "flow"),  # call +0x10
        ("C3", "dangerous", "flow"),  # ret
        ("50", "risky", "reg_write"),  # push rax modifies rsp
        ("48 83 EC 20", "risky", "reg_write"),  # sub rsp, 0x20 modifies rsp
        ("F0 01 08", "dangerous", "atomic"),  # lock add [rax], ecx
        ("F3 A4", "dangerous", "rep"),  # rep movsb
    ],
)
def test_assess_nop_safety_classifications(
    hex_bytes: str, expected_level: str, expected_code: str
) -> None:
    ip = 0x400100
    raw = bytes.fromhex(hex_bytes)
    report = patch.assess_nop(raw, ip, read=_FailRead())
    assert report.level == expected_level
    assert any(i.code == expected_code for i in report.issues)


def test_assess_nop_detects_interior_branch_target_as_dangerous() -> None:
    ip = 0x400100
    report = patch.assess_nop(b"\x90\x90", ip, read=_FailRead(), branch_targets={ip + 1})
    assert report.level == "dangerous"
    assert any(i.code == "branch_into_span" for i in report.issues)


def test_assess_nop_detects_0xff_boundary_crossing() -> None:
    ip = 0x4000FE
    raw = bytes.fromhex("89 48 10") + b"\x90" * 256
    report = patch.assess_nop(raw[:3], ip, read=_MapRead(ip, raw))
    assert report.level == "risky"
    assert any(i.code == "crosses_ff" for i in report.issues)


# -- assess_patch -------------------------------------------------------------------------------
def test_assess_patch_identical_bytes_is_safe() -> None:
    ip = 0x400100
    raw = bytes.fromhex("B8 01 00 00 00")
    report = patch.assess_patch(ip, raw, raw, read=_MapRead(ip, raw + b"\xc3" + b"\x90" * 256))
    assert report.safe is True


def test_assess_patch_safe_immediate_replacement() -> None:
    ip = 0x400100
    orig = bytes.fromhex("B8 01 00 00 00")
    repl = bytes.fromhex("B8 E7 03 00 00")
    report = patch.assess_patch(ip, orig, repl, read=_MapRead(ip, orig + b"\xc3" + b"\x90" * 256))
    assert report.level == "safe"


def test_assess_patch_invalid_bytes_dangerous() -> None:
    ip = 0x400100
    orig = bytes.fromhex("90 90")
    report = patch.assess_patch(ip, orig, b"\xff\xff", read=_FailRead())
    assert report.level == "dangerous"
    assert any(i.code == "invalid" for i in report.issues)


def test_assess_patch_length_mismatch_dangerous() -> None:
    report = patch.assess_patch(0x400100, b"\x90\x90", b"\x90", read=_FailRead())
    assert report.level == "dangerous"
    assert any(i.code == "length" for i in report.issues)


def test_assess_patch_mid_instruction_branch_target_dangerous() -> None:
    ip = 0x400100
    orig = bytes.fromhex("89 C0 89 C0")
    repl = bytes.fromhex("66 B8 01 00")
    report = patch.assess_patch(ip, orig, repl, read=_FailRead(), branch_targets={ip + 2})
    assert report.level == "dangerous"
    assert any(i.code == "branch_into_span" for i in report.issues)


def test_assess_patch_flag_dropping_replacement_risky() -> None:
    ip = 0x400100
    orig = bytes.fromhex("39 48 10")
    repl = bytes.fromhex("89 48 10")
    after = bytes.fromhex("7E 10") + b"\x90" * 256
    report = patch.assess_patch(ip, orig, repl, read=_MapRead(ip, orig + after))
    assert report.level == "risky"
    assert any(i.code == "flags" for i in report.issues)


# -- page_reader & branch_targets_of ------------------------------------------------------------
def test_page_reader_and_branch_targets() -> None:
    page = cp.Page(0x400000, b"\x90\xeb\x00", 0x400000)
    read = patch.page_reader(page)
    assert read(0x400001, 2) == b"\xeb\x00"
    with pytest.raises(ReadFailed):
        read(0x3FFFFF, 2)
    targets = patch.branch_targets_of(
        [cp.Line(0x400000, b"\xeb\x10", "jmp 0x400012", target=0x400012)]
    )
    assert targets == frozenset({0x400012})


# -- parse_hex_patch ----------------------------------------------------------------------------
def test_parse_hex_patch_exact_and_nop_padded() -> None:
    padded, insns, pad = patch.parse_hex_patch("B8 01 00 00 00", 5, offset=0x100)
    assert padded == bytes.fromhex("B8 01 00 00 00")
    assert pad == 0
    assert insns == ["mov eax, 1"]

    padded2, insns2, pad2 = patch.parse_hex_patch("31 C0", 5, offset=0x100)
    assert padded2 == b"\x31\xc0\x90\x90\x90"
    assert pad2 == 3
    assert insns2 == ["xor eax, eax", "nop", "nop", "nop"]


def test_parse_hex_patch_errors() -> None:
    with pytest.raises(ValueError, match="Type hex bytes"):
        patch.parse_hex_patch("   ", 4)
    with pytest.raises(ValueError, match="hex pairs"):
        patch.parse_hex_patch("ZZ", 4)
    with pytest.raises(ValueError, match="Patch needs 3 bytes"):
        patch.parse_hex_patch("90 90 90", 2)


# -- invert_branch & force_jump -----------------------------------------------------------------
def test_invert_branch_and_force_jump() -> None:
    ip = 0x400100
    je_short = bytes.fromhex("74 05")
    inv = patch.invert_branch(je_short, ip)
    assert inv is not None
    assert inv[0] == bytes.fromhex("75 05")
    assert "jne" in inv[1]

    forced = patch.force_jump(je_short, ip)
    assert forced is not None
    assert forced[0] == bytes.fromhex("EB 05")
    assert "jmp" in forced[1]

    # near 6-byte jle +0x200 -> jg +0x200; force -> 5-byte jmp + 1 NOP
    jle_near = bytes.fromhex("0F 8E 00 02 00 00")
    inv_near = patch.invert_branch(jle_near, ip)
    assert inv_near is not None
    assert len(inv_near[0]) == 6
    assert inv_near[0][:2] == b"\x0f\x8f"
    forced_near = patch.force_jump(jle_near, ip)
    assert forced_near is not None
    assert len(forced_near[0]) == 6
    assert forced_near[0][0] == 0xE9
    assert forced_near[0][-1] == 0x90


def test_invert_and_force_reject_non_branches_and_jrcxz() -> None:
    ip = 0x400100
    assert patch.invert_branch(b"\x90", ip) is None
    assert patch.force_jump(b"\x90", ip) is None
    # jrcxz +2 has ConditionCode.NONE -> invert_branch returns None
    assert patch.invert_branch(b"\xe3\x02", ip) is None


# -- assemble_inline_patch ----------------------------------------------------------------------
def test_assemble_inline_patch_pads_with_nops() -> None:
    asm = _FakeAsm(code=b"\x31\xc0")
    padded, insns, pad = patch.assemble_inline_patch(
        asm, "xor eax, eax", 0x1000, b"\xb8\x01\x00\x00\x00", module_size=0x10000
    )
    assert padded == b"\x31\xc0\x90\x90\x90"
    assert pad == 3
    assert insns == ["xor eax, eax", "nop", "nop", "nop"]
    assert asm.calls[0][1].org == 0x1000
    assert asm.calls[0][1].module_size == 0x10000


def test_assemble_inline_patch_errors() -> None:
    with pytest.raises(ValueError, match="Line 1: bad"):
        patch.assemble_inline_patch(_FakeAsm(error=(1, "bad")), "bad", 0x10, b"\x90\x90")
    with pytest.raises(ValueError, match="Patch needs 4 bytes"):
        patch.assemble_inline_patch(_FakeAsm(code=b"\x90\x90\x90\x90"), "x", 0x10, b"\x90\x90")


def test_assemble_inline_patch_with_real_nasm() -> None:
    try:
        asm = default_assembler()
    except AssemblerNotFound:
        pytest.skip("NASM not installed")
    padded, insns, pad = patch.assemble_inline_patch(
        asm, "xor eax, eax", 0x1000, bytes(5), module_size=0x10000
    )
    assert padded == b"\x31\xc0\x90\x90\x90"
    assert pad == 3
    assert insns[0] == "xor eax, eax"
