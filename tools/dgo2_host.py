"""Offline ABI 2, SPI8 and packed-14 reference tools for the Z8 DGO experiment."""
import argparse
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
from struct import Struct, unpack_from


MAGIC = b"Z8DGO2\0\0"
ABI = 2
WORD = Struct("<I")
HEADER = Struct("<8sHHIQHHHH")
FIELDS = Struct("<12IQ2I")
VOLUME_SIZE = 0xf2000
WIDTH, HEIGHT, PITCH = 8280, 5520, 14496


@dataclass(frozen=True)
class Status:
    epoch: int
    profile: int = 0
    driver: int = 0
    mode: int = 0
    shot: int = 0
    phase: int = 0
    reason: int = 0
    owned_units: int = 0
    restore_pending: int = 0
    restores: int = 0
    tx_seen: int = 0
    fused_rows: int = 0
    pdaf_rows: int = 0
    fusion_ticks: int = 0
    last_hal_rc: int = 0
    pair_ready: int = 0


LAYOUT = (32, 96, 32, 16, 48, 48)


def decode_status(raw):
    if len(raw) != 96:
        raise ValueError("ABI 2 status must contain 96 bytes")
    magic, version, header_len, total, epoch, *sections = HEADER.unpack_from(raw)
    if (magic, version) != (MAGIC, ABI) or (header_len, total, *sections) != LAYOUT or not epoch:
        raise ValueError("Invalid status identity, epoch or section table")
    status = Status(epoch, *FIELDS.unpack_from(raw, header_len))
    if (status.profile > 2 or status.phase > 5 or status.reason > 7 or status.owned_units & ~0x8000 or
            status.restore_pending > 1 or status.pair_ready > 1 or status.tx_seen & ~0xff):
        raise ValueError("Unknown ABI 2 status value")
    return status


def encode_status(status):
    fields = asdict(status)
    epoch = fields.pop("epoch")
    raw = HEADER.pack(MAGIC, ABI, *LAYOUT[:2], epoch, *LAYOUT[2:]) + FIELDS.pack(*fields.values())
    decode_status(raw)
    return raw


CAPTURE = 0xa101b0000
VOL38_POINTER = 0xa0496f6a0
VOL38_SHA = "bcd1206e7a04031f912ec1544f32df2c7273d81133c2d8a74c680cbd734910a9"
PLAN = Struct("<QQIIQQIIII")
DDR, DDR_END = 0xa00000000, 0xa40000000


@dataclass(frozen=True)
class Fixture:
    """A complete, exclusively owned QEMU HCG plane at sensor origin (0, 0)."""
    address: int
    size: int
    width: int
    height: int
    pitch: int
    sha256: str


def qmp_status(g):
    snapshot = g.read_bytes(CAPTURE, 96 + PLAN.size + 4)
    if WORD.unpack_from(snapshot, 96 + PLAN.size)[0]:
        raise ValueError("Capture transition in progress; sample at the next VM stop")
    return decode_status(snapshot[:96])


def _dram(address, size):
    spans = ((DDR, DDR_END), (0x840000000, 0x8adf8da00), (0x8adf8dc00, 0x8fff47400))
    if not any(start <= address < end and 0 < size <= end-address for start, end in spans):
        raise ValueError("Expected a complete span in emulated Z8 DDR")


def _chunks(g, address, size):
    for off in range(0, size, 16384):
        yield g.read_bytes(address + off, min(16384, size - off))


def qmp_arm(g, epoch, shot, fixture=None):
    """Publish one arm to a stopped VM. Volume checks precede the first control write."""
    s = qmp_status(g)
    if s.epoch != epoch or not 0 < shot <= 0xffffffff:
        raise ValueError("Stale epoch or invalid shot")
    # CONFIGURED/NONE with the new number written is an interrupted publication.
    staged = s.phase == 1 and s.reason == 0 and shot == s.shot and (
        WORD.unpack(g.read_bytes(CAPTURE + 96 + 16, 4))[0] == shot)
    if shot == s.shot and not staged:
        return s
    if s.phase not in (0, 1, 5) or s.restore_pending or (not staged and shot != s.shot + 1):
        raise ValueError("Capture busy or shot out of sequence")
    vol = int.from_bytes(g.read_bytes(VOL38_POINTER, 8), "little")
    _dram(vol, VOLUME_SIZE)
    volume = b"".join(_chunks(g, vol, VOLUME_SIZE))
    if sha256(volume).hexdigest() != VOL38_SHA:
        raise ValueError("Expected real C3.11 Vol 38 in guest DDR")
    for cmd in (5, 0x26):
        mode_packets(volume, 11, cmd)
    address = size = width = height = pitch = 0
    profile = 1
    if fixture is not None:
        address, size = fixture.address, fixture.size
        width, height, pitch = fixture.width, fixture.height, fixture.pitch
        geometry(width, height, pitch)
        _dram(address, size)
        if size != pitch * height:
            raise ValueError("Incomplete HCG fixture")
        digest = sha256()
        for chunk in _chunks(g, address, size):
            digest.update(chunk)
        if digest.hexdigest() != fixture.sha256:
            raise ValueError("HCG bytes differ from the completed fixture")
        profile = 2
    plan = PLAN.pack(epoch, vol, shot, profile, address, size, width, height, pitch, 0)
    status = encode_status(Status(epoch, profile=profile, shot=shot, phase=2,
                                  restores=s.restores, pair_ready=int(fixture is not None)))
    g.wr(CAPTURE + 48, 1)
    for i in range(0, len(plan), 4):
        g.wr(CAPTURE + 96 + i, WORD.unpack_from(plan, i)[0])
    for i in range(32, 96, 4):
        if i not in (44, 48):
            g.wr(CAPTURE + i, WORD.unpack_from(status, i)[0])
    g.wr(CAPTURE + 44, shot)
    g.wr(CAPTURE + 48, 2)  # Publish ARMED last; a partial upload cannot start an experiment.
    return qmp_status(g)


