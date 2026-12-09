"""UI tests for Tier 2: safety analysis, Quick Test NOP, PatchDialog, PatchEntryView, Journal."""

from __future__ import annotations

import dataclasses

import pytest
from PySide6.QtCore import QItemSelection, QItemSelectionModel

from cheatmaker.core.locker import NOP
from cheatmaker.core.pro import compile as pc_compile
from cheatmaker.core.pro.model import ProCheat
from cheatmaker.ui.pro import code_tab as ct_ui
from cheatmaker.ui.pro.journal_dialog import JournalDialog
from cheatmaker.ui.pro.patch_dialog import PatchDialog


def _select_rows(table, rows: list[int]) -> None:
    sel = QItemSelection()
    model = table.model()
    for r in rows:
        sel.select(model.index(r, 0), model.index(r, 0))
    table.selectionModel().select(
        sel,
        QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
    )


def _row_by_ip(code_tab, ip: int) -> int:
    for k, ln in enumerate(code_tab.rows):
        if ln.ip == ip:
            return k
    raise AssertionError(f"{ip:#x} not found in loaded code rows")


# -- CodeTab safety badges, confirm_unsafe, multi-insn NOP --------------------------------------
def test_code_tab_safety_badges_and_unsafe_confirmation(pro) -> None:
    g = pro.game
    assert g is not None
    base = g.module_base + 0x100
    # 0: mov [rax+0x10], ecx (3B, safe)
    # 3: sub [rax+0x10], ecx (3B, risky: reads/writes flags before jle)
    # 6: jle +0x10           (2B, dangerous: flow)
    # 8: nop                 (1B, safe)
    seq = bytes.fromhex("89 48 10 29 48 10 7E 10 90") + b"\x90" * 128
    pro.ctl.session.require_client().write(g.pid, base, seq)

    pro.code.go(base)
    r_mov = _row_by_ip(pro.code, base)
    r_sub = _row_by_ip(pro.code, base + 3)
    r_jle = _row_by_ip(pro.code, base + 6)
    r_nop = _row_by_ip(pro.code, base + 8)

    assert pro.code.table.item(r_mov, ct_ui.COL_SAFETY).text() == "Safe"
    assert pro.code.table.item(r_sub, ct_ui.COL_SAFETY).text() == "Risky"
    assert pro.code.table.item(r_jle, ct_ui.COL_SAFETY).text() == "Dangerous"

    made: list[tuple[str, int, int]] = []
    pro.code.make_entry = lambda kind, off: made.append((kind, off, 0))
    pro.code.make_nop_span = lambda off, length: made.append(("span", off, length))

    # Declining unsafe confirmation blocks NOP on Dangerous jle
    pro.code.confirm_unsafe = lambda _msg: False
    _select_rows(pro.code.table, [r_jle])
    pro.code._make("nop")
    assert made == []

    # Accepting allows it
    pro.code.confirm_unsafe = lambda _msg: True
    pro.code._make("nop")
    assert made == [("nop", 0x106, 0)]

    # Contiguous multi-instruction selection -> make_nop_span
    made.clear()
    _select_rows(pro.code.table, [r_mov, r_sub])
    pro.code._make("nop")
    assert made == [("span", 0x100, 6)]

    # Non-contiguous selection cannot be NOPed or Patched
    made.clear()
    _select_rows(pro.code.table, [r_mov, r_nop])
    pro.code._update_buttons()
    assert not pro.code.nop_btn.isEnabled()
    pro.code._make("nop")
    assert made == []


# -- CodeTab Quick Test NOP, Restore, Keep as cheat ---------------------------------------------
def test_code_tab_quick_test_nop_restore_and_keep(pro) -> None:
    g = pro.game
    assert g is not None
    base = g.module_base + 0x200
    orig = bytes.fromhex("89 48 10 89 50 14")
    client = pro.ctl.session.require_client()
    client.write(g.pid, base, orig + b"\xc3" + b"\x90" * 64)
    pro.code.go(base)

    r0 = _row_by_ip(pro.code, base)
    r1 = _row_by_ip(pro.code, base + 3)
    _select_rows(pro.code.table, [r0, r1])

    pro.code.do_test_nop()
    assert client.read(g.pid, base, 6) == bytes([NOP]) * 6
    assert len(pro.journal.active_entries()) == 1
    assert pro.code.restore_test_btn.isEnabled()
    assert pro.code.keep_test_btn.isEnabled()

    # Restore puts original bytes back AND clears active journal count
    pro.code.do_restore_test()
    assert client.read(g.pid, base, 6) == orig
    assert pro.journal.active_entries() == []
    assert not pro.code.restore_test_btn.isEnabled()

    # Keep test restores memory FIRST so compile.enable never hits SiteChanged
    seen_before_make: list[bytes] = []
    kept: list[tuple[int, int]] = []

    def capture_span(off: int, length: int) -> None:
        seen_before_make.append(client.read(g.pid, g.module_base + off, length))
        kept.append((off, length))

    pro.code.make_nop_span = capture_span
    _select_rows(pro.code.table, [r0, r1])
    pro.code.do_test_nop()
    assert client.read(g.pid, base, 6) == bytes([NOP]) * 6
    pro.code.do_keep_test()
    assert seen_before_make == [orig]
    assert kept == [(0x200, 6)]


