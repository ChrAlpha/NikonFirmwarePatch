#!/usr/bin/env python3
"""Build the experimental DGO Phase 1 probe firmware (never a public feature group).

The four feature groups are built and independently verified exactly as patch.py does; the probe
is then layered on that EG and the difference is required to stay inside its declared windows.
"""
import argparse
import binascii
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from features import FEATURES, build  # noqa: E402
from verify import verify_pair  # noqa: E402
from z8patch.compiled import FLAGS, compiler_identity  # noqa: E402
from z8patch.linker import general_registers_only, link  # noqa: E402
from z8prores.package import PACKAGE_BYTES, Package, require, require_official_input, sha  # noqa: E402

BASE = 0x40160000
CODE, CODE_END = 0x40BA0000, 0x40BB0000
STATE_END = 0x40BB2000          # zero page 0x40BB0000.. is copied by the text loader as RAM state
LOADER = 0x1024D8C              # movz/movk x8: end of the text copy (z8patch.shared.loader)
ENTRY = 'z8_dgo_still_alloc_entry'
SOURCE = 'z8dgoprobe/src/unit.c'
# Prologue hooks: first instruction displaced into dgo_orig_<address>, which resumes at +4.
DISPLACED = {0x40CAE4D4: 'f60f1df8', 0x41166D6C: 'ff0301d1', 0x41177E0C: 'ff0302d1',
             0x40EA99C8: 'f75bbda9', 0x407FE228: 'f40f1ef8'}
# (site, stock instruction, link, entry): call-site hooks keep `bl`, prologue hooks use `b`.
HOOKS = (
    (0x410B47E8, '414cfe97', True, 'z8_dgo_still_alloc_entry'),
    (0x410B2FCC, '68ecef97', True, 'z8_dgo_frontend_cfg_entry'),
    (0x40CAE4D4, 'f60f1df8', False, 'z8_dgo_frontend_start_entry'),
    (0x41166D6C, 'ff0301d1', False, 'z8_dgo_spi_cmd_entry'),
    (0x41177E0C, 'ff0302d1', False, 'z8_dgo_spi_tx_entry'),
    (0x40EA99C8, 'f75bbda9', False, 'z8_dgo_pre_sflt_entry'),
    (0x407FE228, 'f40f1ef8', False, 'z8_dgo_svc_lookup_entry'),
)
LAYOUT = ('sandbox_bytes', 'ctrl_bytes', 'telemetry_bytes', 'spi_log_entry_bytes', 'plan_bytes', 'plan_offset',
          'queue_offset', 'ctrl_offset', 'gate_offset', 'telemetry_offset', 'spi_log_offset', 'vol38_offset')


