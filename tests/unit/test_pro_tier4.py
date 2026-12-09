"""Tier 4 unit tests: PR-4 watch/sampler filters, PR-13 klog, PR-8 writable vars, PR-11 debugger."""

from __future__ import annotations

import socket
import struct
import threading
import time

import iced_x86 as ix
import pytest

from cheatmaker.console.client import (
    TEMP_BP_SLOTS,
    ThreadInfo,
    WatchHit,
)
from cheatmaker.console.fake import FakeStop
from cheatmaker.console.klog import KlogStream, classify_line
from cheatmaker.console.ps5debug_ng import (
    FXSAVE_XMM_OFFSET,
    REG64_SIZE,
    Cmd,
    Status,
    pack_struct_reg,
    parse_struct_reg,
    parse_xmm,
)
from cheatmaker.core import cave as cv
from cheatmaker.core.freezer import Freezer
from cheatmaker.core.pro import access_sampler as sm
from cheatmaker.core.pro import compile as pc_
from cheatmaker.core.pro import filters as pf
from cheatmaker.core.pro import sites
from cheatmaker.core.pro import watch_session as ws
from cheatmaker.core.pro.asm import FakeAssembler
from cheatmaker.core.pro.debug_controller import (
    STACK_ENTRIES,
    DebugController,
    format_xmm,
)
from cheatmaker.core.pro.journal import WriteJournal
from cheatmaker.core.pro.model import ProCheat, Variable
from cheatmaker.core.values import ValueType
from cheatmaker.errors import DebuggerError, DebuggerInUse
from tests import fakegame as fg
from tests.minicpu import Cpu, FlatMemory
from tests.unit.test_debugger import DebugServer, stop_packet
from tests.unit.test_debugger import session as dbg_session

# ======================================================================================
# 1. PR-4 Watch & Sampler Filters
# ======================================================================================


def test_parse_filter_all_forms_and_validation():
    g = fg.build(1)
    game = g.session.require_game()

    assert pf.parse_filter("   ") is None

    f_reg = pf.parse_filter("r12 == 0x20000100")
    assert f_reg is not None and f_reg.kind == "reg" and f_reg.reg == "r12"
    assert f_reg.op == "==" and f_reg.value == 0x20000100

    f_mem = pf.parse_filter("[r12+0x8] == 0x40048")
    assert f_mem is not None and f_mem.kind == "mem" and f_mem.reg == "r12"
    assert f_mem.offset == 8 and f_mem.size == 4 and f_mem.value == 0x40048

    f_neg = pf.parse_filter("qword [rax-0x10] != 0")
    assert f_neg is not None and f_neg.offset == -16 and f_neg.size == 8 and f_neg.op == "!="

    f_place = pf.parse_filter("in 0x400100, eboot.bin+0x200", game)
    assert f_place is not None and f_place.kind == "addr_list" and f_place.op == "in"
    assert f_place.addresses == (0x400100, fg.BASE + 0x200)

    f_list = pf.parse_filter("r12 not in 0x20000100 0x20000800")
    assert f_list is not None and f_list.reg == "r12" and f_list.op == "not in"
    assert f_list.addresses == (0x20000100, 0x20000800)

    for bad in ("xyz == 1", "[xyz] == 1", "in ", "r12 == notanumber", "[r12] ~~ 1"):
        with pytest.raises(ValueError):
            pf.parse_filter(bad, game)


