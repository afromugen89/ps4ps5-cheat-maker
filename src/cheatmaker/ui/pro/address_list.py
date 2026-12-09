"""The Pro address list (spec PR-2): description, type, value, set, freeze, group,
comment and badge, plus Show in Memory, Pointer scan and Find what writes / accesses.
Freezes use the shared Freezer under ``pro:`` keys, so they never touch a guided
freeze."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from cheatmaker.console.client import WatchKind
from cheatmaker.core.cheats import Cheat
from cheatmaker.core.pro import addresses as ad
from cheatmaker.core.pro import compile as pc_compile
from cheatmaker.core.pro.journal import WriteJournal
from cheatmaker.core.pro.watch_session import MAX_WATCH_SLOTS, WatchTarget
from cheatmaker.core.values import ValueType
from cheatmaker.ui import copying
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pointer_dialog import PointerDialog
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.tab import ProMessages, ProTab
from cheatmaker.ui.tasks import TaskRunner

COL_DESC, COL_ADDR, COL_TYPE, COL_VALUE, COL_FREEZE, COL_GROUP, COL_COMMENT, COL_BADGE = range(8)
HEADERS = ["Description", "Address", "Type", "Value", "Freeze", "Group", "Comment", "Badge"]
TYPES = tuple(ValueType)
AUTO_REFRESH_MS = 1000
log = logging.getLogger(__name__)


def parse_value(text: str, vtype: ValueType) -> float | int:
    text = text.strip()
    try:
        value = float(text) if vtype.is_float else int(text, 0)
    except ValueError:
        raise ValueError(f"“{text}” isn't a {vtype.label.lower()}.") from None
    vtype.encode(value)  # ValueError when it doesn't fit
    return value


class AddressListTab(ProTab):
    def __init__(
        self,
        ctl: Controller,
        tasks: TaskRunner,
        msgs: ProMessages | None = None,
        journal: WriteJournal | None = None,
    ) -> None:
        super().__init__(ctl, tasks, msgs)
        self.rows: list[ad.AddressRow] = []
        self.journal = journal
        self.writer = pc_compile.ProWriter(ctl.session, warn=self.msgs.say, journal=journal)
        self.show_memory: Callable[[int], None] = lambda addr: None  # set by the window
        self.watch: Callable[[list[WatchTarget]], None] = lambda targets: None  # the window
        self.ask_text: Callable[[str, str, str], str | None] = self._ask_text
        self.pick_save_file: Callable[[str], str] = self._pick_save_file
        self.pick_load_file: Callable[[str], str] = self._pick_load_file
        self.exec_dialog: Callable[[object], object] = lambda d: d.exec()
        self._filling = False
        self._paused = False  # freezes held back while the game isn't running
        self._reading = False

        self.hint = QLabel(hints.ADDRESSES)
        self.hint.setWordWrap(True)
        self.table = QTableWidget(0, len(HEADERS))
        self.table.setHorizontalHeaderLabels(HEADERS)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.add_btn = QPushButton("Add address...")
        self.remove_btn = QPushButton("Remove")
        self.refresh_btn = QPushButton("Read values")
        self.auto_refresh = QCheckBox(hints.AUTO_REFRESH)
        self.auto_refresh.setToolTip(hints.AUTO_REFRESH_TIP)
        self.memory_btn = QPushButton("Show in Memory")
        self.pointer_btn = QPushButton("Pointer scan...")
        self.writes_btn = QPushButton(hints.FIND_WRITES)
        self.accesses_btn = QPushButton(hints.FIND_ACCESSES)
        self.make_cheat_btn = QPushButton(hints.ADDR_MAKE_CHEAT)
        self.save_list_btn = QPushButton(hints.ADDR_SAVE_LIST)
        self.load_list_btn = QPushButton(hints.ADDR_LOAD_LIST)

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(AUTO_REFRESH_MS)
        self._refresh_timer.timeout.connect(self._on_auto_refresh)

        row = QHBoxLayout()
        for w in (
            self.add_btn,
            self.remove_btn,
            self.refresh_btn,
            self.auto_refresh,
            self.memory_btn,
            self.pointer_btn,
            self.writes_btn,
            self.accesses_btn,
        ):
            row.addWidget(w)
        row.addStretch(1)
        row2 = QHBoxLayout()
        for w in (self.make_cheat_btn, self.save_list_btn, self.load_list_btn):
            row2.addWidget(w)
        row2.addStretch(1)
        lay = QVBoxLayout(self.body)
        lay.addWidget(self.hint)
        lay.addWidget(self.table, 1)
        lay.addLayout(row)
        lay.addLayout(row2)

        self.add_btn.clicked.connect(self.do_add)
        self.remove_btn.clicked.connect(self.do_remove)
        self.refresh_btn.clicked.connect(self.refresh_values)
        self.auto_refresh.toggled.connect(self._sync_timer)
        self.memory_btn.clicked.connect(self._show_memory)
        self.pointer_btn.clicked.connect(self.do_pointer)
        self.writes_btn.clicked.connect(lambda: self.find_what("write"))
        self.accesses_btn.clicked.connect(lambda: self.find_what("access"))
        self.make_cheat_btn.clicked.connect(self.do_make_cheat)
        self.save_list_btn.clicked.connect(self.do_save_list)
        self.load_list_btn.clicked.connect(self.do_load_list)
        self.table.itemChanged.connect(self._item_changed)
        self.table.itemSelectionChanged.connect(self._update_buttons)
        copying.install_copy_shortcut(self.table, self.copy_rows)
        copying.bind_context_menu(self.table, self._build_menu)
        self._update_buttons()

    def _ask_text(self, title: str, prompt: str, default: str) -> str | None:
        text, ok = QInputDialog.getText(self, title, prompt, text=default)
        return text if ok else None

    def _pick_save_file(self, suggested: str) -> str:
        path, _ = QFileDialog.getSaveFileName(
            self, hints.ADDR_SAVE_TITLE, suggested, "Address lists (*.json)"
        )
        return path

    def _pick_load_file(self, suggested: str) -> str:
        path, _ = QFileDialog.getOpenFileName(
            self, hints.ADDR_LOAD_TITLE, suggested, "Address lists (*.json)"
        )
        return path

    # -- rows ------------------------------------------------------------------------------
    def add(
        self,
        address: int,
        vtype: ValueType,
        description: str = "",
        comment: str = "",
        *,
        refresh: bool = True,
    ) -> ad.AddressRow:
        """Add an address (from the scanner, or typed); one row per address."""
        for row in self.rows:
            if row.address == address:
                changed = False
                if description and not row.description:
                    row.description = description
                    changed = True
                if comment and not row.comment:
                    row.comment = comment
                    changed = True
                if changed and refresh:
                    self.fill()
                return row
        row = ad.AddressRow(address, vtype, description, comment=comment)
        self.rows.append(row)
        if refresh:
            self.refresh_values()
        return row

    def add_many(self, items: Sequence[tuple[int, ValueType, str, str]]) -> list[ad.AddressRow]:
        """Add multiple ``(address, vtype, description, comment)`` rows and refresh once."""
        added = [
            self.add(addr, vtype, desc, comment, refresh=False)
            for addr, vtype, desc, comment in items
        ]
        self.refresh_values()
        return added

    def selected_rows(self) -> list[ad.AddressRow]:
        picked = sorted({i.row() for i in self.table.selectionModel().selectedRows()})
        return [self.rows[k] for k in picked if k < len(self.rows)]

    def fill(self) -> None:
        self._filling = True
        try:
            self.table.setRowCount(len(self.rows))
            game = self.game
            for k, row in enumerate(self.rows):
                self._set(k, COL_DESC, row.description)
                self._set(k, COL_ADDR, ad.place_text(row.address, game), editable=False)
                box = QComboBox()
                for t in TYPES:
                    box.addItem(t.name.lower(), t)
                box.setCurrentIndex(TYPES.index(row.vtype))
                box.currentIndexChanged.connect(lambda _i, r=row, b=box: self._retype(r, b))
                self.table.setCellWidget(k, COL_TYPE, box)
                value = "??" if row.value is None else row.vtype.text(row.value)
                self._set(k, COL_VALUE, value)
                freeze = QTableWidgetItem()
                freeze.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable
                    | Qt.ItemFlag.ItemIsEnabled
                    | Qt.ItemFlag.ItemIsSelectable
                )
                on = row.frozen is not None
                freeze.setCheckState(Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                self.table.setItem(k, COL_FREEZE, freeze)
                self._set(k, COL_GROUP, row.group)
                self._set(k, COL_COMMENT, row.comment)
                self._set_badge(k, row)
        finally:
            self._filling = False
        self._update_buttons()

    def _set(self, k: int, col: int, text: str, editable: bool = True) -> None:
        item = QTableWidgetItem(text)
        if not editable:
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
        self.table.setItem(k, col, item)

    def _set_badge(self, k: int, row: ad.AddressRow) -> None:
        if self.game is None:
            self._set(k, COL_BADGE, "", editable=False)
            return
        b = ad.row_badge(self.ctl.session, row)
        self._set(k, COL_BADGE, b.target, editable=False)
        self.table.item(k, COL_BADGE).setToolTip(b.tooltip)

    def _update_buttons(self) -> None:
        selected = self.selected_rows()
        one = len(selected) == 1
        self.remove_btn.setEnabled(bool(selected))
        self.memory_btn.setEnabled(one)
        self.pointer_btn.setEnabled(one)
        self.refresh_btn.setEnabled(bool(self.rows))
        picked = 0 < len(selected) <= MAX_WATCH_SLOTS
        self.writes_btn.setEnabled(picked)
        self.accesses_btn.setEnabled(picked)
        self.make_cheat_btn.setEnabled(bool(selected) and self.running)
        self.save_list_btn.setEnabled(bool(self.rows))
        self.load_list_btn.setEnabled(self.game is not None)

    def find_what(self, kind: WatchKind) -> None:
        """Find what writes / accesses the picked rows (up to 4): the Watch tab."""
        rows = self.selected_rows()[:MAX_WATCH_SLOTS]
        try:
            targets = [WatchTarget(r.address, r.vtype.size, kind) for r in rows]
        except ValueError as exc:  # an address the PS5 can't watch at that size
            self.msgs.fail(exc, "pro_watch")
            return
        if targets:
            self.watch(targets)

    def frozen_count(self) -> int:
        return sum(row.frozen is not None for row in self.rows)

    def game_state_changed(self, new_game: bool) -> None:
        if new_game:
            # the Controller already cleared every freeze for the new game
            for row in self.rows:
                row.frozen = None
            self._paused = False
            self.writer = pc_compile.ProWriter(
                self.ctl.session, warn=self.msgs.say, journal=self.journal
            )
        elif not self.running and not self._paused and self.frozen_count():
            # the game has gone: stop writing there, but remember what to keep
            for row in self.rows:
                if row.frozen is not None:
                    self.ctl.freezer.unfreeze(row.key)
            self._paused = True
            log.info("action=pro_freeze paused=%d", self.frozen_count())
        elif self.running and self._paused:
            self._paused = False
            for row in self.rows:
                if row.frozen is not None:
                    ad.freeze(self.ctl.session, self.ctl.freezer, row, row.frozen)
        self._sync_timer()
        self.fill()

    # -- reading and editing -------------------------------------------------------------
    def _sync_timer(self) -> None:
        if self.auto_refresh.isChecked() and self.isVisible() and self.running:
            if not self._refresh_timer.isActive():
                self._refresh_timer.start()
        elif self._refresh_timer.isActive():
            self._refresh_timer.stop()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._sync_timer()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._sync_timer()

    def _on_auto_refresh(self) -> None:
        if (
            self.auto_refresh.isChecked()
            and self.isVisible()
            and self.running
            and self.rows
            and not self._reading
            and self.table.state() != QAbstractItemView.State.EditingState
        ):
            self._refresh_in_place()

    def _refresh_in_place(self) -> None:
        rows, session = list(self.rows), self.ctl.session
        if not self.running or not rows or self._reading:
            return
        self._reading = True

        def done(values) -> None:
            self._reading = False
            for row, value in zip(rows, values, strict=True):
                row.value = value
            self._update_value_cells()

        def fail(exc: Exception) -> None:
            self._reading = False
            self.msgs.fail(exc, "pro_read")

        self.tasks.run(lambda: ad.read_values(session, rows), done, fail)

    def _update_value_cells(self) -> None:
        if self.table.rowCount() != len(self.rows):
            self.fill()
            return
        if self.table.state() == QAbstractItemView.State.EditingState:
            return
        self._filling = True
        try:
            for k, row in enumerate(self.rows):
                item = self.table.item(k, COL_VALUE)
                text = "??" if row.value is None else row.vtype.text(row.value)
                if item is None:
                    self._set(k, COL_VALUE, text)
                elif item.text() != text:
                    item.setText(text)
        finally:
            self._filling = False

    def refresh_values(self) -> None:
        if not self.running or not self.rows:
            self.fill()
            return
        rows, session = list(self.rows), self.ctl.session
        self._reading = True

        def done(values) -> None:
            self._reading = False
            for row, value in zip(rows, values, strict=True):
                row.value = value
            self.fill()

        def fail(exc: Exception) -> None:
            self._reading = False
            self.msgs.fail(exc, "pro_read")

        self.tasks.run(lambda: ad.read_values(session, rows), done, fail)

    def _item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or item.row() >= len(self.rows):
            return
        row, col = self.rows[item.row()], item.column()
        try:
            if col == COL_DESC:
                row.description = item.text()
            elif col == COL_GROUP:
                row.group = item.text()
            elif col == COL_COMMENT:
                row.comment = item.text()
            elif col == COL_VALUE:
                self.set_value(row, parse_value(item.text(), row.vtype))
                return
            elif col == COL_FREEZE:
                self.set_freeze(row, item.checkState() == Qt.CheckState.Checked)
                return
        except Exception as exc:
            self.msgs.fail(exc, "pro_address")
        self.fill()

    def set_value(self, row: ad.AddressRow, value: float | int) -> None:
        """Set once; a frozen row keeps the new value (AC-2.3)."""
        try:
            ad.set_value(row, value, self.writer.write_checked)
            if row.frozen is not None:
                ad.freeze(self.ctl.session, self.ctl.freezer, row, value)
        except Exception as exc:
            self.msgs.fail(exc, "pro_set")
        self.fill()

    def set_freeze(self, row: ad.AddressRow, on: bool) -> None:
        try:
            if on:
                value = row.value
                if value is None:
                    raise ValueError("This address can't be read, so there is nothing to keep.")
                ad.freeze(self.ctl.session, self.ctl.freezer, row, value)
            else:
                ad.unfreeze(self.ctl.freezer, row)
        except Exception as exc:
            self.msgs.fail(exc, "pro_freeze")
        self.fill()

    def _retype(self, row: ad.AddressRow, box: QComboBox) -> None:
        if row.frozen is not None:
            ad.unfreeze(self.ctl.freezer, row)
        row.vtype = box.currentData()
        self.refresh_values()

    # -- actions --------------------------------------------------------------------------
    def do_add(self) -> None:
        text = self.ask_text(hints.TAB_ADDRESSES, hints.ADD_ADDRESS, "0x")
        if not text:
            return
        try:
            addr = ad.parse_place(text, self.ctl.session.require_game())
        except Exception as exc:
            self.msgs.fail(exc, "pro_address")
            return
        self.add(addr, ValueType.INT32)

    def do_remove(self) -> None:
        for row in self.selected_rows():
            if row.frozen is not None:
                ad.unfreeze(self.ctl.freezer, row)
            self.rows.remove(row)
        self.fill()

    def _show_memory(self) -> None:
        picked = self.selected_rows()
        if len(picked) == 1:
            self.show_memory(picked[0].address)

    def do_pointer(self) -> None:
        picked = self.selected_rows()
        if len(picked) != 1:
            return
        row = picked[0]

        def use(chain, _vtype) -> None:
            row.comment = f"pointer: {chain.label()}"
            self.msgs.say(
                hints.POINTER_FOUND.format(
                    place=ad.place_text(row.address, self.game), chain=chain.label()
                )
            )
            self.fill()

        try:
            dlg = PointerDialog(self.ctl, row.address, row.vtype, use, self)
        except Exception as exc:
            self.msgs.fail(exc, "pro_pointer")
            return
        self.exec_dialog(dlg)

    def copy_addresses(self) -> None:
        rows = self.selected_rows()
        if not rows:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        text = "\n".join(ad.place_text(r.address, self.game) for r in rows)
        if copying.copy_text(text):
            msg = hints.COPIED if len(rows) == 1 else hints.COPIED_LINES.format(n=len(rows))
            self.msgs.say(msg)

    def copy_rows(self) -> None:
        rows = self.selected_rows()
        if not rows:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        lines: list[str] = []
        for r in rows:
            val = "??" if r.value is None else r.vtype.text(r.value)
            place = ad.place_text(r.address, self.game)
            parts = [p for p in (r.description, place, r.vtype.name.lower(), val, r.comment) if p]
            lines.append("\t".join(parts))
        if copying.copy_text("\n".join(lines)):
            msg = hints.COPIED if len(lines) == 1 else hints.COPIED_LINES.format(n=len(lines))
            self.msgs.say(msg)

    def do_make_cheat(self) -> list[Cheat]:
        picked = self.selected_rows()
        if not picked or not self.running:
            return []
        try:
            created = [ad.as_cheat(self.ctl.session, row) for row in picked]
        except Exception as exc:
            self.msgs.fail(exc, "pro_make_cheat")
            return []
        cf = self.ctl.ensure_file()
        cf.cheats.extend(created)
        self.ctl.cheats_changed.emit()
        if len(created) == 1:
            self.msgs.say(hints.ADDR_MADE_ONE.format(name=created[0].name))
        else:
            self.msgs.say(hints.ADDR_MADE_MANY.format(n=len(created)))
        return created

    def do_save_list(self) -> None:
        if not self.rows:
            return
        game = self.game
        suggested = (
            str(ad.default_list_path(game.title_id, game.version))
            if game is not None
            else "addresses.json"
        )
        path = self.pick_save_file(suggested)
        if not path:
            return
        try:
            saved = ad.save_list(path, self.rows, game)
        except Exception as exc:
            self.msgs.fail(exc, "pro_address_save")
            return
        self.msgs.say(hints.ADDR_SAVED_LIST.format(n=len(self.rows), path=saved))

    def do_load_list(self) -> None:
        try:
            game = self.ctl.session.require_game()
        except Exception as exc:
            self.msgs.fail(exc, "pro_address_load")
            return
        suggested = str(ad.default_list_path(game.title_id, game.version))
        path = self.pick_load_file(suggested)
        if not path:
            return
        try:
            loaded = ad.load_list(path, game)
        except Exception as exc:
            self.msgs.fail(exc, "pro_address_load")
            return
        by_key = {(r.address, r.vtype): r for r in self.rows}
        for item in loaded:
            existing = by_key.get((item.address, item.vtype))
            if existing is not None:
                if item.description:
                    existing.description = item.description
                if item.group:
                    existing.group = item.group
                if item.comment:
                    existing.comment = item.comment
            else:
                self.rows.append(item)
                by_key[(item.address, item.vtype)] = item
        self.refresh_values()
        self.msgs.say(hints.ADDR_LOADED_LIST.format(n=len(loaded), path=path))

    def _build_menu(self, menu: QMenu) -> None:
        rows = self.selected_rows()
        if not rows:
            return
        one = len(rows) == 1
        picked = 0 < len(rows) <= MAX_WATCH_SLOTS
        menu.addAction(hints.COPY_ADDRESS if one else hints.COPY_ADDRESSES, self.copy_addresses)
        menu.addAction(hints.COPY_ROWS, self.copy_rows)
        menu.addSeparator()
        mem = menu.addAction(hints.SHOW_MEMORY, self._show_memory)
        mem.setEnabled(one)
        writes = menu.addAction(hints.FIND_WRITES, lambda: self.find_what("write"))
        writes.setEnabled(picked)
        accesses = menu.addAction(hints.FIND_ACCESSES, lambda: self.find_what("access"))
        accesses.setEnabled(picked)
        ptr = menu.addAction("Pointer scan...", self.do_pointer)
        ptr.setEnabled(one)
        mk = menu.addAction(hints.ADDR_MAKE_CHEAT, self.do_make_cheat)
        mk.setEnabled(self.running)
        menu.addSeparator()
        menu.addAction("Remove", self.do_remove)

    def closing(self) -> None:
        self._refresh_timer.stop()
        for row in self.rows:
            if row.frozen is not None:
                ad.unfreeze(self.ctl.freezer, row)
