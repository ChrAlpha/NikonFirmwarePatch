import dataclasses
from hashlib import sha256
from unittest.mock import patch
import struct
import unittest

from tools import dgo2_host as d


def exposure():
    return [bytes.fromhex(s) for s in (
        "8100653412785600", "81006b55037709", "81008401",
        "8100e2123456", "8100e6abcdef", "8101760a")]


def volume_fixture():
    blob = bytearray(d.VOLUME_SIZE)
    blob[0xe47c0:0xe47ce] = bytes(range(14))
    for start, stride, length_at, lengths in (
        (0xe5810, 432, 0xe79d0, [5, 5, 16, 6, 4, 4, 4, 4, 5, 5, 5, 15, 6, 4]),
        (0xed140, 512, 0xeef40, [5] * 89 + [44]),
    ):
        struct.pack_into(f"<{len(lengths)}H", blob, length_at, *lengths)
        for mode in range(15):
            pos = start + mode * stride
            for i, n in enumerate(lengths):
                blob[pos:pos + n] = bytes([0x81, 0x01, i]) + bytes([mode]) * (n - 3)
                pos += n
    return bytes(blob)


class AbiTests(unittest.TestCase):
    def test_status_layout_and_byte_order(self):
        s = d.Status(0x1020304050607080, 2, 4, 2, 17, 3, 0, 0, 1, 2, 0xfb, 11, 1, 2**40, 3, 1)
        raw = d.encode_status(s)
        self.assertEqual(raw[:16].hex(), "5a3844474f3200000200200060000000")
        self.assertEqual(raw[24:32].hex(), "2000100030003000")
        self.assertEqual(struct.unpack_from("<I", raw, 44), (17,))
        self.assertEqual(struct.unpack_from("<Q", raw, 80), (2**40,))
        self.assertEqual(d.decode_status(raw), s)
        self.assertEqual(len(raw), 96)

    def test_invalid_status_layout(self):
        raw = d.encode_status(d.Status(2))
        for off in (0, 8, 10, 12, 16, 24, 26, 28, 30):
            with self.subTest(offset=off), self.assertRaises(ValueError):
                d.decode_status(raw[:off] + b"\0" + raw[off+1:])
        for bad in (raw[:-1], raw + b"x"):
            with self.assertRaises(ValueError):
                d.decode_status(bad)

    def test_out_of_range_status(self):
        for field, value in dict(phase=6, profile=3, restore_pending=2, pair_ready=2, reason=8,
                                 tx_seen=256, owned_units=0x70220).items():
            with self.subTest(field=field), self.assertRaises(ValueError):
                d.encode_status(dataclasses.replace(d.Status(1), **{field: value}))

class StoppedGuest:
    def __init__(self):
        self.root = bytearray(4096)
        self.root[:96] = d.encode_status(d.Status(4))
        self.volume = volume_fixture()
        self.voladdr = d.DDR + 0x800000
        self.hcg = b"Bayer14"
        self.address = d.DDR + 0x1000000
        self.writes = []
        self.fail_on = None

    def read_bytes(self, address, size):
        if address == d.VOL38_POINTER:
            return struct.pack("<Q", self.voladdr)
        for base, blob in ((d.CAPTURE,self.root), (self.voladdr,self.volume), (self.address,self.hcg)):
            offset = address - base
            if 0 <= offset <= len(blob)-size:
                return bytes(blob[offset:offset+size])
        raise AssertionError("Unexpected guest read")

    def wr(self, address, value):
        if (address,value) == self.fail_on:
            raise ConnectionError("Interrupted publication")
        if not d.CAPTURE <= address <= d.CAPTURE+96+d.PLAN.size-4:
            raise AssertionError("Write outside the QMP record")
        self.writes.append((address,value))
        struct.pack_into("<I",self.root,address-d.CAPTURE,value)