def test_watch_session_filter_counts_filtered_out():
    g = fg.build(1)
    g.fake.poke(fg.PID, fg.BASE + 0x100, fg.VMOVSS_W)

    def read(addr, n):
        return g.fake.read(fg.PID, addr, n)

    flt = pf.parse_filter(f"[r12] == {fg.PLAYER_VT:#x}")
    assert flt is not None

    dbg_sess = g.fake.debugger.open(fg.PID)
    dbg_sess.stops = [
        FakeStop(0, WatchHit(fg.WRITER + len(fg.VMOVSS_W), {"r12": g.player})),
        FakeStop(0, WatchHit(fg.WRITER + len(fg.VMOVSS_W), {"r12": g.enemies[0]})),
        FakeStop(0, WatchHit(fg.WRITER + len(fg.VMOVSS_W), {"r12": g.enemies[1]})),
        FakeStop(0, WatchHit(fg.WRITER + len(fg.VMOVSS_W), {"r12": g.player})),
    ]
    res = ws.WatchSession(
        dbg_sess,
        read,
        [ws.WatchTarget(g.health_addr, 4, "write")],
        seconds=1.0,
        max_hits=10,
        clock=dbg_sess.clock,
        filt=flt,
    ).run(threading.Event())

    assert res.hits == 2
    assert res.filtered_out == 2
    assert len(res.rows) == 1
    assert res.rows[0].count == 2


def test_sampler_code_filter_execution_and_flags_on_minicpu():
    mem = FlatMemory()
    code_base = 0x400000
    cave_addr = 0x403000
    table_addr = 0x405000
    player = 0x2000_0100
    enemy = 0x2000_0800
    mem.map(code_base, b"\x00" * 0x8000)
    mem.map(0x2000_0000, b"\x00" * 0x2000)
    mem.map(0x7FFF_0000, b"\x00" * 0x4000)

    # Put distinct field+0x08 IDs
    mem.write(player + 0x08, struct.pack("<I", 0x40048))
    mem.write(enemy + 0x08, struct.pack("<I", 0x99999))
    # Hooked instruction: vmovss [r12+0x2ac], xmm1
    mem.write(code_base + 0x100, fg.VMOVSS_W)
    span = list(ix.Decoder(64, fg.VMOVSS_W, ip=code_base + 0x100))

    target = cv.Target(ix.Register.R12, fg.HP)
    flt = cv.Filter("field", field=0x08, field_value=0x40048)
    cave = cv.sampler_code(span, target, table_addr, cave_addr, only_me=flt)
    mem.write(cave_addr, cave)
    mem.write(code_base + 0x100, cv.jmp_patch(code_base + 0x100, cave_addr, len(fg.VMOVSS_W)))

    # Enemy run: filtered out, must not record into table, must keep CF/ZF flags intact and write HP
    cpu = Cpu(mem)
    cpu["rsp"] = 0x7FFF_3000
    cpu["r12"] = enemy
    cpu["xmm1"] = struct.unpack("<I", struct.pack("<f", 55.0))[0]
    cpu.rflags |= 0x41  # CF | ZF
    cpu.run(code_base + 0x100, code_base + 0x100 + len(fg.VMOVSS_W))
    assert (cpu.rflags & 0x41) == 0x41
    assert struct.unpack("<f", mem.read(enemy + fg.HP, 4))[0] == pytest.approx(55.0)
    assert all(q == 0 for (q,) in struct.iter_unpack("<Q", mem.read(table_addr, cv.TABLE_SIZE)))

    # Player run: matches filter, records player into table
    cpu2 = Cpu(mem)
    cpu2["rsp"] = 0x7FFF_3000
    cpu2["r12"] = player
    cpu2["xmm1"] = struct.unpack("<I", struct.pack("<f", 77.0))[0]
    cpu2.run(code_base + 0x100, code_base + 0x100 + len(fg.VMOVSS_W))
    assert struct.unpack("<f", mem.read(player + fg.HP, 4))[0] == pytest.approx(77.0)
    recorded = {q for (q,) in struct.iter_unpack("<Q", mem.read(table_addr, cv.TABLE_SIZE)) if q}
    assert recorded == {player}


