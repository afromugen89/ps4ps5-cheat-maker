"""Unit tests for Tier 3 core modules: memory_page write/ptr, templates, compare, addresses JSON."""

from __future__ import annotations

import json

import pytest

from cheatmaker.core.pro import addresses as ad
from cheatmaker.core.pro import compare as pc_compare
from cheatmaker.core.pro import compile as pc_compile
from cheatmaker.core.pro import memory_page as mp
from cheatmaker.core.pro import templates
from cheatmaker.core.pro.asm import CaveContext, default_assembler
from cheatmaker.core.pro.journal import WriteJournal
from cheatmaker.core.pro.model import ProCheat, Variable
from cheatmaker.core.session import GameInfo
from cheatmaker.core.values import ValueType
from cheatmaker.errors import ConsoleBusy, LockFailed, ReadFailed
from tests import fakegame as fg


# -- memory_page editing & pointer helpers ------------------------------------------------------
def test_parse_hex_byte_and_bytes() -> None:
    assert mp.parse_hex_byte("90") == 0x90
    assert mp.parse_hex_byte(" 0x0a ") == 0x0A
    assert mp.parse_hex_byte("ffh") == 0xFF
    assert mp.parse_hex_byte("C") == 0x0C
    for bad in ("", "zz", "100", "-1", "90 90"):
        with pytest.raises(ValueError):
            mp.parse_hex_byte(bad)

    assert mp.parse_hex_bytes("90 90 cc") == b"\x90\x90\xcc"
    assert mp.parse_hex_bytes("0x48, 0x89, 0x00") == b"\x48\x89\x00"
    assert mp.parse_hex_bytes("90cc") == b"\x90\xcc"
    assert mp.parse_hex_bytes("0xdeadbeef") == bytes.fromhex("deadbeef")
    assert mp.parse_hex_bytes("f") == b"\x0f"
    for bad in ("", "  ", "abc", "gg", "0x123"):
        with pytest.raises(ValueError):
            mp.parse_hex_bytes(bad)


def test_write_bytes_and_read_pointer_on_fakegame() -> None:
    game = fg.build(1)
    journal = WriteJournal()
    writer = pc_compile.ProWriter(game.session, journal=journal)
    page = mp.read_page(game.session, fg.HEAP)

    # Write 4 bytes and verify console, journal, and updated MemPage
    addr = fg.HEAP + 0x20
    new_bytes = (4242).to_bytes(4, "little")
    updated = mp.write_bytes(page, addr, new_bytes, writer.write_checked)
    assert updated.known(addr, 4) == new_bytes
    assert game.fake.peek(fg.PID, addr, 4) == new_bytes
    assert len(journal.active_entries()) == 1
    assert journal.active_entries()[0].source == "memory_view"

    # Undo restores original bytes
    journal.undo_one(game.session, journal.active_entries()[0].id)
    assert game.fake.peek(fg.PID, addr, 4) != new_bytes

    # Unknown / unmapped page refuses writes without calling writer
    unmapped_page = mp.read_page(game.session, fg.HEAP + fg.HEAP_SIZE)
    with pytest.raises(ValueError, match="unknown or unmapped"):
        mp.write_bytes(unmapped_page, fg.HEAP + fg.HEAP_SIZE, b"\x90", writer.write_checked)

    # Pointer helper reads non-zero 8-byte LE pointer and rejects zero/unknown
    ptr_addr = fg.HEAP + 0x40
    target = fg.PLAYER_AT[1]
    page2 = mp.write_bytes(page, ptr_addr, target.to_bytes(8, "little"), writer.write_checked)
    assert mp.read_pointer(page2, ptr_addr) == target

    zero_page = mp.write_bytes(page2, ptr_addr, bytes(8), writer.write_checked)
    assert mp.read_pointer(zero_page, ptr_addr) is None
    assert mp.read_pointer(page2, page2.start + mp.PAGE - 4) is None
    assert mp.read_pointer(unmapped_page, unmapped_page.start) is None


# -- cave templates & snippets (PR-10 R2 + AC-10.1) ---------------------------------------------
def test_detect_hook_target_variants() -> None:
    tf = templates.detect_hook_target(fg.VMOVSS_W, fg.WRITER)
    assert tf == templates.HookTarget("r12", fg.HP, 4, True, True)

    ti = templates.detect_hook_target(fg.SUB_W, fg.SUB_SITE)
    assert ti == templates.HookTarget("rax", fg.HP32, 4, False, True)
    assert ti.scratch64 == "rbx" and ti.scratch32 == "ebx"

    t64 = templates.detect_hook_target(fg.MOV64_W, fg.MOV64_SITE)
    assert t64 == templates.HookTarget("rbx", fg.HP64, 8, False, True)

    t_default = templates.detect_hook_target(b"\x90")
    assert t_default == templates.HookTarget("rax", 0, 4, False, False)


