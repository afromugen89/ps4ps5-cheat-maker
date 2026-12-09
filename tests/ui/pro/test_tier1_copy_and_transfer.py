"""UI tests for Tier 1: multi-row copy, context menus, AddressList auto-refresh, Simple->Pro."""

from __future__ import annotations

from PySide6.QtCore import QItemSelection, QItemSelectionModel
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QMenu

from cheatmaker.console.client import ScanHit, WatchHit
from cheatmaker.core.cheats import Cheat, Location, LocationKind
from cheatmaker.core.locker import Writer
from cheatmaker.core.pro import access_sampler as sm
from cheatmaker.core.pro import watch_session as ws
from cheatmaker.core.scanner import Match
from cheatmaker.core.values import ValueType
from cheatmaker.ui.lock_wizard import LockWizard
from cheatmaker.ui.pro import address_list as al_ui


def _select_rows(table, rows: list[int]) -> None:
    sel = QItemSelection()
    model = table.model()
    for r in rows:
        sel.select(model.index(r, 0), model.index(r, 0))
    table.selectionModel().select(
        sel,
        QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
    )


def _action_texts(widget) -> list[str]:
    menu = QMenu(widget)
    widget._build_menu(menu)
    return [a.text() for a in menu.actions() if not a.isSeparator()]


# -- CodeTab clipboard & context menu -----------------------------------------------------------
def test_code_tab_multi_row_copy_and_context_menu(pro) -> None:
    g = pro.game
    assert g is not None
    addr = g.module_base
    pro.code.go(addr)
    assert len(pro.code.rows) >= 3

    _select_rows(pro.code.table, [0, 1])
    pro.code.copy_disassembly()
    clip = QGuiApplication.clipboard().text()
    lines = clip.splitlines()
    assert len(lines) == 2
    assert pro.code.rows[0].text in lines[0]
    assert pro.code.rows[1].text in lines[1]

    pro.code.copy_instructions()
    assert QGuiApplication.clipboard().text().splitlines() == [
        pro.code.rows[0].text,
        pro.code.rows[1].text,
    ]

    pro.code.copy_addresses()
    addr_lines = QGuiApplication.clipboard().text().splitlines()
    assert len(addr_lines) == 2

    pro.code.copy_bytes()
    expected_hex = (pro.code.rows[0].raw + pro.code.rows[1].raw).hex(" ").upper()
    assert QGuiApplication.clipboard().text() == expected_hex

    _select_rows(pro.code.table, [0])
    texts = _action_texts(pro.code)
    assert any("Memory" in t for t in texts)
    assert any("disassembly" in t.lower() for t in texts)


# -- WatchTab & AccessPanel clipboard & menus ---------------------------------------------------
def test_watch_and_access_panel_copy_and_registers(pro) -> None:
    g = pro.game
    assert g is not None
    hit1 = WatchHit(
        rip=g.module_base + 0x100,
        regs={"rax": 0x20001000, "rcx": 42, "rip": g.module_base + 0x100},
    )
    hit2 = WatchHit(
        rip=g.module_base + 0x120,
        regs={"rax": 0x20002000, "rip": g.module_base + 0x120},
    )
    pro.watch.running_targets = [ws.WatchTarget(0x20001000, 4, "write")]
    pro.watch.rows = [
        ws.InstructionRow(g.module_base + 0x100, "mov [rax+0x10], ecx", 0, 5, hit1, hit1),
        ws.InstructionRow(g.module_base + 0x120, "add ecx, 1", 0, 2, hit2, hit2),
    ]
    pro.watch._fill_rows()

    _select_rows(pro.watch.table, [0, 1])
    pro.watch.copy_selected()
    disasm = QGuiApplication.clipboard().text()
    assert "mov [rax+0x10], ecx" in disasm
    assert "add ecx, 1" in disasm

    pro.watch.copy_instructions()
    assert QGuiApplication.clipboard().text() == "mov [rax+0x10], ecx\nadd ecx, 1"

    pro.watch.table.selectRow(0)
    pro.watch.copy_registers()
    regs_clip = QGuiApplication.clipboard().text()
    assert "rax" in regs_clip and "0x0000000020001000" in regs_clip
    assert "rcx" in regs_clip and "0x000000000000002A" in regs_clip

    pro.watch.access.rows = [
        sm.AccessRow(address=0x20001010, object=0x20001000, count=3),
    ]
    pro.watch.access._fill()
    _select_rows(pro.watch.access.table, [0])
    pro.watch.access.copy_selected()
    assert "0x20001000" in QGuiApplication.clipboard().text()
    pro.watch.access.copy_objects()
    assert QGuiApplication.clipboard().text() == "0x20001000"


