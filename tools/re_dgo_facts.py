"""Read-only audit of the four frozen Z8 DGO inputs. Run from any directory."""
from hashlib import sha256
from pathlib import Path
import struct

from capstone import CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN, Cs
import numpy as np


SCRATCH = Path(__file__).resolve().parents[2]
INPUTS = (
    ("z8-photo-lut-runtime/z8-main-payload.bi", "2b43a31c9de838f84b12416de4348a7004e65be07f853ec56ec2b10f3a8e3853"),
    ("z8-dgo-phase0/z8_vol38_0x5c.bin", "bcd1206e7a04031f912ec1544f32df2c7273d81133c2d8a74c680cbd734910a9"),
    ("z8-dgo-phase1/build/camera/f3/e0-rows0-1199.bin", "842e096fabf43be4c82e56ff043a78926294fca9970840907420872ccc086a38"),
    ("z8-dgo-phase1/build/camera/dual/ref.bin", "de16852003f8a1927b1e6dd52d6d62e48b7eea1af266941e8eb9b3252e480e70"),
)
BASE = 0x40160000
WIDTH, PITCH = 8280, 14496


def vol38(blob):
    lengths = struct.unpack_from("<90H", blob, 0xeef40)
    five = struct.unpack_from("<14H", blob, 0xe79d0)
    assert sum(lengths) == 489 and struct.unpack_from("<H", blob, 0xeef40 + 2 * len(lengths)) == (0,)
    assert sum(five) == 88 and struct.unpack_from("<H", blob, 0xe79d0 + 2 * len(five)) == (0,)
    print("[vol38] cmd26 LE16 lengths", *lengths)
    print("[vol38] cmd5 LE16 lengths", *five)
    packets, tables = [], []
    for mode in range(15):
        page = blob[0xed140 + mode * 512:0xed140 + (mode + 1) * 512]
        row, pos = {}, 0
        for n in lengths:
            assert n >= 4 and page[pos] == 0x81
            reg = int.from_bytes(page[pos + 1:pos + 3], "big")
            assert reg not in row
            row[reg] = page[pos + 3:pos + n]
            pos += n
        assert not any(page[pos:])
        packets.append(row)
        table = blob[0xe5810 + mode * 432:0xe5810 + (mode + 1) * 432]
        assert all(table[p] == 0x81 for p in np.cumsum((0,) + five[:-1])) and not any(table[sum(five):])
        tables.append(table)
        assert list(row) == list(packets[0])
        print(f"[vol38] m{mode:02} HMAX={struct.unpack('<2H', row[0x601])}",
              *(f"{r:04x}={row[r].hex()}" for r in (0x60b, 0x3e19, 0x18a3, 0x39d3, 0x166, 0x16f, 0x10c, 0x12b)))
    changed = [i for i in range(432) if len({t[i] for t in tables}) > 1]
    print("[vol38] cmd5 varying byte offsets (hex)", *(f"{i:02x}" for i in changed))
    for m, table in enumerate(tables):
        print(f"[vol38] cmd5 m{m:02}", bytes(table[i] for i in changed).hex())
    # Group identical payloads to make every cmd26 difference inspectable.
    for reg in packets[0]:
        groups = {}
        for m, row in enumerate(packets):
            groups.setdefault(row[reg], []).append(str(m))
        if len(groups) > 1:
            print(f"[vol38] {reg:04x}", " ".join(f"{','.join(ids)}={v.hex()}" for v, ids in groups.items()))
    return struct.unpack("<2H", packets[0][0x601])


def edges(words, target, conditional=False):
    encodings = [(0x7c000000, 0x14000000, 26, 0)]  # B and BL
    if conditional:
        encodings += [(0xff000010, 0x54000000, 19, 5), (0x7e000000, 0x34000000, 19, 5),
                      (0x7e000000, 0x36000000, 14, 5)]  # B.cond, CBZ/NZ, TBZ/NZ
    sites = []
    for mask, opcode, bits, shift in encodings:
        sign = 1 << (bits - 1)
        center = (target - BASE) // 4
        start = max(0, center - sign)
        part = words[start:center + sign + 1]
        index = np.flatnonzero((part & mask) == opcode)
        imm = ((part[index] >> shift) & (2 * sign - 1)).astype(np.int64)
        match = index + start + (imm ^ sign) - sign == center
        sites.extend((BASE + (index[match] + start) * 4).tolist())
    return sorted(sites)


