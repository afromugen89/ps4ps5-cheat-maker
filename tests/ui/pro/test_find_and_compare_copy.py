"""Code view Ctrl+F find bar and Compare-objects table copy."""

from __future__ import annotations

import struct

from PySide6.QtCore import QItemSelection, QItemSelectionModel
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QMenu

from cheatmaker.core.pro import code_page as cp
from cheatmaker.core.pro import compare as pc_compare
from cheatmaker.ui import copying
from cheatmaker.ui.pro import hints
from cheatmaker.ui.pro.compare_dialog import ObjectCompareDialog


def _select_rows(table, rows: list[int]) -> None:
    sel = QItemSelection()
    model = table.model()
    for r in rows:
        sel.select(model.index(r, 0), model.index(r, 0))
    table.selectionModel().select(
        sel,
        QItemSelectionModel.SelectionFlag.ClearAndSelect | QItemSelectionModel.SelectionFlag.Rows,
    )


# -- pure helpers -------------------------------------------------------------------------------
def test_find_matches_ignores_case_and_spaces() -> None:
    hay = [
        "eboot.bin+0x10 0x410 c5 f2 5c c0 vsubss xmm0, xmm1, xmm0",
        "eboot.bin+0x14 0x414 c5 fa 11 83 44 86 00 00 vmovss [rbx+0x8644], xmm0",
        "eboot.bin+0x1c 0x41c c3 ret",
    ]
    assert cp.find_matches(hay, "RBX + 0x8644") == [1]
    assert cp.find_matches(hay, "C5 F2 5C C0") == [0]
    assert cp.find_matches(hay, "xmm0") == [0, 1]
    assert cp.find_matches(hay, "0x41c") == [2]
    assert cp.find_matches(hay, "   ") == []
    assert cp.find_matches(hay, "nothere") == []


def test_format_table_aligns_columns() -> None:
    text = copying.format_table(["Offset", "Player"], [["+0x8c ★", "0x44"], ["+0x9c", "0x3e"]])
    lines = text.splitlines()
    assert lines[0].split() == ["Offset", "Player"]
    assert set(lines[1].replace(" ", "")) == {"-"}
    assert lines[2].startswith("+0x8c ★  0x44")
    assert lines[3].index("0x3e") == lines[2].index("0x44")
    assert copying.format_table(["A"], []) == ""


# -- Code tab find bar --------------------------------------------------------------------------
def test_code_tab_find_bar_next_prev_and_wrap(pro) -> None:
    code = pro.code
    g = pro.game
    assert g is not None
    code.go(g.module_base)
    assert len(code.rows) >= 4
    assert code.find_bar.isHidden()

    code.open_find()
    assert not code.find_bar.isHidden()

    # search for an instruction text that exists on the page
    word = code.rows[2].text.split()[0]
    _select_rows(code.table, [0])
    code.find_edit.setText(word.upper())
    assert 2 in code.matches
    first = code.matches[0]
    assert code.selected_line() is code.rows[first]
    assert code.find_count.text() == hints.FIND_COUNT.format(i=1, n=len(code.matches))

    # next walks forward then wraps; previous wraps backwards
    for k in range(1, len(code.matches)):
        code.find_next()
        assert code.selected_line() is code.rows[code.matches[k]]
    code.find_next()
    assert code.selected_line() is code.rows[code.matches[0]]
    code.find_prev()
    assert code.selected_line() is code.rows[code.matches[-1]]

    # an address finds its row
    target = code.rows[3]
    code.find_edit.setText(f"{target.ip:#x}")
    assert 3 in code.matches

    code.find_edit.setText("definitely-not-an-instruction")
    assert code.matches == []
    assert code.find_count.text() == hints.FIND_NONE
    assert not code.find_next_btn.isEnabled()

    code.close_find()
    assert code.find_bar.isHidden()


# -- Compare objects copy -----------------------------------------------------------------------
def _comparison() -> pc_compare.ObjectComparison:
    player = bytearray(0x40)
    e1 = bytearray(0x40)
    e2 = bytearray(0x40)
    struct.pack_into("<I", player, 0x8C % 0x40, 0x44)
    struct.pack_into("<I", player, 0x10, 0x12F88)
    struct.pack_into("<I", e1, 0x10, 0x12F92)
    struct.pack_into("<I", e2, 0x10, 0x122AE)
    return pc_compare.compare_snapshots(
        0x2044D1F80,
        bytes(player),
        [0x2044D4120, 0x2053EC710],
        [bytes(e1), bytes(e2)],
        base_reg="rdi",
    )


def test_compare_dialog_copies_rows_and_whole_table(pro) -> None:
    dlg = ObjectCompareDialog(pro.ctl, pro.tasks, pro.msgs, [0x2044D1F80])
    dlg.comparison = _comparison()
    dlg._fill_table()
    assert dlg.table.rowCount() == 2
    assert dlg.copy_table_btn.isEnabled()

    dlg.copy_table()
    text = QGuiApplication.clipboard().text()
    lines = text.splitlines()
    assert "0x2044d1f80" in lines[0]  # summary names the player
    assert "Other 1 (0x2044d4120)" in lines[1] and "Other 2 (0x2053ec710)" in lines[1]
    assert len(lines) == 2 + 1 + 2  # summary, header, rule, 2 rows
    assert any("0x12f88" in ln and "0x12f92" in ln and "0x122ae" in ln for ln in lines)

    _select_rows(dlg.table, [1])
    dlg.copy_rows()
    rows_text = QGuiApplication.clipboard().text().splitlines()
    assert len(rows_text) == 4
    assert rows_text[3].split()[0] == dlg.table.item(1, 0).text().split()[0]

    menu = QMenu(dlg)
    dlg._build_menu(menu)
    texts = [a.text() for a in menu.actions() if not a.isSeparator()]
    assert texts == [hints.COPY_ROWS, hints.COPY_TABLE, hints.COMPARE_COPY]
