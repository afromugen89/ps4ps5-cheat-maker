"""Pro write journal and safe undo (spec PR-13).

Every write sent through ``ProWriter`` can be recorded here (address, old bytes, new
bytes, timestamp, source) so the user can inspect recent patches and undo one or all of
them in reverse order, reading back each site to verify restoration.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from cheatmaker.core.session import Session
from cheatmaker.errors import CheatMakerError

if TYPE_CHECKING:
    from cheatmaker.core.pro.compile import ProWriter

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class JournalEntry:
    """One recorded Pro memory/code write."""

    id: int
    timestamp: float
    pid: int
    address: int
    old: bytes
    new: bytes
    source: str
    undone: bool = False


class WriteJournal:
    """In-memory history of Pro writes for the current game session."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._next_id = 1
        self.entries: list[JournalEntry] = []
        self.on_change: list[Callable[[], None]] = []

    def _notify(self) -> None:
        for cb in list(self.on_change):
            cb()

    def record(
        self, pid: int, address: int, old: bytes, new: bytes, source: str
    ) -> JournalEntry | None:
        """Record a write when bytes actually changed; skips no-ops."""
        if old == new or not new:
            return None
        entry = JournalEntry(
            id=self._next_id,
            timestamp=self._clock(),
            pid=pid,
            address=address,
            old=bytes(old),
            new=bytes(new),
            source=source,
        )
        self._next_id += 1
        self.entries.append(entry)
        self._notify()
        return entry

    def active_entries(self) -> list[JournalEntry]:
        """Entries not yet undone, oldest first."""
        return [e for e in self.entries if not e.undone]

    def last_active(self) -> JournalEntry | None:
        """Most recent active entry, or None when everything has been undone."""
        for e in reversed(self.entries):
            if not e.undone:
                return e
        return None

    def rollback_since(self, index: int) -> None:
        """Drop entries appended from ``index`` onward (used when an atomic enable rolls back)."""
        if 0 <= index < len(self.entries):
            del self.entries[index:]
            self._notify()

    def undo_one(
        self,
        session: Session,
        entry_id: int,
        writer: ProWriter | None = None,
        *,
        force: bool = False,
    ) -> JournalEntry:
        """Restore ``entry.old`` at ``entry.address`` and read back to verify."""
        from cheatmaker.core.pro.compile import ProWriter, SiteChanged

        idx = next((i for i, e in enumerate(self.entries) if e.id == entry_id), None)
        if idx is None:
            raise ValueError(f"Unknown journal entry #{entry_id}.")
        entry = self.entries[idx]
        if entry.undone:
            raise ValueError(f"Journal entry #{entry_id} was already undone.")
        game = session.require_game()
        if game.pid != entry.pid:
            raise CheatMakerError("That write belonged to an earlier game run.")
        client = session.require_client()
        found = client.read(game.pid, entry.address, len(entry.old))
        if not force and found not in (entry.new, entry.old):
            raise SiteChanged([(entry.address, entry.new, found)])
        w = writer if writer is not None else ProWriter(session)
        w.write_checked(entry.address, entry.old, f"undo:{entry.source}", record=False)
        updated = replace(entry, undone=True)
        self.entries[idx] = updated
        log.info(
            "action=pro_journal_undo id=%d addr=%#x source=%s",
            entry.id,
            entry.address,
            entry.source,
        )
        self._notify()
        return updated

    def undo_all(
        self,
        session: Session,
        writer: ProWriter | None = None,
        *,
        force: bool = False,
    ) -> list[JournalEntry]:
        """Undo every active write in reverse chronological order (AC-13.1)."""
        from cheatmaker.core.pro.compile import ProWriter

        active = list(reversed(self.active_entries()))
        if not active:
            return []
        w = writer if writer is not None else ProWriter(session)
        undone: list[JournalEntry] = []
        for entry in active:
            undone.append(self.undo_one(session, entry.id, w, force=force))
        return undone

    def clear(self) -> None:
        if not self.entries:
            return
        self.entries.clear()
        self._notify()


__all__ = ["JournalEntry", "WriteJournal"]