def branch(at, to, link_register=False):
    delta = to - at
    require(delta % 4 == 0 and -(1 << 27) <= delta < (1 << 27), 'Branch out of range')
    return struct.pack('<I', (0x94000000 if link_register else 0x14000000) | (delta // 4 & 0x3FFFFFF))


def source_hashes():
    folder = ROOT / 'z8dgoprobe/src'
    return {p.relative_to(ROOT).as_posix(): sha(p.read_bytes()) for p in sorted(folder.iterdir()) if p.is_file()}


def compile_probe(compiler='clang'):
    """Probe code, entry addresses and the sandbox layout it exports."""
    found = compiler if os.path.dirname(compiler) else shutil.which(compiler)
    require(found, 'Compiler not found: ' + compiler)
    with tempfile.TemporaryDirectory(prefix='z8dgoprobe-') as folder:
        obj = Path(folder) / 'unit.o'
        cmd = [os.path.abspath(found), *FLAGS, '-Iz8dgoprobe/src', '-c', str(ROOT / SOURCE), '-o', str(obj)]
        result = subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT)
        require(result.returncode == 0, 'Compiler failed: ' + result.stderr[-5000:])
        code, sections, symbols, _ = link(obj.read_bytes(), CODE, CODE_END, ENTRY)
    general_registers_only(code, sections, CODE)
    entries = {k: int(v['va'], 16) for k, v in symbols.items()}
    for site, old in DISPLACED.items():
        at = entries[f'dgo_orig_{site:08x}'] - CODE
        require(code[at:at + 4] == bytes.fromhex(old) and code[at + 4:at + 8] == branch(CODE + at + 4, site + 4),
                f'Displaced instruction mismatch at {site:#x}')
    at = entries['z8_dgo_layout'] - CODE
    layout = dict(zip(LAYOUT, struct.unpack_from(f'<{len(LAYOUT)}I', code, at)))
    return code, entries, dict(compiler=compiler_identity(found), sha256=sha(code), bytes=len(code),
                               source_sha256=source_hashes(), layout=layout)


def layer(base_eg, code, entries):
    """Probe EG and the windows it may differ from the verified four-group EG."""
    eg = bytearray(base_eg)
    require(not any(eg[CODE - BASE:STATE_END - BASE]), 'Probe area is not free in the four-group EG')
    eg[CODE - BASE:CODE - BASE + len(code)] = code
    windows = [(CODE - BASE, CODE - BASE + len(code))]
    for site, old, link_register, name in HOOKS:
        at = site - BASE
        require(eg[at:at + 4] == bytes.fromhex(old), f'Hook site {site:#x} differs from C3.11')
        eg[at:at + 4] = branch(site, entries[name], link_register)
        windows.append((at, at + 4))
    movz, movk = struct.unpack_from('<II', eg, LOADER)
    require(movz & 0xFFE0001F == 0xD2800008 and movk & 0xFFE0001F == 0xF2A00008, 'Text loader shape')
    end = (movz >> 5 & 0xFFFF) | (movk >> 5 & 0xFFFF) << 16
    if end < STATE_END:
        struct.pack_into('<II', eg, LOADER, 0xD2800008 | (STATE_END & 0xFFFF) << 5,
                         0xF2A00008 | (STATE_END >> 16) << 5)
        windows.append((LOADER, LOADER + 8))
    eg[-2:] = binascii.crc_hqx(bytes(eg[:-2]), 0).to_bytes(2, 'big')
    windows.append((len(eg) - 2, len(eg)))
    require(binascii.crc_hqx(bytes(eg), 0) == 0, 'Invalid probe EG CRC')
    return bytes(eg), windows, max(end, STATE_END)


def delta_inside(base, probe, windows):
    """Every byte outside the windows is identical."""
    end = 0
    for lo, hi in sorted(windows):
        require(end <= lo and base[end:lo] == probe[end:lo], 'Probe changes bytes outside its windows')
        end = hi
    require(base[end:] == probe[end:], 'Probe changes bytes outside its windows')


def build_probe(raw, version, tag, compiler='clang'):
    require_official_input(raw)
    package = Package(raw)
    module = 'eg2070_' + version.replace('.', '') + tag + '.bi'
    base_eg, report = build(package.eg, version, tag, list(FEATURES))
    base_packet, _ = package.replace_eg(base_eg, module)
    base_check = verify_pair(raw, base_packet, list(FEATURES), expected_version=version, expected_tag=tag)
    code, entries, unit = compile_probe(compiler)
    eg, windows, loader_end = layer(base_eg, code, entries)
    delta_inside(base_eg, eg, windows)
    packet, checked = package.replace_eg(eg, module)
    manifest = dict(
        status='EXPERIMENTAL_PROBE_BUILT', scope='DGO Phase 1 probe on the four feature groups; camera test only',
        input_sha256=package.sha256, output_sha256=sha(packet), output_eg_sha256=sha(eg),
        output_identity=f'{version}.{tag}', features=list(FEATURES),
        base=dict(eg_sha256=sha(base_eg), packet_sha256=sha(base_packet), verification=base_check,
                  edits=len(report['edits'])),
        probe=dict(unit, code=hex(CODE), state_page=hex(CODE_END), state_va='0xa101b0000',
                   loader_end=hex(loader_end), trigger='Lo 1.0 (ISO 32) single still, normal photo pool',
                   service_subcommands=dict(read='0xf941', write='0xf942'),
                   hooks=[dict(site=hex(s), stock=o, branch='bl' if l else 'b', entry=hex(entries[n]))
                          for s, o, l, n in HOOKS],
                   windows=[[hex(lo), hi - lo] for lo, hi in sorted(windows)]),
        output_modules=checked.modules)
    return packet, manifest


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('firmware', type=Path, help='Official Nikon Z8 C 3.11 update package')
    ap.add_argument('--output', type=Path, required=True, help='New directory for the probe firmware')
    ap.add_argument('--version', required=True, help='Output version NN.NN; a new one per camera iteration')
    ap.add_argument('--tag', default='d0', help='Internal revision suffix: lowercase letter plus digit')
    ap.add_argument('--compiler', default='clang')
    a = ap.parse_args()
    require(a.firmware.stat().st_size == PACKAGE_BYTES, 'Unsupported firmware length')
    require(not a.output.exists(), 'Output directory already exists; use a new directory')
    packet, manifest = build_probe(a.firmware.read_bytes(), a.version, a.tag, a.compiler)
    try:
        commit = subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip()
        dirty = bool(subprocess.check_output(['git', '-C', str(ROOT), 'status', '--porcelain'], text=True).strip())
        manifest['provenance'] = dict(source_commit=commit, source_tree_clean=not dirty)
    except (OSError, subprocess.CalledProcessError):
        manifest['provenance'] = dict(source_commit=None, source_tree_clean=None)
    name = 'Z_8_' + manifest['output_identity'][:5].replace('.', '') + '.bin'
    a.output.mkdir(parents=True)
    (a.output / name).write_bytes(packet)
    require(sha((a.output / name).read_bytes()) == manifest['output_sha256'], 'Output readback mismatch')
    (a.output / 'SHA256SUMS.txt').write_text(manifest['output_sha256'] + '  ' + name + '\n')
    (a.output / 'manifest.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps(dict(output=str(a.output / name), sha256=manifest['output_sha256'],
                          probe_code_sha256=manifest['probe']['sha256']), indent=2))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as e:
        raise SystemExit('ERROR: ' + str(e))
