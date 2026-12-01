"""Execute the raw MAIN capture hooks and the stock C3.11 sensor oracle in Unicorn."""
import argparse
from hashlib import sha256
from pathlib import Path
import struct
import sys
import unittest

from capstone import Cs, CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_BLOCK, UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ
from unicorn.arm64_const import (UC_ARM64_REG_CPACR_EL1, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                 UC_ARM64_REG_X0, UC_ARM64_REG_X30, UC_ARM64_REG_TPIDR_EL1)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import dgo2_host as d
from z8dgo2.build import BASE, COPY_END, DEFAULT, GUEST_TEXT, PROLOGUES, SIZE, build_main, check_delta
from z8prores.package import Package, require_official_input, sha


DATA, STACK, STOP = 0x200000, 0x600000, 0x800000
LO, HI = 0x230003, 0x300013
PLANE = struct.Struct("<4Q")
STOCK_BASE = 0x40160000
HAL = 0x41166d6c
TX = 0x41177e0c
CONTEXT = 0xa0496f278
VOLUME_PTR = 0xa0496f6a0
VOLUME = 0xa08000000


def pages(size):
    return (size + 4095) & ~4095


def call(uc, entry, *args, count=10_000_000, stop=STOP):
    for i, value in enumerate(args):
        uc.reg_write(UC_ARM64_REG_X0 + i, value)
    uc.reg_write(UC_ARM64_REG_X30, STOP)
    uc.reg_write(UC_ARM64_REG_SP, STACK + 0xf000)
    try:
        uc.emu_start(entry, stop, count=count)
    except Exception as exc:
        raise AssertionError(f"Guest fault from {entry:#x} at PC {uc.reg_read(UC_ARM64_REG_PC):#x}") from exc
    if uc.reg_read(UC_ARM64_REG_PC) != stop:
        raise AssertionError(f"Call at {entry:#x} exceeded {count} instructions")
    return uc.reg_read(UC_ARM64_REG_X0)


class StockSensor:
    def __init__(self, eg, volume):
        self.uc = uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        # Only C3.11 text is executable here. No patched code or MMIO is installed.
        size = 0x1200000
        uc.mem_map(STOCK_BASE, size, UC_PROT_READ | UC_PROT_EXEC)
        uc.mem_write(STOCK_BASE, eg[:size])
        initialized = eg[0x4b13000:0x4dc0000]
        uc.mem_map(0xa02808000, pages(len(initialized)), UC_PROT_READ)
        uc.mem_write(0xa02808000, initialized)
        uc.mem_map(0xa0496f000, 0x4000)
        uc.mem_map(VOLUME, pages(len(volume)), UC_PROT_READ)
        uc.mem_write(VOLUME, volume)
        uc.mem_write(VOLUME_PTR, struct.pack("<Q", VOLUME))
        uc.mem_map(STACK, 0x10000)
        uc.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
        self.packets = []
        uc.hook_add(UC_HOOK_CODE, self.capture_tx, begin=TX, end=TX)

    def capture_tx(self, uc, pc, size, _):
        ptr, length = (uc.reg_read(UC_ARM64_REG_X0 + i) for i in (0, 1))
        self.packets.append(bytes(uc.mem_read(ptr, length)))
        uc.reg_write(UC_ARM64_REG_X0, 0)
        uc.reg_write(UC_ARM64_REG_PC, uc.reg_read(UC_ARM64_REG_X30))

    def send(self, driver, command):
        uc = self.uc
        uc.mem_write(CONTEXT, struct.pack("<I", driver))
        self.packets = []
        rc = call(uc, HAL, command, CONTEXT, count=2_000_000)
        if rc or struct.unpack("<Q", uc.mem_read(VOLUME_PTR, 8))[0] != VOLUME:
            raise AssertionError("Stock sensor command failed or replaced Vol 38")
        return self.packets


class NativeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code = IMAGE[GUEST_TEXT-BASE:GUEST_TEXT-BASE+CODE_SIZE]
        cls.sym, cls.volume, cls.eg = SYMBOLS, VOL, STOCK

    def setUp(self):
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.uc.mem_map(GUEST_TEXT, pages(len(self.code)), UC_PROT_READ | UC_PROT_EXEC)
        self.uc.mem_write(GUEST_TEXT, self.code)
        self.uc.mem_map(DATA, 0x200000)
        self.uc.mem_map(STACK, 0x10000)
        self.uc.reg_write(UC_ARM64_REG_CPACR_EL1, 0)

    def run_pixels(self, w, h, pitch, *, measure=False):
        frame = list(d.fixture_rows(w, h, pitch))
        low, high, expected = (b"".join(rows) for rows in zip(*frame))
        span = len(low)
        self.uc.mem_write(LO-1, b"X"+low+b"Y")
        self.uc.mem_write(HI-1, b"A"+high+b"B")
        self.uc.mem_write(DATA, PLANE.pack(LO, span, 1, 2) + PLANE.pack(HI, span, 1, 2))
        instructions = 0
        def count_instruction(uc, address, size, _):
            nonlocal instructions
            instructions += 1
        if measure:
            self.uc.hook_add(UC_HOOK_CODE, count_instruction, begin=GUEST_TEXT, end=GUEST_TEXT + len(self.code) - 1)
        self.assertEqual(call(self.uc, self.sym["fuse_packed14_dgo"], DATA, DATA+PLANE.size, w, h, pitch), 1)
        self.assertEqual(bytes(self.uc.mem_read(LO-1, span+2)), b"X"+expected+b"Y")
        self.assertEqual(bytes(self.uc.mem_read(HI-1, span+2)), b"A"+high+b"B")
        if measure:
            print(f"Unicorn A64 {w}x{h} pitch={pitch}: {instructions} retired instructions, "
                  f"{instructions/(w*h):.3f} per input pixel (including PDAF rows)")

    def test_fusion_all_groups_and_short_final_line(self):
        self.run_pixels(20, 18, 41)

    def test_last_group_at_unmapped_page_boundary(self):
        pages_at = (0x11000000, 0x21000000)
        low, high, expected = next(d.fixture_rows(4, 1, 7))
        for base, data in zip(pages_at, (low, high)):
            self.uc.mem_map(base, 4096)
            self.uc.mem_write(base + 4089, data)
        left, right = (base + 4089 for base in pages_at)
        self.uc.mem_write(DATA, PLANE.pack(left, 7, 1, 1) + PLANE.pack(right, 7, 1, 1))
        self.assertEqual(call(self.uc, self.sym["fuse_packed14_dgo"], DATA, DATA + PLANE.size, 4, 1, 7), 1)
        self.assertEqual(bytes(self.uc.mem_read(left, 7)), expected)

    def test_fusion_full_capture_pitch(self):
        self.run_pixels(8280, 12, 14496, measure=True)

    def test_aligned_blocks_and_tail_at_guard_page(self):
        bases = (0x11000000, 0x21000000)
        for base in bases:
            self.uc.mem_map(base, 4096)
        for width, pitch in ((32, 56), (36, 64), (64, 112)):
            with self.subTest(width=width):
                low, high, expected = next(d.fixture_rows(width, 1, pitch))
                left, right = (base + 4096 - pitch for base in bases)
                for addr, data in ((left, low), (right, high)):
                    self.uc.mem_write(addr, data)
                self.uc.mem_write(DATA, PLANE.pack(left, pitch, 1, 1) + PLANE.pack(right, pitch, 1, 1))
                self.assertEqual(call(self.uc, GUEST_TEXT, DATA, DATA+PLANE.size, width, 1, pitch), 1)
                self.assertEqual(bytes(self.uc.mem_read(left, pitch)), expected)
                self.assertEqual(bytes(self.uc.mem_read(right, pitch)), high)

    def test_fusion_preconditions_leave_frame_stock(self):
        initial = bytes(range(128))
        self.uc.mem_write(LO, initial)
        for addr, n, epoch, shot, w, h, pitch in (
            (HI, 7, 3, 4, 4, 1, 8), (HI, 128, 2, 4, 4, 1, 7), (HI, 128, 3, 0, 4, 1, 7),
            (LO+1, 128, 3, 4, 4, 1, 7), (0, 128, 3, 4, 4, 1, 7),
            (2**64-3, 128, 3, 4, 4, 1, 7), (HI, 128, 3, 4, 8, 2, 13),
            (HI, 128, 3, 4, 6, 2, 14), (HI, 128, 3, 4, 4, 0, 7),
            (HI, 128, 3, 4, 8280, 5520, 14490),
        ):
            self.uc.mem_write(DATA, PLANE.pack(LO, 128, 3, 4) + PLANE.pack(addr, n, epoch, shot))
            with self.subTest(addr=addr, n=n, epoch=epoch, shot=shot, w=w, h=h, pitch=pitch):
                self.assertEqual(call(self.uc, self.sym["fuse_packed14_dgo"], DATA, DATA+PLANE.size, w,h,pitch), 0)
                self.assertEqual(bytes(self.uc.mem_read(LO, 128)), initial)

    def test_cache_operations_target_row_lines(self):
        dis = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)
        seen = []
        def op(uc, pc, size, info):
            name, reg = info
            seen.append((name, None if reg is None else uc.reg_read(UC_ARM64_REG_X0 + reg)))
        for pc, _, mnemonic, args in dis.disasm_lite(self.code, GUEST_TEXT):
            if mnemonic == "dc":
                operand, reg = args.split(", ")
                self.assertEqual(operand, "civac")
                self.uc.hook_add(UC_HOOK_CODE, op, (mnemonic, int(reg[1:])), begin=pc, end=pc)
            elif mnemonic == "dsb":
                self.assertEqual(args, "sy")
                self.uc.hook_add(UC_HOOK_CODE, op, (mnemonic, None), begin=pc, end=pc)
        self.run_pixels(36, 18, 69)
        expected = []
        for y in range(18):
            if y % 12 == 5:
                continue
            for base, barrier in ((LO,False),(HI,True),(LO,True)):
                start = base + y * 69
                expected.extend(("dc", n) for n in range(start & ~63, start + 63, 64))
                if barrier:
                    expected.append(("dsb", None))
        self.assertEqual(seen, expected)

    def test_stock_sensor_lists(self):
        sensor = StockSensor(self.eg, self.volume)
        for drv, mode in ((0,0),(4,2),(19,11)):
            for cmd in (5, 0x26):
                with self.subTest(driver=drv, mode=mode, cmd=cmd):
                    packets = sensor.send(drv, cmd)
                    self.assertEqual(packets, d.mode_packets(self.volume, mode, cmd))

    def test_stock_exposure_reference(self):
        sensor = StockSensor(self.eg, self.volume)
        uc = sensor.uc
        original = struct.pack("<HBBIHBBI", 0x234, 0x17, 0, 0x12345, 0x351, 0x29, 0, 0x23456)
        for drv, mode in ((0,0),(4,2)):
            with self.subTest(driver=drv):
                uc.mem_write(CONTEXT + 0x138, original)
                packets = sensor.send(drv, 9)
                paired = d.wire_oracle(self.volume, mode, packets)
                self.assertEqual(paired["restore"][9], packets)
                by_address = {int.from_bytes(p[1:3], "big"):p[3:] for p in packets}
                changed = {int.from_bytes(p[1:3], "big"):p[3:] for p in paired["experimental"][9]}
                self.assertEqual(by_address[0x65][:4], bytes.fromhex("34025103"))
                self.assertEqual(changed[0x65][:4], bytes.fromhex("34023402"))
                self.assertEqual((by_address[0x6b][3], changed[0x6b][3]), (0x29,0x17))
                self.assertEqual(changed[0xe6], by_address[0xe2])
                self.assertEqual(changed[0x84][0] ^ by_address[0x84][0], 2)
                # Feed equal exposure parameters into the unchanged HAL. Compare every
                # packet, allowing only the experiment's one intentional CG-bit difference.
                uc.mem_write(CONTEXT + 0x140, original[:8])
                native = sensor.send(drv, 9)
                expected = list(paired["experimental"][9])
                i = next(i for i, p in enumerate(expected) if p[:3] == bytes.fromhex("810084"))
                expected[i] = expected[i][:3] + bytes([expected[i][3] ^ 2]) + expected[i][4:]
                self.assertEqual(native, expected)

    def test_offline_wire_prediction_with_and_without_native_mode_list(self):
        sensor = StockSensor(self.eg, self.volume)
        for drv, mode in ((0, 0), (4, 2)):
            exposure = (9, sensor.send(drv, 9))
            five = (5, sensor.send(drv, 5))
            mode_list = (0x26, sensor.send(drv, 0x26))
            expected = [(cmd, p) for cmd in (5, 0x26) for p in sensor.send(19, cmd)]
            expected += [(9, p) for p in d.paired_exposure(exposure[1])]
            for sequence in ([five, exposure], [five, mode_list, exposure]):
                with self.subTest(driver=drv, stock_commands=len(sequence)):
                    self.assertEqual(d.expected_shot_trace(self.volume, mode, sequence), expected)