class QmpTests(unittest.TestCase):
    def setUp(self):
        self.g = StoppedGuest()
        # Unit tests use a deterministic volume. The Unicorn suite enforces the real digest.
        digest = patch.object(d, "VOL38_SHA", sha256(self.g.volume).hexdigest())
        digest.start()
        self.addCleanup(digest.stop)
        self.fixture = d.Fixture(self.g.address,7,4,1,7,sha256(self.g.hcg).hexdigest())

    def test_arm_publishes_last_and_retry_is_idempotent(self):
        g = self.g
        self.assertEqual(d.qmp_arm(g,4,1,self.fixture), d.Status(4,profile=2,shot=1,phase=2,pair_ready=1))
        self.assertEqual(d.PLAN.unpack_from(g.root,96), (4,g.voladdr,1,2,g.address,7,4,1,7,0))
        self.assertEqual(g.writes[-1],(d.CAPTURE+48,2))
        writes = g.writes.copy()
        d.qmp_arm(g,4,1,self.fixture)
        self.assertEqual(g.writes,writes)

    def test_interrupted_arm_can_resume(self):
        for boundary in ((d.CAPTURE+96+16,1),(d.CAPTURE+44,1),(d.CAPTURE+48,2)):
            with self.subTest(boundary=boundary):
                g = StoppedGuest()
                g.fail_on = boundary
                with self.assertRaises(ConnectionError):
                    d.qmp_arm(g,4,1)
                self.assertEqual(d.qmp_status(g).phase,1)
                g.fail_on = None
                self.assertEqual(d.qmp_arm(g,4,1),d.Status(4,profile=1,shot=1,phase=2))

    def test_bad_volume_pointer_digest_and_hcg_extent(self):
        g = self.g
        for address in (0x40160000,0x150d9a00,0x150c0030,0,2**64-1,d.DDR_END-16,0x8adf8d900):
            with self.subTest(volume=address), self.assertRaises(ValueError):
                g.voladdr = address
                d.qmp_arm(g,4,1)
        g.voladdr = d.DDR+0x800000
        for bad in (dict(size=6),dict(address=d.DDR_END-2),dict(width=3),dict(sha256="0"*64)):
            with self.subTest(fixture=bad), self.assertRaises(ValueError):
                d.qmp_arm(g,4,1,dataclasses.replace(self.fixture,**bad))
        g.volume = bytes(d.VOLUME_SIZE)
        with self.assertRaises(ValueError):
            d.qmp_arm(g,4,1)
        self.assertFalse(g.writes)

    def test_boot_epoch_pending_restore_and_snapshot(self):
        g = self.g
        for epoch,shot in ((3,1),(4,0),(4,2),(4,2**32)):
            with self.subTest(epoch=epoch,shot=shot), self.assertRaises(ValueError):
                d.qmp_arm(g,epoch,shot)
        g.root[:96] = d.encode_status(d.Status(4,profile=1,shot=1,phase=4,restore_pending=1))
        with self.assertRaises(ValueError):
            d.qmp_arm(g,4,2)
        with self.assertRaises(ValueError):
            d.qmp_release(g,4,2)
        d.WORD.pack_into(g.root,96+d.PLAN.size,1)
        with self.assertRaises(ValueError):
            d.qmp_arm(g,4,1)
        self.assertFalse(g.writes)

    def test_release_waits_for_active_capture(self):
        g = self.g
        for phase in range(6):
            with self.subTest(phase=phase):
                s = d.Status(4,profile=1,shot=1,phase=phase,restore_pending=int(phase in (3,4)))
                g.root[:96] = d.encode_status(s)
                after = d.qmp_release(g,4,1)
                expected = s if phase in (3,4) else dataclasses.replace(s,phase=0,profile=0)
                self.assertEqual(after,expected)
                self.assertEqual(d.PLAN.unpack_from(g.root,96)[-1],1)


