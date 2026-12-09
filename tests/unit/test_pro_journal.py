"""Unit tests for core.pro.journal (WriteJournal) and ProWriter / compile journal hooks."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from cheatmaker.core.pro import compile as pc_compile
from cheatmaker.core.pro.journal import WriteJournal
from cheatmaker.core.pro.model import ProCheat, ProEntry
from cheatmaker.errors import WriteFailed


@dataclass
class _Game:
    pid: int = 101
    module_base: int = 0x400000
    module_end: int = 0x500000


class _Client:
    def __init__(self, base: int = 0x400000, size: int = 0x10000) -> None:
        self.base = base
        self.mem = bytearray([0x90] * size)
        self.fail_on_write: set[int] = set()

    def write_init(self, addr: int, data: bytes) -> None:
        off = addr - self.base
        self.mem[off : off + len(data)] = data

    def read(self, pid: int, addr: int, size: int) -> bytes:
        off = addr - self.base
        if off < 0 or off + size > len(self.mem):
            raise WriteFailed("out of range")
        return bytes(self.mem[off : off + size])

    def write(self, pid: int, addr: int, data: bytes) -> None:
        if addr in self.fail_on_write:
            raise WriteFailed(f"rejected write at {addr:#x}")
        off = addr - self.base
        if off < 0 or off + len(data) > len(self.mem):
            raise WriteFailed("out of range")
        self.mem[off : off + len(data)] = data


class _Session:
    def __init__(self, client: _Client, game: _Game | None = None) -> None:
        self.client = client
        self.game = game if game is not None else _Game()

    def require_game(self) -> _Game:
        return self.game

    def require_client(self) -> _Client:
        return self.client


# -- WriteJournal unit behavior -----------------------------------------------------------------
def test_journal_record_skips_noops_and_notifies() -> None:
    now = [100.0]
    journal = WriteJournal(clock=lambda: now[0])
    events: list[int] = []
    journal.on_change.append(lambda: events.append(len(journal.entries)))

    assert journal.record(101, 0x400100, b"\x90", b"\x90", "noop") is None
    assert journal.record(101, 0x400100, b"", b"", "empty") is None
    assert events == []

    e1 = journal.record(101, 0x400100, b"\x29\x48\x10", b"\x90\x90\x90", "patch1")
    now[0] = 105.0
    e2 = journal.record(101, 0x400200, b"\x74\x05", b"\x75\x05", "patch2")

    assert e1 is not None and e1.id == 1 and e1.timestamp == 100.0
    assert e2 is not None and e2.id == 2 and e2.timestamp == 105.0
    assert [e.id for e in journal.active_entries()] == [1, 2]
    assert journal.last_active() == e2
    assert events == [1, 2]


def test_journal_undo_one_and_conflict_handling() -> None:
    client = _Client()
    session = _Session(client)
    addr = 0x400100
    orig = bytes.fromhex("29 48 10")
    new = b"\x90\x90\x90"
    client.write_init(addr, new)

    journal = WriteJournal()
    entry = journal.record(101, addr, orig, new, "quick test")
    assert entry is not None

    undone = journal.undo_one(session, entry.id)  # type: ignore[arg-type]
    assert undone.undone is True
    assert client.read(101, addr, 3) == orig
    assert journal.active_entries() == []
    assert journal.last_active() is None

    with pytest.raises(ValueError, match="already undone"):
        journal.undo_one(session, entry.id)  # type: ignore[arg-type]

    # Conflict check when another write overwrote memory meanwhile
    e2 = journal.record(101, addr, orig, new, "second")
    assert e2 is not None
    client.write_init(addr, b"\xcc\xcc\xcc")
    with pytest.raises(pc_compile.SiteChanged):
        journal.undo_one(session, e2.id)  # type: ignore[arg-type]

    forced = journal.undo_one(session, e2.id, force=True)  # type: ignore[arg-type]
    assert forced.undone is True
    assert client.read(101, addr, 3) == orig


def test_journal_undo_wrong_pid_and_undo_all_reverse_order() -> None:
    client = _Client()
    session = _Session(client, _Game(pid=202))
    journal = WriteJournal()

    old_entry = journal.record(101, 0x400100, b"\x11", b"\x22", "old-run")
    assert old_entry is not None
    with pytest.raises(Exception, match="earlier game run"):
        journal.undo_one(session, old_entry.id)  # type: ignore[arg-type]
    journal.clear()
    assert journal.entries == []

    # Sequential edits at the SAME address must undo newest -> oldest to land on very first bytes
    a = 0x400300
    client.write_init(a, b"\xcc")
    e1 = journal.record(202, a, b"\xaa", b"\xbb", "step1")
    e2 = journal.record(202, a, b"\xbb", b"\xcc", "step2")
    assert e1 is not None and e2 is not None

    undone = journal.undo_all(session)  # type: ignore[arg-type]
    assert [e.id for e in undone] == [e2.id, e1.id]
    assert client.read(202, a, 1) == b"\xaa"
    assert journal.active_entries() == []


# -- ProWriter & compile integration ------------------------------------------------------------
def test_new_nop_entry_length_and_new_bytes_entry() -> None:
    client = _Client()
    session = _Session(client)
    site1 = 0x400200
    orig = bytes.fromhex("89 48 10 B8 01 00 00 00")  # 8 bytes
    client.write_init(site1, orig)

    nop_span = pc_compile.new_nop_entry(session, 0x200, length=len(orig))  # type: ignore[arg-type]
    assert nop_span.kind == "nop"
    assert nop_span.off == orig
    assert nop_span.on == b"\x90" * 8

    custom_on = bytes.fromhex("90 90 90 B8 E7 03 00 00")
    patch_entry = pc_compile.new_bytes_entry(
        session,
        0x200,
        custom_on,
        orig,  # type: ignore[arg-type]
    )
    assert patch_entry.kind == "bytes"
    assert patch_entry.off == orig
    assert patch_entry.on == custom_on


def test_pro_writer_journal_records_enable_disable_and_rolls_back_failure() -> None:
    client = _Client()
    session = _Session(client)
    journal = WriteJournal()
    writer = pc_compile.ProWriter(session, journal=journal)  # type: ignore[arg-type]

    # Single-entry cheat enables cleanly and records in journal
    client.write_init(0x400100, b"\x89\x48\x10")
    client.write_init(0x400120, b"\x89\x50\x14")
    pc = ProCheat(
        "c1",
        "Test Patch",
        entries=[
            ProEntry("nop", 0x100, b"\x89\x48\x10", b"\x90\x90\x90"),
            ProEntry("bytes", 0x120, b"\x89\x50\x14", b"\x90\x90\x90"),
        ],
    )
    pc_compile.enable(session, pc, writer, [])  # type: ignore[arg-type]
    assert len(journal.active_entries()) == 2
    assert client.read(101, 0x400100, 3) == b"\x90\x90\x90"
    assert client.read(101, 0x400120, 3) == b"\x90\x90\x90"

    # Undo all restores both sites cleanly
    journal.undo_all(session, writer=writer)  # type: ignore[arg-type]
    assert client.read(101, 0x400100, 3) == b"\x89\x48\x10"
    assert client.read(101, 0x400120, 3) == b"\x89\x50\x14"
    assert journal.active_entries() == []

    # record=False does not append to journal
    writer.write(0x400100, b"\x89\x48\x10", "silent", old=b"\x90\x90\x90", record=False)
    assert journal.entries == [] or len(journal.active_entries()) == 0

    # Enable + disable records both write and restore
    pc_compile.enable(session, pc, writer, [])  # type: ignore[arg-type]
    assert len(journal.active_entries()) == 2
    pc_compile.disable(session, pc, writer, sleep=lambda _s: None)  # type: ignore[arg-type]
    assert client.read(101, 0x400100, 3) == b"\x89\x48\x10"
    assert client.read(101, 0x400120, 3) == b"\x89\x50\x14"
    assert len(journal.active_entries()) == 4

    # Mid-enable write failure rolls back BOTH memory and journal entries appended for this enable
    before_fail = len(journal.entries)
    client.fail_on_write.add(0x400120)
    with pytest.raises(WriteFailed):
        pc_compile.enable(session, pc, writer, [])  # type: ignore[arg-type]
    assert client.read(101, 0x400100, 3) == b"\x89\x48\x10"
    assert len(journal.entries) == before_fail