def address_loads(words, target):
    """MOVZ low half + MOVK high half in the same register, as emitted by this compiler."""
    lo = ((target & 0xffff) << 5) | 0x52800000
    hi = ((target >> 16) << 5) | 0x72a00000
    sites = []
    for i in np.flatnonzero((words & 0x7fffffe0) == lo):
        # Include W and X constructions and the compiler's interleaved independent loads.
        reg = int(words[i]) & 31
        if np.any((words[i + 1:i + 17] & 0x7fffffff) == (hi | reg)):
            sites.append(BASE + 4 * int(i))
    return sites


def firmware(blob):
    md = Cs(CS_ARCH_ARM64, CS_MODE_LITTLE_ENDIAN)
    words = np.frombuffer(blob, "<u4", count=len(blob) // 4)

    def insns(a, b):
        return list(md.disasm_lite(blob[a - BASE:b - BASE], a))

    def values(a, fmt):
        return struct.unpack_from("<" + fmt, blob, a - 0xa02808000 + 0x4b13000)

    ranges = ((0x40c1fb50, 0x40c20184), (0x40cac45c, 0x40cac514), (0x40c204dc, 0x40c206c0),
              (0x40cad6d0, 0x40cadac8), (0x410b14d8, 0x410b1928), (0x40cae16c, 0x40cae2e4))
    for a, b in ranges:
        decoded = insns(a, b)
        assert len(decoded) * 4 == b - a
        print(f"[disasm] {a:08x}..{b:08x} {len(decoded)} instructions")
    for a in (0x40c1fb54, 0x40c1fb58, 0x40c1fb64, 0x40c1fb74, 0x40c1fb9c, 0x40c1fba4,
              0x40c1fc54, 0x40c1fc58, 0x40c1fcb8, 0x40c1fcc8, 0x40cac46c, 0x40cac474,
              0x40c1fce4, 0x40c1fcf4, 0x40c1fcf8, 0x40c1fd68, 0x40c2011c, 0x40cad7f0,
              0x40cac4a0, 0x40cac510, 0x40cae2a8, 0x41153858, 0x41155c78, 0x41155c88,
              0x411588f8, 0x411591bc, 0x4115ff94, 0x41160000, 0x41161fe8, 0x411679f8,
              0x41167b90, 0x41167bbc, 0x410b28ac, 0x40e8d6c0, 0x4115541c, 0x41155434,
              0x40f542f8, 0x40f542fc, 0x40c00284, 0x40c00290, 0x40f58850):
        _, _, name, args = insns(a, a + 4)[0]
        print(f"[disasm] {a:08x} {name} {args}")
    for a in (0x40cac424, 0x40cac440, 0x40cac45c, 0x40cac478, 0x40cac514, 0x40cac55c,
              0x40cac5b4, 0x40cac5d8, 0x40cac5fc, 0x40cac620, 0x40c1fbb8, 0x40cad6d0,
              0x410b14d8, 0x40cae16c, 0x41155b7c, 0x41158850, 0x411717f4):
        refs = edges(words, a)
        literals = blob.count(struct.pack("<Q", a))
        print(f"[disasm] {a:08x} B/BL", " ".join(f"{p:08x}" for p in refs) or "none", "literal u64", literals)
        if 0x40cac424 <= a <= 0x40cac620:
            loads = address_loads(words, a)
            print(f"[disasm] {a:08x} MOVZ/MOVK materializations", [hex(pc) for pc in loads])
            assert not loads and not literals
    hooks = {0x410b47e8: "414cfe97", 0x410b2fcc: "68ecef97", 0x40cae4d4: "f60f1df8",
             0x41166d6c: "ff0301d1", 0x41177e0c: "ff0302d1", 0x40ea99c8: "f75bbda9",
             0x407fe228: "f40f1ef8", 0x41184e08: "a19bee97", 0x40f54308: "c1aff297",
             0x41155310: "ff0301d1"}
    for a, expected in hooks.items():
        raw = blob[a - BASE:a - BASE + 4].hex()
        assert raw == expected, (hex(a), raw)
        incoming = edges(words, a + 4, conditional=True)
        assert incoming == ([0x410b1fd8] if a == 0x410b2fcc else [])
        print(f"[disasm] site {a:08x} {raw}", *insns(a, a + 4)[0][2:], "edges to +4", [hex(p) for p in incoming])
    drivers = values(0xa02aaa3d0, "23I")
    print("[disasm] driver 0..22 -> mode", *drivers)
    for p, fmt in ((0xa02a99778, "9Q"), (0xa02aaa930, "4I"), (0xa02aaa940, "4I"),
                   (0xa02aaa650, "5I"), (0xa02a98340, "11Q"), (0xa029da170, "8I"),
                   (0xa029d8ed0, "6I"), (0xa029da0b0, "8I"), (0xa029cfd84, "3I"),
                   (0xa029cf9e8, "14Q"), (0xa029ec6f0, "6I"), (0xa0280d6a8, "2Q"),
                   (0xa0280d6e0, "2Q")):
        print(f"[disasm] {p:x}", *(f"{x:x}" for x in values(p, fmt)))
    # Each preset arm sets K, X and Y in the request assembled by 411668ac.
    preset = {0x6a38: (1, 9, 0), 0x6a50: (5, 4, 3), 0x6a60: (5, 8, 3),
              0x6a6c: (5, 4, 2), 0x6a84: (5, 5, 2), 0x6a90: (5, 6, 2),
              0x6a1c: (5, 7, 2), 0x6a9c: (5, 5, 1), 0x6aac: (5, 6, 1), 0x6ac0: (5, 8, 1)}
    for i, jump in enumerate(values(0xa02a98340, "11Q")):
        kind, x, y = preset[jump & 0xffff]
        if y == 1:
            driver = values(0xa02aaa940, "4I")[x - 5]
        elif y == 2:
            driver = values(0xa02aaa650, "5I")[x - 4]
        elif y == 3:
            driver = 15 if x == 8 else 7
        else:
            driver = 0
        print(f"[disasm] preset {i:02} K/X/Y={kind}/{x}/{y} driver={driver} mode={drivers[driver]}")
    for cmd in (5, 9, 0x26):
        assert values(0xa02a99e70 + cmd * 15, "15B") == tuple(range(15))
    # Route tuple source and final two words from each arm of the 410b163c switch.
    routes = {0x1654: (4, 0, 0, 0, 0, 0), 0x1880: (0, 0, 0, 0, 0, 0)}
    for arm, ptr, e, f in ((0x1668, 0xa029cac80, 1, 1), (0x169c, 0xa029ec6b0, 1, 2),
                           (0x16d0, 0xa029cac80, 1, 2), (0x1704, 0xa029ec6c0, 0, 1),
                           (0x1734, 0xa029ec6a0, 1, 2), (0x1774, 0xa029ec680, 0, 0),
                           (0x17a4, 0xa029ec670, 0, 0), (0x17ec, 0xa029ec660, 0, 1),
                           (0x1838, 0xa029ec690, 1, 1)):
        routes[arm] = (*values(ptr, "4I"), e, f)
    for mode, jump in enumerate(values(0xa029ec258, "19Q"), 1):
        a, b, c, d, e, f = routes[0x1654 if mode == 12 else jump & 0xffff]
        route = ((1 if a == 4 else a & 3) << 8 | (0 if b == 4 else b & 3) << 6 |
                 (c & 1) << 5 | (d & 1) << 4 | (e & 1) << 2 | (f & 3))
        print(f"[disasm] frontend mode {mode:02} route={route:#05x}")


def unpack(blob):
    rows = np.frombuffer(blob, np.uint8).reshape(-1, PITCH)
    assert not np.any(rows[:, WIDTH * 14 // 8:])
    groups = rows[:, :WIDTH * 14 // 8].reshape(len(rows), -1, 7)
    pixels = np.empty((*groups.shape[:2], 4), dtype=np.uint16)
    for k in range(4):
        byte, shift = divmod(14 * k, 8)
        word = groups[:, :, byte].astype(np.uint32) | groups[:, :, byte + 1].astype(np.uint32) << 8
        if shift > 2:
            word |= groups[:, :, byte + 2].astype(np.uint32) << 16
        pixels[:, :, k] = word >> shift & 16383
    return pixels.reshape(-1, WIDTH)


def fold(signal, positions, width):
    phase = (positions % width * 128 // width).astype(np.intp)
    counts = np.bincount(phase, minlength=128)
    means = np.bincount(phase, weights=signal, minlength=128) / counts
    energy = np.average((means - signal.mean()) ** 2, weights=counts) / signal.var()
    return means, energy


def bar_scores(profile, scale):
    """Lower of the two bar contrasts against both adjacent flanks, at every shift."""
    n = len(profile)
    total = np.r_[0., np.cumsum(np.tile(profile, 3))]
    scores = []
    for x, end in ((1880, 2100), (5200, 5300)):
        width = round((end - x) * scale)
        at = np.arange(n) + round(x * scale)
        left = total[at] - total[at - width]
        center = total[at + width] - total[at]
        right = total[at + 2 * width] - total[at + width]
        scores.append((center - np.maximum(left, right)) / width)
    return np.minimum(*scores) / np.ptp(np.percentile(profile, (1, 99)))


def bars(pixels, width):
    flat = pixels.ravel()
    rows = flat[:len(flat) // width * width].reshape(-1, width)
    cut, tail = divmod(len(flat) // 2, width)
    scores = []
    for lane in (0, 1):
        train = rows[lane:cut:2].mean(0)
        start = cut + bool(tail)
        test = rows[start + (lane - start) % 2::2].mean(0)
        best, held = -np.inf, 0.
        for scale in sorted({1., width / WIDTH}):
            for sign in (1, -1):
                for orientation in (1, -1):
                    score = bar_scores(sign * train[::orientation], scale)
                    shift = score.argmax()
                    if score[shift] > best:
                        best = score[shift]
                        held = bar_scores(sign * test[::orientation], scale)[shift]
        scores.append(held)
    return scores


def forensics(images, hmax):
    predicted = WIDTH * hmax[1] / hmax[0]
    print(f"[vol38] HMAX1/HMAX0={hmax[1]/hmax[0]:.6f}, scaled width={predicted:.3f}")
    for name, blob, height in zip(("f3", "ref"), images, (1200, 2400), strict=True):
        pixels = unpack(blob)
        assert pixels.shape == (height, WIDTH)
        print(f"[camera] {name} {height} rows, six zero pad bytes/row, full DN p01/50/99",
              np.percentile(pixels, (1, 50, 99)).astype(int).tolist())
        pixels = pixels[:1200]
        groups = pixels.reshape(len(pixels), -1, 4).mean(2)
        native_r = np.corrcoef(groups[:-2].ravel(), groups[2:].ravel())[0, 1]
        print(f"[camera] {name} correlation at two native rows={native_r:.4f}")
        signal = pixels.reshape(-1, 16).mean(1)
        train, test = np.split(signal, 2)
        pos = np.arange(len(train)) * 16
        widths = [WIDTH, round(predicted / 8) * 4, round(predicted / 4) * 4, 11900, 23800]
        if name == "f3":
            for lo, hi in ((11600, 12100), (23200, 24100)):
                widths.append(max(range(lo, hi + 1, 4), key=lambda w: fold(train, pos, w)[1]))
            assert widths[-2:] == [11892, 23784]
        else:
            widths.extend((11892, 23784))
        for w in widths:
            first, e1 = fold(train, pos, w)
            second, e2 = fold(test, pos + len(pos) * 16, w)
            score = np.corrcoef(first, second)[0, 1]
            print(f"[camera] {name} width={w} energy={e1:.4f}/{e2:.4f} phase-r={score:.4f}",
                  "held-out two-bar scores", "/".join(f"{s:.3f}" for s in bars(pixels, w)))


def main():
    blobs = []
    for tag, (name, expected) in zip(("disasm", "vol38", "camera", "camera"), INPUTS, strict=True):
        blob = (SCRATCH / name).read_bytes()
        assert sha256(blob).hexdigest() == expected, name
        print(f"[{tag}] {name} {len(blob)} bytes sha256={expected}")
        blobs.append(blob)
    hmax = vol38(blobs[1])
    firmware(blobs[0])
    forensics(blobs[2:], hmax)


if __name__ == "__main__":
    main()
