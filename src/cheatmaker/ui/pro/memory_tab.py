"""The Pro Memory view (spec PR-7): 4 KiB a page, ``??`` for memory the game doesn't
have (AC-7.1), inline hex & value-inspector editing through ``ProWriter`` / ``WriteJournal``,
8-byte pointer following, and Back/Forward navigation."""

from __future__ import annotations

import math
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFormLayout,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from cheatmaker.core.pro import compile as pc_compile
from cheatmaker.core.pro import memory_page as mp
from cheatmaker.core.pro.addresses import parse_place, place_text
from cheatmaker.core.pro.journal import WriteJournal
from cheatmaker.core.values import ValueType
from cheatmaker.ui import copying
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cave_editor import mono
from cheatmaker.ui.pro.tab import ProMessages, ProTab
from cheatmaker.ui.tasks import TaskRunner

COL_TEXT = mp.ROW  # the last column: the row as text


def _parse_typed_value(text: str, vtype: ValueType) -> float | int:
    s = text.strip()
    try:
        value: float | int = float(s) if vtype.is_float else int(s, 0)
    except ValueError:
        raise ValueError(f"“{s}” isn't a {vtype.label.lower()}.") from None
    if isinstance(value, float) and not math.isfinite(value):
        raise ValueError(f"“{s}” isn't a finite number.")
    try:
        vtype.encode(value)
    except OverflowError:
        raise ValueError(f"“{s}” is out of range for {vtype.label.lower()}.") from None
    return value


