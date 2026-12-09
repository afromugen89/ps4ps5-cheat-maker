"""Addresses as the Pro window shows and reads them (``eboot.bin+0x5e1536c``)."""

from __future__ import annotations

import itertools
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

from cheatmaker.core.cheats import MAIN_MODULE, Cheat, Location
from cheatmaker.core.freezer import Freezer
from cheatmaker.core.pro.badge import Badge, badge
from cheatmaker.core.session import GameInfo, Session
from cheatmaker.core.values import ValueType
from cheatmaker.errors import ConsoleBusy, ReadFailed

log = logging.getLogger(__name__)
_ROW_IDS = itertools.count(1)
LIST_FORMAT_VERSION = 1

_PLACE = re.compile(
    r"^\s*(?:(?P<module>[\w.\-]+)?\s*\+\s*)?(?P<num>(?:0x)?[0-9a-f]+)h?\s*$", re.IGNORECASE
)
BAD_PLACE = "Type an address like eboot.bin+0x1234, +0x1234 or 0x41234."


def parse_place(text: str, game: GameInfo) -> int:
    """The absolute address for what the player typed. ``eboot.bin+X`` / ``+X`` is X
    from the game's module start; a bare number is an address when it is at or above
    the module start, otherwise an offset into the module. Numbers are hex. ValueError
    with ``BAD_PLACE`` for anything else."""
    m = _PLACE.match(text)
    if m is None:
        raise ValueError(BAD_PLACE)
    module = m["module"]
    if module is not None and module.lower() not in (MAIN_MODULE, game.process.lower()):
        raise ValueError(f"Only the game's own module ({MAIN_MODULE}) can be used here.")
    num = int(m["num"], 16)
    explicit = "+" in text
    if explicit or num < game.module_base:
        return game.module_base + num
    return num


def place_text(addr: int, game: GameInfo | None) -> str:
    """``eboot.bin+0x1234`` inside the game's module, else ``0x...``."""
    if game is not None and game.module_base <= addr < game.module_end:
        return f"{MAIN_MODULE}+{addr - game.module_base:#x}"
    return f"{addr:#x}"


# -- the address list (spec PR-2) ---------------------------------------------------------
@dataclass
class AddressRow:
    """One address the player keeps: what it is, how to read it, and its freeze."""

    address: int
    vtype: ValueType
    description: str = ""
    group: str = ""
    comment: str = ""
    value: float | int | None = None  # as last read; None: couldn't be read
    frozen: float | int | None = None  # the value kept while frozen
    row_id: int = field(default_factory=lambda: next(_ROW_IDS))

    @property
    def key(self) -> str:
        return freeze_key(self.row_id, self.address)


def freeze_key(row_id: int, addr: int) -> str:
    """The Freezer key of a Pro address-list freeze: never a guided one's, and one per
    row (two rows on one address, e.g. as two types, freeze separately)."""
    return f"pro:{row_id}:{addr:x}"


def read_values(session: Session, rows: Sequence[AddressRow]) -> list[float | int | None]:
    """Each row's value now (None where it can't be read; the link stays up)."""
    game = session.require_game()
    client = session.require_client()
    out: list[float | int | None] = []
    for row in rows:
        try:
            out.append(row.vtype.decode(client.read(game.pid, row.address, row.vtype.size)))
        except ConsoleBusy:
            raise
        except ReadFailed:
            out.append(None)
    return out


def set_value(row: AddressRow, value: float | int, write) -> None:
    """Write ``value`` once at the row's address (``write(addr, data, source)``: the
    Pro writer, which logs and reads back)."""
    write(row.address, row.vtype.encode(value), "address_list")
    row.value = value


def freeze(session: Session, freezer: Freezer, row: AddressRow, value: float | int) -> None:
    """Keep writing ``value`` (the Freezer's rate, at least 10 a second; AC-2.3)."""
    game = session.require_game()
    freezer.freeze(row.key, [(game.pid, row.address, row.vtype.encode(value))])
    row.frozen = value
    log.info("action=pro_freeze addr=%#x type=%s", row.address, row.vtype.name)