def test_access_sampler_filters_and_fallback_path():
    g = fg.build(1)
    # Seed the object table with player and enemy, then run sample() with only_me filter
    wf = pf.parse_filter("[r12+0x8] == 0x40048")
    assert wf is not None
    # Simulate cave writing to the object table during sleep
    table = cv.find_table(g.session)

    def simulate_game(_secs: float) -> None:
        # Hook is written in game memory: check only_me encoded jmp+cmp exists in cave!
        slot_p = ((g.player >> 4) & (cv.TABLE_SLOTS - 1)) * 8
        g.fake.poke(fg.PID, table + slot_p, struct.pack("<Q", g.player))

    res = sm.sample(
        g.session,
        fg.WRITER,
        pc_.ProWriter(g.session),
        seconds=0.1,
        cancel=threading.Event(),
        sleep=simulate_game,
        filt=wf,
    )
    assert [r.object for r in res.rows] == [g.player]

    # Fallback: accesses_from_hits with filter & read
    op = sm.operand_at(g.fake.read(fg.PID, fg.WRITER, 16), fg.WRITER)
    assert op is not None
    hits = [
        WatchHit(fg.WRITER, {"r12": g.player}),
        WatchHit(fg.WRITER, {"r12": g.enemies[0]}),
    ]
    g.fake.poke(fg.PID, g.player + 0x8, struct.pack("<I", 0x40048))
    g.fake.poke(fg.PID, g.enemies[0] + 0x8, struct.pack("<I", 0x99999))
    rows = sm.accesses_from_hits(
        hits,
        op,
        filt=pf.parse_filter("[r12+0x8] == 0x40048"),
        read=lambda a, n: g.fake.read(fg.PID, a, n),
    )
    assert [r.object for r in rows] == [g.player]


# ======================================================================================
# 2. PR-13 Kernel Log Viewer (port 3232)
# ======================================================================================


def test_klog_classify_and_stream_over_loopback_socket():
    assert classify_line("fatal trap 12: page fault while in kernel mode") == "fault"
    assert classify_line("SIGSEGV in thread 42") == "fault"
    assert classify_line("WARNING: timeout waiting for ack") == "warn"
    assert classify_line("booting kernel module") == "normal"

    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]

    received = []
    states = []
    done = threading.Event()

    def on_line(item):
        received.append(item)
        if len(received) >= 3:
            done.set()

    stream = KlogStream("127.0.0.1", port, on_line=on_line, on_state=states.append)
    stream.start()
    conn, _ = srv.accept()
    try:
        conn.sendall(b"normal boot line\nkernel ")
        time.sleep(0.02)
        conn.sendall(b"panic: fatal trap\nwarning: disk slow\n")
        assert done.wait(2.0)
    finally:
        conn.close()
        stream.stop()
        srv.close()

    assert [ln.level for ln in received[:3]] == ["normal", "fault", "warn"]
    assert stream.total_count == 3
    assert stream.fault_count == 1
    assert "connected" in states


# ======================================================================================
# 3. PR-8 Writable Cave Variables
# ======================================================================================


def test_writable_variable_model_and_slot_placement():
    const_var = Variable("mult", ValueType.FLOAT, 2.0, "c")
    assert const_var.to_json() == {"name": "mult", "type": "float", "value": 2.0, "comment": "c"}

    wvar = Variable("cnt", ValueType.INT32, 7, "hits", writable=True, slot=0x4100)
    d = wvar.to_json()
    assert d == {
        "name": "cnt",
        "type": "int32",
        "value": 7,
        "comment": "hits",
        "writable": True,
        "slot": "0x4100",
    }
    assert Variable.from_json(d) == wvar

    g = fg.build(1)
    entry = pc_.new_cave_entry(g.session, fg.WRITER - fg.BASE, "original\njmp return\n")
    pc = ProCheat("p1", "Count", [entry], [Variable("cnt", ValueType.INT32, 0, writable=True)])
    assert not pc_.layout_current(pc)

    # Preview context supplies placeholder symbol even when unplaced
    preview_ctx = pc_.context(pc, entry, fg.WRITER - fg.BASE + pc_.FAR, preview=True)
    assert "cnt" in preview_ctx.symbols

    res = pc_.build(g.session, pc, entry, FakeAssembler())
    assert res.ok
    assert pc_.layout_current(pc)
    slot = pc.variables[0].slot
    assert slot is not None
    assert (slot, slot + 4) in sites.pro_ranges(pc)
    assert sites.slot_rooms([pc]) == [(slot, slot + 4)]

    # Syntax failure on rebuild must not leave newly added writable var placed
    pc.variables.append(Variable("cnt2", ValueType.INT32, 1, writable=True))
    bad = FakeAssembler()
    bad.fail = (1, "boom")
    err = pc_.build(g.session, pc, entry, bad)
    assert not err.ok and pc.variables[1].slot is None