@pytest.mark.needs_nasm
@pytest.mark.parametrize(
    ("hook_off", "off_bytes"),
    [
        (fg.WRITER - fg.BASE, fg.VMOVSS_W),
        (fg.SUB_SITE - fg.BASE, fg.SUB_W),
        (fg.MOV64_SITE - fg.BASE, fg.MOV64_W),
    ],
)
def test_all_templates_assemble_with_nasm(hook_off: int, off_bytes: bytes) -> None:
    asm = default_assembler()
    ctx = CaveContext(org=0x3000, hook=hook_off, original=off_bytes, module_size=fg.CODE_SIZE)
    variables = [
        Variable("v_int", ValueType.INT32, 777),
        Variable("v_flt", ValueType.FLOAT, 3.0),
    ]
    for tpl in templates.TEMPLATES:
        src = templates.render_template(
            tpl.id,
            off_bytes,
            hook_off,
            var_name="v_int",
            float_var_name="v_flt",
        )
        res = asm.assemble(src, ctx, variables)
        assert res.ok, f"{tpl.id} failed with variables: {res.error}\n{src}"
        assert len(res.code) > 0

        src_plain = templates.render_template(tpl.id, off_bytes, hook_off)
        res_plain = asm.assemble(src_plain, ctx, ())
        assert res_plain.ok, f"{tpl.id} failed plain: {res_plain.error}\n{src_plain}"


@pytest.mark.needs_nasm
@pytest.mark.parametrize(
    ("template_id", "hook_site", "form", "start", "hit_to", "expected"),
    [
        ("never_down", fg.WRITER, "float", 100.0, 80.0, 100.0),
        ("never_down", fg.WRITER, "float", 80.0, 95.0, 95.0),
        ("always_full", fg.WRITER, "float", 80.0, 50.0, 100.0),
        ("half_damage", fg.WRITER, "float", 100.0, 80.0, 90.0),
        ("half_damage", fg.WRITER, "float", 80.0, 90.0, 90.0),
        ("never_down", fg.SUB_SITE, "int32", 100, 80, 100),
        ("never_down", fg.SUB_SITE, "int32", 80, 95, 95),
        ("always_full", fg.SUB_SITE, "int32", 80, 50, 999),
        ("half_damage", fg.SUB_SITE, "int32", 100, 80, 90),
    ],
)
def test_templates_execute_safely_on_fakegame_cpu(
    template_id: str, hook_site: int, form: str, start: float | int, hit_to: float | int, expected
) -> None:
    game = fg.build(1)
    asm = default_assembler()
    entry = pc_compile.new_cave_entry(game.session, hook_site - fg.BASE)
    entry.source = templates.render_template(template_id, entry.off, entry.offset)
    pc = ProCheat("c1", template_id, [entry])
    res = pc_compile.build(game.session, pc, entry, asm)
    assert res.ok, res.error

    writer = pc_compile.ProWriter(game.session)
    pc_compile.enable(game.session, pc, writer)
    try:
        game.set_value(game.player, start, form)
        game.hit(game.player, hit_to, form)
        assert game.value(game.player, form) == expected
    finally:
        pc_compile.disable(game.session, pc, writer, sleep=lambda _s: None)


