"""Tier 4 Pro UI tests: 6-tab invariant, Watch/Sampler filters, Klog, Writable vars, Debugger."""

from __future__ import annotations

import struct

from PySide6.QtCore import Qt

from cheatmaker.console.client import ThreadInfo, WatchHit
from cheatmaker.console.fake import FakeStop
from cheatmaker.console.klog import KlogLine
from cheatmaker.console.ps5debug_ng import FXSAVE_XMM_OFFSET
from cheatmaker.core.pro import compile as pc_
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cheats_tab import VAR_IN_FILE, VAR_VALUE, VAR_WRITABLE
from cheatmaker.ui.pro.debug_dialog import DebuggerDialog
from cheatmaker.ui.pro.klog_dialog import KernelLogDialog
from tests import fakegame as fg


def test_pro_window_keeps_six_tabs_and_launches_top_bar_dialogs(pro, monkeypatch):
    assert pro.tabs.count() == len(pro.pro_tabs) == 6
    opened = []
    monkeypatch.setattr(pro, "exec_dialog", lambda d: opened.append(type(d)))

    pro.klog_btn.click()
    pro.debug_btn.click()
    assert opened == [KernelLogDialog, DebuggerDialog]


def test_watch_tab_filter_bar_and_access_panel_validation(pro, game):
    wt = pro.watch
    wt.clock = game.fake.debugger.clock
    wt.access.sleep = lambda _s: None
    wt.place.setText(hex(game.health_addr))
    wt.add_btn.click()

    # Invalid filter prevents starting and writes failure to status
    wt.filter_edit.setText("badreg == 1")
    wt.start()
    assert not wt.watching
    assert "Unknown register" in pro.status.text()

    # Valid filter counts filtered_out in filter_status
    game.fake.poke(fg.PID, fg.BASE + 0x100, fg.VMOVSS_W)
    game.fake.debugger.stops = [
        FakeStop(0, WatchHit(fg.WRITER + len(fg.VMOVSS_W), {"r12": game.player})),
        FakeStop(0, WatchHit(fg.WRITER + len(fg.VMOVSS_W), {"r12": game.enemies[0]})),
    ]
    wt.filter_edit.setText(f"[r12] == {fg.PLAYER_VT:#x}")
    wt.seconds = 0.2
    wt.start()
    assert hints.FILTER_COUNT.format(n=1) in wt.filter_status.text()
    assert wt.table.rowCount() == 1

    # Access panel rejects bad filter cleanly
    ap = wt.access
    ap.filter_edit.setText("rcx > 0")
    ap.sample_at(fg.WRITER)
    assert not ap.sampling
    assert "equality check" in pro.status.text()


def test_kernel_log_dialog_filtering_search_and_close(win, qtbot):
    fake_streams = []

    class FakeStream:
        def __init__(self, host, port, *, on_line=None, on_state=None):
            self.host, self.port = host, port
            self.on_line, self.on_state = on_line, on_state
            self.stopped = False
            fake_streams.append(self)

        def start(self):
            if self.on_state:
                self.on_state("connected")

        def stop(self):
            self.stopped = True

    dlg = KernelLogDialog(win.ctl, win.open_pro() or win.pro.msgs, stream_factory=FakeStream)
    qtbot.addWidget(dlg)
    dlg.start_stream()
    assert len(fake_streams) == 1
    st = fake_streams[0]

    dlg._on_line(KlogLine(1, "kernel booted", "normal"))
    dlg._on_line(KlogLine(2, "WARNING: low free pages", "warn"))
    dlg._on_line(KlogLine(3, "fatal trap 12: page fault in eboot", "fault"))
    assert "3 line(s) · 1 fault(s)" in dlg.status.text()
    assert dlg.view.toPlainText().count("\n") == 2

    dlg.faults_only.setChecked(True)
    assert dlg.view.toPlainText().strip() == "fatal trap 12: page fault in eboot"

    dlg.faults_only.setChecked(False)
    dlg.search_edit.setText("low free")
    assert dlg.view.toPlainText().strip() == "WARNING: low free pages"

    dlg.clear()
    assert dlg.view.toPlainText() == ""
    dlg.close()
    assert st.stopped


