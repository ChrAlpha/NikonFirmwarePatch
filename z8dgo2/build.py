"""Link the eight local capture hooks into a C3.11 raw MAIN for the QEMU loader."""
import argparse
from hashlib import sha256
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from z8patch.compiled import FLAGS, compiler_identity
from z8patch.linker import general_registers_only, link

BASE, GUEST_TEXT, ROOT_VA, COPY_END = 0x40160000, 0x40ba0000, 0x40bb0000, 0x40bb1000
SIZE = 81_807_709
STOCK_HASH = "2b43a31c9de838f84b12416de4348a7004e65be07f853ec56ec2b10f3a8e3853"
DEFAULT = ROOT / "build/dgo2-qemu"
ENTRY = "fuse_packed14_dgo"
CALLS = {0x41184e08: 0x40d2bc8c, 0x40f54308: 0x40c0020c,
         0x410b47e8: 0x410478ec, 0x410b2fcc: 0x40cae16c}
PROLOGUES = {0x41166d6c: 0xd10103ff, 0x41177e0c: 0xd10203ff,
             0x41155310: 0xd10103ff, 0x40ea99c8: 0xa9bd5bf7}
EXTERNAL = {*CALLS.values(), *(p + 4 for p in PROLOGUES), 0x411679dc, 0x40f54398, 0x40c002a0}


def branch(pc, target, call=False):
    distance = target - pc
    if distance % 4 or not -(1 << 27) <= distance < 1 << 27:
        raise ValueError(f"Invalid AArch64 branch {pc:#x} to {target:#x}")
    return (0x94000000 if call else 0x14000000) | (distance // 4 & 0x03ffffff)


def compile_unit(directory):
    prefix = subprocess.check_output(["mise", "where", "clang@19.1.7"], text=True).strip()
    clang = str(Path(prefix) / ".mise-bins/clang")
    compiler = compiler_identity(clang)
    if not compiler.startswith("clang version 19.1.7 "):
        raise ValueError(f"Unexpected clang identity {compiler}")
    with tempfile.TemporaryDirectory(dir=directory) as work:
        obj = Path(work) / "unit.o"
        subprocess.run([clang, *FLAGS, "-c", "z8dgo2/src/unit.c", "-o", str(obj)], cwd=ROOT, check=True)
        code, sections, symbols, relocations = link(obj.read_bytes(), GUEST_TEXT, ROOT_VA, ENTRY)
    general_registers_only(code, sections, GUEST_TEXT)
    externals = {int(r["resolved"], 16) for r in relocations if r["symbol"].startswith("original_")}
    if externals != EXTERNAL:
        raise ValueError(f"Unexpected stock references {externals ^ EXTERNAL}")
    names = {k: int(v["va"], 16) for k, v in symbols.items() if k == ENTRY or k.startswith("dgo2_")}
    for pc, word in PROLOGUES.items():
        stub = names[f"dgo2_original_{pc:x}"]
        if struct.unpack_from("<II", code, stub - GUEST_TEXT) != (word, branch(stub + 4, pc + 4)):
            raise ValueError(f"Invalid displaced prologue at {pc:#x}")
    return code, names


def check_delta(stock, image, edits):
    if len(image) != len(stock):
        raise ValueError("Raw MAIN length changed")
    windows = [(GUEST_TEXT, ROOT_VA), (0x41184d8c, 0x41184d94)]
    windows.extend((pc, pc + 4) for pc in (*CALLS, *PROLOGUES))
    pos = 0
    a, b = memoryview(stock), memoryview(image)
    for va, old, new in sorted(edits):
        if not any(start <= va < end and len(new) <= end - va for start, end in windows):
            raise ValueError(f"Undeclared edit at {va:#x}")
        off = va - BASE
        if off < pos or len(new) != len(old) or a[off:off+len(old)] != old:
            raise ValueError(f"Overlapping edit or stock word mismatch at {va:#x}")
        if a[pos:off] != b[pos:off] or b[off:off+len(new)] != new:
            raise ValueError(f"Unexpected raw MAIN delta at or before {va:#x}")
        pos = off + len(new)
    if a[pos:] != b[pos:]:
        raise ValueError("Unexpected trailing raw MAIN delta")


def build_main(stock, directory):
    if len(stock) != SIZE or sha256(stock).hexdigest() != STOCK_HASH:
        raise ValueError("Expected the exact C3.11 raw MAIN payload")
    if any(stock[GUEST_TEXT-BASE:COPY_END+0x1000-BASE]):
        raise ValueError("Reserved text, root or retained epoch page is occupied")
    # The live-close observer identifies these stock continuations without displacing them.
    live_words = {pc: branch(pc, 0x41166d6c, True) for pc in (0x41163c18, 0x41163cfc)}
    live_words.update({pc: branch(pc, 0x41161720, True) for pc in (0x40f57058, 0x40f5877c)})
    live_words.update({0x41161790: 0xd63f0100, 0x411617a8: 0xb9000109, 0x411617ac: 0xf900027f})
    for pc, word in live_words.items():
        if struct.unpack_from("<I", stock, pc - BASE)[0] != word:
            raise ValueError(f"Continuous-LV stock instruction differs at {pc:#x}")
    code, symbols = compile_unit(directory)
    edits = [(GUEST_TEXT, bytes(len(code)), code)]
    # MOVZ/MOVK x8 name the exclusive copy end. The epoch page lies beyond it.
    edits.append((0x41184d8c, bytes.fromhex("081e9fd26811a8f2"),
                  struct.pack("<II", 0xd2800008 | (COPY_END & 0xffff) << 5,
                              0xf2a00008 | (COPY_END >> 16) << 5)))
    words = {pc: branch(pc, dest, True) for pc, dest in CALLS.items()} | PROLOGUES
    for pc, word in words.items():
        target = symbols[f"dgo2_hook_{pc:x}"]
        edits.append((pc, struct.pack("<I", word), struct.pack("<I", branch(pc, target, pc in CALLS))))
    raw = bytearray(stock)
    for va, old, new in edits:
        off = va - BASE
        if raw[off:off+len(old)] != old:
            raise ValueError(f"Displaced stock bytes differ at {va:#x}")
        raw[off:off+len(new)] = new
    check_delta(stock, raw, edits)
    return raw, symbols, len(code)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path, help="Read-only z8-main-payload.bi")
    parser.add_argument("--output", type=Path, default=DEFAULT, help="Worktree output directory")
    args = parser.parse_args()
    directory = args.output.resolve()
    if not directory.is_relative_to(ROOT):
        parser.error("output must be inside this worktree")
    directory.mkdir(parents=True, exist_ok=True)
    raw, _, code_size = build_main(args.stock.read_bytes(), directory)
    path = directory / "main-dgo2.bi"
    with tempfile.NamedTemporaryFile(dir=directory, delete=False) as out:
        out.write(raw)
    Path(out.name).replace(path)
    print(f"{sha256(raw).hexdigest()}  {path}")
    print(f"{len(raw)} raw MAIN bytes, {code_size} linked bytes, 8 hooks; stock words, delta, general_registers_only PASS")


if __name__ == "__main__":
    main()