def qmp_release(g, epoch, shot):
    """Cancel a matching arm, or defer release to the native completion/worker."""
    s = qmp_status(g)
    if s.epoch != epoch or s.shot != shot:
        raise ValueError("Stale release")
    g.wr(CAPTURE + 96 + PLAN.size - 4, 1)
    if s.phase not in (3, 4):
        g.wr(CAPTURE + 32, 0)
        g.wr(CAPTURE + 92, 0)
        g.wr(CAPTURE + 48, 0)
    return qmp_status(g)


def mode_packets(volume, mode, cmd):
    if len(volume) != VOLUME_SIZE or not 0 <= mode < 15 or cmd not in (5, 0x26):
        raise ValueError("Expected Vol 38, a mode in 0..14 and cmd 5 or 0x26")
    start, stride, lengths, count, used = ((0xe5810, 432, 0xe79d0, 14, 88) if cmd == 5 else
                                           (0xed140, 512, 0xeef40, 90, 489))
    sizes = unpack_from(f"<{count + 1}H", volume, lengths)
    if sizes[-1] or sum(sizes) != used:
        raise ValueError("Invalid LE16 packet length table")
    pos = start + mode * stride
    packets = []
    for n in sizes[:-1]:
        if n < 4 or volume[pos] != 0x81:
            raise ValueError("Invalid SPI8 packet header")
        packets.append(bytes(volume[pos:pos + n]))
        pos += n
    if cmd == 0x26:
        packets.insert(0, b"\x81\x01\x78" + volume[0xe47c0:0xe47ce])
    return packets


def paired_exposure(stock):
    """Model a cmd 9 from its stock wire packets. Exposure also depends on live HAL state."""
    stock = tuple(bytes(packet) for packet in stock)
    source = {}
    for packet in stock:
        if len(packet) < 4 or packet[0] != 0x81:
            raise ValueError("Invalid exposure packet")
        address = int.from_bytes(packet[1:3], "big")
        source.update((address + i, value) for i, value in enumerate(packet[3:]))
    mirror = {0x67: 0x65, 0x68: 0x66, 0x6e: 0x6c, 0xe6: 0xe2, 0xe7: 0xe3, 0xe8: 0xe4}
    if not ({0x84, *mirror, *mirror.values()} <= source.keys()):
        raise ValueError("Incomplete stock PGC, FDG, SHR or conversion gain")
    overrides = {dst: source[src] for dst, src in mirror.items()}
    overrides[0x84] = source[0x84] ^ 2
    result = []
    for packet in stock:
        address = int.from_bytes(packet[1:3], "big")
        result.append(packet[:3] + bytes(overrides.get(address + i, v) for i, v in enumerate(packet[3:])))
    return result


def wire_oracle(volume, mode, stock_exposure):
    if mode not in (0, 2):
        raise ValueError("Expected a qualified stock still mode")
    stock_exposure = tuple(bytes(packet) for packet in stock_exposure)

    def sequence(m, exposure):
        return {5: mode_packets(volume, m, 5), 0x26: mode_packets(volume, m, 0x26), 9: exposure}
    return {"experimental": sequence(11, paired_exposure(stock_exposure)),
            "restore": sequence(mode, list(stock_exposure))}


def expected_shot_trace(volume, mode, stock_commands):
    """Predict the experimental wire stream from a complete archived still sequence."""
    stock_commands = tuple(stock_commands)
    order = tuple(cmd for cmd, _ in stock_commands)
    if order not in ((5, 9), (5, 0x26, 9)):
        raise ValueError("Expected cmd 5, an optional native 0x26, then exposure")
    oracle = wire_oracle(volume, mode, stock_commands[-1][1])
    for cmd, packets in stock_commands[:-1]:
        if list(packets) != oracle["restore"][cmd]:
            raise ValueError(f"Stock cmd {cmd:#x} differs from mode {mode}")
    return [(cmd, packet) for cmd in (5, 0x26, 9) for packet in oracle["experimental"][cmd]]


def geometry(width, height, pitch):
    row = width // 4 * 7
    if (not 0 < width <= WIDTH or width % 4 or not 0 < height <= HEIGHT or
            not row <= pitch <= PITCH or ((width, height) == (WIDTH, HEIGHT) and pitch != PITCH)):
        raise ValueError("Invalid packed-14 geometry")
    return row