class MemoryTab(ProTab):
    def __init__(
        self,
        ctl: Controller,
        tasks: TaskRunner,
        msgs: ProMessages | None = None,
        journal: WriteJournal | None = None,
    ) -> None:
        super().__init__(ctl, tasks, msgs)
        self.journal = journal
        self.writer = pc_compile.ProWriter(ctl.session, warn=self.msgs.say, journal=journal)
        self.page: mp.MemPage | None = None
        self.target: int | None = None
        self.add_address: Callable[[int, ValueType], None] = lambda a, t: None
        self.ask_text: Callable[[str, str, str], str | None] = self._ask_text
        self._gen = 0  # page requests: only the last one asked for is shown
        self._filling = False
        self._back: list[int] = []
        self._forward: list[int] = []

        self.hint = QLabel(hints.MEMORY)
        self.hint.setWordWrap(True)
        self.back_btn = QPushButton("Back")
        self.fwd_btn = QPushButton("Forward")
        self.prev_btn = QPushButton("Previous page")
        self.place = QLineEdit()
        self.place.setPlaceholderText("0x20000000 or eboot.bin+0x1234")
        self.go_btn = QPushButton("Go")
        self.next_btn = QPushButton("Next page")
        self.refresh_btn = QPushButton("Refresh")
        self.follow_btn = QPushButton(hints.MEMORY_FOLLOW_PTR)

        self.table = QTableWidget(mp.PAGE // mp.ROW, mp.ROW + 1)
        self.table.setHorizontalHeaderLabels([f"{k:X}" for k in range(mp.ROW)] + ["Text"])
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setFont(mono())
        self.table.horizontalHeader().setDefaultSectionSize(28)
        self.table.setColumnWidth(COL_TEXT, 160)

        self.selected_label = QLabel("")
        self.selected_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.values: dict[str, QLineEdit] = {}
        form = QFormLayout()
        for vt in mp.INSPECT_TYPES:
            edit = QLineEdit(mp.UNKNOWN)
            edit.setFont(mono())
            edit.setReadOnly(True)
            edit.setToolTip(hints.MEMORY_INSPECT_TIP)
            edit.returnPressed.connect(lambda v=vt, ed=edit: self.edit_value(v, ed.text()))
            self.values[vt.name] = edit
            form.addRow(vt.name.lower(), edit)
        inspector = QWidget()
        il = QVBoxLayout(inspector)
        il.addWidget(self.selected_label)
        il.addLayout(form)
        il.addWidget(self.follow_btn)
        il.addStretch(1)

        top = QHBoxLayout()
        top.addWidget(self.back_btn)
        top.addWidget(self.fwd_btn)
        top.addWidget(self.prev_btn)
        top.addWidget(self.place, 1)
        top.addWidget(self.go_btn)
        top.addWidget(self.next_btn)
        top.addWidget(self.refresh_btn)
        mid = QHBoxLayout()
        mid.addWidget(self.table, 3)
        mid.addWidget(inspector, 1)
        lay = QVBoxLayout(self.body)
        lay.addWidget(self.hint)
        lay.addLayout(top)
        lay.addLayout(mid, 1)

        self.back_btn.clicked.connect(self.go_back)
        self.fwd_btn.clicked.connect(self.go_forward)
        self.go_btn.clicked.connect(self.do_go)
        self.place.returnPressed.connect(self.do_go)
        self.prev_btn.clicked.connect(lambda: self._step(-mp.PAGE))
        self.next_btn.clicked.connect(lambda: self._step(mp.PAGE))
        self.refresh_btn.clicked.connect(self.reload)
        self.follow_btn.clicked.connect(self.follow_pointer)
        self.table.currentCellChanged.connect(lambda *_a: self._inspect())
        self.table.itemChanged.connect(self._hex_item_changed)
        copying.install_copy_shortcut(self.table, self.copy_byte)
        copying.bind_context_menu(self.table, self._build_menu)
        self._update_buttons()

    def _ask_text(self, title: str, prompt: str, default: str) -> str | None:
        text, ok = QInputDialog.getText(self, title, prompt, text=default)
        return text if ok else None

    def game_state_changed(self, new_game: bool) -> None:
        if new_game:
            self.writer = pc_compile.ProWriter(
                self.ctl.session, warn=self.msgs.say, journal=self.journal
            )
            self._back.clear()
            self._forward.clear()
        self._inspect()
        self._update_buttons()

    def _update_buttons(self) -> None:
        self.back_btn.setEnabled(bool(self._back))
        self.fwd_btn.setEnabled(bool(self._forward))
        self.prev_btn.setEnabled(self.page is not None and self.page.start >= mp.PAGE)
        self.next_btn.setEnabled(self.page is not None)
        self.refresh_btn.setEnabled(self.target is not None and self.running)
        addr = self.selected_address()
        has_ptr = (
            self.running
            and self.page is not None
            and addr is not None
            and mp.read_pointer(self.page, addr) is not None
        )
        self.follow_btn.setEnabled(has_ptr)

    # -- navigation ---------------------------------------------------------------------------
    def do_go(self) -> None:
        try:
            addr = parse_place(self.place.text(), self.ctl.session.require_game())
        except Exception as exc:
            self.msgs.fail(exc, "pro_memory")
            return
        self.go(addr)

    def _step(self, delta: int) -> None:
        if self.page is not None and self.page.start + delta >= 0:
            self.go(self.page.start + delta)

    def reload(self) -> None:
        """Re-read the currently visible address/page without pushing history."""
        if self.target is not None and self.running:
            self.go(self.target, record_history=False)

    def go_back(self) -> None:
        if not self._back:
            return
        prev = self._back.pop()
        if self.target is not None:
            self._forward.append(self.target)
        self.go(prev, record_history=False)

    def go_forward(self) -> None:
        if not self._forward:
            return
        nxt = self._forward.pop()
        if self.target is not None:
            self._back.append(self.target)
        self.go(nxt, record_history=False)

    def follow_pointer(self) -> None:
        addr = self.selected_address()
        if addr is None or self.page is None:
            return
        ptr = mp.read_pointer(self.page, addr)
        if ptr is None:
            self.msgs.say(hints.MEMORY_NO_POINTER)
            return
        self.go(ptr)
        self.msgs.say(hints.MEMORY_FOLLOWED.format(place=place_text(ptr, self.game)))

    def go(self, addr: int, *, record_history: bool = True) -> None:
        """Show the page holding ``addr`` with that byte selected (also "Show in Memory")."""
        if record_history and self.target is not None and self.target != addr:
            self._back.append(self.target)
            self._forward.clear()
        self._gen += 1
        gen, session = self._gen, self.ctl.session

        def failed(exc: BaseException) -> None:
            if gen == self._gen:
                self.msgs.fail(exc, "pro_memory")
                self._update_buttons()

        self.tasks.run(
            lambda: mp.read_page(session, addr), lambda page: self._loaded(gen, page, addr), failed
        )

    def _loaded(self, gen: int, page: mp.MemPage, addr: int) -> None:
        if gen != self._gen:
            return  # a newer page was asked for
        self.page, self.target = page, addr
        self.place.setText(place_text(addr, self.game))
        rows = len(page.data) // mp.ROW
        self._filling = True
        try:
            self.table.setVerticalHeaderLabels(
                [f"{page.start + r * mp.ROW:X}" for r in range(rows)]
            )
            for r in range(rows):
                row = page.data[r * mp.ROW : (r + 1) * mp.ROW]
                for c, b in enumerate(row):
                    item = QTableWidgetItem(mp.hex_cell(b))
                    if b is None:
                        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                    else:
                        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsEditable)
                    self.table.setItem(r, c, item)
                text_item = QTableWidgetItem(mp.text_cell(row))
                text_item.setFlags(text_item.flags() & ~Qt.ItemFlag.ItemIsEditable)
                self.table.setItem(r, COL_TEXT, text_item)
            at = addr - page.start
            self.table.setCurrentCell(at // mp.ROW, at % mp.ROW)
            self.table.scrollToItem(self.table.currentItem())
        finally:
            self._filling = False
        self._inspect()
        self._update_buttons()

    # -- inspection & editing -----------------------------------------------------------------
    def selected_address(self) -> int | None:
        r, c = self.table.currentRow(), self.table.currentColumn()
        if self.page is None or r < 0 or not 0 <= c < mp.ROW:
            return None
        return self.page.start + r * mp.ROW + c

    def _inspect(self) -> None:
        addr = self.selected_address()
        if addr is None or self.page is None:
            for ed in self.values.values():
                ed.setReadOnly(True)
            self._update_buttons()
            return
        self.selected_label.setText(hints.MEMORY_SELECTED.format(place=place_text(addr, self.game)))
        for vt, text in mp.inspect(self.page, addr):
            ed = self.values[vt.name]
            ed.setText(text)
            ed.setReadOnly(text == mp.UNKNOWN or not self.running)
        self._update_buttons()

    def _sync_cells(self, addr: int, count: int) -> None:
        if self.page is None or count <= 0:
            return
        lo = max(0, addr - self.page.start)
        hi = min(len(self.page.data), addr - self.page.start + count)
        rows = range(lo // mp.ROW, (max(lo, hi - 1)) // mp.ROW + 1)
        self._filling = True
        try:
            for r in rows:
                row = self.page.data[r * mp.ROW : (r + 1) * mp.ROW]
                for c, b in enumerate(row):
                    item = self.table.item(r, c)
                    cell = mp.hex_cell(b)
                    if item is not None and item.text() != cell:
                        item.setText(cell)
                text_item = self.table.item(r, COL_TEXT)
                txt = mp.text_cell(row)
                if text_item is not None and text_item.text() != txt:
                    text_item.setText(txt)
        finally:
            self._filling = False

    def write_at(self, addr: int, data: bytes) -> bool:
        """Write ``data`` into mapped memory at ``addr`` via ``ProWriter`` + ``WriteJournal``."""
        if self.page is None or not self.running:
            return False
        try:
            updated = mp.write_bytes(
                self.page, addr, data, self.writer.write_checked, source="memory_view"
            )
        except Exception as exc:
            self.msgs.fail(exc, "pro_memory_write")
            self._sync_cells(addr, len(data))
            self._inspect()
            return False
        self.page = updated
        self._sync_cells(addr, len(data))
        self._inspect()
        self.msgs.say(hints.MEMORY_WROTE.format(n=len(data), place=place_text(addr, self.game)))
        return True

    def _hex_item_changed(self, item: QTableWidgetItem) -> None:
        if self._filling or self.page is None:
            return
        r, c = item.row(), item.column()
        if not 0 <= r < mp.PAGE // mp.ROW or not 0 <= c < mp.ROW:
            return
        addr = self.page.start + r * mp.ROW + c
        try:
            byte = mp.parse_hex_byte(item.text())
        except Exception as exc:
            self.msgs.fail(exc, "pro_memory_write")
            self._sync_cells(addr, 1)
            return
        old = self.page.known(addr, 1)
        if old == bytes([byte]):
            self._sync_cells(addr, 1)
            return
        self.write_at(addr, bytes([byte]))

    def edit_value(self, vt: ValueType, text: str) -> bool:
        """Write an edited inspector value at the selected address."""
        addr = self.selected_address()
        if addr is None or self.page is None or not self.running:
            return False
        if self.page.known(addr, vt.size) is None:
            self.msgs.say("Cannot write to unknown or unmapped memory (??).")
            self._inspect()
            return False
        try:
            val = _parse_typed_value(text, vt)
            data = vt.encode(val)
        except Exception as exc:
            self.msgs.fail(exc, "pro_memory_write")
            self._inspect()
            return False
        if self.page.known(addr, vt.size) == data:
            self._inspect()
            return False
        return self.write_at(addr, data)

    def do_edit_bytes(self) -> None:
        addr = self.selected_address()
        if addr is None or self.page is None or not self.running:
            return
        cur = self.page.known(addr, 4) or self.page.known(addr, 1)
        default = cur.hex(" ").upper() if cur is not None else ""
        text = self.ask_text(
            hints.MEMORY_EDIT_BYTES,
            hints.MEMORY_EDIT_BYTES_PROMPT.format(place=place_text(addr, self.game)),
            default,
        )
        if not text:
            return
        try:
            data = mp.parse_hex_bytes(text)
        except Exception as exc:
            self.msgs.fail(exc, "pro_memory_write")
            return
        self.write_at(addr, data)

    # -- clipboard & actions ------------------------------------------------------------------
    def copy_address(self) -> None:
        addr = self.selected_address()
        if addr is None:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        if copying.copy_text(place_text(addr, self.game)):
            self.msgs.say(hints.COPIED)

    def copy_byte(self) -> None:
        addr = self.selected_address()
        if addr is None or self.page is None:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        item = self.table.currentItem()
        if item is not None and copying.copy_text(item.text()):
            self.msgs.say(hints.COPIED)

    def copy_row_hex(self) -> None:
        if self.page is None:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        r = self.table.currentRow()
        if r < 0:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        row = self.page.data[r * mp.ROW : (r + 1) * mp.ROW]
        hex_str = " ".join(mp.hex_cell(b) for b in row)
        if copying.copy_text(hex_str):
            self.msgs.say(hints.COPIED)

    def _add_selected(self) -> None:
        addr = self.selected_address()
        if addr is not None:
            self.add_address(addr, ValueType.INT32)
            self.msgs.say(hints.ADDED.format(n=1))

    def _build_menu(self, menu: QMenu) -> None:
        addr = self.selected_address()
        if addr is None or self.page is None:
            return
        menu.addAction(hints.COPY_ADDRESS, self.copy_address)
        menu.addAction(hints.COPY_BYTES, self.copy_byte)
        menu.addAction(hints.COPY_ROWS, self.copy_row_hex)
        menu.addSeparator()
        edit_act = menu.addAction(hints.MEMORY_EDIT_BYTES, self.do_edit_bytes)
        edit_act.setEnabled(self.running and self.page.known(addr, 1) is not None)
        follow_act = menu.addAction(hints.MEMORY_FOLLOW_PTR, self.follow_pointer)
        follow_act.setEnabled(self.running and mp.read_pointer(self.page, addr) is not None)
        menu.addSeparator()
        menu.addAction(hints.ACCESS_ADD, self._add_selected)
