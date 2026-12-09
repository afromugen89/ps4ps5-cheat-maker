"""Interactive debugger dialog (spec PR-11 R3)."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cheatmaker.console.ps5debug_ng import _GP_ORDER, _TAIL_ORDER
from cheatmaker.core.pro.addresses import parse_place, place_text
from cheatmaker.core.pro.debug_controller import (
    DebugController,
    StopSnapshot,
    format_xmm,
)
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cave_editor import mono
from cheatmaker.ui.pro.tab import ProMessages

POLL_MS = 100
_REG_ORDER = (*_TAIL_ORDER, *_GP_ORDER)


class DebuggerDialog(QDialog):
    """Interactive debugger over ``DebugController`` (AC-11.1 to AC-11.3)."""

    def __init__(
        self,
        ctl: Controller,
        msgs: ProMessages,
        *,
        debug_ctl: DebugController | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.ctl = ctl
        self.msgs = msgs
        self.debug_ctl = debug_ctl or DebugController(ctl.session, freezer=ctl.freezer)
        self.ask_text: Callable[[str, str, str], str | None] = self._ask_text
        self._filling = False

        self.setWindowTitle(hints.DEBUG_TITLE)
        self.resize(1120, 720)

        self.attach_btn = QPushButton(hints.DEBUG_ATTACH)
        self.detach_btn = QPushButton(hints.DEBUG_DETACH)
        self.halt_btn = QPushButton(hints.DEBUG_HALT)
        self.continue_btn = QPushButton(hints.DEBUG_CONTINUE)
        self.step_in_btn = QPushButton(hints.DEBUG_STEP_IN)
        self.step_over_btn = QPushButton(hints.DEBUG_STEP_OVER)
        self.step_out_btn = QPushButton(hints.DEBUG_STEP_OUT)
        self.run_to_btn = QPushButton(hints.DEBUG_RUN_TO)

        self.freezer_banner = QLabel(hints.DEBUG_FREEZER_PAUSED)
        self.freezer_banner.setWordWrap(True)
        self.freezer_banner.setStyleSheet(
            "background: #fff3cd; color: #664d03; padding: 4px 8px; border: 1px solid #ffe69c;"
        )
        self.freezer_banner.setVisible(False)
        self.status = QLabel("Detached.")
        self.status.setWordWrap(True)

        self.disasm = QTableWidget(0, 3)
        self.disasm.setHorizontalHeaderLabels(["Address", "Bytes", "Instruction"])
        self.disasm.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.disasm.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.disasm.setFont(mono())
        self.disasm.verticalHeader().setVisible(False)
        self.disasm.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)

        # Sub-tabs: Breakpoints, Watchpoints, Stack, Threads
        self.sub_tabs = QTabWidget()

        bp_tab = QWidget()
        self.bp_table = QTableWidget(0, 3)
        self.bp_table.setHorizontalHeaderLabels(["Slot", "Address", "Enabled"])
        self.bp_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bp_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bp_table.setFont(mono())
        self.bp_table.verticalHeader().setVisible(False)
        self.bp_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.add_bp_btn = QPushButton("Add breakpoint...")
        self.toggle_bp_btn = QPushButton("Toggle")
        self.remove_bp_btn = QPushButton("Remove")
        bp_btns = QHBoxLayout()
        for w in (self.add_bp_btn, self.toggle_bp_btn, self.remove_bp_btn):
            bp_btns.addWidget(w)
        bp_btns.addStretch(1)
        bp_lay = QVBoxLayout(bp_tab)
        bp_lay.addWidget(self.bp_table, 1)
        bp_lay.addLayout(bp_btns)
        self.sub_tabs.addTab(bp_tab, "Breakpoints")

        watch_tab = QWidget()
        self.watch_table = QTableWidget(0, 4)
        self.watch_table.setHorizontalHeaderLabels(["Slot", "Address", "Size", "Kind"])
        self.watch_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.watch_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.watch_table.setFont(mono())
        self.watch_table.verticalHeader().setVisible(False)
        self.watch_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.add_watch_btn = QPushButton("Add watchpoint...")
        self.remove_watch_btn = QPushButton("Remove")
        watch_btns = QHBoxLayout()
        watch_btns.addWidget(self.add_watch_btn)
        watch_btns.addWidget(self.remove_watch_btn)
        watch_btns.addStretch(1)
        watch_lay = QVBoxLayout(watch_tab)
        watch_lay.addWidget(self.watch_table, 1)
        watch_lay.addLayout(watch_btns)
        self.sub_tabs.addTab(watch_tab, "Watchpoints")

        self.stack_table = QTableWidget(0, 4)
        self.stack_table.setHorizontalHeaderLabels(["#", "Address", "Value", "Symbol"])
        self.stack_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.stack_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.stack_table.setFont(mono())
        self.stack_table.verticalHeader().setVisible(False)
        self.stack_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self.sub_tabs.addTab(self.stack_table, "Stack (16)")

        self.threads_table = QTableWidget(0, 3)
        self.threads_table.setHorizontalHeaderLabels(["LWPID", "Priority", "Name"])
        self.threads_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.threads_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.threads_table.setFont(mono())
        self.threads_table.verticalHeader().setVisible(False)
        self.threads_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self.sub_tabs.addTab(self.threads_table, "Threads")

        left_split = QSplitter(Qt.Orientation.Vertical)
        left_split.addWidget(self.disasm)
        left_split.addWidget(self.sub_tabs)
        left_split.setStretchFactor(0, 2)
        left_split.setStretchFactor(1, 2)

        right_panel = QWidget()
        self.reg_table = QTableWidget(0, 2)
        self.reg_table.setHorizontalHeaderLabels(["Register", "Value"])
        self.reg_table.setFont(mono())
        self.reg_table.verticalHeader().setVisible(False)
        self.reg_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        self.xmm_table = QTableWidget(0, 2)
        self.xmm_table.setHorizontalHeaderLabels(["XMM", "Value"])
        self.xmm_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.xmm_table.setFont(mono())
        self.xmm_table.verticalHeader().setVisible(False)
        self.xmm_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        right_lay = QVBoxLayout(right_panel)
        right_lay.addWidget(QLabel("Registers (edit Value to modify)"))
        right_lay.addWidget(self.reg_table, 2)
        right_lay.addWidget(QLabel("XMM0-15"))
        right_lay.addWidget(self.xmm_table, 1)

        main_split = QSplitter()
        main_split.addWidget(left_split)
        main_split.addWidget(right_panel)
        main_split.setStretchFactor(0, 3)
        main_split.setStretchFactor(1, 2)

        bar = QHBoxLayout()
        for w in (
            self.attach_btn,
            self.detach_btn,
            self.halt_btn,
            self.continue_btn,
            self.step_in_btn,
            self.step_over_btn,
            self.step_out_btn,
            self.run_to_btn,
        ):
            bar.addWidget(w)
        bar.addStretch(1)

        lay = QVBoxLayout(self)
        lay.addLayout(bar)
        lay.addWidget(self.freezer_banner)
        lay.addWidget(self.status)
        lay.addWidget(main_split, 1)

        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self.poll_once)

        self.attach_btn.clicked.connect(self.attach)
        self.detach_btn.clicked.connect(self.detach)
        self.halt_btn.clicked.connect(self.halt)
        self.continue_btn.clicked.connect(self.continue_run)
        self.step_in_btn.clicked.connect(self.step_in)
        self.step_over_btn.clicked.connect(self.step_over)
        self.step_out_btn.clicked.connect(self.step_out)
        self.run_to_btn.clicked.connect(self.do_run_to)
        self.add_bp_btn.clicked.connect(self.do_add_breakpoint)
        self.toggle_bp_btn.clicked.connect(self.do_toggle_breakpoint)
        self.remove_bp_btn.clicked.connect(self.do_remove_breakpoint)
        self.add_watch_btn.clicked.connect(self.do_add_watch)
        self.remove_watch_btn.clicked.connect(self.do_remove_watch)
        self.bp_table.itemSelectionChanged.connect(self._update_buttons)
        self.watch_table.itemSelectionChanged.connect(self._update_buttons)
        self.reg_table.itemChanged.connect(self._reg_edited)

        self._update_buttons()

    def _ask_text(self, title: str, prompt: str, default: str) -> str | None:
        text, ok = QInputDialog.getText(self, title, prompt, text=default)
        return text if ok else None

    def attach(self) -> bool:
        try:
            self.debug_ctl.attach()
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_attach")
            self.status.setText(str(exc))
            return False
        self.status.setText(hints.DEBUG_ATTACHED)
        self.timer.start()
        self._refresh_lists()
        self._update_buttons()
        return True

    def attach_and_break(self, addr: int) -> None:
        """Attach if needed, set a breakpoint at ``addr``, and poll once."""
        if not self.debug_ctl.attached and not self.attach():
            return
        try:
            self.debug_ctl.add_breakpoint(addr)
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_bp")
            return
        self._refresh_lists()
        self._update_buttons()
        self.poll_once()

    def detach(self) -> None:
        self.timer.stop()
        try:
            self.debug_ctl.detach()
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_detach")
        self.freezer_banner.setVisible(False)
        self.status.setText(hints.DEBUG_DETACHED)
        self._clear_stop_views()
        self._refresh_lists()
        self._update_buttons()

    def halt(self) -> None:
        try:
            self.debug_ctl.halt()
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_halt")
            return
        self.poll_once()

    def continue_run(self) -> None:
        try:
            self.debug_ctl.continue_run()
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_continue")
            return
        self.freezer_banner.setVisible(False)
        self.status.setText(hints.DEBUG_ATTACHED)
        self._update_buttons()

    def step_in(self) -> None:
        try:
            self.debug_ctl.step_in()
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_step")
            return
        self.freezer_banner.setVisible(False)
        self._update_buttons()
        self.poll_once()

    def step_over(self) -> None:
        try:
            self.debug_ctl.step_over()
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_step_over")
            return
        self.freezer_banner.setVisible(False)
        self._update_buttons()
        self.poll_once()

    def step_out(self) -> None:
        try:
            self.debug_ctl.step_out()
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_step_out")
            return
        self.freezer_banner.setVisible(False)
        self._update_buttons()
        self.poll_once()

    def do_run_to(self) -> None:
        text = self.ask_text(hints.DEBUG_TITLE, hints.DEBUG_RUN_TO_PROMPT, "eboot.bin+0x")
        if not text:
            return
        try:
            addr = parse_place(text, self.ctl.session.require_game())
            self.debug_ctl.run_to(addr)
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_run_to")
            return
        self.freezer_banner.setVisible(False)
        self._update_buttons()
        self.poll_once()

    def do_add_breakpoint(self) -> None:
        text = self.ask_text(hints.DEBUG_TITLE, hints.DEBUG_ADD_BP_PROMPT, "eboot.bin+0x")
        if not text:
            return
        try:
            addr = parse_place(text, self.ctl.session.require_game())
            self.debug_ctl.add_breakpoint(addr)
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_bp")
            return
        self._refresh_lists()
        self._update_buttons()

    def do_toggle_breakpoint(self) -> None:
        row = self.bp_table.currentRow()
        bps = self.debug_ctl.breakpoints
        if not 0 <= row < len(bps):
            return
        try:
            self.debug_ctl.toggle_breakpoint(bps[row].address)
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_bp")
            return
        self._refresh_lists()
        self._update_buttons()

    def do_remove_breakpoint(self) -> None:
        row = self.bp_table.currentRow()
        bps = self.debug_ctl.breakpoints
        if not 0 <= row < len(bps):
            return
        try:
            self.debug_ctl.remove_breakpoint(bps[row].slot)
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_bp")
            return
        self._refresh_lists()
        self._update_buttons()

    def do_add_watch(self) -> None:
        text = self.ask_text(hints.DEBUG_TITLE, hints.DEBUG_ADD_WATCH_PROMPT, "0x")
        if not text:
            return
        try:
            addr = parse_place(text, self.ctl.session.require_game())
            self.debug_ctl.add_watch(addr, 4, "write")
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_watch")
            return
        self._refresh_lists()
        self._update_buttons()

    def do_remove_watch(self) -> None:
        row = self.watch_table.currentRow()
        items = sorted(self.debug_ctl.watches.items())
        if not 0 <= row < len(items):
            return
        slot = items[row][0]
        try:
            self.debug_ctl.remove_watch(slot)
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_watch")
            return
        self._refresh_lists()
        self._update_buttons()

    def poll_once(self) -> StopSnapshot | None:
        if not self.debug_ctl.attached:
            return None
        try:
            snap = self.debug_ctl.poll_stop(0.0)
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_poll")
            self.detach()
            return None
        if snap is not None:
            self._show_stop(snap)
        return snap

    def _show_stop(self, snap: StopSnapshot) -> None:
        game = self.ctl.session.game
        paused = hints.DEBUG_FREEZER_PAUSED if snap.frozen_paused else ""
        self.freezer_banner.setVisible(snap.frozen_paused)
        self.status.setText(
            hints.DEBUG_STOPPED_AT.format(
                place=place_text(snap.rip, game),
                thread=f"{snap.thread} ({snap.lwpid})",
                signal=snap.signal,
                paused=paused,
            ).strip()
        )
        self._fill_disasm(snap.rip)
        self._fill_regs(snap)
        self._fill_xmm(snap)
        self._fill_stack(snap)
        self._fill_threads(snap)
        self._refresh_lists()
        self._update_buttons()

    def _fill_disasm(self, rip: int) -> None:
        game = self.ctl.session.game
        rows = self.debug_ctl.disassemble_around(rip)
        self.disasm.setRowCount(len(rows))
        for k, (addr, raw, text) in enumerate(rows):
            a_item = QTableWidgetItem(place_text(addr, game))
            b_item = QTableWidgetItem(raw.hex(" ").upper())
            t_item = QTableWidgetItem(text)
            if addr == rip:
                for it in (a_item, b_item, t_item):
                    it.setBackground(QColor("#fff3cd"))
            self.disasm.setItem(k, 0, a_item)
            self.disasm.setItem(k, 1, b_item)
            self.disasm.setItem(k, 2, t_item)
            if addr == rip:
                self.disasm.selectRow(k)

    def _fill_regs(self, snap: StopSnapshot) -> None:
        self._filling = True
        try:
            names = [r for r in _REG_ORDER if r in snap.regs]
            for extra in sorted(snap.regs):
                if extra not in names:
                    names.append(extra)
            self.reg_table.setRowCount(len(names))
            for k, name in enumerate(names):
                name_item = QTableWidgetItem(name.upper())
                name_item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                val_item = QTableWidgetItem(f"{snap.regs[name]:#x}")
                val_item.setFlags(
                    Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                    | Qt.ItemFlag.ItemIsEditable
                )
                self.reg_table.setItem(k, 0, name_item)
                self.reg_table.setItem(k, 1, val_item)
        finally:
            self._filling = False

    def _reg_edited(self, item: QTableWidgetItem) -> None:
        if self._filling or item.column() != 1:
            return
        name_item = self.reg_table.item(item.row(), 0)
        if name_item is None:
            return
        name = name_item.text().strip().lower()
        try:
            val = int(item.text().strip(), 0)
            snap = self.debug_ctl.set_register(name, val)
        except Exception as exc:
            self.msgs.fail(exc, "pro_debug_reg")
            if self.debug_ctl.last_stop is not None:
                self._fill_regs(self.debug_ctl.last_stop)
            return
        self._show_stop(snap)

    def _fill_xmm(self, snap: StopSnapshot) -> None:
        keys = [f"xmm{i}" for i in range(16) if f"xmm{i}" in snap.xmm]
        self.xmm_table.setRowCount(len(keys))
        for k, name in enumerate(keys):
            self.xmm_table.setItem(k, 0, QTableWidgetItem(name.upper()))
            self.xmm_table.setItem(k, 1, QTableWidgetItem(format_xmm(snap.xmm[name])))

    def _fill_stack(self, snap: StopSnapshot) -> None:
        game = self.ctl.session.game
        self.stack_table.setRowCount(len(snap.stack))
        for k, entry in enumerate(snap.stack):
            self.stack_table.setItem(k, 0, QTableWidgetItem(str(entry.index)))
            self.stack_table.setItem(k, 1, QTableWidgetItem(f"{entry.address:#x}"))
            self.stack_table.setItem(k, 2, QTableWidgetItem(f"{entry.value:#018x}"))
            self.stack_table.setItem(
                k, 3, QTableWidgetItem(entry.symbol or place_text(entry.value, game))
            )

    def _fill_threads(self, snap: StopSnapshot) -> None:
        self.threads_table.setRowCount(len(snap.threads))
        for k, th in enumerate(snap.threads):
            items = (
                QTableWidgetItem(str(th.lwpid)),
                QTableWidgetItem(str(th.priority)),
                QTableWidgetItem(th.name),
            )
            if th.lwpid == snap.lwpid:
                for it in items:
                    it.setBackground(QColor("#e8f4fd"))
            for col, it in enumerate(items):
                self.threads_table.setItem(k, col, it)

    def _clear_stop_views(self) -> None:
        self._filling = True
        try:
            self.disasm.setRowCount(0)
            self.reg_table.setRowCount(0)
            self.xmm_table.setRowCount(0)
            self.stack_table.setRowCount(0)
            self.threads_table.setRowCount(0)
        finally:
            self._filling = False

    def _refresh_lists(self) -> None:
        game = self.ctl.session.game
        bps = self.debug_ctl.breakpoints
        self.bp_table.setRowCount(len(bps))
        for k, bp in enumerate(bps):
            self.bp_table.setItem(k, 0, QTableWidgetItem(str(bp.slot)))
            self.bp_table.setItem(k, 1, QTableWidgetItem(place_text(bp.address, game)))
            self.bp_table.setItem(k, 2, QTableWidgetItem("Yes" if bp.enabled else "No"))

        watches = sorted(self.debug_ctl.watches.items())
        self.watch_table.setRowCount(len(watches))
        for k, (slot, (addr, size, kind)) in enumerate(watches):
            self.watch_table.setItem(k, 0, QTableWidgetItem(str(slot)))
            self.watch_table.setItem(k, 1, QTableWidgetItem(place_text(addr, game)))
            self.watch_table.setItem(k, 2, QTableWidgetItem(str(size)))
            self.watch_table.setItem(k, 3, QTableWidgetItem(kind))

    def _update_buttons(self) -> None:
        attached = self.debug_ctl.attached
        stopped = self.debug_ctl.stopped
        has_game = self.ctl.session.game is not None
        self.attach_btn.setEnabled(not attached and has_game)
        self.detach_btn.setEnabled(attached)
        self.halt_btn.setEnabled(attached and not stopped)
        self.continue_btn.setEnabled(stopped)
        self.step_in_btn.setEnabled(stopped)
        self.step_over_btn.setEnabled(stopped)
        self.step_out_btn.setEnabled(stopped)
        self.run_to_btn.setEnabled(attached)
        self.add_bp_btn.setEnabled(attached)
        bp_picked = self.bp_table.currentRow() >= 0
        self.toggle_bp_btn.setEnabled(attached and bp_picked)
        self.remove_bp_btn.setEnabled(attached and bp_picked)
        self.add_watch_btn.setEnabled(attached)
        self.remove_watch_btn.setEnabled(attached and self.watch_table.currentRow() >= 0)

    def closeEvent(self, event) -> None:
        self.detach()
        super().closeEvent(event)
