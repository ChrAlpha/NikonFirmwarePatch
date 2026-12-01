"""Execute the isolated DGO2 CPU unit and read-only C3.11 sensor references in Unicorn."""
import argparse
from pathlib import Path
import struct
import sys
import tempfile
import unittest

from capstone import Cs, CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, UC_PROT_EXEC, UC_PROT_READ
from unicorn.arm64_const import (UC_ARM64_REG_CPACR_EL1, UC_ARM64_REG_PC, UC_ARM64_REG_SP,
                                 UC_ARM64_REG_X0, UC_ARM64_REG_X30)

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import dgo2_host as d
from z8dgo2.build import GUEST_TEXT, check_stock, compile_cpu_unit
from z8prores.package import Package, sha


DATA, STACK, STOP = 0x200000, 0x600000, 0x800000
LO, HI = 0x230003, 0x300013
PLANE = struct.Struct("<4Q")
STOCK_BASE = 0x40160000
HAL = 0x41166d6c
TX = 0x41177e0c
CONTEXT = 0xa0496f278
VOLUME_PTR = 0xa0496f6a0
VOLUME = 0x900000


def pages(size):
    return (size + 4095) & ~4095


def call(uc, entry, *args, count=10_000_000):
    for i, value in enumerate(args):
        uc.reg_write(UC_ARM64_REG_X0 + i, value)
    uc.reg_write(UC_ARM64_REG_X30, STOP)
    uc.reg_write(UC_ARM64_REG_SP, STACK + 0xf000)
    uc.emu_start(entry, STOP, count=count)
    if uc.reg_read(UC_ARM64_REG_PC) != STOP:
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
        (ROOT / "build").mkdir(exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(dir=ROOT / "build")
        cls.addClassCleanup(cls.temp.cleanup)
        cls.code, cls.manifest = compile_cpu_unit(cls.temp.name)
        cls.sym = cls.manifest["symbols"]
        cls.volume = ARGS.vol38.read_bytes()
        if sha(cls.volume) != "bcd1206e7a04031f912ec1544f32df2c7273d81133c2d8a74c680cbd734910a9":
            raise ValueError("Unexpected Vol 38")
        check_stock(ARGS.stock)
        cls.eg = Package(ARGS.stock.read_bytes()).eg
        if sha(cls.eg[:-2]) != "2b43a31c9de838f84b12416de4348a7004e65be07f853ec56ec2b10f3a8e3853":
            raise ValueError("Unexpected MAIN payload")

    def setUp(self):
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.uc.mem_map(GUEST_TEXT, pages(len(self.code)), UC_PROT_READ | UC_PROT_EXEC)
        self.uc.mem_write(GUEST_TEXT, self.code)
        self.uc.mem_map(DATA, 0x200000)
        self.uc.mem_map(STACK, 0x10000)
        self.uc.reg_write(UC_ARM64_REG_CPACR_EL1, 0)

    def validate(self, raw, status=None, sample_bytes=80, written=0):
        record = d.encode_status(status or d.Status(4, profile=2, phase=1))
        self.uc.mem_write(DATA, raw)
        self.uc.mem_write(DATA + 0x2000, record)
        return call(self.uc, self.sym["dgo2_validate_request"], DATA, len(raw), DATA + 0x2000, sample_bytes, written)

    def test_poisoned_status_two_epochs(self):
        counter = DATA + 0x400
        self.uc.mem_write(counter, struct.pack("<Q", 76))
        for n in (77, 78):
            self.uc.mem_write(DATA, b"\xff" * 112)
            call(self.uc, self.sym["dgo2_reset_capture"], DATA, counter)
            self.assertEqual(bytes(self.uc.mem_read(DATA, 96)), d.encode_status(d.Status(n)))
            self.assertEqual(bytes(self.uc.mem_read(DATA + 96, 16)), bytes(16))
            self.assertEqual(struct.unpack("<Q", self.uc.mem_read(counter, 8))[0], n)

    def test_abi_negative(self):
        good = d.encode_request(d.Request(d.Action.STATUS, 0))
        for off, val, expected in ((0, 1, 1), (8, 1, 1), (10, 99, 5), (12, 20, 1), (16, 2, 2)):
            with self.subTest(offset=off):
                raw = good[:off] + bytes([val]) + good[off+1:]
                self.assertEqual(self.validate(raw), expected)
        self.assertEqual(self.validate(good[:-1]), d.Result.BAD_ABI)
        self.assertEqual(self.validate(good), d.Result.OK)

    def test_regions_and_wraparound(self):
        for region, n, off, write, expected in (
            (1, 1, 79, False, 0), (1, 2, 79, False, 4), (1, 2, 2**64-1, False, 4),
            (1, 4, 80, True, 4), (1, 4, 0, True, 3), (2, 3, d.VOLUME_SIZE-3, False, 0),
            (2, 4, d.VOLUME_SIZE-3, False, 4), (2, 4, 0, True, 4),
            (3, 4, 0x18, False, 0), (3, 4, 0x30, False, 0), (3, 4, 0x31, False, 4),
            (3, 8, 0x18, False, 4), (3, 4, 0x1e000, False, 4), (3, 4, 0x19b20, True, 4),
            (3, 4, 0x19b0c, True, 4), (3, 4, 0x19b0c, False, 4), (1, 1, 0x40160000, True, 4),
            (3, 4, 0x100000, True, 4), (4, 4, 0x40160000, True, 4), (5, 4, 0, True, 4),
        ):
            with self.subTest(region=region, off=off, write=write, n=n):
                op = d.Action.POKE if write else d.Action.PEEK
                body = d.REGION.pack(region, n, off) + (bytes(n) if write else b"")
                raw = d.REQUEST.pack(d.MAGIC, 2, op, 24 + len(body), 4) + body
                self.assertEqual(self.validate(raw, written=80), expected)

    def test_configuration_and_arm_checks(self):
        def raw(op, v):
            return d.encode_request(d.Request(op, 4, d.WORD.pack(v)))
        passive = d.Status(4)
        pending = d.Status(4, profile=1, shot=1, phase=4, restore_pending=1)
        self.assertEqual(self.validate(raw(d.Action.CONFIGURE, 1), passive), d.Result.OK)
        self.assertEqual(self.validate(raw(d.Action.CONFIGURE, 2), pending), d.Result.BUSY)
        self.assertEqual(self.validate(raw(d.Action.ARM, 2), pending), d.Result.BUSY)
        self.assertEqual(self.validate(raw(d.Action.ARM, 1), pending), d.Result.OK)
        self.assertEqual(self.validate(raw(d.Action.ARM, 1), passive), d.Result.BUSY)
        self.assertEqual(self.validate(raw(d.Action.ARM, 1), d.Status(4, profile=2, phase=1)), d.Result.BUSY)
        self.assertEqual(self.validate(raw(d.Action.ARM, 1), d.Status(4, profile=2, phase=1, pair_ready=1)), d.Result.OK)

    def reset(self):
        self.uc.mem_write(DATA + 0x100, bytes(8))
        call(self.uc, self.sym["dgo2_reset_capture"], DATA, DATA + 0x100)

    def status(self):
        return d.decode_status(bytes(self.uc.mem_read(DATA, 96)))

    def control(self, action, value=None):
        body = b"" if value is None else d.WORD.pack(value)
        req = d.encode_request(d.Request(action, 1, body))
        self.uc.mem_write(DATA + 0x200, req)
        return call(self.uc, self.sym["dgo2_control"], DATA, DATA + 0x200, len(req))

    def arm_wire(self):
        self.reset()
        self.assertEqual(self.control(d.Action.CONFIGURE, 1), 0)
        self.assertEqual(self.control(d.Action.ARM, 1), 0)

    def test_still_gate_and_arm_consumption(self):
        self.reset()
        self.assertEqual(call(self.uc, self.sym["dgo2_still"], DATA, 96, 0, 0, 0), 0)
        self.assertEqual(self.status(), d.Status(1, reason=1))
        gates = [(96, 0, 0, 0, 1), (80, 0, 0, 1, 2)]
        gates += [(80, g, 0, 0, 2) for g in range(3, 7)]
        gates += [(80, 0, pool, 0, 2) for pool in (2, 3)]
        for iso, release, pool, e8, reason in gates:
            with self.subTest(iso=iso, release=release, pool=pool, e8=e8):
                self.arm_wire()
                self.assertEqual(call(self.uc, self.sym["dgo2_still"], DATA, iso, release, pool, e8), 0)
                self.assertEqual(self.status(), d.Status(1, profile=1, shot=1, phase=1, reason=reason))
                self.assertEqual(self.control(d.Action.ARM, 1), 0)
                self.assertEqual(self.status().phase, 1)

    def test_restore_waits_for_tx_close_and_handoff(self):
        for completions in ((2, 3, 1), (3, 1, 2), (1, 2, 3)):
            with self.subTest(order=completions):
                self.arm_wire()
                self.assertEqual(call(self.uc, self.sym["dgo2_still"], DATA, 80, 0, 0, 0), 1)
                observe = self.sym["dgo2_observe"]
                self.assertEqual(call(self.uc, observe, DATA, 1, 1, 0), 0)
                self.assertEqual(self.status().restore_pending, 1)
                self.assertEqual(call(self.uc, observe, DATA, 2, 1, 4), 0)
                self.assertEqual(call(self.uc, observe, DATA, 1, 2, 4), 0)
                for i, event in enumerate(completions):
                    self.assertEqual(call(self.uc, observe, DATA, 1, 1, event), int(i == 2))
                self.assertEqual(self.control(d.Action.ARM, 2), d.Result.BUSY)
                finish = self.sym["dgo2_restored"]
                self.assertEqual(call(self.uc, finish, DATA, 1, 1, 5, 0), 0)
                self.assertEqual((self.status().phase, self.status().restore_pending), (4, 1))
                self.assertEqual(call(self.uc, finish, DATA, 1, 1, 0, 0), 1)
                self.assertEqual((self.status().phase, self.status().reason, self.status().restores), (5, 7, 1))
                self.assertEqual(call(self.uc, finish, DATA, 1, 1, 0, 0), 0)

    def test_abort_no_next_sensor_command(self):
        self.arm_wire()
        call(self.uc, self.sym["dgo2_still"], DATA, 80, 0, 0, 0)
        observe = self.sym["dgo2_observe"]
        call(self.uc, observe, DATA, 1, 1, 0)
        call(self.uc, observe, DATA, 1, 1, 1)
        self.assertEqual(self.control(d.Action.RELEASE), 0)
        self.assertEqual(self.status().phase, 3)
        self.assertEqual(call(self.uc, self.sym["dgo2_restored"], DATA, 1, 1, 0, 0), 0)
        self.assertEqual(call(self.uc, observe, DATA, 1, 1, 4), 1)  # confirmed quiescent cancellation
        self.assertEqual(call(self.uc, self.sym["dgo2_restored"], DATA, 1, 1, 0, 0), 1)
        self.assertEqual(self.status(), d.Status(1, shot=1, reason=4, restores=1))

    def test_partial_exclusive_ownership(self):
        self.arm_wire()
        call(self.uc, self.sym["dgo2_still"], DATA, 80, 0, 0, 0)
        start = self.sym["dgo2_record_start"]
        wants = 0x70220 | 0x8000
        for epoch, exclusive, successful in ((0, wants, wants), (1, 0x70220, wants), (1, wants, 0x70220)):
            self.assertEqual(call(self.uc, start, DATA, epoch, 1, wants, exclusive, successful), 0)
        self.assertEqual(call(self.uc, start, DATA, 1, 1, wants, wants, wants), 0x8000)
        self.assertEqual(call(self.uc, self.sym["dgo2_observe"], DATA, 1, 1, 4), 1)
        self.assertEqual(call(self.uc, self.sym["dgo2_restored"], DATA, 1, 1, 0, 0x70220), 0)
        self.assertEqual(self.status().owned_units, 0x8000)
        self.assertEqual(call(self.uc, self.sym["dgo2_restored"], DATA, 1, 1, 0, 0x8000), 1)
        self.assertEqual(self.status().owned_units, 0)

    def test_zero_copy_donor_views(self):
        self.uc.mem_map(VOLUME, pages(len(self.volume)), UC_PROT_READ)
        self.uc.mem_write(VOLUME, self.volume)
        args = (VOLUME, len(self.volume), DATA, DATA + 8)
        self.assertEqual(call(self.uc, self.sym["dgo2_donor_views"], *args), 1)
        first, second = struct.unpack("<2Q", self.uc.mem_read(DATA, 16))
        for ptr, cmd, length in ((first, 5, 88), (second, 0x26, 489)):
            packets = d.mode_packets(self.volume, 11, cmd)
            expected = b"".join(packets[1:] if cmd == 0x26 else packets)
            self.assertTrue(VOLUME <= ptr <= VOLUME + len(self.volume) - length)
            self.assertEqual(bytes(self.uc.mem_read(ptr, length)), expected)
        self.assertEqual(call(self.uc, self.sym["dgo2_donor_views"], VOLUME, 0, DATA, DATA+8), 0)
        self.assertEqual(bytes(self.uc.mem_read(VOLUME, len(self.volume))), self.volume)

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

    def test_entire_frame_against_oracle(self):
        width, height, pitch = d.WIDTH, d.HEIGHT, d.PITCH
        span = height * pitch
        lo, hi = 0x10000000, 0x20000000
        self.uc.mem_map(lo, pages(span))
        self.uc.mem_map(hi, pages(span))
        for y, (low, high, _) in enumerate(d.fixture_rows(width, height, pitch)):
            self.uc.mem_write(lo + y*pitch, low)
            self.uc.mem_write(hi + y*pitch, high)
        self.uc.mem_write(DATA, PLANE.pack(lo, span, 3, 9) + PLANE.pack(hi, span, 3, 9))
        self.assertEqual(call(self.uc, self.sym["fuse_packed14_dgo"],
                              DATA, DATA + PLANE.size, width, height, pitch, count=0), 1)
        for y, (_, original_high, expected) in enumerate(d.fixture_rows(width, height, pitch)):
            self.assertTrue(self.uc.mem_read(lo + y*pitch, pitch) == expected, f"LCG row {y}")
            self.assertTrue(self.uc.mem_read(hi + y*pitch, pitch) == original_high, f"HCG row {y}")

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


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stock", type=Path, required=True)
    parser.add_argument("--vol38", type=Path, required=True)
    ARGS = parser.parse_args()
    unittest.main(argv=[sys.argv[0]], verbosity=2)
