"""Write log (JournalDialog) for inspecting and undoing Pro memory/code writes."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cheatmaker.core.pro.addresses import place_text
from cheatmaker.core.pro.compile import SiteChanged
from cheatmaker.core.pro.journal import JournalEntry, WriteJournal
from cheatmaker.ui import copying
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cave_editor import mono
from cheatmaker.ui.pro.tab import ProMessages

COL_ID, COL_TIME, COL_ADDR, COL_SOURCE, COL_BYTES, COL_STATUS = range(6)


class JournalDialog(QDialog):
    def __init__(
        self,
        ctl: Controller,
        journal: WriteJournal,
        msgs: ProMessages,
        *,
        show_code: Callable[[int], None],
        on_undone: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(hints.JOURNAL_TITLE)
        self.resize(780, 420)
        self.ctl = ctl
        self.journal = journal
        self.msgs = msgs
        self.show_code = show_code
        self.on_undone = on_undone
        self.confirm_conflict: Callable[[str], bool] = self._confirm_conflict
        self._rows: list[JournalEntry] = []

        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["#", "Time", "Address", "Source", "Old -> New", "Status"]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setFont(mono())
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setSectionResizeMode(
            COL_BYTES, QHeaderView.ResizeMode.Stretch
        )

        self.undo_one_btn = QPushButton(hints.JOURNAL_UNDO_ONE)
        self.undo_all_btn = QPushButton(hints.JOURNAL_UNDO_ALL)
        self.show_code_btn = QPushButton(hints.SHOW_CODE)
        self.copy_btn = QPushButton(hints.JOURNAL_COPY)
        self.close_btn = QPushButton("Close")

        btn_row = QHBoxLayout()
        for w in (self.undo_one_btn, self.undo_all_btn, self.show_code_btn, self.copy_btn):
            btn_row.addWidget(w)
        btn_row.addStretch(1)
        btn_row.addWidget(self.close_btn)

        lay = QVBoxLayout(self)
        lay.addWidget(self.hint)
        lay.addWidget(self.table, 1)
        lay.addLayout(btn_row)

        self.undo_one_btn.clicked.connect(self.do_undo_one)
        self.undo_all_btn.clicked.connect(self.do_undo_all)
        self.show_code_btn.clicked.connect(self._show_selected_code)
        self.copy_btn.clicked.connect(self.copy_log)
        self.close_btn.clicked.connect(self.accept)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        copying.install_copy_shortcut(self.table, self.copy_log)

        self.journal.on_change.append(self.fill)
        self.fill()

    def _confirm_conflict(self, detail: str) -> bool:
        ans = QMessageBox.question(
            self,
            hints.JOURNAL_CONFLICT_TITLE,
            detail,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        return ans == QMessageBox.StandardButton.Yes

    def fill(self) -> None:
        game = self.ctl.session.game
        self._rows = list(reversed(self.journal.entries))
        self.hint.setText("" if self._rows else hints.JOURNAL_EMPTY)
        self.table.setRowCount(len(self._rows))
        for k, entry in enumerate(self._rows):
            ts = datetime.fromtimestamp(entry.timestamp).strftime("%H:%M:%S")
            diff = f"{entry.old.hex(' ').upper()} -> {entry.new.hex(' ').upper()}"
            status = "Undone" if entry.undone else "Active"
            cells = (
                str(entry.id),
                ts,
                place_text(entry.address, game),
                entry.source,
                diff,
                status,
            )
            for col, text in enumerate(cells):
                self.table.setItem(k, col, QTableWidgetItem(text))
        self._update_buttons()

    def selected_entry(self) -> JournalEntry | None:
        rows = self.table.selectionModel().selectedRows()
        if not rows:
            return None
        idx = rows[0].row()
        return self._rows[idx] if 0 <= idx < len(self._rows) else None

    def _update_buttons(self) -> None:
        entry = self.selected_entry()
        has_active = bool(self.journal.active_entries())
        running = self.ctl.session.connected and self.ctl.session.game is not None
        self.undo_one_btn.setEnabled(entry is not None and not entry.undone and running)
        self.undo_all_btn.setEnabled(has_active and running)
        self.show_code_btn.setEnabled(entry is not None and running)
        self.copy_btn.setEnabled(bool(self._rows))

    def _format_conflict(self, exc: SiteChanged) -> str:
        game = self.ctl.session.game
        rows = [
            hints.SITE_ROW.format(
                place=place_text(addr, game),
                expected=want.hex(" ").upper(),
                found=got.hex(" ").upper(),
            )
            for addr, want, got in exc.found
        ]
        return hints.JOURNAL_CONFLICT_ASK.format(reason="\n".join(rows))

    def do_undo_one(self) -> None:
        entry = self.selected_entry()
        if entry is None or entry.undone:
            return
        try:
            self.journal.undo_one(self.ctl.session, entry.id)
        except SiteChanged as exc:
            if not self.confirm_conflict(self._format_conflict(exc)):
                return
            try:
                self.journal.undo_one(self.ctl.session, entry.id, force=True)
            except Exception as err:
                self.msgs.fail(err, "pro_undo")
                return
        except Exception as exc:
            self.msgs.fail(exc, "pro_undo")
            return
        self.on_undone()
        self.msgs.say(
            hints.UNDO_DONE.format(
                source=entry.source, place=place_text(entry.address, self.ctl.session.game)
            )
        )
        self.fill()

    def do_undo_all(self) -> None:
        active = self.journal.active_entries()
        if not active:
            return
        undone: list[JournalEntry] = []
        for entry in reversed(active):
            try:
                undone.append(self.journal.undo_one(self.ctl.session, entry.id))
            except SiteChanged as exc:
                if not self.confirm_conflict(self._format_conflict(exc)):
                    break
                try:
                    undone.append(self.journal.undo_one(self.ctl.session, entry.id, force=True))
                except Exception as err:
                    self.msgs.fail(err, "pro_undo")
                    break
            except Exception as exc:
                self.msgs.fail(exc, "pro_undo")
                break
        if undone:
            self.on_undone()
            self.msgs.say(hints.JOURNAL_RESTORED_ALL.format(n=len(undone)))
        self.fill()

    def _show_selected_code(self) -> None:
        entry = self.selected_entry()
        if entry is not None:
            self.show_code(entry.address)

    def copy_log(self) -> None:
        game = self.ctl.session.game
        lines = []
        for entry in self._rows:
            ts = datetime.fromtimestamp(entry.timestamp).strftime("%H:%M:%S")
            status = "Undone" if entry.undone else "Active"
            lines.append(
                f"#{entry.id}\t{ts}\t{place_text(entry.address, game)}\t"
                f"{entry.source}\t{entry.old.hex(' ').upper()} -> {entry.new.hex(' ').upper()}\t"
                f"{status}"
            )
        if copying.copy_text("\n".join(lines)):
            self.msgs.say(hints.COPIED_LINES.format(n=len(lines)))

    def _unhook(self) -> None:
        if self.fill in self.journal.on_change:
            self.journal.on_change.remove(self.fill)

    def done(self, result: int) -> None:
        self._unhook()
        super().done(result)