# -- PatchDialog (NASM, Hex, Branch Helpers, Live Test auto-restore) ----------------------------
def test_patch_dialog_hex_branch_helpers_and_live_test_restore(pro) -> None:
    g = pro.game
    assert g is not None
    base = g.module_base + 0x300
    je_bytes = bytes.fromhex("74 05")
    client = pro.ctl.session.require_client()
    client.write(g.pid, base, je_bytes + b"\x90" * 64)

    dlg = PatchDialog(
        pro.ctl,
        None,
        0x300,
        je_bytes,
        writer=pc_compile.ProWriter(pro.ctl.session, journal=pro.journal),
        confirm_unsafe=lambda _m: True,
        parent=pro,
    )
    assert dlg.invert_btn.isEnabled()
    assert dlg.force_jmp_btn.isEnabled()

    dlg.do_invert_branch()
    assert dlg._compiled == bytes.fromhex("75 05")

    dlg.do_force_jump()
    assert dlg._compiled == bytes.fromhex("EB 05")

    dlg.do_fill_nops()
    assert dlg._compiled == b"\x90\x90"

    # Test live writes to game memory; Cancel auto-restores & marks journal undone
    dlg.do_invert_branch()
    dlg.do_test()
    assert dlg.testing is True
    assert client.read(g.pid, base, 2) == bytes.fromhex("75 05")
    assert len(pro.journal.active_entries()) == 1

    dlg.reject()
    assert client.read(g.pid, base, 2) == je_bytes
    assert pro.journal.active_entries() == []

    # Test live + accept restores live bytes before setting result_bytes
    dlg2 = PatchDialog(
        pro.ctl,
        None,
        0x300,
        je_bytes,
        writer=pc_compile.ProWriter(pro.ctl.session, journal=pro.journal),
        confirm_unsafe=lambda _m: True,
        parent=pro,
    )
    dlg2.do_force_jump()
    dlg2.do_test()
    assert client.read(g.pid, base, 2) == bytes.fromhex("EB 05")
    dlg2.accept()
    assert dlg2.result_bytes == bytes.fromhex("EB 05")
    assert client.read(g.pid, base, 2) == je_bytes


@pytest.mark.needs_nasm
def test_patch_dialog_nasm_inline_assembly(pro, nasm) -> None:
    from cheatmaker.core.pro import patch

    g = pro.game
    assert g is not None
    base = g.module_base + 0x350
    orig = bytes.fromhex("B8 01 00 00 00")  # mov eax, 1 (5B)
    pro.ctl.session.require_client().write(g.pid, base, orig + b"\xc3" + b"\x90" * 32)
    dlg = PatchDialog(
        pro.ctl,
        nasm,
        0x350,
        orig,
        read=patch.session_reader(pro.ctl.session),
        confirm_unsafe=lambda _m: True,
        parent=pro,
    )
    dlg.asm_radio.setChecked(True)
    dlg.input.setPlainText("xor eax, eax")
    assert dlg._compiled == bytes.fromhex("31 C0 90 90 90")
    dlg.reject()