def test_cheats_tab_writable_checkbox_column_and_live_edit(win, pro, tab, game):
    assert tab.vars.columnCount() == 6
    tab.new_cheat("WritableTest", "cave", fg.WRITER - fg.BASE)
    c = tab.selected()
    assert c is not None and c.pro is not None

    tab.do_add_variable()
    assert tab.vars.item(0, VAR_IN_FILE) is not None
    assert tab.vars.item(0, VAR_WRITABLE) is not None
    tab.vars.item(0, VAR_WRITABLE).setCheckState(Qt.CheckState.Checked)
    assert c.pro.variables[0].writable is True
    assert c.pro.variables[0].slot is None

    # Build places writable variable slot
    tab.build_entry(c.pro.entries[0])
    slot = c.pro.variables[0].slot
    assert slot is not None

    # Turn on and edit live value
    tab.set_on(c, True)
    assert c.enabled
    tab.vars.item(0, VAR_VALUE).setText("42")
    assert pc_.read_variable(win.ctl.session, c.pro, "value1") == 42
    tab.set_on(c, False)


def test_debugger_dialog_code_tab_stop_snapshot_reg_edit_and_detach(
    win, pro, game, qtbot, monkeypatch
):
    game.fake.poke(fg.PID, fg.RSP, struct.pack("<Q", fg.BASE + 0x200))
    for i in range(1, 16):
        game.fake.poke(fg.PID, fg.RSP + i * 8, struct.pack("<Q", fg.HEAP + i * 0x10))

    win.ctl.freezer.freeze("hp", [(fg.PID, game.health_addr, struct.pack("<f", 888.0))])

    # Launch via CodeTab.debug_at through ProWindow
    captured = []
    monkeypatch.setattr(pro, "exec_dialog", lambda d: captured.append(d))
    pro.code.go(fg.WRITER)
    pro.code._debug_here()

    assert len(captured) == 1 and isinstance(captured[0], DebuggerDialog)
    dlg: DebuggerDialog = captured[0]
    qtbot.addWidget(dlg)

    assert dlg.debug_ctl.attached
    assert [b.address for b in dlg.debug_ctl.breakpoints] == [fg.WRITER]

    # Queue breakpoint stop with XMM0 bytes and 16 stack entries
    fpu = bytearray(832)
    vec0 = struct.pack("<4f", 3.5, 4.5, 0.0, 1.0)
    fpu[FXSAVE_XMM_OFFSET : FXSAVE_XMM_OFFSET + 16] = vec0
    game.fake.debugger.thread_list = [ThreadInfo(100, 700, "Main"), ThreadInfo(102, 400, "Render")]
    game.fake.debugger.stops.append(
        FakeStop(
            0,
            WatchHit(fg.WRITER, {"rip": fg.WRITER, "rsp": fg.RSP, "rax": 0x12}),
            fpu=bytes(fpu),
            kind="bp",
        )
    )
    snap = dlg.poll_once()
    assert snap is not None
    assert dlg.freezer_banner.isHidden() is False
    assert hints.DEBUG_FREEZER_PAUSED in dlg.freezer_banner.text()
    assert win.ctl.freezer.held
    assert dlg.stack_table.rowCount() == 16
    assert dlg.xmm_table.rowCount() == 16
    assert "3.5" in dlg.xmm_table.item(0, 1).text()
    assert dlg.threads_table.rowCount() == 2
    assert dlg.disasm.rowCount() >= 1

    # Edit RAX register via table cell
    rax_row = next(
        r for r in range(dlg.reg_table.rowCount()) if dlg.reg_table.item(r, 0).text() == "RAX"
    )
    dlg.reg_table.item(rax_row, 1).setText("0x55667788")
    assert game.fake.debugger.get_regs(100)["rax"] == 0x55667788

    # Closing dialog detaches, clears breakpoints, and resumes freezer
    dlg.close()
    assert not dlg.debug_ctl.attached
    assert game.fake.debugger.breakpoints == {}
    assert not win.ctl.freezer.held
