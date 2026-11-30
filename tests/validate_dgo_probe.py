#!/usr/bin/env python3
"""Execute the DGO Phase 1 probe from its built EG in Unicorn, with native callees as recording stubs.

Usage: python -B tests/validate_dgo_probe.py --stock Z_8_0311.bin [--vol38 z8_vol38_0x5c.bin] [unittest args]
Needs unicorn 2.1 besides the project requirements. The Vol 38 dump defaults to a synthetic table set
with the dumped packet headers; pass the camera dump to check the shadow against real tables.
"""
import argparse
import struct
import sys
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_MEM_READ, UcError  # noqa: E402
from unicorn.arm64_const import (UC_ARM64_REG_LR, UC_ARM64_REG_PC, UC_ARM64_REG_SP,  # noqa: E402
                                 UC_ARM64_REG_X0)
from tools import dgo_phase1_usb as host  # noqa: E402
from z8dgoprobe import build as probe  # noqa: E402
from z8prores.package import Package  # noqa: E402

BASE = 0x40160000
DATA_VA, DATA_OFF, DATA_END = 0xA02808000, 0x4B13000, 0x4DC0000
STATE = 0xA101B0000
SPI_CMD = STATE + 0x44            # Z8DgoState.spi_cmd
HEAP = 0xA20000000
POOL = 0x840000000
STACK = 0xA30000000
RETURN = 0xA30F00000
ISO, RELEASE, POOL_SEL = 0xA03D47B68, 0xA03D7C7A4, 0xA03F31A68
VOL38_PTR, CTX, DRIVER_MODE, STILL_CFG, START_OBJ = 0xA0496F6A0, 0xA0496F278, 0xA02AAA3D0, 0xA047CAEE0, 0xA02F21778
VOL38_COPY = 0xA21000000
OBJ_150C = 0xA0280D6A8
WIDTH, ROWS, STRIDE = 8280, 24, 14496
ALL_UNITS, KEEP_S0, SENSOR, S1_BLOCK, CANARY, ANALYSE, LIVE = 0x38020, 0x8, 0x20, 0x40, 0x80, 0x100, 0x200
MIRROR = 0x6
LV_CFG = 0xA047CC688
FRAME_OFFSET = 0x200
BLOCK = FRAME_OFFSET + STRIDE * ROWS + 0x200
CMD26, CMD5 = 0xED140, 0xE5810
# Continuations reached by displaced prologues and the stack adjustment each first instruction made.
RESUME = {0x40CAE4D8: 0x30, 0x41166D70: 0x40, 0x41177E10: 0x80, 0x40EA99CC: 0x30, 0x407FE22C: 0x20}
STUBS = ('0x410478ec 0x40cae16c 0x41047478 0x41047b68 0x40d2c408 0x40d2b8b8 0x40d2b9c8 0x40c7c778 '
         '0x40cabafc 0x40cabf38 0x40caacb4 0x40cac1f8 0x40cac478 0x40c1fc40 0x40c1fc6c 0x407df0d4 '
         '0x40800af0 0x407defe4').split()
# Firmware cache range routines: from 0x88000 bytes they run whole-cache maintenance, which hung
# armed stills on the camera, so no probe entry may call them.
FW_CACHE = (0x40d2b8b8, 0x40d2b9c8)
FIXTURE = {}


def synthetic_vol38():
    vol = bytearray(0xF2000)
    for m in range(15):
        t = CMD26 + m * 0x200
        vol[t:t + 0x200] = bytes([m]) * 0x200
        vol[t + 0x46:t + 0x4D] = bytes.fromhex('81012b') + bytes([0xF0 + m, 3, 0xFF, 0])
        vol[t + 0x93:t + 0x9A] = bytes.fromhex('810601c001c001')
        vol[CMD5 + m * 0x1B0:CMD5 + (m + 1) * 0x1B0] = bytes([0x40 + m]) * 0x1B0
    return bytes(vol)