# -- CheatsTab PatchEntryView, Edit patch..., Add patch... --------------------------------------
def test_cheats_tab_patch_entry_view_edit_and_add_patch(tab) -> None:
    g = tab.game
    assert g is not None
    off = 0x400
    orig = bytes.fromhex("B8 01 00 00 00")
    client = tab.ctl.session.require_client()
    client.write(g.pid, g.module_base + off, orig + b"\xc3" + b"\x90" * 32)

    cave_e = pc_compile.new_cave_entry(tab.ctl.session, off)
    cave_e.cave = 0x1000
    cave_e.cave_bytes = b"\xc3"
    cave_e.on = b"\xe9\xfb\x0b\x00\x00"
    nop_e = pc_compile.new_nop_entry(tab.ctl.session, off, length=len(orig))
    pc = ProCheat("p1", "Mixed Cheat", entries=[cave_e, nop_e])
    cheat = pc_compile.compile_cheat(pc)
    tab.ctl.ensure_file().cheats.append(cheat)
    tab.fill()
    tab.select_cheat(cheat)

    tab.entries.setCurrentRow(0)
    assert tab.editor_stack.currentWidget() is tab.editor

    tab.entries.setCurrentRow(1)
    assert tab.editor_stack.currentWidget() is tab.patch_view
    assert "B8 01 00 00 00" in tab.patch_view.original_box.toPlainText()

    # Edit patch... replaces NOP with custom bytes & recompiles cheat
    new_on = bytes.fromhex("B8 E7 03 00 00")

    def fake_exec(dlg) -> int:
        dlg.result_bytes = new_on
        return 1

    tab.exec_dialog = fake_exec
    tab.patch_view.edit_btn.click()
    assert nop_e.on == new_on
    assert nop_e.kind == "bytes"
    assert cheat.locations[-1].on == new_on

    # Add patch... appends another bytes entry
    off2 = 0x410
    orig2 = bytes.fromhex("89 48 10")
    tab.ctl.session.require_client().write(g.pid, g.module_base + off2, orig2 + b"\xc3")
    tab.ask_text = lambda _t, _p, _d: f"eboot.bin+0x{off2:X}"
    new_on2 = bytes.fromhex("90 90 90")

    def fake_exec2(dlg) -> int:
        dlg.result_bytes = new_on2
        return 1

    tab.exec_dialog = fake_exec2
    tab.add_patch_btn.click()
    assert len(pc.entries) == 3
    assert pc.entries[-1].on == new_on2


# -- ProWindow Journal, Header Undo, JournalDialog, 6-tab invariant -----------------------------
def test_pro_window_journal_undo_and_six_tabs(pro) -> None:
    assert pro.tabs.count() == len(pro.pro_tabs) == 6
    g = pro.game
    assert g is not None

    off = 0x500
    addr = g.module_base + off
    orig = bytes.fromhex("89 48 10")
    patched = b"\x90\x90\x90"
    client = pro.ctl.session.require_client()
    client.write(g.pid, addr, orig + b"\xc3" + b"\x90" * 32)

    entry = pc_compile.new_bytes_entry(pro.ctl.session, off, patched, orig)
    pc = ProCheat("j1", "Journal Cheat", entries=[entry])
    cheat = pc_compile.compile_cheat(pc)
    pro.ctl.ensure_file().cheats.append(cheat)
    pro.cheats.fill()
    pro.cheats.select_cheat(cheat)

    # Enable directly via writer -> header shows count & Undo is enabled
    writer = pc_compile.ProWriter(pro.ctl.session, warn=pro.msgs.say, journal=pro.journal)
    pc_compile.enable(pro.ctl.session, pc, writer, [])
    cheat.enabled = True
    pro.ctl.cheats_changed.emit()

    assert "(1)" in pro.journal_btn.text()
    assert pro.undo_btn.isEnabled()
    assert client.read(g.pid, addr, 3) == patched

    # Header Undo restores memory, updates active count, and clears cheat enabled state
    pro.undo_btn.click()
    assert client.read(g.pid, addr, 3) == orig
    assert pro.journal.active_entries() == []
    assert not pro.undo_btn.isEnabled()
    assert cheat.enabled is False

    # JournalDialog Undo All restores multiple writes
    off2 = 0x510
    addr2 = g.module_base + off2
    client.write(g.pid, addr2, orig)
    writer.write_checked(addr, patched, "write1", old=orig)
    writer.write_checked(addr2, patched, "write2", old=orig)
    assert len(pro.journal.active_entries()) == 2

    dlg = JournalDialog(
        pro.ctl,
        pro.journal,
        pro.msgs,
        show_code=pro.show_code_at,
        on_undone=pro._after_undo,
        parent=pro,
    )
    dlg.do_undo_all()
    assert client.read(g.pid, addr, 3) == orig
    assert client.read(g.pid, addr2, 3) == orig
    assert pro.journal.active_entries() == []
    dlg.accept()

    # Switching to a different PID clears the journal
    pro._on_game(dataclasses.replace(g, pid=g.pid + 1))
    assert pro.journal.entries == []
