#!/usr/bin/env python3
"""DGO Phase 1 host tool on synthetic data; no camera, firmware or USB."""
import io
from pathlib import Path
import struct
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import dgo_phase1_usb as host  # noqa: E402

WIDTH, ROWS, STRIDE, OFFSET, BLACK = 256, 48, 448, 0x200, 1008


def pack_row(values):
    out = bytearray()
    for g in range(0, len(values), 4):
        v = sum((values[g + i] & 0x3FFF) << (14 * i) for i in range(4))
        out += v.to_bytes(7, 'little')
    return bytes(out).ljust(STRIDE, b'\0')


def canary_block(size):
    return b''.join(struct.pack('<Q', ((host.CANARY ^ i) & 0xFFFFFFFF) << 32 | ((~host.CANARY ^ i) & 0xFFFFFFFF))
                    for i in range(size // 8))


def sandbox(**fields):
    t = dict.fromkeys(host.TELEMETRY_FIELDS, 0)
    t.update(telemetry_defaults())
    t.update(d980_cfg=bytes(88), d980_fmt=bytes(8), d980_geom=bytes(8), pad=0,
             d9a0_cfg=struct.pack('<I4H', 3, WIDTH, 0, ROWS, 0).ljust(88, b'\0'))
    t.update(fields)
    values = []
    for name in host.TELEMETRY_FIELDS:
        n = host.GROUPS.get(name, 1)
        values += list(t[name]) if n > 1 else [t[name]]
    raw = bytearray(host.LAYOUT['vol38_offset'])
    raw[:16] = host.SANDBOX_MAGIC + struct.pack('<II', 1, host.LAYOUT['vol38_offset'])
    at = host.LAYOUT['ctrl_offset']
    raw[at:at + host.CTRL.size] = host.pack_ctrl(host.stage0())
    host.TELEMETRY.pack_into(raw, host.LAYOUT['telemetry_offset'], *values)
    return bytes(raw)


def telemetry_defaults():
    return {name: [0] * n for name, n in host.GROUPS.items()}


class Analysis(unittest.TestCase):
    def frames(self, ratio, written):
        block = OFFSET + STRIDE * ROWS + 0x200
        s0 = bytearray(block)
        s1 = bytearray(canary_block(block))
        for y in range(ROWS):
            level = [BLACK + 200 + 40 * ((x // 64) + 3 * (y // 16)) + (x & 1) * 30 for x in range(WIDTH)]
            s0[OFFSET + y * STRIDE:OFFSET + (y + 1) * STRIDE] = pack_row(level)
            if y in written:
                other = [min(16383, BLACK + round((v - BLACK) * ratio)) for v in level]
                s1[OFFSET + y * STRIDE:OFFSET + (y + 1) * STRIDE] = pack_row(other)
        return bytes(s0), bytes(s1)

    def run_analysis(self, ratio, written, s0_present=True):
        s0, s1 = self.frames(ratio, written)
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            fields = dict(stride=STRIDE, rows=ROWS, frame_offset=OFFSET, format=3, s1_rows_written=len(written))
            (folder / 'sandbox.bin').write_bytes(sandbox(**fields))
            (folder / 's1-block.bin').write_bytes(s1)
            if s0_present:
                (folder / 's0-block.bin').write_bytes(s0)
            return host.analyze(folder, black=BLACK, step=2, tile=32)

    def test_ratio_and_coverage(self):
        report = self.run_analysis(4.0, range(ROWS))
        self.assertEqual((report['s1_rows_written'], report['s1_first_row'], report['s1_last_row']), (ROWS, 0, ROWS - 1))
        for name in ('R', 'Gr', 'Gb', 'B'):
            self.assertAlmostEqual(report['channels'][name]['ratio_s1_over_s0'], 4.0, delta=0.02)
            self.assertGreater(report['channels'][name]['correlation'], 0.99)

    def test_partial_and_missing_stream1(self):
        report = self.run_analysis(1.0, range(8, 20))
        self.assertEqual((report['s1_rows_written'], report['s1_first_row'], report['s1_last_row']), (12, 8, 19))
        report = self.run_analysis(1.0, ())
        self.assertEqual(report['s1_rows_written'], 0)
        self.assertNotIn('channels', report)


class Control(unittest.TestCase):
    def test_round_trip_and_fields(self):
        c = host.set_fields(host.stage0(), ['hmax0=0x1c0', 'flags=mirror_shr,keep_s0', 'units=sif1,d9a0',
                                            's1_window=f003ff00', 'shr1_delta=-12', 'cg_xor=0'])
        raw = host.pack_ctrl(c)
        self.assertEqual(len(raw), 96)
        back = dict(zip(host.CTRL_FIELDS, host.CTRL.unpack(raw)))
        self.assertEqual(back, c)
        self.assertEqual((back['flags'], back['units'], back['shr1_delta']), (10, 0x18000, -12))
        for bad in ('magic=1', 'nothing=1', 's1_window=00', 'flags=unknown'):
            with self.subTest(bad), self.assertRaises((RuntimeError, KeyError)):
                host.set_fields(host.stage0(), [bad])

    def test_sandbox_checks(self):
        raw = sandbox()
        ctrl, gate, t, spi = host.parse_sandbox(raw)
        self.assertEqual((ctrl['donor_mode'], gate['still_allocs'], gate['last_skip'], t['shot_seq'], spi), (11, 0, None, 0, []))
        with self.assertRaises(RuntimeError):
            host.parse_sandbox(b'X' + raw[1:])
        with self.assertRaises(RuntimeError):
            host.parse_sandbox(raw[:12] + struct.pack('<I', 1) + raw[16:])


class Stages(unittest.TestCase):
    def test_stage_fields(self):
        reads = []

        class Fake(host.Ptp):
            def __init__(self):
                pass

            shot = dict(shot_seq=1, mode=2)

            def region(self, region, length, out=None, chunk=0, start=0):
                reads.append((region, length, start))
                return bytes.fromhex('fc00ff00')

            def sandbox(self):
                return None, None, self.shot, None

        zero, one, two, three = (Fake().stage(n) for n in (0, 1, 2, 3))
        self.assertEqual(zero, host.stage0())
        self.assertEqual((zero['units'], zero['flags'] & (host.FLAGS['sensor'] | host.FLAGS['keep_s0'])), (0, 0))
        self.assertEqual(one, dict(zero, preset=1, units=sum(host.UNITS.values()),
                                   flags=zero['flags'] | host.FLAGS['s1_block'] | host.FLAGS['canary'] | host.FLAGS['analyse']))
        self.assertEqual(reads, [(3, 4, host.CMD26 + 11 * host.CMD26_STRIDE + host.WINDOW)])
        self.assertEqual((two['target_mode'], two['s1_window'], two['hmax0'], two['cg_xor'], two['flags']),
                         (2, bytes.fromhex('fc00ff00'), 0, 0, host.FLAGS['keep_s0'] | host.FLAGS['sensor'] | host.FLAGS['s1_block']
                          | host.FLAGS['canary'] | host.FLAGS['analyse']))
        self.assertEqual(three, dict(one, preset=3, target_mode=2,
                                     flags=one['flags'] | host.FLAGS['sensor'] | host.FLAGS['keep_s0']))
        fresh = Fake()
        fresh.shot = dict(shot_seq=0, mode=0)
        with self.assertRaises(RuntimeError):
            fresh.stage(2)


class Chunks(unittest.TestCase):
    def test_reads_avoid_packet_multiples(self):
        seen = []

        class Fake(host.Ptp):
            def __init__(self):
                pass

            def transact(self, opcode, params, data_in=False, data_out=None):
                seen.append(params[3])
                return bytes(params[3]), 0x2001, (0x2001, 0, 0)

        out = io.BytesIO()
        Fake().region(1, 3 * 1012 + 4, out=out, chunk=1012)
        self.assertEqual(len(out.getvalue()), 3 * 1012 + 4)
        self.assertTrue(all((12 + n) % 512 for n in seen), seen)


if __name__ == '__main__':
    unittest.main(verbosity=2)