class Machine:
    def __init__(self):
        eg = FIXTURE['eg']
        self.uc = uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        uc.mem_map(0x40000000, 0x5000000)
        uc.mem_write(BASE, eg[:-2])
        uc.mem_map(0xA02800000, 0x2800000)
        uc.mem_write(DATA_VA, eg[DATA_OFF:DATA_END])
        for va, size in ((STATE, 0x10000), (HEAP, 0x400000), (VOL38_COPY, 0x100000), (POOL, 0x400000),
                         (STACK - 0x100000, 0x100000), (RETURN, 0x1000), (0x150C0000, 0x20000)):
            uc.mem_map(va, size)
        uc.mem_write(VOL38_COPY, FIXTURE['vol38'])
        self.q(VOL38_PTR, VOL38_COPY)
        self.q(START_OBJ, OBJ_150C)
        self.w(DRIVER_MODE + 4, 1)
        self.calls, self.heap, self.pool = [], HEAP, POOL
        self.handles = {}
        self.payload = HEAP + 0x300000
        for name in STUBS:
            uc.hook_add(UC_HOOK_CODE, self.stub, begin=int(name, 16), end=int(name, 16))
        for site in RESUME:
            uc.hook_add(UC_HOOK_CODE, self.stub, begin=site, end=site)
        uc.hook_add(UC_HOOK_CODE, lambda u, a, s, d: u.emu_stop(), begin=RETURN, end=RETURN)
        self.mmio = []
        uc.hook_add(UC_HOOK_MEM_READ, lambda u, kind, a, n, v, d: self.mmio.append(a), begin=0x150D9800, end=0x150D9BFF)
        self.e0 = self.handle(BLOCK)
        self.w(ISO, 64)

    def w(self, va, v):
        self.uc.mem_write(va, struct.pack('<I', v))

    def q(self, va, v):
        self.uc.mem_write(va, struct.pack('<Q', v))

    def r(self, va, n):
        return bytes(self.uc.mem_read(va, n))

    def u32(self, va):
        return struct.unpack('<I', self.r(va, 4))[0]

    def u64(self, va):
        return struct.unpack('<Q', self.r(va, 8))[0]

    def handle(self, size):
        """Still handle E -> block {base, bytes} as in 0x410479dc."""
        e, blk, base = self.pool, self.pool + 0x40, self.pool + 0x1000
        self.pool = (base + size + 0xFFF) & ~0xFFF
        self.q(e + 8, blk)
        self.q(blk, base)
        self.w(blk + 8, size)
        self.handles[e] = base
        return e

    def reg(self, i):
        return self.uc.reg_read(UC_ARM64_REG_X0 + i)

    def stub(self, uc, address, size, data):
        args = [self.reg(i) for i in range(5)]
        result = 0
        if address == 0x410478ec:
            result = self.e0
        elif address == 0x41047478:
            result = self.handle(args[2])
        elif address == 0x40d2c408:
            result, self.heap = self.heap, self.heap + ((args[0] + 0xFFF) & ~0xFFF)
        elif address == 0x40c7c778:
            self.q(args[0], 1000 + len(self.calls))
        elif address == 0x40cac478:
            args.append(self.r(args[0], 0x58))
            args.append(self.r(self.u64(args[0] + 0x18), 6))
        elif address == 0x41166d70:
            args.append(self.u64(VOL38_PTR))
            args.append(self.r(CTX + 0x138, 0x10))
        elif address == 0x41177e10:
            args.append(self.r(args[0], args[1]))
        elif address == 0x407defe4:
            result = self.payload
        elif address == 0x40800af0:
            result = 1
        self.calls.append((address, args))
        uc.reg_write(UC_ARM64_REG_X0, result)
        if address in RESUME:
            uc.reg_write(UC_ARM64_REG_SP, uc.reg_read(UC_ARM64_REG_SP) + RESUME[address])
        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_LR))

    def call(self, name, *args):
        fn = FIXTURE['entries'][name]
        for i, v in enumerate(args):
            self.uc.reg_write(UC_ARM64_REG_X0 + i, v)
        self.uc.reg_write(UC_ARM64_REG_SP, STACK - 0x100)
        self.uc.reg_write(UC_ARM64_REG_LR, RETURN)
        self.calls = []
        try:
            self.uc.emu_start(fn, RETURN, count=200_000_000)
        except UcError as e:
            raise AssertionError(f'{name} faulted at {self.uc.reg_read(UC_ARM64_REG_PC):#x}: {e}')
        cache = [hex(at) for at, _ in self.calls if at in FW_CACHE]
        if cache:
            raise AssertionError(f'{name} called the firmware cache routines {cache}')
        return self.reg(0)

    def called(self, address):
        return [a for at, a in self.calls if at == address]

    # Probe state page (Z8DgoState) and sandbox.
    def sandbox(self):
        return self.u64(STATE)

    def armed(self):
        return self.u32(STATE + 0x30)

    def telem(self):
        return host.parse_sandbox(self.r(self.sandbox(), host.LAYOUT['vol38_offset']))[2]

    def gate(self):
        return host.parse_sandbox(self.r(self.sandbox(), host.LAYOUT['vol38_offset']))[1]

    def ctrl_bytes(self):
        return self.r(self.sandbox() + FIXTURE['layout']['ctrl_offset'], FIXTURE['layout']['ctrl_bytes'])

    def open_sandbox(self):
        """Create the sandbox as the first USB status read does."""
        rec = self.call('z8_dgo_svc_lookup_entry', 0xF941)
        req = HEAP + 0x3D0000
        self.uc.mem_write(req + 0x0C, struct.pack('<5I', 0xF941, 0, 0, 16, 0))
        Machine.call_raw(self, struct.unpack_from('<Q', self.r(rec + 0x18, 8))[0], 0, req)
        return self.sandbox()

    def write(self, payload):
        """A 0xF942 payload as the host sends it; returns the response parameters."""
        rec = self.call('z8_dgo_svc_lookup_entry', 0xF942)
        check, execute = struct.unpack_from('<2Q', self.r(rec + 0x18, 16))
        req = HEAP + 0x3D0000
        self.uc.mem_write(req + 0x0C, struct.pack('<5I', 0xF942, len(payload), 0, 0, 0))
        self.uc.mem_write(self.payload - 12, struct.pack('<I', 12 + len(payload)) + bytes(8) + payload)
        assert Machine.call_raw(self, check, 0, req) == 1
        Machine.call_raw(self, execute, 0, req)
        return struct.unpack('<3I', self.r(self.called(0x407df0d4)[-1][3], 12))

    def write_ctrl(self, ctrl):
        return self.write(ctrl)

    def poke(self, address, data):
        return self.write(host.POKE_MAGIC + struct.pack('<QII', address, len(data), 0) + data)

    def plan(self, spec):
        if not self.sandbox():
            self.open_sandbox()
        self.poke(self.sandbox() + FIXTURE['layout']['plan_offset'], host.pack_plan(spec))

    def lab(self):
        return host.parse_lab(self.r(self.sandbox(), FIXTURE['layout']['vol38_offset']))

    def configure(self, units=0, flags=0, **fields):
        """Write the camera's control with these units, extra flags and u8 fields (target_mode, donor_mode)."""
        if not self.sandbox():
            self.open_sandbox()
        ctrl = bytearray(self.ctrl_bytes())
        struct.pack_into('<2I', ctrl, 0x10, struct.unpack_from('<I', ctrl, 0x10)[0] | flags, units)
        for name, value in fields.items():
            ctrl[{'target_mode': 0x18, 'donor_mode': 0x19}[name]] = value
        return self.write_ctrl(bytes(ctrl))

    def arm(self, units=0, flags=0):
        if units or flags:
            self.configure(units, flags)
        self.w(ISO, 80)
        assert self.call('z8_dgo_still_alloc_entry', 1, self.m()) == self.e0
        assert self.armed() == 1

    def m(self):
        m = HEAP + 0x380000
        self.uc.mem_write(m + 0xE8, b'\0')
        return m

    def d980(self, addr0=None):
        """Stock-shaped D980 configuration at still cfg + 0x640, frame inside E0's block."""
        cfg, d = STILL_CFG, STILL_CFG + 0x640
        self.w(cfg, 0x401E)
        fmt, geom = HEAP + 0x390000, HEAP + 0x390010
        self.uc.mem_write(fmt, struct.pack('<IHH', 3, STRIDE, 0))
        self.uc.mem_write(geom, struct.pack('<4H', WIDTH, 0, ROWS, 0))
        self.q(d + 0x08, fmt)
        self.q(d + 0x10, geom)
        self.uc.mem_write(d + 0x18, bytes([1, 0, 0, 0, 7, 1, 0, 0, 0, 0]) + struct.pack('<H', STRIDE))
        self.w(d + 0x2C, 0)
        self.q(d + 0x30, self.handles[self.e0] + FRAME_OFFSET if addr0 is None else addr0)
        return cfg


