"""Player vs Enemy object comparator dialog (spec PR-5 R2).

Launched from ``AccessPanel`` ("Compare objects...") once 2+ distinct objects have been
sampled. Reads up to ``COMPARE_BYTES`` (0x200) per object via ``core/pro/compare.py``,
lists player-distinguishing 4-byte fields first, previews the NASM check, and lets the
user copy or insert the condition straight into the active Cave editor.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from cheatmaker.core.pro import compare as pc_compare
from cheatmaker.core.pro.access_sampler import Operand
from cheatmaker.ui import copying
from cheatmaker.ui.controller import Controller
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.cave_editor import mono
from cheatmaker.ui.pro.tab import ProMessages
from cheatmaker.ui.tasks import TaskRunner

MAX_OTHER_COLS = 6


class ObjectCompareDialog(QDialog):
    def __init__(
        self,
        ctl: Controller,
        tasks: TaskRunner,
        msgs: ProMessages,
        objects: Sequence[int],
        *,
        default_player: int | None = None,
        operand: Operand | None = None,
        on_use_condition: Callable[[str, int, int], None] | None = None,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.ctl = ctl
        self.tasks = tasks
        self.msgs = msgs
        self.objects = [o for o in dict.fromkeys(objects) if o]
        self.operand = operand
        self.on_use_condition = on_use_condition or (lambda _r, _o, _v: None)
        self.comparison: pc_compare.ObjectComparison | None = None
        self.visible_rows: list[pc_compare.FieldRow] = []

        self.setWindowTitle(hints.COMPARE_TITLE)
        self.resize(920, 620)

        self.hint = QLabel(hints.COMPARE_HINT)
        self.hint.setWordWrap(True)

        self.player_box = QComboBox()
        for addr in self.objects:
            self.player_box.addItem(f"{addr:#x}", addr)
        if default_player in self.objects:
            self.player_box.setCurrentIndex(self.objects.index(default_player))

        self.reg_edit = QLineEdit(operand.base_name if operand is not None else "rax")
        self.reg_edit.setMaximumWidth(90)
        self.reg_edit.setFont(mono())
        self.reread_btn = QPushButton(hints.COMPARE_REREAD)

        self.unique_only = QCheckBox(hints.COMPARE_UNIQUE_ONLY)
        self.unique_only.setChecked(True)
        self.hide_same = QCheckBox(hints.COMPARE_HIDE_SAME)
        self.hide_same.setChecked(True)

        self.status = QLabel("")
        self.status.setWordWrap(True)

        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Offset", "Player (hex)", "Player (int / float)"])
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setFont(mono())

        self.snippet_view = QPlainTextEdit()
        self.snippet_view.setReadOnly(True)
        self.snippet_view.setFont(mono())
        self.snippet_view.setMaximumHeight(180)

        self.copy_btn = QPushButton(hints.COMPARE_COPY)
        self.copy_table_btn = QPushButton(hints.COMPARE_COPY_TABLE)
        self.use_btn = QPushButton(hints.COMPARE_USE)
        self.close_btn = QPushButton("Close")

        top = QHBoxLayout()
        top.addWidget(QLabel(hints.COMPARE_PLAYER))
        top.addWidget(self.player_box, 1)
        top.addWidget(QLabel(hints.COMPARE_REG))
        top.addWidget(self.reg_edit)
        top.addWidget(self.reread_btn)

        filters = QHBoxLayout()
        filters.addWidget(self.unique_only)
        filters.addWidget(self.hide_same)
        filters.addStretch(1)

        btns = QHBoxLayout()
        btns.addWidget(self.copy_btn)
        btns.addWidget(self.copy_table_btn)
        btns.addStretch(1)
        btns.addWidget(self.use_btn)
        btns.addWidget(self.close_btn)

        lay = QVBoxLayout(self)
        lay.addWidget(self.hint)
        lay.addLayout(top)
        lay.addLayout(filters)
        lay.addWidget(self.status)
        lay.addWidget(self.table, 1)
        lay.addWidget(QLabel("Condition preview (NASM):"))
        lay.addWidget(self.snippet_view)
        lay.addLayout(btns)

        self.player_box.currentIndexChanged.connect(lambda _i: self.refresh())
        self.reread_btn.clicked.connect(self.refresh)
        self.unique_only.toggled.connect(self._on_filter_changed)
        self.hide_same.toggled.connect(lambda _v: self._fill_table())
        self.table.itemSelectionChanged.connect(self._update_snippet)
        self.reg_edit.textChanged.connect(lambda _t: self._update_snippet())
        self.copy_btn.clicked.connect(self.copy_condition)
        self.copy_table_btn.clicked.connect(self.copy_table)
        copying.install_copy_shortcut(self.table, self.copy_rows)
        copying.bind_context_menu(self.table, self._build_menu)
        self.use_btn.clicked.connect(self.use_condition)
        self.close_btn.clicked.connect(self.reject)

        self._update_buttons()
        self.refresh()

    def _on_filter_changed(self, checked: bool) -> None:
        self.hide_same.setEnabled(not checked)
        self._fill_table()

    def refresh(self) -> None:
        player = self.player_box.currentData()
        if player is None or len(self.objects) < 2:
            self._update_buttons()
            return
        try:
            reg = pc_compare.normalize_reg(self.reg_edit.text() or "rax")
        except ValueError as exc:
            self.msgs.fail(exc, "pro_compare")
            return
        session = self.ctl.session
        disp = self.operand.disp if self.operand is not None else None
        objs = list(self.objects)
        self.reread_btn.setEnabled(False)

        def work() -> pc_compare.ObjectComparison:
            return pc_compare.compare_objects(session, player, objs, base_reg=reg, field_disp=disp)

        def done(comp: pc_compare.ObjectComparison) -> None:
            self.reread_btn.setEnabled(True)
            self.comparison = comp
            self._fill_table()

        def fail(exc: BaseException) -> None:
            self.reread_btn.setEnabled(True)
            self.comparison = None
            self.visible_rows = []
            self.table.setRowCount(0)
            self.snippet_view.clear()
            self.status.setText(str(exc))
            self.msgs.fail(exc, "pro_compare")
            self._update_buttons()

        self.tasks.run(work, done, fail)

    def _fill_table(self) -> None:
        comp = self.comparison
        if comp is None:
            self.visible_rows = []
            self.table.setRowCount(0)
            self._update_snippet()
            return
        shown_others = comp.others[:MAX_OTHER_COLS]
        headers = ["Offset", "Player (hex)", "Player (int / float)"] + [
            f"Other {i + 1} ({addr:#x})" for i, addr in enumerate(shown_others)
        ]
        self.table.setColumnCount(len(headers))
        self.table.setHorizontalHeaderLabels(headers)
        rows = comp.filtered(
            unique_only=self.unique_only.isChecked(),
            hide_same=self.hide_same.isChecked(),
        )
        self.visible_rows = rows
        self.table.setRowCount(len(rows))
        for k, row in enumerate(rows):
            tag = " ★" if row.unique_to_player else ""
            values = [f"+{row.offset:#x}{tag}", row.player_hex, row.player_detail] + [
                f"{v:#x}" for v in row.others_u32[:MAX_OTHER_COLS]
            ]
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                if row.unique_to_player and col == 0:
                    item.setToolTip("Value appears in Player and in no other compared object.")
                self.table.setItem(k, col, item)
        summary = hints.COMPARE_SUMMARY.format(
            player=f"{comp.player:#x}", n=len(comp.others), size=pc_compare.COMPARE_BYTES
        )
        if comp.skipped:
            summary += f" ({len(comp.skipped)} unreadable object(s) skipped.)"
        if not rows:
            summary = f"{summary}\n{hints.COMPARE_NONE}"
        self.status.setText(summary)
        self.hide_same.setEnabled(not self.unique_only.isChecked())
        if rows:
            self.table.setCurrentCell(0, 0)
            self.table.selectRow(0)
        self._update_snippet()

    def selected_field(self) -> pc_compare.FieldRow | None:
        r = self.table.currentRow()
        if not 0 <= r < len(self.visible_rows):
            return None
        return self.visible_rows[r]

    def _update_snippet(self) -> None:
        field = self.selected_field()
        if field is None:
            self.snippet_view.clear()
            self._update_buttons()
            return
        try:
            reg = pc_compare.normalize_reg(self.reg_edit.text() or "rax")
            text = pc_compare.condition_snippet(reg, field.offset, field.player_u32)
            self.snippet_view.setPlainText(text)
        except ValueError as exc:
            self.snippet_view.setPlainText(f"; {exc}")
        self._update_buttons()

    def _update_buttons(self) -> None:
        field = self.selected_field()
        valid_reg = True
        try:
            pc_compare.normalize_reg(self.reg_edit.text() or "")
        except ValueError:
            valid_reg = False
        has_snippet = field is not None and valid_reg
        self.copy_btn.setEnabled(has_snippet)
        self.copy_table_btn.setEnabled(bool(self.visible_rows))
        self.use_btn.setEnabled(has_snippet)

    def copy_condition(self) -> None:
        text = self.snippet_view.toPlainText()
        if copying.copy_text(text):
            self.msgs.say(hints.COPIED)
        else:
            self.msgs.say(hints.COPIED_NOTHING)

    def use_condition(self) -> None:
        field = self.selected_field()
        if field is None:
            return
        try:
            reg = pc_compare.normalize_reg(self.reg_edit.text() or "")
        except ValueError as exc:
            self.msgs.fail(exc, "pro_compare")
            return
        self.on_use_condition(reg, field.offset, field.player_u32)
        self.accept()

    # -- copying the table -----------------------------------------------------------------------
    def _headers(self) -> list[str]:
        model = self.table.model()
        return [
            str(model.headerData(c, Qt.Orientation.Horizontal) or "")
            for c in range(self.table.columnCount())
        ]

    def _row_cells(self, r: int) -> list[str]:
        cells = []
        for c in range(self.table.columnCount()):
            item = self.table.item(r, c)
            cells.append(item.text() if item is not None else "")
        return cells

    def _selected_row_indices(self) -> list[int]:
        rows = {i.row() for i in self.table.selectionModel().selectedRows()}
        return sorted(r for r in rows if r < self.table.rowCount())

    def table_text(self, rows: Sequence[int] | None = None) -> str:
        """The table (or ``rows`` of it) as aligned plain text, headed by the summary."""
        picked = range(self.table.rowCount()) if rows is None else rows
        body = copying.format_table(self._headers(), [self._row_cells(r) for r in picked])
        if not body:
            return ""
        summary = self.status.text().strip()
        return f"{summary}\n{body}" if summary else body

    def copy_table(self) -> None:
        text = self.table_text()
        if copying.copy_text(text):
            self.msgs.say(hints.COPIED_LINES.format(n=self.table.rowCount()))
        else:
            self.msgs.say(hints.COPIED_NOTHING)

    def copy_rows(self) -> None:
        rows = self._selected_row_indices()
        if not rows:
            self.msgs.say(hints.COPIED_NOTHING)
            return
        if copying.copy_text(self.table_text(rows)):
            self.msgs.say(hints.COPIED_LINES.format(n=len(rows)))

    def _build_menu(self, menu: QMenu) -> None:
        if not self.visible_rows:
            return
        act_rows = menu.addAction(hints.COPY_ROWS, self.copy_rows)
        act_rows.setEnabled(bool(self._selected_row_indices()))
        menu.addAction(hints.COPY_TABLE, self.copy_table)
        menu.addSeparator()
        act_cond = menu.addAction(hints.COMPARE_COPY, self.copy_condition)
        act_cond.setEnabled(self.copy_btn.isEnabled())
