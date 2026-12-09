"""A 4 KiB page of game memory for the Pro Memory view (spec PR-7).

Only the parts of the page inside readable memory maps are read; everything else is
unknown and shown as ``??`` (AC-7.1). NG answers reads in unmapped gaps with zeros, so
the map, not a read error, says what is unknown. A read that fails anyway leaves its
part unknown too, and never drops the connection.
"""

from __future__ import annotations

import logging
import re
import struct
from collections.abc import Callable
from dataclasses import dataclass

from cheatmaker.core.session import Session
from cheatmaker.core.values import ValueType
from cheatmaker.errors import ConsoleBusy, ReadFailed

log = logging.getLogger(__name__)

PAGE = 0x1000
ROW = 16
UNKNOWN = "??"
INSPECT_TYPES = (
    ValueType.INT8,
    ValueType.UINT8,
    ValueType.INT16,
    ValueType.UINT16,
    ValueType.INT32,
    ValueType.UINT32,
    ValueType.INT64,
    ValueType.UINT64,
    ValueType.FLOAT,
    ValueType.DOUBLE,
)
"""Every PR-2 number type, in the order the value inspector lists them."""
_HEX_BYTE = re.compile(r"^(?:0x)?([0-9a-f]{1,2})h?$", re.IGNORECASE)


@dataclass(frozen=True)
class MemPage:
    start: int
    data: tuple[int | None, ...]  # one entry per byte; None: unknown

    def known(self, addr: int, size: int) -> bytes | None:
        """``size`` bytes at ``addr`` when they are all on the page and known."""
        at = addr - self.start
        if at < 0 or at + size > len(self.data):
            return None
        part = self.data[at : at + size]
        if any(b is None for b in part):
            return None
        return bytes(part)  # type: ignore[arg-type]


def page_start(addr: int) -> int:
    return addr & ~(PAGE - 1)


def read_page(session: Session, addr: int) -> MemPage:
    """The 4 KiB page holding ``addr``."""
    game = session.require_game()
    client = session.require_client()
    start = page_start(addr)
    end = start + PAGE
    data: list[int | None] = [None] * PAGE
    for m in client.maps(game.pid):
        lo, hi = max(m.start, start), min(m.end, end)
        if lo >= hi or not m.readable:
            continue
        try:
            got = client.read(game.pid, lo, hi - lo)
        except ConsoleBusy:
            raise
        except ReadFailed as exc:
            log.info("action=pro_memory addr=%#x len=%d unreadable: %s", lo, hi - lo, exc)
            continue
        data[lo - start : lo - start + len(got)] = got
    return MemPage(start, tuple(data))


def hex_cell(b: int | None) -> str:
    return UNKNOWN if b is None else f"{b:02X}"


def text_cell(row: tuple[int | None, ...]) -> str:
    return "".join("?" if b is None else chr(b) if 0x20 <= b < 0x7F else "." for b in row)


def inspect(page: MemPage, addr: int) -> list[tuple[ValueType, str]]:
    """The value at ``addr`` as every PR-2 type; ``??`` where a byte is unknown or the
    value runs off the page."""
    out = []
    for vt in INSPECT_TYPES:
        raw = page.known(addr, vt.size)
        out.append((vt, UNKNOWN if raw is None else vt.text(vt.decode(raw))))
    return out


def parse_hex_byte(text: str) -> int:
    """Parse one hex byte (``90``, ``0x90``, ``90h``, ``A``). Raises ValueError."""
    s = text.strip()
    m = _HEX_BYTE.match(s)
    if m is None:
        raise ValueError(f"“{text.strip()}” isn't a hex byte (expected 00..FF).")
    return int(m.group(1), 16)


def parse_hex_bytes(text: str) -> bytes:
    """Parse one or more hex bytes (``90 90``, ``0x90, 0xCC``, or ``90CC``). Raises ValueError."""
    s = text.strip()
    if not s:
        raise ValueError("Type one or more hex bytes (for example: 90 90).")
    if "," in s or any(ch.isspace() for ch in s):
        tokens = [tok for part in s.split(",") for tok in part.split() if tok]
        if not tokens:
            raise ValueError("Type one or more hex bytes (for example: 90 90).")
        return bytes(parse_hex_byte(tok) for tok in tokens)
    cleaned = s[2:] if s.lower().startswith("0x") else s[:-1] if s.lower().endswith("h") else s
    if not cleaned or any(c not in "0123456789abcdefABCDEF" for c in cleaned):
        raise ValueError(f"“{s}” isn't valid hex bytes.")
    if len(cleaned) % 2:
        if len(cleaned) == 1:
            return bytes([int(cleaned, 16)])
        raise ValueError("Hex bytes must have two digits per byte (or separate them with spaces).")
    return bytes.fromhex(cleaned)


def write_bytes(
    page: MemPage,
    addr: int,
    data: bytes,
    write: Callable[..., None],
    *,
    source: str = "memory_view",
) -> MemPage:
    """Write ``data`` into mapped memory on ``page`` through ``write(addr, data, source, old=old)``.

    Refuses writes overlapping unknown/unmapped (``??``) bytes or crossing off the page,
    then returns the updated ``MemPage`` snapshot.
    """
    if not data:
        raise ValueError("Nothing to write.")
    old = page.known(addr, len(data))
    if old is None:
        raise ValueError("Cannot write to unknown or unmapped memory (??).")
    write(addr, data, source, old=old)
    at = addr - page.start
    updated = list(page.data)
    updated[at : at + len(data)] = list(data)
    return MemPage(page.start, tuple(updated))


def read_pointer(page: MemPage, addr: int) -> int | None:
    """Read an 8-byte little-endian pointer from ``page`` at ``addr``, else None."""
    raw = page.known(addr, 8)
    if raw is None:
        return None
    ptr = struct.unpack("<Q", raw)[0]
    return ptr or None


__all__ = [
    "INSPECT_TYPES",
    "PAGE",
    "ROW",
    "UNKNOWN",
    "MemPage",
    "hex_cell",
    "inspect",
    "page_start",
    "parse_hex_byte",
    "parse_hex_bytes",
    "read_page",
    "read_pointer",
    "text_cell",
    "write_bytes",
]