@pytest.mark.needs_nasm
def test_writable_variable_executes_mutates_data_on_minicpu_and_disables(nasm):
    g = fg.build(1)
    hook = fg.WRITER - fg.BASE
    entry = pc_.new_cave_entry(g.session, hook, "inc dword [rel cnt]\noriginal\njmp return\n")
    pc = ProCheat(
        "p1",
        "HitCount",
        [entry],
        [Variable("cnt", ValueType.INT32, 0, writable=True)],
        editable="cnt",
    )
    res = pc_.build(g.session, pc, entry, nasm)
    assert res.ok, res.error
    slot = pc.variables[0].slot
    assert slot is not None

    # Compiled cheat has writable slot line first + cave + jump, and editable points to slot
    compiled = pc_.compile_cheat(pc)
    assert compiled.locations[0].offset == slot
    assert compiled.value_type is ValueType.INT32
    assert compiled.value_at == [(0, 0), (0, 1), (0, 2), (0, 3)]

    journal = WriteJournal()
    writer = pc_.ProWriter(g.session, journal=journal)
    assert pc_.enable(g.session, pc, writer) is False
    assert pc_.is_on(g.session, pc)

    # Execute the hooked writer on MiniCpu via fg.Game.hit() (plus game_ticks)
    g.hit(g.player, 10.0)
    first = pc_.read_variable(g.session, pc, "cnt")
    assert first > 0
    g.hit(g.player, 10.0)
    second = pc_.read_variable(g.session, pc, "cnt")
    assert second > first

    # With mutated runtime .data (!= initial 0), is_on() and already_on still pass
    assert pc_.is_on(g.session, pc) is True
    assert pc_.enable(g.session, pc, writer) is True

    # Pause background per-read ticks so read-back sees the exact value we wrote
    g.capture_ticks = False
    how = pc_.set_variable(pc, "cnt", 10, session=g.session, writer=writer, on=True)
    assert how == pc_.WRITTEN
    assert pc_.read_variable(g.session, pc, "cnt") == 10

    # Disable zeroes both cave and .data, recording actual 10 (not stale 0) in WriteJournal
    assert pc_.disable(g.session, pc, writer, sleep=lambda _s: None) is True
    assert not pc_.is_on(g.session, pc)
    assert g.fake.peek(fg.PID, fg.BASE + slot, 4) == b"\x00\x00\x00\x00"
    data_entries = [e for e in journal.entries if e.source == f"{pc.id}:data"]
    assert data_entries and data_entries[-1].old == struct.pack("<i", 10)


# ======================================================================================
# 4. PR-11 Interactive Debugger
# ======================================================================================


def test_pack_struct_reg_and_parse_xmm():
    raw = bytearray(REG64_SIZE)
    struct.pack_into("<IHHIHH", raw, 120, 12, 0x2B, 0x33, 4, 0x1B, 0x23)
    packed = pack_struct_reg({"rax": 0x11223344, "rip": 0x400500, "rsp": 0x7FFF1000}, bytes(raw))
    assert packed[120:136] == raw[120:136]
    regs = parse_struct_reg(packed)
    assert regs["rax"] == 0x11223344 and regs["rip"] == 0x400500 and regs["rsp"] == 0x7FFF1000

    fpu = bytearray(832)
    vec0 = struct.pack("<4f", 1.5, 2.5, -3.0, 4.0)
    fpu[FXSAVE_XMM_OFFSET : FXSAVE_XMM_OFFSET + 16] = vec0
    xmm = parse_xmm(bytes(fpu))
    assert len(xmm) == 16 and xmm["xmm0"] == vec0
    assert "1.5" in format_xmm(vec0)