BOOT = 0x41184cf0
REGISTER, ALLOC, FRONTEND = 0x40f54308, 0x410b47e8, 0x410b2fcc
CLOSE, SFLT = 0x41155310, 0x40ea99c8
WORKER, CALLBACK, READY = 0xa03bbb4e0, 0x40f54398, 0xa0497cfa4
PHYSICAL, COPY_START = 0xa0f800000, 0x40200000
CPU, OBJECTS = 0xa01ff0000, 0xa08500000
STEP, SHOT_DATA, METADATA = OBJECTS, OBJECTS + 0x8000, OBJECTS + 0xa000
HANDLE, BLOCK, FLAGS = OBJECTS + 0xe000, OBJECTS + 0xe100, OBJECTS + 0xe200
FMT, GEOM = OBJECTS + 0xe400, OBJECTS + 0xe410
CFG = 0xa047caee0
ISO, RELEASE, POOL = 0xa03d47b68, 0xa03d7c7a4, 0xa03f31a68
LEFT, RIGHT = 0x8a4273000, 0xa19000000
EXPOSURE = struct.pack("<HBBIHBBI", 0x234, 0x17, 0, 0x12345, 0x351, 0x29, 0, 0x23456)


class ImageGuest:
    """Model peripherals, pool leases and RTOS primitives. All eight patched sites execute."""
    def __init__(self):
        self.uc = uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.signals, self.copies, self.forwards = [], [], []
        self.trace, self.sources, self.commands, self.frontends = [], [], [], []
        self.allocated, self.consumed, self.prologues = [], [], set()
        self.ack, self.fail_at, self.readout_waits = 1, None, []
        self.next_handle = HANDLE
        self.command = None
        uc.mem_map(BASE, 0x1200000, UC_PROT_READ | UC_PROT_EXEC)
        uc.mem_write(BASE, IMAGE[:0x1200000])
        initialized = STOCK[0x4b13000:0x4dc0000]
        uc.mem_map(0xa02808000, pages(len(initialized)))
        uc.mem_write(0xa02808000, initialized)
        for addr, n in ((PHYSICAL, 0xa00000), (0xa0496e000, 0x10000), (CPU, 4096),
                        (OBJECTS, 0x10000), (STACK, 0x10000), (CFG & ~4095, 0x4000),
                        (WORKER & ~4095, 4096), (0xa03b87000, 0x2000),
                        *((v & ~4095, 4096) for v in (ISO, RELEASE, POOL))):
            uc.mem_map(addr, n)
        uc.mem_map(VOLUME, pages(len(VOL)), UC_PROT_READ)
        uc.mem_write(VOLUME, VOL)
        self.quad(VOLUME_PTR, VOLUME)
        self.quad(CPU, CPU + 0x100)
        uc.reg_write(UC_ARM64_REG_TPIDR_EL1, CPU)
        uc.reg_write(UC_ARM64_REG_CPACR_EL1, 3 << 20)
        self.quad(0xa04971770, OBJECTS + 0xf000)  # native TX enable descriptor
        self.quad(STEP+0x18, SHOT_DATA)
        self.quad(SHOT_DATA+0x680, FLAGS)
        self.quad(SHOT_DATA+0x790, METADATA)
        self.quad(HANDLE+8, BLOCK)
        self.quad(BLOCK, LEFT)
        self.wr(BLOCK+8, d.PITCH*d.HEIGHT)
        uc.mem_write(CONTEXT+0x138, EXPOSURE)
        for pc in PROLOGUES:
            self.watch(pc+4, lambda pc=pc: self.prologues.add(pc))
        self.watch(HAL+4, self.command_entry)
        self.watch(TX+4, lambda: self.sources.append((self.reg(0), self.reg(1))))
        self.edge(0x40ca4a1c, self.spi_transfer)
        self.edge(0x41186718, lambda: PHYSICAL)
        self.edge(0x40ca9aa0, self.copy_text)
        self.edge(0x41184e48, self.map_text)
        self.edge(0x40d2bc8c, self.post)
        self.callback_stub = self.edge(CALLBACK, lambda: self.forwards.append((self.reg(0), self.status().restore_pending)))
        self.edge(0x41047a00, lambda: 1)  # pool present
        self.edge(0x41047478, self.pool_alloc)
        self.edge(0x40d2be54, self.readout_wait)
        self.edge(0x40e87c54, self.stock_consumer)
        for pc in (0x40c00500, 0x40d2b9c0, 0x40d2c660, 0x40d2bbbc, 0x40d2d498,
                   0x410615e0, 0x41047afc, 0x40d2b9c8, 0x41151100, 0x41178224,
                   0x40ca7ac4, 0x40d2bcc8, 0x40ca80a0, 0x40d2bd04, 0x40ca80d0,
                   0x4104a260, 0x4104d2dc, 0x40e88d10, 0x4105d220, 0x40eb8854,
                   0x40eb88a4, 0x4104d600):
            self.edge(pc, lambda: 0)
        for pc in (0x40cac6e4, 0x40cabafc, 0x40caacb4, 0x40cafad4, 0x40cac1f8, 0x40cab048):
            self.edge(pc, lambda pc=pc: self.frontends.append((pc, self.reg(0), self.reg(1))))
        self.work_bits = None
        self.edge(0x40d2bd34, self.receive)

    def read_bytes(self, address, size):
        return bytes(self.uc.mem_read(address, size))

    def wr(self, address, value):
        self.uc.mem_write(address, struct.pack("<I", value))

    def quad(self, address, value):
        self.uc.mem_write(address, struct.pack("<Q", value))

    def reg(self, index):
        return self.uc.reg_read(UC_ARM64_REG_X0 + index)

    def watch(self, pc, observer):
        self.uc.hook_add(UC_HOOK_CODE, lambda *_: observer(), begin=pc, end=pc)

    def edge(self, pc, operation):
        def invoke(*_):
            result = operation()
            self.uc.reg_write(UC_ARM64_REG_X0, result or 0)
            self.uc.reg_write(UC_ARM64_REG_PC, self.uc.reg_read(UC_ARM64_REG_X30))
        return self.uc.hook_add(UC_HOOK_CODE, invoke, begin=pc, end=pc)

    def copy_text(self):
        dest, source, size = (self.reg(i) for i in (1, 2, 3))
        self.copies.append((dest, source, size))
        self.uc.mem_write(dest, self.read_bytes(source, size))

    def map_text(self):
        assert (self.reg(0), self.reg(1), self.reg(2)) == (COPY_START, PHYSICAL, 0xa00000)
        assert self.read_bytes(PHYSICAL+GUEST_TEXT-COPY_START, CODE_SIZE) == self.read_bytes(GUEST_TEXT, CODE_SIZE)

    def post(self):
        event, bits = self.reg(0), self.reg(1)
        self.signals.append((event, bits, self.status().epoch))
        return 1

    def boot(self, warm=False):
        call(self.uc, BOOT, 1, int(warm))

    def register(self):
        call(self.uc, REGISTER, WORKER, CALLBACK, 0xfff7f1ff, OBJECTS, stop=REGISTER+4)
        assert int.from_bytes(self.read_bytes(WORKER+0x50, 4), "little") == 0xfff7f3ff
        assert int.from_bytes(self.read_bytes(WORKER+0x48, 8), "little") == SYMBOLS["dgo2_worker"]

    def status(self):
        return d.qmp_status(self)

    def pool_alloc(self):
        self.allocated.append((self.reg(0), self.reg(1), self.reg(2)))
        return self.next_handle

    def alloc(self, iso=80, release=0, pool=0, e8=0):
        self.uc.mem_write(FLAGS+0x28, bytes(2))
        self.wr(ISO, iso)
        self.wr(RELEASE, release)
        self.wr(POOL, pool)
        self.uc.mem_write(METADATA+0xe8, bytes([e8]))
        self.uc.reg_write(UC_ARM64_REG_X0+19, SHOT_DATA)
        # Enter the two stock loads before the call. Run past stock's E-handle store.
        return call(self.uc, ALLOC-8, stop=ALLOC+12)

    def command_entry(self):
        self.command = self.reg(0)
        self.commands.append((self.command, self.reg(1)))

    def spi_transfer(self):
        desc = self.reg(1)
        data = int.from_bytes(self.read_bytes(desc, 8), "little")
        n = int.from_bytes(self.read_bytes(desc+0x10, 4), "little")
        words = self.read_bytes(data, 2*n)
        assert not any(words[1::2])
        self.trace.append((self.command, words[::2]))
        return int(self.fail_at == len(self.trace))

    def send(self, cmd, context=CONTEXT):
        return call(self.uc, HAL, cmd, context)

    def readout_wait(self):
        assert self.reg(1) == 0x1000
        self.readout_waits.append((self.status().phase, len(self.signals)))
        return self.ack

    def frame(self, width, height, pitch):
        self.wr(CFG, 0x4000)
        self.quad(CFG+0x648, FMT)
        self.quad(CFG+0x650, GEOM)
        self.quad(CFG+0x670, LEFT)
        self.wr(FMT, 5)
        self.uc.mem_write(GEOM, struct.pack("<4H", width, 0, height, 0))
        self.wr(CFG+0x662, pitch)
        self.wr(BLOCK+8, pitch*height)
        call(self.uc, FRONTEND, CFG, stop=FRONTEND+4)

    def stock_consumer(self):
        self.consumed.append((self.reg(0), self.status().fused_rows, self.status().restore_pending,
                              self.read_bytes(LEFT, 7) if self.status().profile == 2 else None))

    def receive(self):
        if self.work_bits is None:
            raise AssertionError("Worker waited again before returning to the receive loop")
        assert self.work_bits & self.reg(1) == self.work_bits
        self.wr(self.reg(2), self.work_bits)
        self.work_bits = None

    def dispatch(self, bits):
        self.work_bits = bits
        # Execute the real registered worker from entry through BLR(callback).
        call(self.uc, 0x40c00264, WORKER, stop=0x40c00294)

    def arm(self, fixture=None):
        s = self.status()
        return d.qmp_arm(self, s.epoch, s.shot+1, fixture)

    def wake_count(self):
        return sum((obj, bits) == (WORKER+0x38, 0x200) for obj, bits, _ in self.signals)

