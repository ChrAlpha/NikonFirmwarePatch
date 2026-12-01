"""Build the isolated AArch64 DGO2 processing unit for Unicorn."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from z8patch.compiled import FLAGS, compiler_identity
from z8patch.linker import general_registers_only, link

GUEST_TEXT = 0x100000
ENTRY = "fuse_packed14_dgo"


def compile_cpu_unit(directory):
    toolchain = subprocess.check_output(["mise", "where", "clang@19.1.7"], text=True).strip()
    clang = str(Path(toolchain) / ".mise-bins" / "clang")
    compiler = compiler_identity(clang)
    if not compiler.startswith("clang version 19.1.7 "):
        raise ValueError(f"Unexpected clang identity {compiler}")
    with tempfile.TemporaryDirectory(dir=directory) as work:
        obj = Path(work) / "unit.o"
        subprocess.run([clang, *FLAGS, "-c", "z8dgo2/src/unit.c", "-o", str(obj)], cwd=ROOT, check=True)
        code, sections, symbols, relocs = link(obj.read_bytes(), GUEST_TEXT, GUEST_TEXT + 65536, ENTRY)
    general_registers_only(code, sections, GUEST_TEXT)
    if any(not GUEST_TEXT <= int(r["resolved"], 16) < GUEST_TEXT + len(code) for r in relocs):
        raise ValueError("CPU unit has an external relocation")
    names = sorted(n for n in symbols if n == ENTRY or n.startswith("dgo2_"))
    return code, dict(artifact="isolated-unicorn-unit", compiler=compiler, flags=FLAGS,
                      base=GUEST_TEXT, symbols={n: int(symbols[n]["va"], 16) for n in names},
                      sections=sections, general_registers_only=True, sha256=hashlib.sha256(code).hexdigest())


def check_stock(stock):
    expected = json.loads((ROOT / "resources/input.json").read_text())
    with stock.open("rb") as handle:
        digest = hashlib.file_digest(handle, "sha256").hexdigest()
    if digest != expected["sha256"] or stock.stat().st_size != expected["bytes"]:
        raise ValueError("C3.11 reference package identity mismatch")
    return digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stock", type=Path, help="Read-only C3.11 reference package")
    parser.add_argument("--version", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    digest = check_stock(args.stock)
    args.output.mkdir(parents=True, exist_ok=True)
    code, manifest = compile_cpu_unit(args.output)
    manifest.update(reference_sha256=digest, version=args.version)
    metadata = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode()
    (args.output / "dgo2-unit.a64").write_bytes(code)
    (args.output / "manifest.json").write_bytes(metadata)
    (args.output / "SHA256SUMS.txt").write_text(
        f"{manifest['sha256']}  dgo2-unit.a64\n{hashlib.sha256(metadata).hexdigest()}  manifest.json\n")
    print(f"Unicorn processing unit {len(code)} bytes, SHA-256 {manifest['sha256']}")


if __name__ == "__main__":
    main()