# -- MemoryTab, ScannerTab, AddressListTab copy & navigation ------------------------------------
def test_memory_scanner_and_address_list_copy(pro) -> None:
    g = pro.game
    assert g is not None
    pro.memory.go(g.module_base)
    pro.memory.copy_address()
    clip = QGuiApplication.clipboard().text()
    assert "eboot.bin+0x0" in clip or "0x" in clip
    pro.memory.copy_byte()
    assert len(QGuiApplication.clipboard().text()) == 2
    pro.memory.copy_row_hex()
    assert len(QGuiApplication.clipboard().text().split()) == 16

    pro.scanner.hits = [
        ScanHit(
            address=0x20001000,
            value=ValueType.INT32.encode(10),
            previous=None,
            first=None,
            vtype=ValueType.INT32,
        ),
        ScanHit(
            address=0x20001004,
            value=ValueType.INT32.encode(20),
            previous=None,
            first=None,
            vtype=ValueType.INT32,
        ),
    ]
    pro.scanner._show_hits()
    _select_rows(pro.scanner.table, [0, 1])
    pro.scanner.copy_addresses()
    assert QGuiApplication.clipboard().text().splitlines() == ["0x20001000", "0x20001004"]
    pro.scanner.copy_rows()
    rows_text = QGuiApplication.clipboard().text()
    assert "0x20001000" in rows_text and "10" in rows_text
    _select_rows(pro.scanner.table, [0])
    pro.scanner._show_selected_memory()
    assert pro.tabs.currentWidget() is pro.memory

    pro.addresses.add_many(
        [
            (0x20001000, ValueType.INT32, "Health", "main"),
            (0x20001004, ValueType.FLOAT, "Stamina", ""),
        ]
    )
    _select_rows(pro.addresses.table, [0, 1])
    pro.addresses.copy_addresses()
    assert QGuiApplication.clipboard().text().splitlines() == ["0x20001000", "0x20001004"]
    pro.addresses.copy_rows()
    assert "Health" in QGuiApplication.clipboard().text()


# -- AddressListTab Auto-refresh in-place -------------------------------------------------------
def test_address_list_auto_refresh_updates_in_place_without_resetting_widgets(pro) -> None:
    g = pro.game
    assert g is not None
    addr = g.module_base + 0x2000
    client = pro.ctl.session.require_client()
    client.write(g.pid, addr, ValueType.INT32.encode(100))

    pro.show()
    pro.tabs.setCurrentWidget(pro.addresses)
    pro.addresses.add(addr, ValueType.INT32, "Ammo", "note")
    pro.addresses.table.selectRow(0)
    combo_before = pro.addresses.table.cellWidget(0, al_ui.COL_TYPE)
    assert combo_before is not None

    pro.addresses.auto_refresh.setChecked(True)
    assert pro.addresses._refresh_timer.isActive() is True

    client.write(g.pid, addr, ValueType.INT32.encode(250))
    pro.addresses._on_auto_refresh()

    assert pro.addresses.table.cellWidget(0, al_ui.COL_TYPE) is combo_before
    assert pro.addresses.table.item(0, al_ui.COL_VALUE).text() == "250"
    assert [r.row() for r in pro.addresses.table.selectionModel().selectedRows()] == [0]

    pro.addresses.closing()
    assert pro.addresses._refresh_timer.isActive() is False