class Layout(unittest.TestCase):
    def test_host_mirror_matches_unit(self):
        self.assertEqual(host.LAYOUT, FIXTURE['layout'])


class PassThrough(unittest.TestCase):
    def test_stock_still_is_untouched(self):
        mc = Machine()
        self.assertEqual(mc.call('z8_dgo_still_alloc_entry', 1, mc.m()), mc.e0)
        self.assertEqual((mc.armed(), mc.sandbox()), (0, 0))
        self.assertFalse(mc.called(0x41047478))
        cfg = mc.d980()
        mc.call('z8_dgo_frontend_cfg_entry', cfg)
        self.assertEqual([c[0] for c in mc.calls], [0x40cae16c])
        mc.call('z8_dgo_spi_cmd_entry', 0x26, CTX)
        self.assertEqual(mc.called(0x41166d70)[0][5], VOL38_COPY)
        data = HEAP + 0x3A0000
        mc.uc.mem_write(data, bytes.fromhex('81008402'))
        mc.call('z8_dgo_spi_tx_entry', data, 4)
        self.assertEqual(mc.called(0x41177e10)[0][0], data)

    def test_excluded_contexts(self):
        for name, va, value in (('C30', RELEASE, 3), ('C15', RELEASE, 6), ('pool 0x43', POOL_SEL, 2)):
            with self.subTest(name):
                mc = Machine()
                mc.w(ISO, 80)
                mc.w(va, value)
                mc.call('z8_dgo_still_alloc_entry', 1, mc.m())
                self.assertEqual((mc.armed(), mc.sandbox()), (0, 0))
                self.assertFalse(mc.called(0x41047478))
        mc = Machine()
        mc.w(ISO, 80)
        m = mc.m()
        mc.uc.mem_write(m + 0xE8, b'\1')
        mc.call('z8_dgo_still_alloc_entry', 1, m)
        self.assertEqual(mc.armed(), 0)

    def test_gate_record_once_a_sandbox_exists(self):
        mc = Machine()
        rec = mc.call('z8_dgo_svc_lookup_entry', 0xF941)
        check = struct.unpack_from('<Q', mc.r(rec + 0x18, 8))[0]
        req = HEAP + 0x3D0000
        mc.uc.mem_write(req + 0x0C, struct.pack('<5I', 0xF941, 0, 0, 16, 0))
        Machine.call_raw(mc, check, 0, req)
        mc.w(0xA03D74254, 0)
        mc.w(RELEASE, 4)
        mc.call('z8_dgo_still_alloc_entry', 1, mc.m())
        self.assertEqual(mc.gate(), dict(still_allocs=1, armed_shots=0, last_skip='iso', iso=64, ds_2200=0,
                                         release_mode=4, pool_sel=0, m_e8=0))
        mc.w(ISO, 80)
        mc.w(RELEASE, 0)
        mc.call('z8_dgo_still_alloc_entry', 1, mc.m())
        self.assertEqual((mc.gate()['still_allocs'], mc.gate()['armed_shots'], mc.gate()['last_skip'], mc.armed()),
                         (2, 1, None, 1))
        mc.call('z8_dgo_still_alloc_entry', 1, mc.m())
        self.assertEqual((mc.gate()['last_skip'], mc.armed()), ('busy', 1))


