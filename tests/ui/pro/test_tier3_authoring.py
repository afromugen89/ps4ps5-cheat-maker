"""UI tests for Tier 3 authoring features: editable Memory view, Cave templates/shortcuts,
Object Comparator dialog, and Address List Save/Load + Make cheat."""

from __future__ import annotations

import struct

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication

from cheatmaker.core.pro import compile as pc_compile
from cheatmaker.core.pro import memory_page as mp
from cheatmaker.core.pro.asm import default_assembler
from cheatmaker.core.values import ValueType
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.compare_dialog import ObjectCompareDialog
from tests import fakegame as fg


# -- PR-7 R2: Editable Memory view & WriteJournal undo ------------------------------------------
def test_memory_tab_hex_and_inspector_edits_record_journal_and_undo(pro, game) -> None:
    mem = pro.memory
    target = fg.HEAP + 0x20
    game.fake.poke(fg.PID, target, (100).to_bytes(4, "little"))
    mem.go(target)

    # 1. Edit one hex byte in table -> updates FakeConsole, ASCII column, inspector, WriteJournal
    row, col = divmod(target - mem.page.start, mp.ROW)
    mem.table.item(row, col).setText("7F")
    assert game.fake.peek(fg.PID, target, 1) == b"\x7f"
    assert mem.values["UINT8"].text() == "127"
    assert len(pro.journal.active_entries()) == 1

    # Undo last write restores byte and reloads memory view
    pro.do_undo_last()
    assert game.fake.peek(fg.PID, target, 4) == (100).to_bytes(4, "little")
    assert mem.values["INT32"].text() == "100"
    assert pro.journal.active_entries() == []

    # 2. Edit typed FLOAT value in inspector -> writes LE float bytes & updates hex grid
    mem.values["FLOAT"].setText("250.5")
    mem.values["FLOAT"].returnPressed.emit()
    want = struct.pack("<f", 250.5)
    assert game.fake.peek(fg.PID, target, 4) == want
    for k, b in enumerate(want):
        assert mem.table.item(row, col + k).text() == f"{b:02X}"
    assert len(pro.journal.active_entries()) == 1

    # Undo restores INT32 100 again
    pro.do_undo_last()
    assert game.fake.peek(fg.PID, target, 4) == (100).to_bytes(4, "little")

    # 3. Bad inspector input doesn't crash or write
    mem.values["UINT8"].setText("999")
    mem.values["UINT8"].returnPressed.emit()
    assert game.fake.peek(fg.PID, target, 4) == (100).to_bytes(4, "little")
    assert mem.values["INT32"].text() == "100"


def test_memory_tab_unmapped_cannot_edit_and_follow_pointer_plus_history(pro, game) -> None:
    mem = pro.memory
    # Unmapped page bytes stay non-editable and inspector edits refuse
    unmapped = fg.HEAP + fg.HEAP_SIZE
    mem.go(unmapped)
    assert not (mem.table.item(0, 0).flags() & Qt.ItemFlag.ItemIsEditable)
    assert mem.values["INT32"].isReadOnly()
    assert not mem.edit_value(ValueType.INT32, "123")

    # Pointer at HEAP+0x40 -> PLAYER_AT[1]
    ptr_loc = fg.HEAP + 0x40
    game.fake.poke(fg.PID, ptr_loc, fg.PLAYER_AT[1].to_bytes(8, "little"))
    mem.go(ptr_loc)
    assert mem.follow_btn.isEnabled()

    mem.follow_btn.click()
    assert mem.target == fg.PLAYER_AT[1]
    assert mem.back_btn.isEnabled()

    # Back & Forward history
    mem.back_btn.click()
    assert mem.target == ptr_loc
    assert mem.fwd_btn.isEnabled()
    mem.fwd_btn.click()
    assert mem.target == fg.PLAYER_AT[1]

    # Multi-byte edit prompt
    mem.ask_text = lambda *_a: "AA BB"
    mem.do_edit_bytes()
    assert game.fake.peek(fg.PID, fg.PLAYER_AT[1], 2) == b"\xaa\xbb"


# -- PR-10 R2: Cave editor templates, snippets, copy buttons, Ctrl+S ----------------------------
@pytest.mark.needs_nasm
def test_cave_editor_templates_copy_and_ctrl_s_build(pro, win, game) -> None:
    # Switch ProWindow's Cheats tab / CaveEditor to real NASM so templates assemble & build
    asm = default_assembler()
    pro.assembler = asm
    pro.cheats.assembler = asm
    pro.cheats.editor.assembler = asm

    answers = [
        "Always full HP",
        f"eboot.bin+{fg.WRITER - fg.BASE:#x}",
    ]
    pro.cheats.ask_text = lambda *_a: answers.pop(0)
    pro.cheats.new_btn.click()
    cheat = pro.cheats.selected()
    assert cheat is not None and cheat.pro is not None

    ed = pro.cheats.editor
    assert ed.template_btn.isEnabled()
    assert ed.source.toPlainText() == pc_compile.DEFAULT_SOURCE

    # Insert full-cave template -> replaces untouched default source
    ed.insert_template("always_full")
    src = ed.source.toPlainText()
    assert "0x42c80000" in src
    assert "r12+0x2ac" in src
    assert (
        hints.CAVE_TEMPLATE_INSERTED.format(name="Always full (set constant)") in pro.status.text()
    )

    # Undo reverses template insertion cleanly in one step
    ed.source.undo()
    assert ed.source.toPlainText() == pc_compile.DEFAULT_SOURCE
    ed.source.redo()

    # Assemble & Build via Ctrl+S shortcut
    ed.assemble_now()
    assert ed.error.text() == ""
    assert ed.bytes_view.toPlainText().strip() != ""
    ed._build_shortcut()
    entry = cheat.pro.entries[0]
    assert "Always full" in entry.source
    assert "Built" in pro.status.text()

    # Copy asm & Copy bytes buttons
    ed.copy_source_btn.click()
    assert QGuiApplication.clipboard().text() == ed.source.toPlainText()
    ed.copy_bytes_btn.click()
    assert QGuiApplication.clipboard().text() == ed.bytes_view.toPlainText()

    # Read-only guided cheat keeps templates disabled
    ed.set_entry(cheat.pro, entry, read_only=True)
    assert not ed.template_btn.isEnabled()


