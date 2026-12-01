"""Offline ABI 2, SPI8 and packed-14 reference tools for the Z8 DGO experiment."""
import argparse
from dataclasses import asdict, dataclass
from enum import IntEnum
import json
from pathlib import Path
from struct import Struct, unpack_from


MAGIC = b"Z8DGO2\0\0"
ABI = 2
REQUEST = Struct("<8sHHIQ")
REGION = Struct("<IIQ")
WORD = Struct("<I")
HEADER = Struct("<8sHHIQHHHH")
FIELDS = Struct("<12IQ2I")
VOLUME_SIZE = 0xf2000
WIDTH, HEIGHT, PITCH = 8280, 5520, 14496


class Action(IntEnum):
    STATUS, CONFIGURE, ARM, RELEASE, PEEK, POKE = range(6)


class Result(IntEnum):
    OK, BAD_ABI, STALE, BUSY, RANGE, BAD_ACTION, HAL_ERROR = range(7)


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


@dataclass(frozen=True)
class Request:
    action: Action
    epoch: int
    body: bytes = b""


def decode_request(raw):
    if not REQUEST.size <= len(raw) <= REQUEST.size + REGION.size + 4096:
        raise ValueError("Invalid request length")
    magic, version, op, size, epoch = REQUEST.unpack_from(raw)
    if (magic, version, size) != (MAGIC, ABI, len(raw)):
        raise ValueError("Invalid request header")
    action = Action(op)
    if action != Action.STATUS and epoch == 0:
        raise ValueError("A live epoch is required")
    body = bytes(raw[REQUEST.size:])
    if action in (Action.PEEK, Action.POKE):
        if len(body) < REGION.size:
            raise ValueError("Truncated region descriptor")
        region, n, offset = REGION.unpack_from(body)
        if region not in (1, 2, 3) or not 1 <= n <= 4096 or offset > (1 << 64) - 1 - n:
            raise ValueError("Invalid region, length or extent")
        if len(body) != REGION.size + (n if action == Action.POKE else 0):
            raise ValueError("Region payload does not match byte count")
        if region == 2 and (action == Action.POKE or offset > VOLUME_SIZE - n):
            raise ValueError("The stock resource is a bounded read-only region")
        if region == 3:
            if n != 4 or offset not in (0x18, 0x30, 0x19b0c):
                raise ValueError("Unknown frontend observation")
            if action == Action.POKE and (offset != 0x19b0c or WORD.unpack_from(body, REGION.size)[0] > 1):
                raise ValueError("Invalid frontend bank request")
    elif action in (Action.CONFIGURE, Action.ARM):
        if len(body) != WORD.size:
            raise ValueError("A single 32-bit argument is required")
        value, = WORD.unpack(body)
        if not value or (action == Action.CONFIGURE and value not in (1, 2)):
            raise ValueError("Invalid profile or shot number")
    elif body:
        raise ValueError("Unexpected request body")
    return Request(action, epoch, body)


def encode_request(request):
    raw = REQUEST.pack(MAGIC, ABI, request.action, REQUEST.size + len(request.body), request.epoch) + request.body
    decode_request(raw)
    return raw


@dataclass(frozen=True)
class Reply:
    result: Result
    payload: bytes = b""


def decode_reply(request, result, payload):
    """Result is the native response parameter. Only STATUS and PEEK return data."""
    result = Result(result)
    if result == Result.OK and request.action == Action.STATUS:
        status = decode_status(payload)
        if request.epoch and status.epoch != request.epoch:
            raise ValueError("Reply belongs to another boot")
    elif result == Result.OK and request.action == Action.PEEK:
        if len(payload) != REGION.unpack_from(request.body)[1]:
            raise ValueError("Wrong number of sample bytes")
    elif payload:
        raise ValueError("Unexpected response data")
    return Reply(result, bytes(payload))


def encode_reply(request, reply):
    checked = decode_reply(request, reply.result, reply.payload)
    return int(checked.result), checked.payload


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