class HookTests(unittest.TestCase):
    def setUp(self):
        self.g = ImageGuest()
        self.g.boot()
        self.g.register()

    def test_loader_cold_and_warm_poisoned_epochs(self):
        g = self.g
        g.quad(d.CAPTURE+4096, 76)
        for skip, epoch in ((False, 77), (True, 78)):
            g.uc.mem_write(d.CAPTURE, b"\xff"*4096)
            n = len(g.copies)
            g.boot(skip)
            self.assertEqual(g.status(), d.Status(epoch))
            self.assertEqual(g.read_bytes(d.CAPTURE+96, d.PLAN.size), bytes(d.PLAN.size))
            self.assertEqual(g.read_bytes(d.CAPTURE+4096, 8), struct.pack("<Q", epoch))
            self.assertEqual(g.signals[-2:], [(READY, 0x10000, epoch), (READY, 2, epoch)])
            self.assertEqual(g.copies[n:], [] if skip else [(PHYSICAL, COPY_START, COPY_END-COPY_START)])
        self.assertEqual(g.trace, [])

    def test_worker_registration_and_native_flags(self):
        g = self.g
        for bits in (1, 0x200, 0x204):
            g.dispatch(bits)
        self.assertEqual(g.forwards, [(1, 0), (4, 0)])
        self.assertEqual(g.trace, [])

    def test_native_gate_and_stock_allocation(self):
        g = self.g
        self.assertEqual(g.alloc(96), HANDLE)
        self.assertEqual(g.status(), d.Status(1, reason=1))
        gates = [(96, 0, 0, 0, 1)]
        gates += [(80, release, 0, 0, 2) for release in range(3, 7)]
        gates += [(80, 0, pool, 0, 2) for pool in (2, 3)] + [(80, 0, 0, 1, 2)]
        for iso, release, pool, e8, reason in gates:
            with self.subTest(iso=iso, release=release, pool=pool, e8=e8):
                g.arm()
                self.assertEqual(g.alloc(iso, release, pool, e8), HANDLE)
                self.assertEqual((g.status().phase, g.status().reason), (1, reason))
                self.assertEqual(g.read_bytes(SHOT_DATA+0x3a0, 8), struct.pack("<Q", HANDLE))
                self.assertEqual(g.allocated[-1][1], {2:0x43, 3:0x49}.get(pool, 0x24))
        g.arm()
        g.next_handle = 0
        self.assertEqual(g.alloc(), 0)
        self.assertEqual(g.status().reason, 2)
        self.assertEqual(g.trace, [])
        self.assertEqual(len(g.allocated), len(gates)+2)

    def test_iso64_stock_wire_frontend_and_sflt_before_and_after_arm(self):
        g = self.g
        stock = StockSensor(STOCK,VOL)
        stock.uc.mem_write(CONTEXT+0x138,EXPOSURE)
        expected = [(cmd,p) for cmd in (5,0x26,9) for p in stock.send(0,cmd)]
        for armed in (False,True):
            if armed:
                g.arm()
            g.alloc(96)
            g.frame(20,18,41)
            g.trace.clear()
            for cmd in (5,0x26,9):
                self.assertEqual(g.send(cmd),0)
            self.assertEqual(g.trace,expected)
            call(g.uc,SFLT,STEP)
            s = g.status()
            self.assertEqual((s.reason,s.tx_seen,s.restores,s.owned_units,s.fused_rows),(1,0,0,0,0))
            self.assertEqual(g.consumed[-1][:3],(0,0,0))
        self.assertEqual((len(g.allocated),len(g.frontends),len(g.consumed),g.wake_count()),(2,2,2,0))

    def test_stale_plan_and_invalid_driver(self):
        g = self.g
        g.arm()
        g.quad(d.CAPTURE+96, 0)
        g.alloc()
        self.assertEqual((g.status().phase, g.status().reason), (1, 2))
        g.arm()
        g.alloc()
        g.wr(CONTEXT, 19)
        self.assertEqual(g.send(5), 0)
        self.assertEqual((g.status().reason, g.status().restore_pending), (3, 0))
        self.assertEqual([p for _, p in g.trace], d.mode_packets(VOL, 11, 5))
        self.assertTrue(all(VOLUME+0xe5810+11*432 <= addr < VOLUME+0xe5810+11*432+88 for addr, _ in g.sources))

    def test_arm_published_inside_stock_allocator_is_for_the_next_allocation(self):
        g = self.g
        def publish():
            if not g.status().shot:
                g.arm()
        g.watch(0x410479c8, publish)
        self.assertEqual(g.alloc(), HANDLE)
        self.assertEqual((g.status().phase,g.status().shot),(2,1))
        self.assertEqual(g.alloc(), HANDLE)
        self.assertEqual((g.status().phase,g.status().shot),(3,1))

    def test_fallback_and_replay_share_the_exposure_snapshot(self):
        g = self.g
        g.arm()
        g.alloc()
        g.send(5)
        # Stock may update its primary context while the inserted 0x26 is sending.
        def change_live_exposure():
            if g.command == 0x26:
                g.uc.mem_write(CONTEXT+0x138, bytes(16))
        g.watch(0x41177f04, change_live_exposure)
        ref = StockSensor(STOCK, VOL)
        ref.uc.mem_write(CONTEXT+0x138, EXPOSURE)
        original = ref.send(0,9)
        self.assertEqual(g.send(9),0)
        self.assertEqual([p for cmd,p in g.trace if cmd==9], d.paired_exposure(original))
        call(g.uc,CLOSE)
        call(g.uc,SFLT,STEP)
        g.trace.clear()
        g.dispatch(0x200)
        self.assertEqual([p for cmd,p in g.trace if cmd==9], original)

    def test_unscoped_tx_and_other_task_stay_stock(self):
        g = self.g
        g.arm()
        g.alloc()
        self.assertEqual(g.send(5), 0)
        g.quad(CPU, CPU+0x200)
        self.assertEqual(g.send(0x26), 0)
        self.assertEqual(g.trace[-91:], [(0x26,p) for p in d.mode_packets(VOL, 0, 0x26)])
        self.assertEqual(g.status().tx_seen, 1)
        packet = d.mode_packets(VOL, 0, 5)[0]
        ptr = VOLUME+0xe5810
        self.assertEqual(call(g.uc, TX, ptr, len(packet)), 0)
        self.assertEqual(g.trace[-1][1], packet)
        self.assertEqual(g.sources[-1], (ptr, len(packet)))
        self.assertEqual(call(g.uc, CLOSE), 0)
        self.assertEqual(g.wake_count(), 0)
        g.quad(CPU, CPU+0x100)
        self.assertEqual(g.send(9), 0)
        call(g.uc, SFLT, STEP)
        self.assertEqual((g.status().phase, g.wake_count()), (3, 0))
        self.assertEqual(call(g.uc, CLOSE), 0)
        self.assertEqual((g.status().phase, g.wake_count()), (4, 1))

    def test_interior_frontend_branch_and_stock_evf(self):
        g = self.g
        g.arm()
        g.alloc()
        g.wr(CFG, 0x70220)
        before = g.read_bytes(CFG, 0x1000)
        call(g.uc, FRONTEND, CFG, stop=FRONTEND+4)
        self.assertEqual(g.read_bytes(CFG, 0x1000), before)
        self.assertEqual([(pc, a) for pc, a, b in g.frontends],
                         [(0x40cac1f8, 0x20), (0x40cab048, CFG+0x1f8), (0x40cabafc, 0x10000),
                          (0x40caacb4, 0x20000), (0x40cafad4, 0x40000)])
        g.uc.reg_write(UC_ARM64_REG_X0+19, 0x1234)
        self.assertEqual(call(g.uc, 0x410b1fd8, stop=0x410b2fd4), 0x1234)
        self.assertEqual(len(g.frontends), 5)
        self.assertEqual(g.status().owned_units, 0)
        for pc in (0x40cae4d4, 0x407fe228):
            self.assertEqual(g.read_bytes(pc, 4), STOCK[pc-BASE:pc-BASE+4])

    def test_wire_both_drivers_native_and_inserted_mode_then_stock_replay(self):
        g = self.g
        oracle = StockSensor(STOCK, VOL)
        for driver, mode in ((0, 0), (4, 2)):
            oracle.uc.mem_write(CONTEXT+0x138, EXPOSURE)
            original = oracle.send(driver, 9)
            wire = d.wire_oracle(VOL, mode, original)
            for native_mode in (False, True):
                with self.subTest(driver=driver, native_mode=native_mode):
                    g.wr(CONTEXT, driver)
                    g.uc.mem_write(CONTEXT+0x138, EXPOSURE)
                    g.arm()
                    g.alloc()
                    g.trace.clear()
                    g.sources.clear()
                    g.commands.clear()
                    before = g.read_bytes(CONTEXT, 0x1a8)
                    for cmd in ((5, 0x26, 9) if native_mode else (5, 9)):
                        self.assertEqual(g.send(cmd), 0)
                    self.assertEqual([cmd for cmd, _ in g.commands], [5, 0x26, 9])
                    expected = [(cmd,p) for cmd in (5,0x26,9) for p in wire["experimental"][cmd]]
                    self.assertEqual(g.trace, expected)
                    for start, cmd, sources in ((0xe5810+11*432, 5, g.sources[:14]),
                                                (0xed140+11*512, 0x26, g.sources[15:105])):
                        packets = d.mode_packets(VOL, 11, cmd)
                        offset = 0
                        for (ptr, n), packet in zip(sources, packets[-len(sources):], strict=True):
                            self.assertEqual((ptr, n), (VOLUME+start+offset, len(packet)))
                            offset += n
                        self.assertEqual(offset, 88 if cmd == 5 else 489)
                    self.assertEqual(g.read_bytes(CONTEXT, 0x1a8), before)
                    self.assertEqual((g.status().driver,g.status().mode,g.status().tx_seen), (driver,mode,15))
                    wakes = g.wake_count()
                    if native_mode:
                        call(g.uc, SFLT, STEP)
                    g.ack = 0
                    self.assertEqual(call(g.uc, CLOSE), 0x100)
                    self.assertEqual(g.wake_count(), wakes)
                    g.ack = 1
                    self.assertEqual(call(g.uc, CLOSE), 0)
                    self.assertIn((0x21, 0xa029bdce8), g.commands)
                    self.assertEqual(g.readout_waits[-1][0], 3)
                    if not native_mode:
                        self.assertEqual(g.status().phase, 3)
                        call(g.uc, SFLT, STEP)
                    self.assertEqual((g.status().phase, g.wake_count()), (4, wakes+1))
                    # Change the live context before replay. The worker must use the saved shot.
                    g.wr(CONTEXT, 19)
                    g.uc.mem_write(CONTEXT+0x138, bytes(16))
                    g.trace.clear()
                    g.dispatch(0x204)
                    self.assertEqual(g.trace, [(cmd,p) for cmd in (5,0x26,9) for p in wire["restore"][cmd]])
                    s = g.status()
                    self.assertEqual((s.phase,s.reason,s.restores,s.tx_seen,s.owned_units), (5,7,s.shot,255,0))
                    self.assertEqual(g.forwards[-1], (4,0))
                    self.assertEqual(g.read_bytes(VOLUME_PTR, 8), struct.pack("<Q", VOLUME))
                    self.assertEqual(g.read_bytes(VOLUME, len(VOL)), VOL)
                    self.assertEqual(g.prologues, set(PROLOGUES))

    def test_continuous_lv_worker_close_and_stock_replay(self):
        g = self.g
        gate, callback, secondary = 0xa0496f62c, 0xa0496f668, 0xa029bdce8
        g.uc.hook_del(g.callback_stub)
        g.edge(0x411782d0, lambda: 0)  # stock entry/exit logging
        g.edge(0x41178320, lambda: 0)
        g.wr(secondary, 0)
        g.wr(secondary+0x6c, 1)
        g.uc.mem_write(0xa0496f4df, b"\x01")
        # Select the worker's close branch. Run its real stack frame, BL, deferred
        # callback, gate publication, callback clear and epilogue in the linked MAIN.
        g.watch(0x40f543b4, lambda: g.uc.reg_write(UC_ARM64_REG_PC, site))
        for pc in (0x40f5705c, 0x40f58780):
            g.watch(pc, lambda: g.uc.reg_write(UC_ARM64_REG_PC, 0x40f58478))
        at_return = []
        g.watch(0x41161794, lambda: at_return.append((g.reg(0), g.status().phase, g.wake_count())))
        oracle = StockSensor(STOCK, VOL)
        oracle.uc.mem_write(CONTEXT+0x138, EXPOSURE)
        replay = d.wire_oracle(VOL, 0, oracle.send(0, 9))["restore"]
        for first, stop, site, handoff_first in ((0x41163ca0, 0x41163d04, 0x40f5877c, True),
                                                (0x41163bbc, 0x41163c20, 0x40f57058, False)):
            with self.subTest(site=hex(site)):
                g.arm()
                g.alloc()
                wakes = g.wake_count()
                g.send(5)
                g.wr(gate, 2)
                g.trace.clear()
                call(g.uc, first, stop=stop)
                self.assertEqual(g.trace[0], (0x20, bytes.fromhex("81015f01")))
                self.assertEqual(g.read_bytes(gate, 4), struct.pack("<I", 1))
                if handoff_first:
                    call(g.uc, SFLT, STEP)
                g.send(0x1f, secondary)  # Same register and value, unrelated caller.
                g.quad(callback, 0)
                g.dispatch(0x40)
                self.assertEqual((g.status().phase, g.wake_count()), (3, wakes))

                for failed in (True, False):
                    g.quad(callback, 0x411647f0)
                    g.fail_at = len(g.trace)+1 if failed else None
                    g.dispatch(0x40)
                    self.assertEqual(g.trace[-1], (0x1f, bytes.fromhex("81015f00")))
                    self.assertEqual(at_return[-1], (2 if failed else 0, 3, wakes))
                    self.assertEqual(g.read_bytes(callback, 8), bytes(8))
                    self.assertEqual(g.read_bytes(gate, 4), struct.pack("<I", 2))
                    if failed or not handoff_first:
                        self.assertEqual((g.status().phase, g.wake_count()), (3, wakes))
                if not handoff_first:
                    call(g.uc, SFLT, STEP)
                self.assertEqual((g.status().phase, g.wake_count()), (4, wakes+1))
                g.trace.clear()
                g.dispatch(0x200)
                self.assertEqual(g.trace, [(c, p) for c in (5, 0x26, 9) for p in replay[c]])
                s = g.status()
                self.assertEqual((s.phase, s.restore_pending, s.restores, s.owned_units), (5, 0, s.shot, 0))

    def test_exposure_error_after_cg_preserves_partial_receipt_and_stock_values(self):
        g = self.g
        g.arm()
        g.alloc()
        g.send(5)
        g.send(0x26)
        ref = StockSensor(STOCK,VOL)
        ref.uc.mem_write(CONTEXT+0x138,EXPOSURE)
        stock = ref.send(0,9)
        cg = next(i for i,p in enumerate(stock) if p[:3] == bytes.fromhex("810084"))
        g.fail_at = len(g.trace)+cg+2
        self.assertEqual(g.send(9),2)
        self.assertEqual((g.status().tx_seen,g.status().phase,g.wake_count()),(11,3,0))
        call(g.uc,CLOSE)
        self.assertEqual(g.wake_count(),0)
        call(g.uc,SFLT,STEP)
        g.trace.clear()
        g.fail_at = None
        g.dispatch(0x200)
        self.assertEqual([p for cmd,p in g.trace if cmd==9],stock)
        self.assertEqual((g.status().phase,g.status().reason,g.status().tx_seen),(0,4,0xfb))

    def test_raw_delta_rejects_foreign_words_and_overlaps(self):
        for address in (0x407fe228,0x40cae4d4,GUEST_TEXT-4,COPY_END):
            off = address-BASE
            with self.subTest(address=address), self.assertRaisesRegex(ValueError,"Undeclared"):
                check_delta(STOCK,STOCK,[(address,STOCK[off:off+4],STOCK[off:off+4])])
        word = STOCK[ALLOC-BASE:ALLOC-BASE+4]
        with self.assertRaisesRegex(ValueError,"Overlapping"):
            check_delta(STOCK,STOCK,[(ALLOC,word,word)]*2)
        with self.assertRaisesRegex(ValueError,"delta"):
            check_delta(STOCK,IMAGE,[])

    def test_early_transfer_abort_no_subsequent_sensor_command_and_retry(self):
        g = self.g
        g.arm()
        g.alloc()
        g.fail_at = 3
        self.assertEqual(g.send(5), 2)
        self.assertEqual((g.status().phase,g.status().restore_pending,g.wake_count()), (4,1,1))
        self.assertEqual(g.commands, [(5,CONTEXT)])
        with self.assertRaises(ValueError):
            g.arm()
        # No later sensor command or SFLT/close is injected. The actual worker receives bit 9.
        g.fail_at = len(g.trace)+1
        g.dispatch(0x200)
        self.assertEqual((g.status().phase,g.status().reason,g.status().restores), (4,6,0))
        g.fail_at = None
        g.trace.clear()
        g.dispatch(1)  # next subscribed stock notification retries before its native callback
        self.assertEqual(g.trace, [(cmd,p) for cmd in (5,0x26) for p in d.mode_packets(VOL,0,cmd)])
        self.assertEqual(g.forwards, [(1,0)])
        s = g.status()
        self.assertEqual((s.phase,s.profile,s.reason,s.restore_pending,s.restores,s.tx_seen), (0,0,4,0,1,0x30))

    def test_release_waits_for_native_close_before_exposure(self):
        g = self.g
        g.arm()
        g.alloc()
        g.send(5)
        d.qmp_release(g,1,1)
        g.dispatch(0x200)
        self.assertEqual((g.status().phase,g.status().restore_pending,g.wake_count()), (3,1,0))
        self.assertEqual(call(g.uc,CLOSE),0)
        self.assertEqual((g.status().phase,g.wake_count()), (4,1))
        g.dispatch(0x200)
        self.assertEqual((g.status().phase,g.status().reason,g.status().restores), (0,4,1))

    def test_release_after_exposure_with_a_retired_native_e_slot(self):
        g = self.g
        g.arm()
        g.alloc()
        g.send(5)
        g.send(9)
        call(g.uc,CLOSE)
        self.assertEqual((g.status().phase,g.wake_count()),(3,0))
        n = len(g.commands)
        d.qmp_release(g,1,1)
        # Run the real release-and-clear sequence. Its pool-free primitive is modeled.
        g.edge(0x41047b68,lambda: 0)
        g.uc.reg_write(UC_ARM64_REG_X0+20,SHOT_DATA)
        call(g.uc,0x40ea4884,stop=0x40ea4894)
        self.assertEqual(g.read_bytes(SHOT_DATA+0x3a0,8),bytes(8))
        call(g.uc,SFLT,STEP)
        self.assertEqual((len(g.commands),g.wake_count(),len(g.consumed)),(n,1,0))
        g.dispatch(0x200)
        self.assertEqual((g.status().phase,g.status().tx_seen,g.status().restores),(0,255,1))

    def test_handoff_without_any_experimental_transfer_retires(self):
        g = self.g
        g.arm()
        g.alloc()
        call(g.uc,SFLT,STEP)
        self.assertEqual((g.status().phase,g.wake_count(),g.status().restores),(5,0,0))
        self.assertEqual(g.send(5),0)
        self.assertEqual([p for _,p in g.trace],d.mode_packets(VOL,0,5))

    def run_handoff(self, w, h, pitch):
        g = self.g
        span = pitch*h
        g.uc.mem_map(LEFT, pages(span))
        g.uc.mem_map(RIGHT, pages(span))
        digest = sha256()
        for y,(low,high,_) in enumerate(d.fixture_rows(w,h,pitch)):
            digest.update(high)
            g.uc.mem_write(LEFT+y*pitch,low)
            g.uc.mem_write(RIGHT+y*pitch,high)
        g.arm(d.Fixture(RIGHT, span, w,h,pitch, digest.hexdigest()))
        g.alloc()
        g.frame(w,h,pitch)
        g.send(5)
        g.send(9)
        self.assertEqual(call(g.uc,CLOSE), 0)
        # Another E must neither fuse nor consume the armed shot.
        g.quad(SHOT_DATA+0x3a0, 0)
        self.assertEqual(call(g.uc,SFLT,STEP), 0)
        self.assertEqual((g.status().fused_rows,g.wake_count()), (0,0))
        g.quad(SHOT_DATA+0x3a0, HANDLE)
        # Unicorn basic-block sizes count A64 instructions on this fault-free path.
        instructions, caller = 0, None
        def block(uc, pc, size, _):
            nonlocal instructions, caller
            if pc == GUEST_TEXT:
                caller = uc.reg_read(UC_ARM64_REG_X30)
            elif pc == caller:
                caller = None
            if caller is not None:
                instructions += size // 4
        counter = g.uc.hook_add(UC_HOOK_BLOCK, block, begin=GUEST_TEXT,
                                end=GUEST_TEXT + CODE_SIZE - 1)
        self.assertEqual(call(g.uc,SFLT,STEP,count=0), 0)
        g.uc.hook_del(counter)
        if h == d.HEIGHT:
            print(f"Full pre-SFLT fusion kernel: {instructions} A64 instructions / {w*h} input pixels"
                  f" = {instructions/(w*h):.3f} per pixel")
        pdaf = sum(y%12 == 5 for y in range(h))
        self.assertEqual((g.status().fused_rows,g.status().pdaf_rows,g.status().phase), (h-pdaf,pdaf,4))
        for y,(_,high,expected) in enumerate(d.fixture_rows(w,h,pitch)):
            self.assertEqual(g.read_bytes(LEFT+y*pitch,pitch),expected,f"LCG row {y}")
            self.assertEqual(g.read_bytes(RIGHT+y*pitch,pitch),high,f"HCG row {y}")
        first = next(d.fixture_rows(w,h,pitch))[2][:7]
        self.assertEqual(g.consumed, [(0,h-pdaf,1,first)])
        g.dispatch(0x200)
        self.assertEqual((g.status().restores,g.status().phase,g.status().pair_ready), (1,5,0))
        g.alloc(96)
        self.assertEqual(g.status().fused_rows,h-pdaf)

    def test_small_handoff_packing_pdaf_and_padding(self):
        self.run_handoff(20,18,41)

    def test_all_45705600_samples_through_stock_sflt(self):
        self.run_handoff(d.WIDTH,d.HEIGHT,d.PITCH)

    def test_incomplete_misregistered_or_overlapping_pair_keeps_stock(self):
        g = self.g
        w,h,pitch = 20,18,41
        span = h*pitch
        g.uc.mem_map(LEFT,4096)
        g.uc.mem_map(RIGHT,4096)
        low = b"".join(r[0] for r in d.fixture_rows(w,h,pitch))
        for problem in ("extent","origin","geometry","format","overlap","epoch","mmio","code","bank_gap","done"):
            with self.subTest(problem=problem):
                g.uc.mem_write(LEFT,low)
                g.quad(BLOCK,LEFT)
                address = LEFT+1 if problem=="overlap" else RIGHT
                g.arm(d.Fixture(address,span,w,h,pitch,sha256(g.read_bytes(address,span)).hexdigest()))
                g.alloc()
                g.frame(w,h,pitch)
                if problem == "extent":
                    g.wr(BLOCK+8,span-1)
                elif problem == "origin":
                    g.uc.mem_write(GEOM+2,b"\x01\0")
                elif problem == "geometry":
                    g.wr(GEOM,w-4)
                elif problem == "format":
                    g.wr(FMT,4)
                elif problem == "epoch":
                    g.quad(d.CAPTURE+96,2)
                elif problem == "mmio":
                    g.quad(d.CAPTURE+96+24,0x150d9a00)
                elif problem in ("code","bank_gap"):
                    base = 0x40160000 if problem == "code" else 0x8adf8d900
                    g.quad(CFG+0x670,base)
                    g.quad(BLOCK,base)
                elif problem == "done":
                    g.uc.mem_write(FLAGS+0x28,b"\x01\x01")
                call(g.uc,FRONTEND,CFG,stop=FRONTEND+4)
                g.send(5)
                g.send(9)
                call(g.uc,CLOSE)
                call(g.uc,SFLT,STEP)
                self.assertEqual(g.read_bytes(LEFT,span),low)
                self.assertEqual((g.status().reason,g.status().fused_rows),(5,0))
                g.quad(d.CAPTURE+96,1)
                g.dispatch(0x200)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock", type=Path, required=True, help="C3.11 raw MAIN or read-only official package")
    parser.add_argument("--vol38", type=Path, required=True)
    args = parser.parse_args()
    STOCK = args.stock.read_bytes()
    if len(STOCK) != SIZE:
        require_official_input(STOCK)
        STOCK = bytes(Package(STOCK).eg[:-2])
    VOL = args.vol38.read_bytes()
    if sha(VOL) != d.VOL38_SHA:
        raise ValueError("Unexpected Vol 38")
    IMAGE = (DEFAULT / "main-dgo2.bi").read_bytes()
    built, SYMBOLS, CODE_SIZE = build_main(STOCK, DEFAULT)
    if IMAGE != built:
        raise ValueError("Raw MAIN differs from the checked build; rebuild z8dgo2")
    del built
    unittest.main(argv=[sys.argv[0]], verbosity=2)