# -- Simple Mode -> Pro Mode transfers ----------------------------------------------------------
def test_simple_to_pro_transfers_via_main_window(win, questions, notices, warnings) -> None:
    g = win.ctl.session.require_game()
    addr1 = g.module_base + 0x2010
    addr2 = g.module_base + 0x2014
    client = win.ctl.session.require_client()
    client.write(g.pid, addr1, ValueType.FLOAT.encode(50.0))
    client.write(g.pid, addr2, ValueType.INT32.encode(99))

    # 1) FindWizard -> AddressListTab preserving exact ValueType + notes
    win.find.rows = [
        Match(addr1, 50.0, ValueType.FLOAT.encode(50.0)),
        Match(addr2, 99, ValueType.INT32.encode(99)),
    ]
    win.find.row_types = [ValueType.FLOAT, ValueType.INT32]
    win.find.row_chains = [None, None]
    win.find._n_matches = 2
    win.find._fill_table()
    _select_rows(win.find.table, [0, 1])
    win.find._update_buttons()
    assert win.find.pro_btn.isEnabled()

    win.find.pro_btn.click()
    assert win.pro is not None
    started: list[list[ws.WatchTarget]] = []
    win.pro.watch.start = lambda: started.append(list(win.pro.watch.targets))
    assert win.pro.tabs.currentWidget() is win.pro.addresses
    assert [(r.address, r.vtype) for r in win.pro.addresses.rows] == [
        (addr1, ValueType.FLOAT),
        (addr2, ValueType.INT32),
    ]

    # 2) FindWizard -> MemoryTab
    _select_rows(win.find.table, [0])
    win.find.do_memory_in_pro()
    assert win.pro.tabs.currentWidget() is win.pro.memory
    assert win.pro.memory.target == addr1

    # 3) FindWizard -> WatchTab
    win.find.do_watch_in_pro("write")
    assert win.pro.tabs.currentWidget() is win.pro.watch
    assert started[-1] == [ws.WatchTarget(addr1, 4, "write")]

    # 4) CheatsView -> CheatsTab
    cheat = Cheat(
        name="Simple Cheat",
        locations=[
            Location(LocationKind.SESSION_ADDRESS, addr1, b"\x00\x00\x48\x42", b"\x00\x00\x00\x00")
        ],
        value_type=ValueType.FLOAT,
    )
    win.ctl.ensure_file().cheats.append(cheat)
    win.cheats.fill()
    win.cheats.table.selectRow(0)
    win.cheats.pro_btn.click()
    assert win.pro.tabs.currentWidget() is win.pro.cheats
    assert win.pro.cheats.selected() is cheat

    # 5) LockWizard -> CodeTab closes dialog cleanly before opening Pro
    wiz = LockWizard(win.ctl, cheat, win, open_in_pro_code=win.send_to_pro_code)
    wiz.writers = [Writer(g.module_base + 0x100, b"\x89\x48\x10", "mov [rax+0x10], ecx", 3)]
    wiz._fill()
    wiz.options.setCurrentRow(0)
    untested = []
    wiz._untest = lambda: (untested.append(True), True)[1]
    wiz.do_open_in_pro()
    assert untested == [True]
    assert win.pro.tabs.currentWidget() is win.pro.code

    # 6) MakeItWorkDialog -> WatchTab closes dialog before opening Pro
    dlg = win.make_build_dialog(address=addr2, vtype=ValueType.INT32, name="Ammo")
    dlg.do_open_in_pro()
    assert win.pro.tabs.currentWidget() is win.pro.watch
    assert started[-1] == [ws.WatchTarget(addr2, 4, "write")]