def unfreeze(freezer: Freezer, row: AddressRow) -> None:
    freezer.unfreeze(row.key)
    row.frozen = None


def as_cheat(session: Session, row: AddressRow) -> Cheat:
    """The cheat this row would make: its value written at its place, frozen when the
    row is (a heap address is this session only)."""
    kind, offset = session.classify(row.address)
    value = row.frozen if row.frozen is not None else row.value
    data = row.vtype.encode(value if value is not None else 0)
    return Cheat(
        row.description or place_text(row.address, session.game),
        [Location(kind, offset, data, data)],
        freeze=row.frozen is not None,
        value_type=row.vtype,
    )


def row_badge(session: Session, row: AddressRow) -> Badge:
    """PC only on the heap; CheatRunner, "written once", for a frozen static (AC-2.3)."""
    return badge(as_cheat(session, row))


# -- JSON save / load --------------------------------------------------------------------
def default_list_path(title_id: str, version: str) -> Path:
    """Default per-game address list JSON path under ``app_data_dir()/address_lists``."""
    from cheatmaker.paths import app_data_dir

    safe_ver = re.sub(r"[^A-Za-z0-9._-]", "_", version)
    return app_data_dir() / "address_lists" / f"{title_id.upper()}_{safe_ver}.json"


def rows_to_dict(rows: Sequence[AddressRow], game: GameInfo | None = None) -> dict:
    """Serialize address-list rows to a JSON-compatible dictionary."""
    return {
        "format_version": LIST_FORMAT_VERSION,
        "title_id": game.title_id if game is not None else "",
        "version": game.version if game is not None else "",
        "rows": [
            {
                "place": place_text(r.address, game),
                "type": r.vtype.name.lower(),
                "description": r.description,
                "group": r.group,
                "comment": r.comment,
            }
            for r in rows
        ],
    }


def rows_from_dict(data: object, game: GameInfo) -> list[AddressRow]:
    """Deserialize address-list rows resolved against ``game`` (always unfrozen)."""
    if not isinstance(data, dict):
        raise ValueError("Address list file must contain a JSON object.")
    raw_rows = data.get("rows")
    if not isinstance(raw_rows, list):
        raise ValueError("Address list file is missing its rows list.")
    out: list[AddressRow] = []
    for idx, entry in enumerate(raw_rows, 1):
        if not isinstance(entry, dict):
            raise ValueError(f"Row {idx} isn't a valid entry.")
        place = entry.get("place")
        vtype_name = entry.get("type")
        if not isinstance(place, str) or not isinstance(vtype_name, str):
            raise ValueError(f"Row {idx} is missing a place or value type.")
        addr = parse_place(place, game)
        try:
            vtype = ValueType[vtype_name.strip().upper()]
        except KeyError:
            raise ValueError(f"Row {idx} uses unknown value type {vtype_name!r}.") from None
        out.append(
            AddressRow(
                address=addr,
                vtype=vtype,
                description=str(entry.get("description") or ""),
                group=str(entry.get("group") or ""),
                comment=str(entry.get("comment") or ""),
            )
        )
    return out


def save_list(path: Path | str, rows: Sequence[AddressRow], game: GameInfo | None = None) -> Path:
    dest = Path(path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(rows_to_dict(rows, game), indent=2) + "\n", encoding="utf-8")
    return dest


def load_list(path: Path | str, game: GameInfo) -> list[AddressRow]:
    src = Path(path)
    try:
        raw = json.loads(src.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"Couldn't read {src.name}: {exc.msg}.") from None
    return rows_from_dict(raw, game)


__all__ = [
    "BAD_PLACE",
    "LIST_FORMAT_VERSION",
    "AddressRow",
    "as_cheat",
    "default_list_path",
    "freeze",
    "freeze_key",
    "load_list",
    "parse_place",
    "place_text",
    "read_values",
    "row_badge",
    "rows_from_dict",
    "rows_to_dict",
    "save_list",
    "set_value",
    "unfreeze",
]