class WireTests(unittest.TestCase):
    def test_lengths_preamble_donor_and_restore(self):
        volume = volume_fixture()
        for mode in (0, 2):
            group = d.wire_oracle(volume, mode, exposure())
            for name, m in (("experimental", 11), ("restore", mode)):
                five, c26 = group[name][5], group[name][0x26]
                self.assertEqual((len(five), sum(map(len, five))), (14, 88))
                self.assertEqual((len(c26), sum(map(len, c26[1:]))), (91, 489))
                self.assertEqual(c26[0], b"\x81\x01\x78" + bytes(range(14)))
                self.assertTrue(all(p[-1] == m for p in five + c26[1:]))
        self.assertEqual(group["restore"][9], exposure())

    def test_mirrored_registers(self):
        stock = exposure()
        result = d.paired_exposure(stock)
        self.assertEqual([p.hex() for p in result], ["8100653412341200", "81006b55037703", "81008403",
                                                      "8100e2123456", "8100e6123456", "8101760a"])
        self.assertEqual(stock, exposure())

    def test_missing_native_mode_list_and_mismatched_mode(self):
        volume = volume_fixture()
        five = (5, d.mode_packets(volume, 0, 5))
        mode = (0x26, d.mode_packets(volume, 0, 0x26))
        exp = (9, exposure())
        self.assertEqual(d.expected_shot_trace(volume, 0, [five, exp]),
                         d.expected_shot_trace(volume, 0, [five, mode, exp]))
        for sequence in ([five, mode, mode, exp], [mode, five, exp], [five, (0x26, mode[1][1:]), exp]):
            with self.assertRaises(ValueError):
                d.expected_shot_trace(volume, 0, sequence)
        with self.assertRaises(ValueError):
            d.expected_shot_trace(volume, 2, [five, exp])

    def test_reject_incomplete_exposure_and_malformed_vol38(self):
        with self.assertRaises(ValueError):
            d.paired_exposure(exposure()[1:])
        for off in (0xeef40, 0xeef40 + 180, 0xed140):
            blob = bytearray(volume_fixture())
            blob[off] ^= 1
            with self.subTest(offset=off), self.assertRaises(ValueError):
                d.mode_packets(blob, 0, 0x26)


class FusionTests(unittest.TestCase):
    def test_integer_edges(self):
        expected = (1024, 1025, 1044, 1056, 1040, 2176, 2048, 4736, 4600, 8100)
        self.assertEqual(tuple(d.fuse_sample(*pair) for pair in d.EDGE_PAIRS), expected)

    def test_seven_byte_group(self):
        samples = (0, 0x3fff, 1, 0x3ffe)
        packed = bytes.fromhex("00c0ff1f00f8ff")
        self.assertEqual(d.pack4(samples), packed)
        self.assertEqual(d.unpack4(packed), samples)
        with self.assertRaises(ValueError):
            d.unpack4(packed + b"x")
        with self.assertRaises(ValueError):
            d.pack4((0, 1, 16384, 3))

    def test_pdaf_and_row_padding(self):
        w, h, pitch = 20, 18, 41
        rows = list(d.fixture_rows(w, h, pitch))
        low, high, expected = (b"".join(x) for x in zip(*rows))
        out = d.fuse_frame(low, high, w, h, pitch)
        self.assertEqual(out, expected)
        for y, (l, _, fused) in enumerate(rows):
            self.assertEqual(fused[-6:], b"\xa5" * 6)
            self.assertEqual(l == fused, y in (5, 17))

    def test_scene_motion_and_highlights(self):
        w = 80
        rows = list(d.fixture_rows(w, 24, w // 4 * 7 + 6))
        def sample(row, x):
            start = x // 4 * 7
            return d.unpack4(row[start:start + 7])[x % 4]
        for y, x, changes in ((0, 12, True), (9, 44, False), (0, 44, True), (0, 71, False)):
            low, _, expected = rows[y]
            self.assertEqual(sample(low, x) != sample(expected, x), changes)

    def test_geometry_and_frame_length(self):
        for geom in ((0, 1, 7), (6, 1, 11), (4, 0, 7), (4, 5521, 7), (4, 1, 6), (8280, 5520, 14490)):
            with self.subTest(geom=geom), self.assertRaises(ValueError):
                d.geometry(*geom)
        with self.assertRaises(ValueError):
            d.fuse_frame(bytes(7), bytes(8), 4, 1, 8)


if __name__ == "__main__":
    unittest.main()