# -- PR-5 R2: AccessPanel -> ObjectCompareDialog -> CaveEditor condition ------------------------
@pytest.mark.needs_nasm
def test_access_panel_compare_objects_and_use_as_condition(pro, game) -> None:
    asm = default_assembler()
    pro.assembler = asm
    pro.cheats.assembler = asm
    pro.cheats.editor.assembler = asm

    # Prepare an editable cave cheat hooked at WRITER
    answers = ["Player only HP", f"eboot.bin+{fg.WRITER - fg.BASE:#x}"]
    pro.cheats.ask_text = lambda *_a: answers.pop(0)
    pro.cheats.new_btn.click()
    cheat = pro.cheats.selected()
    assert cheat is not None

    # Sample WRITER on Watch -> Access panel
    panel = pro.watch.access
    panel.sleep = game.fight(1)
    panel.seconds = 0.5
    panel.clock = game.fake.debugger.clock
    panel.sample_at(fg.WRITER)

    assert panel.operand is not None and panel.operand.base_name == "r12"
    assert len(panel.distinct_objects()) >= 2
    assert panel.compare_btn.isEnabled()

    # Hook ProWindow.exec_dialog to interact inside ObjectCompareDialog before closing
    observed: list[ObjectCompareDialog] = []

    def drive_dialog(dlg: ObjectCompareDialog) -> int:
        observed.append(dlg)
        assert dlg.reg_edit.text() == "r12"
        assert dlg.visible_rows
        first = dlg.visible_rows[0]
        assert first.offset == 0 and first.unique_to_player
        assert "cmp dword [r12], " in dlg.snippet_view.toPlainText()
        dlg.use_btn.click()
        return int(dlg.result())

    pro.exec_dialog = drive_dialog
    panel.compare_btn.click()
    assert len(observed) == 1

    # ProWindow switched to Cheats tab and inserted the player check into CaveEditor
    assert pro.tabs.currentWidget() is pro.cheats
    src = pro.cheats.editor.source.toPlainText()
    assert f"cmp dword [r12], {fg.PLAYER_VT:#x}" in src
    assert "jne not_player" in src
    assert hints.COMPARE_INSERTED in pro.status.text()

    # Fallback when no editable cave is open: copies condition to clipboard
    pro.cheats.cheat_list.clearSelection()
    pro.cheats.cheat_list.setCurrentRow(-1)
    assert not pro.cheats.apply_condition("r12", 0, fg.PLAYER_VT)
    assert f"cmp dword [r12], {fg.PLAYER_VT:#x}" in QGuiApplication.clipboard().text()
    assert pro.status.text() == hints.COMPARE_NO_CAVE


# -- Address List: Save/Load JSON & Make cheat --------------------------------------------------
def test_address_list_save_load_and_make_cheat(pro, game, tmp_path) -> None:
    addrs = pro.addresses
    hp_addr = fg.PLAYER_AT[1] + fg.HP
    coins_addr = fg.BASE + 0x4020
    game.fake.poke(fg.PID, coins_addr, (4321).to_bytes(4, "little"))

    row_static = addrs.add(coins_addr, ValueType.INT32, "Obolites", "Module offset")
    row_static.group = "Currency"
    addrs.add(hp_addr, ValueType.FLOAT, "Health", "Player HP")
    addrs.fill()

    list_file = tmp_path / "returnal.json"
    addrs.pick_save_file = lambda _s: str(list_file)
    addrs.save_list_btn.click()
    assert list_file.exists()
    assert "Saved 2 address(es)" in pro.status.text()

    # Clear rows and reload from disk
    addrs.rows.clear()
    addrs.fill()
    assert addrs.table.rowCount() == 0

    addrs.pick_load_file = lambda _s: str(list_file)
    addrs.load_list_btn.click()
    assert len(addrs.rows) == 2
    assert addrs.rows[0].address == coins_addr
    assert addrs.rows[0].description == "Obolites"
    assert addrs.rows[0].group == "Currency"
    assert addrs.rows[0].value == 4321
    assert addrs.rows[1].vtype == ValueType.FLOAT

    # Select row 0 and Make cheat -> appears in My cheats + Pro Cheats tab
    addrs.table.selectRow(0)
    addrs.do_make_cheat()
    cf = pro.ctl.cheat_file
    assert cf is not None and any(c.name == "Obolites" for c in cf.cheats)
    cheat = next(c for c in cf.cheats if c.name == "Obolites")
    assert cheat.value_type == ValueType.INT32
    assert cheat.locations[0].offset == 0x4020
    assert pro.cheats.cheat_list.count() >= 1
