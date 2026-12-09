"""The Pro window (spec PR-1): a second window on the main window's connection and game.

- **One connection.** Every tab uses the ``Controller``'s session; nothing here opens a
  console connection (AC-1.1). Pro work runs on its own ``TaskRunner`` so the guided
  screens' busy state never flickers with the Pro window's polls.
- **Liveness.** Every ``POLL_MS`` the window asks ``Session.game_alive`` on the worker;
  when the game has gone, every tab shows "game not running" (AC-1.2, within 5 s).
- **Safety notice** once per game (title ID), kept in the settings.
- Closing the window stops what the Pro tabs run, never what the guided mode started.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from cheatmaker.console.client import WatchKind
from cheatmaker.core.cheats import Cheat, LocationKind
from cheatmaker.core.pro.access_sampler import Operand
from cheatmaker.core.pro.addresses import place_text
from cheatmaker.core.pro.asm import Assembler, AssemblerNotFound, default_assembler
from cheatmaker.core.pro.compile import SiteChanged
from cheatmaker.core.pro.journal import WriteJournal
from cheatmaker.core.pro.watch_session import WatchTarget
from cheatmaker.core.session import GameInfo
from cheatmaker.core.values import ValueType
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.address_list import AddressListTab
from cheatmaker.ui.pro.cheats_tab import CheatsTab
from cheatmaker.ui.pro.code_tab import CodeTab
from cheatmaker.ui.pro.compare_dialog import ObjectCompareDialog
from cheatmaker.ui.pro.debug_dialog import DebuggerDialog
from cheatmaker.ui.pro.journal_dialog import JournalDialog
from cheatmaker.ui.pro.klog_dialog import KernelLogDialog
from cheatmaker.ui.pro.memory_tab import MemoryTab
from cheatmaker.ui.pro.scanner_tab import ScannerTab
from cheatmaker.ui.pro.tab import ProMessages, ProTab, game_text
from cheatmaker.ui.pro.watch_tab import WatchTab
from cheatmaker.ui.tasks import TaskRunner

log = logging.getLogger(__name__)

POLL_MS = 2000


class ProWindow(QMainWindow):
    def __init__(
        self,
        ctl: Controller,
        parent: QWidget | None = None,
        *,
        save: Callable[[], None] | None = None,
        assembler_factory: Callable[[], Assembler] | None = None,
    ) -> None:
        """``save`` keeps Pro sources in the game's notes (My cheats' FindAgain.save);
        ``assembler_factory`` defaults to NASM from the settings (``nasm_path``)."""
        super().__init__(parent)
        self.ctl = ctl
        self.tasks = TaskRunner(sync=ctl.tasks.sync, parent=self)
        self.save = save or (lambda: None)
        self.msgs = ProMessages(ctl)
        self.assembler = self._make_assembler(assembler_factory)
        self.journal = WriteJournal()
        self.exec_dialog: Callable[[object], object] = lambda d: d.exec()
        self.force_close = False  # the app is closing: no questions
        self._last_pid: int | None = None
        self.setWindowTitle(hints.WINDOW_TITLE)
        self.resize(1100, 720)
        self.header = QLabel()
        self.header.setWordWrap(True)
        self.debug_btn = QPushButton(hints.DEBUG_BTN)
        self.klog_btn = QPushButton(hints.KLOG_BTN)
        self.journal_btn = QPushButton(hints.JOURNAL_BTN)
        self.undo_btn = QPushButton(hints.UNDO_BTN)
        self.tabs = QTabWidget()
        self.pro_tabs: list[ProTab] = []
        self._build_tabs()
        top = QHBoxLayout()
        top.addWidget(self.header, 1)
        top.addWidget(self.debug_btn)
        top.addWidget(self.klog_btn)
        top.addWidget(self.journal_btn)
        top.addWidget(self.undo_btn)
        root = QWidget()
        lay = QVBoxLayout(root)
        lay.addLayout(top)
        lay.addWidget(self.tabs, 1)
        self.setCentralWidget(root)
        self.status = QLabel("")  # Pro's own status line (never the main window's)
        self.status.setWordWrap(True)
        self.statusBar().addWidget(self.status, 1)
        self.msgs.message.connect(self.status.setText)
        self.msgs.site_changed.connect(self.show_site_changed)

        self.journal.on_change.append(self._sync_journal_ui)
        self.debug_btn.clicked.connect(self.do_open_debugger)
        self.klog_btn.clicked.connect(self.do_open_klog)
        self.journal_btn.clicked.connect(self.do_open_journal)
        self.undo_btn.clicked.connect(self.do_undo_last)

        self.alive = True
        self._polling = False
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self.poll)
        ctl.game_changed.connect(self._on_game)
        ctl.connection_changed.connect(lambda _up: self._show_state())
        self._last_pid = self.game.pid if self.game is not None else None
        self._show_state()

    def _make_assembler(self, factory: Callable[[], Assembler] | None) -> Assembler | None:
        """The assembler, or None: the Cheats tab then says "Assembler not found"."""
        try:
            return (factory or (lambda: default_assembler(self.ctl.settings.nasm_path)))()
        except AssemblerNotFound as exc:
            log.warning("action=pro_assembler result=missing reason=%s", exc)
            return None

    def _build_tabs(self) -> None:
        self.scanner = ScannerTab(self.ctl, self.tasks, self.msgs)
        self.add_tab(self.scanner, hints.TAB_SCANNER)
        self.addresses = AddressListTab(self.ctl, self.tasks, self.msgs, journal=self.journal)
        self.add_tab(self.addresses, hints.TAB_ADDRESSES)
        self.code = CodeTab(
            self.ctl,
            self.tasks,
            self.msgs,
            assembler=self.assembler,
            journal=self.journal,
        )
        self.add_tab(self.code, hints.TAB_CODE)
        self.memory = MemoryTab(self.ctl, self.tasks, self.msgs, journal=self.journal)
        self.add_tab(self.memory, hints.TAB_MEMORY)
        self.watch = WatchTab(self.ctl, self.tasks, self.msgs)
        self.add_tab(self.watch, hints.TAB_WATCH)
        self.cheats = CheatsTab(
            self.ctl,
            self.tasks,
            self.assembler,
            self.save,
            self.msgs,
            journal=self.journal,
        )
        self.add_tab(self.cheats, hints.TAB_CHEATS)
        self.code.make_entry = self._entry_from_code
        self.code.make_nop_span = self._nop_span_from_code
        self.code.make_bytes = self._bytes_from_code
        self.code.show_memory = lambda addr: self._show(self.memory, addr)
        self.scanner.add_address = lambda addr, vtype: self.addresses.add(addr, vtype)
        self.scanner.show_code = lambda addr: self._show(self.code, addr)
        self.scanner.show_memory = lambda addr: self._show(self.memory, addr)
        self.addresses.show_memory = lambda addr: self._show(self.memory, addr)
        self.addresses.watch = self.watch_targets
        self.memory.add_address = lambda addr, vtype: self.addresses.add(addr, vtype)
        self.watch.make_entry = self._entry_from_code
        self.watch.show_code = lambda addr: self._show(self.code, addr)
        self.watch.access.add_address = lambda addr, vtype: self.addresses.add(addr, vtype)
        self.watch.access.compare_objects = self.open_object_compare
        self.code.sample = self.sample_access
        self.code.debug_at = lambda addr: self.open_debugger(bp_addr=addr)
        self.cheats.watch = self.watch_targets
        self.cheats.show_code = lambda addr: self._show(self.code, addr)

    def _show(self, tab: CodeTab | MemoryTab, addr: int) -> None:
        self.tabs.setCurrentWidget(tab)
        tab.go(addr)

    def watch_targets(self, targets: list[WatchTarget]) -> None:
        """Find what writes / accesses (address list, export dialog): the Watch tab."""
        self.tabs.setCurrentWidget(self.watch)
        self.watch.watch(targets)

    def sample_access(self, addr: int) -> None:
        """What does the instruction at ``addr`` access (Code view): the Watch tab."""
        self.tabs.setCurrentWidget(self.watch)
        self.watch.access.sample_at(addr)

    def open_object_compare(
        self, player_obj: int, objects: list[int], operand: Operand | None = None
    ) -> None:
        """Launch Player vs Enemy Object Comparator and insert chosen check into CaveEditor."""
        dlg = ObjectCompareDialog(
            self.ctl,
            self.tasks,
            self.msgs,
            objects,
            default_player=player_obj,
            operand=operand,
            on_use_condition=self._use_compare_condition,
            parent=self,
        )
        self.exec_dialog(dlg)

    def _use_compare_condition(self, base_reg: str, offset: int, value: int) -> None:
        self.tabs.setCurrentWidget(self.cheats)
        self.cheats.apply_condition(base_reg, offset, value)

    def _entry_from_code(self, kind: str, offset: int) -> None:
        self.tabs.setCurrentWidget(self.cheats)
        self.cheats.entry_here(kind, offset)

    def _nop_span_from_code(self, offset: int, length: int) -> None:
        self.tabs.setCurrentWidget(self.cheats)
        self.cheats.entry_here_nop(offset, length)

    def _bytes_from_code(self, offset: int, off: bytes, on: bytes) -> None:
        self.tabs.setCurrentWidget(self.cheats)
        self.cheats.entry_here_bytes(offset, off, on)

    # -- Simple -> Pro transfers --------------------------------------------------------------
    def receive_addresses(self, items: Sequence[tuple[int, ValueType, str, str]]) -> None:
        """Accept scan/guided addresses directly into Pro's Address List."""
        self.tabs.setCurrentWidget(self.addresses)
        self.addresses.add_many(items)
        if items:
            self.msgs.say(hints.PRO_RECEIVED_ADDRESS.format(n=len(items)))

    def watch_address(self, addr: int, size: int, kind: WatchKind = "write") -> None:
        """Watch a guided address for writes/accesses inside Pro."""
        try:
            target = WatchTarget(addr, size, kind)
        except ValueError as exc:
            self.msgs.fail(exc, "pro_watch")
            return
        self.watch_targets([target])

    def show_memory_at(self, addr: int) -> None:
        """Open Pro's Memory tab centered on ``addr``."""
        self._show(self.memory, addr)

    def show_code_at(self, addr: int) -> None:
        """Open Pro's Code tab disassembled at ``addr``."""
        self._show(self.code, addr)

    def open_cheat(self, cheat: Cheat) -> None:
        """Open Pro's Cheats tab with ``cheat`` selected."""
        self.tabs.setCurrentWidget(self.cheats)
        self.cheats.fill()
        self.cheats.select_cheat(cheat)
        self.msgs.say(hints.PRO_OPENED_CHEAT.format(name=cheat.name))

    def add_tab(self, tab: ProTab, title: str) -> None:
        self.pro_tabs.append(tab)
        self.tabs.addTab(tab, title)

    # -- write journal & undo ------------------------------------------------------------------
    def _sync_journal_ui(self) -> None:
        n = len(self.journal.active_entries())
        self.journal_btn.setText(hints.JOURNAL_BTN_COUNT.format(n=n) if n else hints.JOURNAL_BTN)
        self.undo_btn.setEnabled(n > 0 and self.game is not None and self.alive)

    def do_undo_last(self) -> None:
        last = self.journal.last_active()
        if last is None:
            self.msgs.say(hints.UNDO_EMPTY)
            return
        try:
            self.journal.undo_one(self.ctl.session, last.id)
        except SiteChanged as exc:
            rows = [
                hints.SITE_ROW.format(
                    place=place_text(addr, self.game),
                    expected=want.hex(" ").upper(),
                    found=got.hex(" ").upper(),
                )
                for addr, want, got in exc.found
            ]
            msg = hints.JOURNAL_CONFLICT_ASK.format(reason="\n".join(rows))
            ans = QMessageBox.question(
                self,
                hints.JOURNAL_CONFLICT_TITLE,
                msg,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if ans != QMessageBox.StandardButton.Yes:
                return
            try:
                self.journal.undo_one(self.ctl.session, last.id, force=True)
            except Exception as err:
                self.msgs.fail(err, "pro_undo")
                return
        except Exception as exc:
            self.msgs.fail(exc, "pro_undo")
            return
        self._after_undo()
        self.msgs.say(
            hints.UNDO_DONE.format(source=last.source, place=place_text(last.address, self.game))
        )

    def do_open_klog(self) -> None:
        dlg = KernelLogDialog(self.ctl, self.msgs, parent=self)
        self.exec_dialog(dlg)

    def do_open_debugger(self) -> None:
        self.open_debugger()

    def open_debugger(self, bp_addr: int | None = None) -> None:
        dlg = DebuggerDialog(self.ctl, self.msgs, parent=self)
        if bp_addr is not None:
            dlg.attach_and_break(bp_addr)
        self.exec_dialog(dlg)

    def do_open_journal(self) -> None:
        dlg = JournalDialog(
            self.ctl,
            self.journal,
            self.msgs,
            show_code=self.show_code_at,
            on_undone=self._after_undo,
            parent=self,
        )
        self.exec_dialog(dlg)

    def _after_undo(self) -> None:
        self._sync_cheat_states_from_memory()
        self.code.reload()
        self.memory.reload()
        self.addresses.refresh_values()

    def _sync_cheat_states_from_memory(self) -> None:
        game = self.game
        cf = self.ctl.cheat_file
        if game is None or cf is None or not self.ctl.session.connected:
            return
        client = self.ctl.session.require_client()
        changed = False
        for c in cf.cheats:
            if not c.enabled or not c.locations:
                continue
            code_locs = [
                loc
                for loc in c.locations
                if loc.kind is LocationKind.CODE_PATCH
                or (loc.kind is LocationKind.SESSION_ADDRESS and loc.anchor is None)
            ]
            if not code_locs:
                continue
            all_off = True
            for loc in code_locs:
                if not loc.off:
                    all_off = False
                    break
                addr = (
                    game.module_base + loc.offset
                    if loc.kind is LocationKind.CODE_PATCH
                    else loc.offset
                )
                try:
                    found = client.read(game.pid, addr, len(loc.off))
                except Exception:
                    all_off = False
                    break
                if found != loc.off:
                    all_off = False
                    break
            if all_off:
                c.enabled = False
                changed = True
        if changed:
            self.ctl.cheats_changed.emit()

    # -- game state ---------------------------------------------------------------
    @property
    def game(self) -> GameInfo | None:
        return self.ctl.session.game if self.ctl.session.connected else None

    def _show_state(self) -> None:
        game = self.game
        self.header.setText(game_text(game, self.ctl.session.connected, self.alive))
        for tab in self.pro_tabs:
            tab.set_game_state(game, self.alive)
        self.debug_btn.setEnabled(game is not None and self.alive)
        self._sync_journal_ui()

    def _on_game(self, game: GameInfo | None) -> None:
        pid = game.pid if game is not None else None
        if pid != self._last_pid:
            self.journal.clear()
            self._last_pid = pid
        self.alive = True  # a newly found game runs
        self._show_state()
        if game is not None and self.isVisible():
            self.show_safety_notice()

    def poll(self) -> None:
        """Ask on the worker whether the game still runs (AC-1.2)."""
        game = self.game
        if self._polling or game is None:
            return
        self._polling = True
        self.tasks.run(
            self.ctl.session.game_alive, lambda ok: self._polled(game, ok), self._poll_failed
        )

    def _polled(self, game: GameInfo, alive: bool) -> None:
        self._polling = False
        if self.game != game or alive == self.alive:
            return  # another game meanwhile, or nothing new
        log.info("action=pro_game_alive pid=%d alive=%s", game.pid, alive)
        self.alive = alive
        self._show_state()

    def _poll_failed(self, exc: BaseException) -> None:
        self._polling = False
        self.msgs.fail(exc, "pro_poll")

    # -- safety notice -----------------------------------------------------------
    def show_safety_notice(self) -> None:
        """Once per game (title ID): single-player, offline, back up the save first."""
        game = self.game
        shown = self.ctl.settings.pro_notice_shown
        if game is None or game.title_id in shown:
            return
        shown.append(game.title_id)
        self.ctl.settings.save()
        QMessageBox.information(self, hints.NOTICE_TITLE, hints.NOTICE)

    # -- details --------------------------------------------------------------------
    def show_site_changed(self, exc: SiteChanged) -> None:
        """Every site that holds other bytes than recorded: place, expected, found."""
        game = self.game
        rows = [
            hints.SITE_ROW.format(
                place=place_text(addr, game),
                expected=want.hex(" ").upper(),
                found=got.hex(" ").upper(),
            )
            for addr, want, got in exc.found
        ]
        QMessageBox.warning(
            self, hints.SITE_CHANGED_TITLE, "\n\n".join([hints.SITE_CHANGED, *rows])
        )

    # -- showing and closing ------------------------------------------------------------
    def showEvent(self, event) -> None:
        """(Re)opened: the liveness poll runs again, starting now."""
        super().showEvent(event)
        if not self.timer.isActive():
            self.timer.start()
            self.poll()

    def confirm_close(self, frozen: int) -> bool:
        answer = QMessageBox.question(
            self, hints.CLOSE_FROZEN_TITLE, hints.CLOSE_FROZEN.format(n=frozen)
        )
        return answer == QMessageBox.StandardButton.Yes

    def closeEvent(self, event) -> None:
        frozen = self.addresses.frozen_count()
        if frozen and not self.force_close and not self.confirm_close(frozen):
            event.ignore()
            return
        self.timer.stop()
        for tab in self.pro_tabs:
            tab.closing()
        super().closeEvent(event)