def test_debug_session_r3_commands_and_detach_wire():
    srv = DebugServer()
    reply_lock = threading.Lock()
    stored_regs = pack_struct_reg({"rax": 0x42, "rip": 0x400100, "rsp": 0x7FFF0000})

    def r3_conn(c: socket.socket) -> None:
        nonlocal stored_regs
        with c:
            while True:
                try:
                    _m, cmd, n = struct.unpack("<III", srv._recv(c, 12))
                    body = srv._recv(c, n) if n else b""
                except (ConnectionError, OSError):
                    return
                srv.commands.append((cmd, body))
                ok = struct.pack("<I", Status.SUCCESS)
                if cmd == Cmd.DEBUG_ATTACH:
                    srv.listening_at_attach.append(srv._port_open())
                    c.sendall(ok)
                    srv._dial()
                elif cmd == Cmd.DEBUG_GET_THREAD_LIST:
                    c.sendall(ok + struct.pack("<II", 1, 100))
                elif cmd == Cmd.DEBUG_THREAD_INFO:
                    name = b"MainThread".ljust(32, b"\x00")
                    c.sendall(ok + struct.pack("<II", 100, 700) + name)
                elif cmd == Cmd.DEBUG_GETREGS:
                    with reply_lock:
                        c.sendall(ok + stored_regs)
                elif cmd == Cmd.DEBUG_SETREGS:
                    with reply_lock:
                        stored_regs = body[8 : 8 + REG64_SIZE]
                    c.sendall(ok)
                else:
                    c.sendall(ok)

    srv._conn = r3_conn  # type: ignore[method-assign]
    s = dbg_session(srv)
    try:
        s.attach()
        s.set_breakpoint(0, 0x400120)
        assert srv.commands[-1] == (Cmd.DEBUG_SET_BREAKPOINT, struct.pack("<IIQ", 0, 1, 0x400120))
        th = s.threads()
        assert th == [ThreadInfo(100, 700, "MainThread")]
        assert s.get_regs(100)["rax"] == 0x42
        s.set_regs(100, {"rax": 0x99})
        assert s.get_regs(100)["rax"] == 0x99
        s.halt()
        assert srv.commands[-1] == (Cmd.DEBUG_CONTINUE, struct.pack("<I", 1))
        srv.send_stop(stop_packet(0x400120, status=0x117F))  # BSD SIGSTOP (17)
        ev = s.next_stop(1.0, allow_stop=True)
        assert ev is not None and ev.signal == 17
        s.step(100)
        assert srv.commands[-1] == (Cmd.DEBUG_STEP_THREAD, struct.pack("<I", 100))
    finally:
        s.detach()
        srv.close()

    clear_bp_cmds = [
        body
        for cmd, body in srv.commands
        if cmd == Cmd.DEBUG_SET_BREAKPOINT and body[4:8] == b"\x00\x00\x00\x00"
    ]
    assert struct.pack("<IIQ", 0, 0, 0) in clear_bp_cmds