class ProbeShot(unittest.TestCase):
    def test_stage0_arms_without_work(self):
        mc = Machine()
        mc.arm()
        self.assertFalse(mc.called(0x41047478))             # no pool allocation
        vol = FIXTURE['layout']['vol38_offset']
        self.assertEqual(mc.r(mc.sandbox() + vol, 0x1000), bytes(0x1000))

    def test_arm_allocates_same_pool(self):
        mc = Machine()
        mc.arm(0, S1_BLOCK | CANARY)
        allocs = mc.called(0x41047478)
        self.assertEqual([a[:3] for a in allocs], [[1, 0x24, BLOCK]])

    def test_control_write_builds_shadow(self):
        mc = Machine()
        result, preset, build_us = mc.configure(0, SENSOR)
        self.assertEqual((result, preset), (0x2001, 0))
        self.assertGreater(build_us, 0)
        sb = mc.sandbox()
        vol = FIXTURE['vol38']
        shadow = mc.r(sb + FIXTURE['layout']['vol38_offset'], len(vol))
        m0, m11 = CMD26, CMD26 + 11 * 0x200
        expected = bytearray(vol[m11:m11 + 0x200])
        expected[0x49:0x4D] = bytes(4)
        expected[0x96:0x9A] = bytes.fromhex('48024802')
        self.assertEqual(shadow[m0:m0 + 0x200], bytes(expected))
        self.assertEqual(shadow[CMD5:CMD5 + 0x1B0], vol[CMD5 + 11 * 0x1B0:CMD5 + 12 * 0x1B0])
        keep = lambda b: b[CMD5 + 0x1B0:m0] + b[m0 + 0x200:] + b[:CMD5]
        self.assertEqual(keep(shadow), keep(vol))
        # The capture uses the shadow as written; arming copies nothing.
        mc.uc.mem_write(VOL38_COPY, b'\xEE' * 0x1000)
        mc.arm()
        self.assertEqual(mc.r(sb + FIXTURE['layout']['vol38_offset'], len(vol)), shadow)
        self.assertEqual(mc.telem()['fail'], 0)

    def test_unbuildable_shadow_fails_the_shot(self):
        mc = Machine()
        mc.configure(0, SENSOR, target_mode=15)
        mc.arm()
        self.assertIn('tables', mc.telem()['fail_reasons'])
        mc.w(CTX, 0)
        mc.call('z8_dgo_spi_cmd_entry', 5, CTX)
        self.assertEqual(mc.called(0x41166d70)[0][5], VOL38_COPY)

    def test_restart_keeps_the_last_shot(self):
        """A watchdog restart keeps DRAM and the heap returns the same block: the sandbox created
        after it keeps the previous boot's gate, telemetry and SPI log, with the control at stage 0."""
        mc = Machine()
        mc.plan(dict(snap=[dict(addr=hex(STILL_CFG), bytes=16, points=['arm'])]))
        mc.arm(ALL_UNITS, S1_BLOCK)
        mc.call('z8_dgo_frontend_cfg_entry', mc.d980())
        sb, before = mc.sandbox(), mc.r(mc.sandbox(), FIXTURE['layout']['vol38_offset'])
        log = mc.lab()['log_used']
        self.assertGreater(log, 0)
        mc.uc.mem_write(STATE, bytes(0x2000))
        mc.heap = HEAP
        self.assertEqual(mc.open_sandbox(), sb)
        ctrl_at, ctrl_bytes = FIXTURE['layout']['ctrl_offset'], FIXTURE['layout']['ctrl_bytes']
        after = mc.r(sb, FIXTURE['layout']['vol38_offset'])
        self.assertEqual(after[ctrl_at + ctrl_bytes:], before[ctrl_at + ctrl_bytes:])
        self.assertEqual(mc.telem()['stage'], 2)
        lab = mc.lab()
        self.assertEqual((lab['log_used'], lab['plan']['snap']), (log, []))
        self.assertEqual(host.CTRL.unpack(after[ctrl_at:ctrl_at + ctrl_bytes]), host.CTRL.unpack(host.pack_ctrl(host.stage0())))
        # A block without the sandbox header starts empty.
        mc.uc.mem_write(STATE, bytes(0x2000))
        mc.heap = HEAP
        mc.uc.mem_write(sb, bytes(8))
        mc.open_sandbox()
        self.assertEqual(mc.telem()['stage'], 0)

    def test_shot_end_to_end(self):
        mc = Machine()
        mc.arm(ALL_UNITS, KEEP_S0 | S1_BLOCK | CANARY | ANALYSE | SENSOR)
        self.assertEqual(len(mc.called(0x41047478)), 2)
        cfg = mc.d980()
        mc.call('z8_dgo_frontend_cfg_entry', cfg)
        order = [c[0] for c in mc.calls if c[0] not in (0x40c7c778,)]
        self.assertEqual(order, [0x40cae16c, 0x40cabafc, 0x40caacb4, 0x40cac1f8, 0x40cac478, 0x40c1fc40])
        self.assertEqual(mc.called(0x40cabafc)[0][:2], [0x10000, cfg + 0x338])
        self.assertEqual(mc.called(0x40caacb4)[0][:2], [0x20000, cfg + 0x20])
        self.assertEqual(mc.called(0x40cac1f8)[0][:2], [0x20, cfg + 0x570])
        self.assertEqual(mc.called(0x40c1fc40)[0][:2], [OBJ_150C, 0x38020])
        d9a0, size = mc.called(0x40cac478)[0][5:7]
        self.assertEqual(struct.unpack_from('<I4H', d9a0), (3, WIDTH, 0, ROWS, 0))
        self.assertEqual(struct.unpack('<3H', size), (0, WIDTH, ROWS))
        self.assertEqual(d9a0[0x20:0x2C], mc.r(cfg + 0x640 + 0x18, 12))
        t = mc.telem()
        s1 = t['s1_base']
        self.assertEqual(struct.unpack_from('<Q', d9a0, 0x38)[0], s1 + FRAME_OFFSET)
        self.assertEqual((t['stride'], t['rows'], t['frame_offset'], t['units_started']),
                         (STRIDE, ROWS, FRAME_OFFSET, 0x38020))

        start = HEAP + 0x3B0000
        mc.w(start, 0x2)
        mc.call('z8_dgo_frontend_start_entry', start)
        self.assertEqual(mc.called(0x40cabf38)[0][:2], [0x10000, start + 0x48])

        mc.w(CTX, 0)
        shadow = mc.sandbox() + FIXTURE['layout']['vol38_offset']
        mc.call('z8_dgo_spi_cmd_entry', 5, CTX)
        self.assertEqual([(a[0], a[5]) for a in mc.called(0x41166d70)], [(5, shadow), (0x26, shadow)])
        self.assertEqual(mc.u64(VOL38_PTR), VOL38_COPY)

        mc.uc.mem_write(CTX + 0x138, struct.pack('<HBxIHBxI', 0x0123, 4, 0x5A9, 0x0777, 1, 0x100))
        before = mc.r(CTX + 0x138, 0x10)
        mc.call('z8_dgo_spi_cmd_entry', 9, CTX)
        during = mc.called(0x41166d70)[0][6]
        self.assertEqual(struct.unpack('<HBxIHBxI', during), (0x0123, 4, 0x5A9, 0x0123, 4, 0x5A9))
        self.assertEqual(mc.r(CTX + 0x138, 0x10), before)

        data = HEAP + 0x3A0000
        mc.uc.mem_write(data, bytes.fromhex('81008402'))
        mc.uc.mem_write(SPI_CMD, struct.pack('<I', 9))   # inside the cmd 9 build
        mc.call('z8_dgo_spi_tx_entry', data, 4)
        sent = mc.called(0x41177e10)[0]
        self.assertEqual(sent[5], bytes.fromhex('81008400'))
        self.assertNotEqual(sent[0], data)
        mc.uc.mem_write(SPI_CMD, struct.pack('<I', 0xFFFFFFFF))

        mc.call('z8_dgo_spi_cmd_entry', 0x21, 0xA029BDCE8)
        self.assertEqual(mc.called(0x40c1fc6c)[0][:2], [OBJ_150C, 0x38020])
        self.assertEqual(mc.armed(), 2)

        s0 = mc.handles[mc.e0] + FRAME_OFFSET
        pattern = bytes(range(256)) * (STRIDE // 256) + bytes(STRIDE % 256)
        for y in range(ROWS):
            mc.uc.mem_write(s0 + y * STRIDE, pattern)
        for y in range(3, 11):
            mc.uc.mem_write(s1 + FRAME_OFFSET + y * STRIDE, pattern)
        step, data_ptr = HEAP + 0x3C0000, HEAP + 0x3C1000
        mc.q(step + 0x18, data_ptr)
        mc.q(data_ptr + 0x3A0, mc.e0)
        mc.call('z8_dgo_pre_sflt_entry', step)
        self.assertEqual(mc.called(0x40ea99cc)[0][0], step)
        self.assertEqual(mc.armed(), 0)
        t = mc.telem()
        self.assertEqual((t['shot_seq'], t['fail'], t['stage']), (1, 0, 6))
        self.assertEqual((t['s1_rows_written'], t['s1_first_row'], t['s1_last_row']), (8, 3, 10))
        self.assertEqual((t['pgc'], t['pgc_applied'], t['cg_0084'], t['cg_0084_applied']),
                         ([0x123, 0x777], [0x123, 0x123], 2, 0))
        self.assertEqual(t['s0']['R']['samples'], t['s1']['R']['samples'])
        copy = t['s0_copy_base'] + FRAME_OFFSET
        self.assertEqual(mc.r(copy, STRIDE * 2), mc.r(s0, STRIDE * 2))       # sampled rows 0 and 1
        self.assertTrue(t['t_inject'] and t['t_analysed'])

        mc.call('z8_dgo_spi_cmd_entry', 0x11, CTX)
        self.assertEqual([(a[0], a[5]) for a in mc.called(0x41166d70)], [(5, VOL38_COPY), (0x26, VOL38_COPY), (0x11, VOL38_COPY)])
        self.assertTrue(mc.telem()['t_restore'])
        mc.call('z8_dgo_spi_cmd_entry', 0x11, CTX)
        self.assertEqual([a[0] for a in mc.called(0x41166d70)], [0x11])

        handles = [h for h in mc.handles if h != mc.e0]
        mc.w(ISO, 64)
        mc.call('z8_dgo_still_alloc_entry', 1, mc.m())
        self.assertEqual(sorted(a[0] for a in mc.called(0x41047b68)), sorted(handles))

    def test_stage0_default_touches_no_unit(self):
        mc = Machine()
        mc.arm()
        mc.call('z8_dgo_frontend_cfg_entry', mc.d980())
        self.assertEqual([c[0] for c in mc.calls if c[0] != 0x40c7c778], [0x40cae16c])
        mc.w(CTX, 1)
        mc.call('z8_dgo_spi_cmd_entry', 0x26, CTX)
        self.assertEqual(mc.called(0x41166d70)[0][5], VOL38_COPY)
        mc.uc.mem_write(CTX + 0x138, struct.pack('<HBxIHBxI', 1, 2, 3, 4, 5, 6))
        mc.call('z8_dgo_spi_cmd_entry', 9, CTX)
        self.assertEqual(struct.unpack('<HBxIHBxI', mc.called(0x41166d70)[0][6]), (1, 2, 3, 4, 5, 6))
        self.assertEqual((mc.telem()['fail'], mc.telem()['units_started']), (0, 0))

    def test_mode_mismatch_keeps_sensor_stock(self):
        mc = Machine()
        mc.arm(0, SENSOR)
        mc.w(CTX, 2)
        mc.w(DRIVER_MODE + 8, 12)
        mc.call('z8_dgo_spi_cmd_entry', 5, CTX)
        self.assertEqual(mc.called(0x41166d70)[0][5], VOL38_COPY)
        self.assertIn('mode', mc.telem()['fail_reasons'])
        mc.uc.mem_write(CTX + 0x138, struct.pack('<HBxIHBxI', 1, 2, 3, 4, 5, 6))
        mc.call('z8_dgo_spi_cmd_entry', 9, CTX)
        self.assertEqual(struct.unpack('<HBxIHBxI', mc.called(0x41166d70)[0][6]), (1, 2, 3, 4, 5, 6))

    def test_live_view_restart_stops_stream1_first(self):
        mc = Machine()
        mc.arm(ALL_UNITS, S1_BLOCK)
        mc.call('z8_dgo_frontend_cfg_entry', mc.d980())
        mc.call('z8_dgo_frontend_cfg_entry', 0xA047CC688)
        self.assertEqual([c[0] for c in mc.calls], [0x40c1fc6c, 0x40cae16c])
        self.assertEqual(mc.armed(), 2)

    def test_burst_frames_leave_the_shot_alone(self):
        mc = Machine()
        mc.arm(ALL_UNITS, S1_BLOCK)
        cfg = mc.d980()
        mc.call('z8_dgo_frontend_cfg_entry', cfg)
        mc.call('z8_dgo_still_alloc_entry', 1, mc.m())
        self.assertEqual([c[0] for c in mc.calls], [0x410478ec])
        self.assertEqual(mc.armed(), 1)
        mc.call('z8_dgo_frontend_cfg_entry', cfg)
        self.assertEqual([c[0] for c in mc.calls], [0x40c1fc6c, 0x40cae16c])
        self.assertEqual(mc.armed(), 2)

    def test_abandoned_capture_ends_and_releases(self):
        mc = Machine()
        mc.arm(0, S1_BLOCK)
        mc.call('z8_dgo_frontend_cfg_entry', 0xA047CC688)
        self.assertEqual([c[0] for c in mc.calls], [0x40cae16c])
        self.assertEqual(mc.armed(), 2)
        mc.w(CTX, 1)
        mc.call('z8_dgo_spi_cmd_entry', 0x26, CTX)
        self.assertEqual(mc.called(0x41166d70)[0][5], VOL38_COPY)
        rec = mc.call('z8_dgo_svc_lookup_entry', 0xF942)
        check, execute = struct.unpack_from('<2Q', mc.r(rec + 0x18, 16))
        size = FIXTURE['layout']['ctrl_bytes']
        req = HEAP + 0x3D0000
        mc.uc.mem_write(req + 0x0C, struct.pack('<5I', 0xF942, size, 0, 0, 0))
        self.assertEqual(Machine.call_raw(mc, check, 0, req), 1)
        ctrl = bytearray(mc.ctrl_bytes())
        ctrl[0x10:0x14] = struct.pack('<I', struct.unpack_from('<I', ctrl, 0x10)[0] | 0x10)
        mc.uc.mem_write(mc.payload - 12, struct.pack('<I', 12 + size) + bytes(8) + bytes(ctrl))
        self.assertEqual(Machine.call_raw(mc, execute, 0, req), 1)
        self.assertEqual((mc.armed(), len(mc.called(0x41047b68))), (0, 1))

    def test_usb_waits_for_the_capture(self):
        mc = Machine()
        mc.arm()
        for code, params in ((0xF941, (0xF941, 0, 0, 16)), (0xF942, (0xF942, FIXTURE['layout']['ctrl_bytes']))):
            rec = mc.call('z8_dgo_svc_lookup_entry', code)
            check = struct.unpack_from('<Q', mc.r(rec + 0x18, 8))[0]
            req = HEAP + 0x3D0000
            mc.uc.mem_write(req + 0x0C, struct.pack('<5I', *(list(params) + [0] * (5 - len(params)))))
            self.assertEqual(Machine.call_raw(mc, check, 0, req), 0)

    def test_unconfigured_units_are_never_read(self):
        mc = Machine()
        mc.arm()
        mc.call('z8_dgo_frontend_cfg_entry', mc.d980())
        mc.call('z8_dgo_spi_cmd_entry', 0x21, 0xA029BDCE8)
        self.assertEqual((mc.mmio, mc.called(0x40c1fc40), mc.called(0x40c1fc6c)), ([], [], []))
        mc = Machine()
        mc.arm(ALL_UNITS, S1_BLOCK)
        mc.call('z8_dgo_frontend_cfg_entry', mc.d980())
        mc.call('z8_dgo_spi_cmd_entry', 0x21, 0xA029BDCE8)
        self.assertEqual(sorted({a & ~0x1FF for a in mc.mmio}), [0x150D9800, 0x150D9A00])

    def test_status_is_read_whenever_the_units_stop(self):
        """On the camera the Bayer handoff can precede command 0x21; the units stop there."""
        mc = Machine()
        mc.arm(ALL_UNITS, S1_BLOCK)
        mc.call('z8_dgo_frontend_cfg_entry', mc.d980())
        step, data_ptr = HEAP + 0x3C0000, HEAP + 0x3C1000
        mc.q(step + 0x18, data_ptr)
        mc.q(data_ptr + 0x3A0, mc.e0)
        mc.call('z8_dgo_pre_sflt_entry', step)
        self.assertEqual(mc.called(0x40c1fc6c)[0][:2], [OBJ_150C, 0x38020])
        self.assertEqual(sorted({a & ~0x1FF for a in mc.mmio}), [0x150D9800, 0x150D9A00])

    def test_live_sensor_changes_outside_shots(self):
        """Live: cmd 9 mirrors Stream 1 and the CG byte is xored on every command, shots or not."""
        mc = Machine()
        mc.configure(0, LIVE)                     # stage 0 keeps mirror_shr | mirror_gain, cg_xor 2
        mc.w(CTX, 0)
        mc.uc.mem_write(CTX + 0x138, struct.pack('<HBxIHBxI', 0x0123, 4, 0x5A9, 0x0777, 1, 0x100))
        before = mc.r(CTX + 0x138, 0x10)
        mc.call('z8_dgo_spi_cmd_entry', 9, CTX)
        during = mc.called(0x41166d70)[0][6]
        self.assertEqual(struct.unpack('<HBxIHBxI', during), (0x0123, 4, 0x5A9, 0x0123, 4, 0x5A9))
        self.assertEqual(mc.r(CTX + 0x138, 0x10), before)
        data = HEAP + 0x3A0000
        for i in range(200):                      # ring log
            mc.uc.mem_write(data, bytes.fromhex('81008402'))
            mc.uc.mem_write(SPI_CMD, struct.pack('<I', 9))
            mc.call('z8_dgo_spi_tx_entry', data, 4)
            self.assertEqual(mc.called(0x41177e10)[0][5], bytes.fromhex('81008400'))
        mc.uc.mem_write(SPI_CMD, struct.pack('<I', 0xFFFFFFFF))
        self.assertEqual((mc.telem()['spi_packets'], mc.armed()), (200, 0))
        ctrl = bytearray(mc.ctrl_bytes())
        struct.pack_into('<I', ctrl, 0x10, 0)                            # flags: live off
        mc.write_ctrl(bytes(ctrl))
        mc.uc.mem_write(SPI_CMD, struct.pack('<I', 9))
        mc.call('z8_dgo_spi_tx_entry', data, 4)
        self.assertEqual(mc.called(0x41177e10)[0][5], bytes.fromhex('81008402'))   # live off: untouched

    def test_spi_queue_in_the_hal_task(self):
        mc = Machine()
        mc.open_sandbox()
        q = bytes([4, 0x81, 0x00, 0x84, 0x03, 5, 0x81, 0x00, 0xE6, 0x10, 0x00])
        at = mc.sandbox() + FIXTURE['layout']['queue_offset']
        mc.poke(at + 16, q + bytes(1))
        mc.poke(at, struct.pack('<I', len(q)))
        mc.w(CTX, 0)
        mc.call('z8_dgo_spi_cmd_entry', 7, CTX)
        sent = [a[5] for a in mc.called(0x41177e10)]
        self.assertEqual(sent, [bytes.fromhex('81008403'), bytes.fromhex('8100e61000')])
        self.assertEqual([c[0] for c in mc.calls if c[0] in (0x41177e10, 0x41166d70)][-1], 0x41166d70)
        self.assertEqual(struct.unpack('<2I', mc.r(at, 8)), (0, 2))
        mc.call('z8_dgo_spi_cmd_entry', 7, 0xA029BDCE8)                 # another context: not drained
        self.assertFalse(mc.called(0x41177e10))

    def test_live_transmitter_log_xor_and_register_queue(self):
        """Live: packets outside the command builder are logged with their caller and changed; a queue
        tied to a register goes out after each packet to it."""
        mc = Machine()
        mc.configure(0, LIVE)
        q = bytes([4, 0x81, 0x00, 0x84, 0x03])
        at = mc.sandbox() + FIXTURE['layout']['queue_offset']
        mc.poke(at + 16, q + bytes(3))
        mc.poke(at + 8, struct.pack('<I', 0x10022))                    # after 0x0022, every time
        mc.poke(at, struct.pack('<I', len(q)))
        data = HEAP + 0x3A0000
        mc.uc.mem_write(data, bytes.fromhex('81008401'))
        mc.call('z8_dgo_spi_tx_entry', data, 4)                         # outside the builder
        self.assertEqual([a[5] for a in mc.called(0x41177e10)], [bytes.fromhex('81008403')])
        for _ in range(2):
            mc.uc.mem_write(data, bytes.fromhex('81002200'))
            mc.call('z8_dgo_spi_tx_entry', data, 4)
            self.assertEqual([a[5] for a in mc.called(0x41177e10)], [bytes.fromhex('81002200'), bytes.fromhex('81008403')])
        self.assertEqual(struct.unpack('<2I', mc.r(at, 8)), (len(q), 2))
        spi = host.parse_sandbox(mc.r(mc.sandbox(), FIXTURE['layout']['vol38_offset']))[3]
        self.assertEqual([(e['cmd'], e['hex'], int(e['caller'], 16)) for e in spi],
                         [(0xFF, '81008403', RETURN & 0xFFFFFFFF), (0xFF, '81002200', RETURN & 0xFFFFFFFF),
                          (0xFF, '81002200', RETURN & 0xFFFFFFFF)])

    def test_plan_unit_configurations(self):
        mc = Machine()
        mc.plan(dict(sif1_cfg=hex(LV_CFG + 0x338), ppc1_cfg=hex(LV_CFG + 0x20), sif1_start='0xA20123400'))
        mc.arm(ALL_UNITS, S1_BLOCK)
        cfg = mc.d980()
        mc.call('z8_dgo_frontend_cfg_entry', cfg)
        self.assertEqual(mc.called(0x40cabafc)[0][:2], [0x10000, LV_CFG + 0x338])
        self.assertEqual(mc.called(0x40caacb4)[0][:2], [0x20000, LV_CFG + 0x20])
        self.assertEqual(mc.called(0x40cac1f8)[0][:2], [0x20, cfg + 0x570])
        start = HEAP + 0x3B0000
        mc.w(start, 0x2)
        mc.call('z8_dgo_frontend_start_entry', start)
        self.assertEqual(mc.called(0x40cabf38)[0][:2], [0x10000, 0xA20123400])

    def test_plan_runs_at_hook_points(self):
        mc = Machine()
        word = HEAP + 0x3E0000
        mc.uc.mem_write(word, struct.pack('<II', 0xAAAA5555, 7))
        mc.plan(dict(patch=[dict(addr=hex(word), keep='0xFFFF0000', set='0x1234', points=['cfg'])],
                     call=[dict(fn='0x41047478', args=['d9a0', 's1+0x100', 1, 'hook'], points=['units'])],
                     snap=[dict(addr=hex(word), bytes=8, points=['arm', 'started']),
                           dict(addr='hook', bytes=4, points=['cmd'])]))
        mc.arm(ALL_UNITS, S1_BLOCK)
        cfg = mc.d980()
        mc.call('z8_dgo_frontend_cfg_entry', cfg)
        self.assertEqual(struct.unpack('<II', mc.r(word, 8)), (0xAAAA1234, 7))
        args = mc.called(0x41047478)[0]
        t = mc.telem()
        self.assertEqual(args[1:4], [t['s1_base'] + FRAME_OFFSET + 0x100, 1, cfg])
        self.assertTrue(STATE <= args[0] < STATE + 0x2000)               # the D9A0 copy
        mc.w(CTX, 0)
        mc.call('z8_dgo_spi_cmd_entry', 9, CTX)
        lab = mc.lab()
        self.assertEqual(int(lab['plan']['call'][0]['ret'], 16) & 0xFFF, 0)    # the stub's handle
        records = host.parse_log(mc.r(int(lab['log'], 16), lab['log_used']))
        self.assertEqual([(r['point'], r['snap'], r['arg']) for r in records],
                         [('arm', 0, 1), ('started', 0, 0x38020), ('cmd', 1, 9)])
        self.assertEqual(records[0]['hex'], '5555aaaa 07000000')
        self.assertEqual(records[1]['hex'], '3412aaaa 07000000')
        self.assertEqual(records[2]['hex'], mc.r(CTX, 4).hex())

    def test_unmappable_d980_starts_nothing(self):
        mc = Machine()
        mc.arm(ALL_UNITS, S1_BLOCK)
        mc.call('z8_dgo_frontend_cfg_entry', mc.d980(addr0=0x900000000))
        self.assertEqual([c[0] for c in mc.calls if c[0] != 0x40c7c778], [0x40cae16c])
        self.assertIn('d9a0', mc.telem()['fail_reasons'])


class ServiceMode(unittest.TestCase):
    def request(self, mc, *params):
        req = HEAP + 0x3D0000
        mc.uc.mem_write(req + 0x0C, struct.pack('<5I', *(list(params) + [0] * (5 - len(params)))))
        return req

    def test_records_and_unknown_codes(self):
        mc = Machine()
        rec = mc.call('z8_dgo_svc_lookup_entry', 0xF941)
        words = struct.unpack('<6Q', mc.r(rec, 48))
        self.assertEqual((words[0] & 0xFFFF, words[0] >> 16 & 0xFF, words[2]), (0xF941, 1, 0))
        rec = mc.call('z8_dgo_svc_lookup_entry', 0xF942)
        words = struct.unpack('<6Q', mc.r(rec, 48))
        self.assertEqual((words[0] & 0xFFFF, words[0] >> 16 & 0xFF, words[2]), (0xF942, 0, 0x407FE0F8))
        mc.call('z8_dgo_svc_lookup_entry', 0xF032)
        self.assertEqual(mc.called(0x407fe22c)[0][0], 0xF032)

    def test_read_bounds_and_bulk(self):
        mc = Machine()
        rec = mc.call('z8_dgo_svc_lookup_entry', 0xF941)
        check, execute = struct.unpack_from('<2Q', mc.r(rec + 0x18, 16))
        header = FIXTURE['layout']['vol38_offset']
        for params, ok in (((0xF941, 0, 0, header), 1), ((0xF941, 0, 1, header), 0), ((0xF941, 1, 0, 16), 0),
                           ((0xF941, 3, 0, 0xF2000), 1), ((0xF941, 9, 0, 4), 0), ((0xF941, 0, 0, 0), 0)):
            with self.subTest(params):
                req = self.request(mc, *params)
                mc.calls = []
                self.assertEqual(Machine.call_raw(mc, check, 0, req), ok)
                if not ok:
                    resp = mc.called(0x407df0d4)[0]
                    self.assertEqual(resp[1:3], [0x2001, 5])
                    self.assertEqual(mc.u32(resp[3]), 0x201D)
        req = self.request(mc, 0xF941, 3, 0x100, 0x2000)
        Machine.call_raw(mc, execute, 0, req)
        bulk = mc.called(0x40800af0)[0]
        self.assertEqual(bulk[:3], [req, VOL38_COPY + 0x100, 0x2000])     # region 3: the stock Vol 38

    def test_peek(self):
        mc = Machine()
        rec = mc.call('z8_dgo_svc_lookup_entry', 0xF941)
        check, execute = struct.unpack_from('<2Q', mc.r(rec + 0x18, 16))
        at = VOL38_COPY + 0x1234 * 4
        lo, hi = at & 0xFFFFFFFF, at >> 32
        for params, ok in (((0xF941, 4, lo, 0x1000, hi), 1), ((0xF941, 4, lo, 0x1004, hi), 0),
                           ((0xF941, 4, lo + 2, 8, hi), 0), ((0xF941, 4, lo, 6, hi), 0)):
            with self.subTest(params):
                self.assertEqual(Machine.call_raw(mc, check, 0, self.request(mc, *params)), ok)
        req = self.request(mc, 0xF941, 4, lo, 0x40, hi)
        self.assertEqual(Machine.call_raw(mc, execute, 0, req), 1)
        bulk = mc.called(0x40800af0)[0]
        self.assertTrue(STATE <= bulk[1] < STATE + 0x2000 and bulk[2] == 0x40)   # CPU copy in the state page
        self.assertEqual(mc.r(bulk[1], 0x40), mc.r(at, 0x40))

    def test_poke_and_call(self):
        mc = Machine()
        mc.open_sandbox()
        at = HEAP + 0x3E0000
        self.assertEqual(mc.poke(at, bytes(range(12)))[:2], (0x2001, 12))
        self.assertEqual(mc.r(at, 12), bytes(range(12)))
        mc.poke(at + 1, b'\xEE\xFF')                                    # unaligned: bytes
        self.assertEqual(mc.r(at, 4), bytes([0, 0xEE, 0xFF, 3]))
        result = mc.write(host.CALL_MAGIC + struct.pack('<7Q', 0x41047478, 1, 0x24, 0x100, 0, 0, 0))
        self.assertEqual(mc.called(0x41047478)[0][:3], [1, 0x24, 0x100])
        self.assertEqual(result[0], 0x2001)
        self.assertEqual(result[1] | result[2] << 32, max(mc.handles))
        resp = mc.write(host.POKE_MAGIC + struct.pack('<QII', at, 64, 0) + bytes(8))   # data shorter than stated
        self.assertEqual(resp[0], 0x201D)

    def test_write_validates_and_releases(self):
        mc = Machine()
        rec = mc.call('z8_dgo_svc_lookup_entry', 0xF942)
        check, execute = struct.unpack_from('<2Q', mc.r(rec + 0x18, 16))
        size = FIXTURE['layout']['ctrl_bytes']
        self.assertEqual(Machine.call_raw(mc, check, 0, self.request(mc, 0xF942, 15)), 0)
        self.assertEqual(Machine.call_raw(mc, check, 0, self.request(mc, 0xF942, 0x1001)), 0)
        req = self.request(mc, 0xF942, size)
        self.assertEqual(Machine.call_raw(mc, check, 0, req), 1)
        ctrl = bytearray(mc.ctrl_bytes())
        ctrl[0x0C:0x10] = struct.pack('<I', 7)
        mc.uc.mem_write(mc.payload - 12, struct.pack('<I', 12 + size) + bytes(8) + bytes(ctrl))
        self.assertEqual(Machine.call_raw(mc, execute, 0, req), 1)
        self.assertEqual(mc.ctrl_bytes(), bytes(ctrl))
        bad = bytearray(ctrl)
        bad[0] ^= 1
        bad[0x0C:0x10] = struct.pack('<I', 9)
        mc.uc.mem_write(mc.payload, bytes(bad))
        self.assertEqual(Machine.call_raw(mc, execute, 0, req), 0)
        self.assertEqual(mc.ctrl_bytes(), bytes(ctrl))
        resp = mc.called(0x407df0d4)[-1]
        self.assertEqual(struct.unpack('<3I', mc.r(resp[3], 12)), (0x201D, 0x1000, struct.unpack_from('<I', bad)[0]))

        mc.arm(0, S1_BLOCK)
        mc.call('z8_dgo_spi_cmd_entry', 0x21, 0xA029BDCE8)
        step, data_ptr = HEAP + 0x3C0000, HEAP + 0x3C1000
        mc.q(step + 0x18, data_ptr)
        mc.q(data_ptr + 0x3A0, mc.e0)
        mc.call('z8_dgo_pre_sflt_entry', step)
        release = bytearray(ctrl)
        release[0x10:0x14] = struct.pack('<I', struct.unpack_from('<I', ctrl, 0x10)[0] | 0x10)
        mc.uc.mem_write(mc.payload, bytes(release))
        Machine.call_raw(mc, execute, 0, req)
        self.assertEqual(len(mc.called(0x41047b68)), 1)
        self.assertFalse(struct.unpack_from('<I', mc.ctrl_bytes(), 0x10)[0] & 0x10)


def call_raw(mc, address, *args):
    for i, v in enumerate(args):
        mc.uc.reg_write(UC_ARM64_REG_X0 + i, v)
    mc.uc.reg_write(UC_ARM64_REG_SP, STACK - 0x100)
    mc.uc.reg_write(UC_ARM64_REG_LR, RETURN)
    mc.calls = []
    mc.uc.emu_start(address, RETURN, count=50_000_000)
    cache = [hex(at) for at, _ in mc.calls if at in FW_CACHE]
    if cache:
        raise AssertionError(f'{address:#x} called the firmware cache routines {cache}')
    return mc.reg(0) & 0xFFFFFFFF


Machine.call_raw = staticmethod(call_raw)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--stock', type=Path, required=True)
    ap.add_argument('--vol38', type=Path)
    ap.add_argument('--compiler', default='clang')
    a, rest = ap.parse_known_args()
    raw = a.stock.read_bytes()
    package = Package(raw)
    from features import FEATURES, build
    base_eg, _ = build(package.eg, '04.09', 'd0', list(FEATURES))
    code, entries, unit = probe.compile_probe(a.compiler)
    eg, _, _ = probe.layer(base_eg, code, entries)
    FIXTURE.update(eg=eg, entries=entries, layout=unit['layout'],
                   vol38=a.vol38.read_bytes() if a.vol38 else synthetic_vol38())
    unittest.main(argv=[sys.argv[0]] + rest, verbosity=2)


if __name__ == '__main__':
    main()