def pack4(values):
    a, b, c, d = values
    if any(v < 0 or v > 16383 for v in (a, b, c, d)):
        raise ValueError("Sample outside the 14-bit domain")
    return (a | b << 14 | c << 28 | d << 42).to_bytes(7, "little")


def unpack4(data):
    if len(data) != 7:
        raise ValueError("A packed group occupies seven bytes")
    word = int.from_bytes(data, "little")
    return tuple((word >> shift) & 16383 for shift in (0, 14, 28, 42))


def fuse_sample(low, high):
    """LCG-domain result. Division by four is independent of the firmware Q16 implementation."""
    if not 0 <= low <= 16383 or not 0 <= high <= 16383:
        raise ValueError("Sample outside the 14-bit domain")
    predicted = 4 * max(low - 1024, 0)
    signal = max(high - 1024, 0)
    if signal >= 14847 or abs(signal - predicted) > max(64, (predicted + 7) // 8):
        return low
    return min(16383, 1024 + (signal + 2) // 4)


def fuse_frame(low, high, width, height, pitch):
    row = geometry(width, height, pitch)
    if len(low) != height * pitch or len(high) != height * pitch:
        raise ValueError("Incomplete packed frame")
    out = bytearray(low)
    for y in range(height):
        if y % 12 == 5:
            continue
        start = y * pitch
        for i in range(start, start + row, 7):
            out[i:i + 7] = pack4(fuse_sample(a, b) for a, b in zip(unpack4(low[i:i+7]), unpack4(high[i:i+7])))
    return bytes(out)


# Edge pairs include the splice (one below and exactly equal), both consistency
# tolerances, half-DN rounding, codes below black and clipped highlights.
EDGE_PAIRS = ((1000, 980), (1024, 1026), (1040, 1104), (1040, 1152), (1040, 1153),
              (2048, 5632), (2048, 5633), (4600, 15870), (4600, 15871), (8100, 16383))


def fixture_rows(width, height, pitch):
    """Yield LCG, HCG and expected output row bytes without holding three full frames."""
    row = geometry(width, height, pitch)
    cache = {}
    for y in range(height):
        pdaf = y % 12 == 5
        motion = height // 3 <= y < max(height // 3 + 1, 2 * height // 3)
        key = (y & 1, pdaf, motion)
        if key not in cache:
            lo, hi = bytearray(), bytearray()
            for x in range(0, width, 4):
                lgroup, hgroup = [], []
                for col in range(x, x + 4):
                    if col < len(EDGE_PAIRS):
                        l, h = EDGE_PAIRS[col]
                    elif col < width // 3:
                        l = 1024 + col % 16
                        h = 1024 + 4 * (l - 1024) + 6 + (y & 1)
                    elif col >= 3 * width // 4:
                        l, h = 8000 + col % 512, 16383
                    else:
                        l = 1200 + (col % 64) * 8
                        h = 1024 + (l - 1024) * 4 + 6
                        if motion and width // 2 <= col < 2 * width // 3:
                            h = 1024
                    lgroup.append(l)
                    hgroup.append(h)
                lo.extend(pack4(lgroup))
                hi.extend(pack4(hgroup))
            lo.extend(b"\xa5" * (pitch - row))
            hi.extend(b"\x5a" * (pitch - row))
            expected = bytes(lo) if pdaf else fuse_frame(lo, hi, width, 1, pitch)
            cache[key] = bytes(lo), bytes(hi), expected
        yield cache[key]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser("status", help="Decode an archived ABI 2 status")
    status.add_argument("record", type=Path)
    wire = commands.add_parser("wire", help="Print experimental and restore packets as hex JSON")
    wire.add_argument("volume", type=Path)
    wire.add_argument("mode", type=int, choices=(0, 2))
    wire.add_argument("exposure", type=Path, help="JSON array of stock cmd 9 packets in hex")
    pair = commands.add_parser("fixture", help="Write LCG, HCG and expected packed-14 planes")
    pair.add_argument("output", type=Path)
    for name in ("width", "height", "pitch"):
        pair.add_argument(name, type=int)
    args = parser.parse_args()
    if args.command == "status":
        print(json.dumps(asdict(decode_status(args.record.read_bytes())), indent=2))
    elif args.command == "wire":
        exposure = [bytes.fromhex(p) for p in json.loads(args.exposure.read_text())]
        result = wire_oracle(args.volume.read_bytes(), args.mode, exposure)
        print(json.dumps({phase: {str(c): [p.hex() for p in packets] for c, packets in group.items()}
                          for phase, group in result.items()}, indent=2))
    else:
        geometry(args.width, args.height, args.pitch)
        args.output.mkdir(parents=True, exist_ok=True)
        with ((args.output / "lcg.raw").open("wb") as low, (args.output / "hcg.raw").open("wb") as high,
              (args.output / "expected.raw").open("wb") as expected):
            for lrow, hrow, out in fixture_rows(args.width, args.height, args.pitch):
                low.write(lrow)
                high.write(hrow)
                expected.write(out)


if __name__ == "__main__":
    main()