# -- object comparator & condition builder (PR-5 R2) --------------------------------------------
@pytest.mark.needs_nasm
def test_compare_objects_highlights_player_fields_and_executes_condition() -> None:
    game = fg.build(1)
    objs = [fg.PLAYER_AT[1], *fg.ENEMIES_AT[1]]
    comp = pc_compare.compare_objects(game.session, fg.PLAYER_AT[1], objs, base_reg="r12")

    assert comp.player == fg.PLAYER_AT[1]
    assert comp.others == fg.ENEMIES_AT[1]
    assert comp.rows[0].offset == 0
    assert comp.rows[0].unique_to_player is True
    assert comp.rows[0].player_u32 == fg.PLAYER_VT
    assert comp.guesses and comp.guesses[0].offset == 0

    unique_rows = comp.filtered(unique_only=True, hide_same=True)
    assert all(r.unique_to_player for r in unique_rows)
    assert len(comp.filtered(unique_only=False, hide_same=False)) >= len(unique_rows)

    # Assemble condition snippet (including high uint32 immediate & label deduplication)
    asm = default_assembler()
    ctx = CaveContext(
        org=0x3000, hook=fg.WRITER - fg.BASE, original=fg.VMOVSS_W, module_size=fg.CODE_SIZE
    )
    high_cond = pc_compare.condition_snippet("r12", 0x18, 0xDEADBEEF)
    assert asm.assemble(high_cond, ctx).ok

    custom = "    original\n    mov dword [r12+0x2ac], 0x42c80000\n    jmp return\n"
    wrapped = pc_compare.wrap_with_condition(custom, "r12", 0, fg.PLAYER_VT)
    wrapped_twice = pc_compare.wrap_with_condition(wrapped, "r12", 4, 1)
    assert "not_player_2:" in wrapped_twice
    assert asm.assemble(wrapped_twice, ctx).ok

    # Execute condition-wrapped cheat on fakegame CPU: player gets 100.0, enemy takes full hit!
    entry = pc_compile.new_cave_entry(game.session, fg.WRITER - fg.BASE)
    entry.source = wrapped
    pc = ProCheat("player-only", "Player only", [entry])
    assert pc_compile.build(game.session, pc, entry, asm).ok
    writer = pc_compile.ProWriter(game.session)
    pc_compile.enable(game.session, pc, writer)
    try:
        enemy = fg.ENEMIES_AT[1][0]
        game.set_value(game.player, 80.0, "float")
        game.set_value(enemy, 80.0, "float")
        game.hit(game.player, 30.0, "float")
        game.hit(enemy, 30.0, "float")
        assert game.value(game.player, "float") == 100.0
        assert game.value(enemy, "float") == 30.0
    finally:
        pc_compile.disable(game.session, pc, writer, sleep=lambda _s: None)


def test_compare_objects_skips_unreadable_enemy_and_reraises_busy(monkeypatch) -> None:
    game = fg.build(1)
    orig_read = game.fake.read
    enemy1, enemy2 = fg.ENEMIES_AT[1]

    def flaky_read(pid: int, addr: int, size: int) -> bytes:
        if addr == enemy1:
            raise ReadFailed("freed")
        return orig_read(pid, addr, size)

    monkeypatch.setattr(game.fake, "read", flaky_read)
    comp = pc_compare.compare_objects(game.session, fg.PLAYER_AT[1], [enemy1, enemy2])
    assert comp.others == (enemy2,)
    assert comp.skipped == (enemy1,)

    monkeypatch.setattr(
        game.fake, "read", lambda pid, addr, size: (_ for _ in ()).throw(LockFailed("nope"))
    )
    # Only ReadFailed/OSError skipped; ConsoleBusy propagates immediately
    monkeypatch.setattr(
        game.fake,
        "read",
        lambda pid, addr, size: (
            orig_read(pid, addr, size)
            if addr == fg.PLAYER_AT[1]
            else (_ for _ in ()).throw(ConsoleBusy("busy"))
        ),
    )
    with pytest.raises(ConsoleBusy):
        pc_compare.compare_objects(game.session, fg.PLAYER_AT[1], [enemy1])


# -- addresses.py JSON save/load & ASLR relocation ----------------------------------------------
def test_address_list_save_and_load_roundtrip(tmp_path) -> None:
    g1 = GameInfo(fg.PID, fg.TITLE, "game", fg.VERSION, "eboot.bin", 0x400000, 0x410000)
    g2 = GameInfo(fg.PID, fg.TITLE, "game", fg.VERSION, "eboot.bin", 0x900000, 0x910000)
    rows = [
        ad.AddressRow(
            address=0x404020,
            vtype=ValueType.INT32,
            description="Coins",
            group="Stats",
            comment="static offset",
            value=4321,
            frozen=4321,
        ),
        ad.AddressRow(
            address=0x200003AC,
            vtype=ValueType.FLOAT,
            description="HP",
            group="Combat",
            comment="heap",
            value=100.0,
        ),
    ]
    dest = tmp_path / "list.json"
    ad.save_list(dest, rows, g1)

    raw = json.loads(dest.read_text(encoding="utf-8"))
    assert raw["format_version"] == ad.LIST_FORMAT_VERSION
    assert raw["rows"][0]["place"] == "eboot.bin+0x4020"
    assert raw["rows"][1]["place"] == "0x200003ac"

    loaded = ad.load_list(dest, g2)
    assert len(loaded) == 2
    assert loaded[0].address == 0x904020  # relocated via eboot.bin base!
    assert loaded[0].vtype == ValueType.INT32
    assert loaded[0].description == "Coins"
    assert loaded[0].group == "Stats"
    assert loaded[0].comment == "static offset"
    assert loaded[0].frozen is None  # never auto-freezes loaded rows
    assert loaded[1].address == 0x200003AC
    assert loaded[1].vtype == ValueType.FLOAT

    bad_path = tmp_path / "bad.json"
    bad_path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match="Couldn't read"):
        ad.load_list(bad_path, g1)