def test_debug_controller_full_workflow_and_ac11():
    g = fg.build(1)
    call_addr = fg.BASE + 0x500
    g.fake.poke(fg.PID, call_addr, b"\xe8\x10\x00\x00\x00")
    ret_addr = fg.BASE + 0x600
    g.fake.poke(fg.PID, fg.RSP, struct.pack("<Q", ret_addr))
    for i in range(1, STACK_ENTRIES):
        g.fake.poke(fg.PID, fg.RSP + i * 8, struct.pack("<Q", fg.HEAP + i * 0x10))

    freezer = Freezer(g.session, hz=10.0)
    freezer.freeze("hp", [(fg.PID, g.health_addr, struct.pack("<f", 999.0))])

    dc = DebugController(g.session, freezer=freezer)
    dc.attach()
    assert g.session.debug_owner == "Pro debugger"
    with pytest.raises(DebuggerInUse), g.session.claim_debugger("other"):
        pass

    # Add BP & watchpoint
    bp = dc.add_breakpoint(call_addr)
    assert bp.slot == 0 and bp.enabled
    toggled = dc.toggle_breakpoint(call_addr)
    assert not toggled.enabled and 0 not in g.fake.debugger.breakpoints
    assert dc.toggle_breakpoint(call_addr).enabled
    w_slot = dc.add_watch(g.health_addr, 4, "write")
    assert w_slot == 0

    # Simulate hitting the breakpoint with XMM data -> AC-11.1 + AC-11.2
    fpu = bytearray(832)
    vec = struct.pack("<4f", 12.5, 1.0, 2.0, 3.0)
    fpu[FXSAVE_XMM_OFFSET : FXSAVE_XMM_OFFSET + 16] = vec
    g.fake.debugger.thread_list = [ThreadInfo(100, 700, "Main"), ThreadInfo(101, 500, "Audio")]
    g.fake.debugger.stops.append(
        FakeStop(
            0,
            WatchHit(call_addr, {"rip": call_addr, "rsp": fg.RSP, "rax": 10}),
            fpu=bytes(fpu),
            kind="bp",
        )
    )
    snap = dc.poll_stop(0.1)
    assert snap is not None
    assert snap.rip == call_addr
    assert len(snap.stack) == 16
    assert snap.stack[0].value == ret_addr
    assert snap.stack[0].symbol == f"eboot.bin+{ret_addr - fg.BASE:#x}"
    assert snap.xmm["xmm0"] == vec
    assert [t.lwpid for t in snap.threads] == [100, 101]
    assert snap.frozen_paused is True and freezer.held

    # Freezer tick is paused while stopped (AC-11.2)
    g.set_health(50.0)
    freezer.tick()
    assert g.health() == pytest.approx(50.0)

    # Edit register while stopped
    snap2 = dc.set_register("rax", 0xCAFEBABE)
    assert snap2.regs["rax"] == 0xCAFEBABE and g.fake.debugger.get_regs(100)["rax"] == 0xCAFEBABE

    # Step over on CALL uses TEMP_BP_SLOTS[0] (28) at call_addr + 5
    dc.step_over()
    assert g.fake.debugger.breakpoints.get(TEMP_BP_SLOTS[0]) == call_addr + 5
    assert not freezer.held

    # Simulate hitting step_over temp BP -> clears temp slot and re-pauses freezer
    hit = WatchHit(call_addr + 5, {"rip": call_addr + 5, "rsp": fg.RSP})
    g.fake.debugger.stops.append(FakeStop(TEMP_BP_SLOTS[0], hit, kind="bp"))
    snap3 = dc.poll_stop(0.1)
    assert snap3 is not None and TEMP_BP_SLOTS[0] not in g.fake.debugger.breakpoints

    # Step out uses TEMP_BP_SLOTS[1] (29) at [RSP] == ret_addr
    dc.step_out()
    assert g.fake.debugger.breakpoints.get(TEMP_BP_SLOTS[1]) == ret_addr

    # Detach clears ALL breakpoints & watchpoints, resumes freezer, releases owner (AC-11.3)
    dc.detach()
    assert g.fake.debugger.state == "detached"
    assert g.fake.debugger.breakpoints == {}
    assert g.fake.debugger.slots == {}
    assert not freezer.held
    assert g.session.debug_owner is None
    with pytest.raises(DebuggerError):
        dc.halt()
