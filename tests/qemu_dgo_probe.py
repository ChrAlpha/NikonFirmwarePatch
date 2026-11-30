#!/usr/bin/env python3
"""Run a built DGO probe package in z8-qemu through its unchanged tools/run_native.py.

Usage: python -B tests/qemu_dgo_probe.py PACKAGE --z8-qemu DIR [--trigger-at S] [--ctrl-units U] [--ctrl-flags F] [--dump-at S]
       -- <run_native.py arguments except --firmware>

--trigger-at holds ISO code 80 (Lo 1.0) from virtual second S on (the replay shoots at the emulated
default ISO). --ctrl-units sets the probe's Stream 1 units and --ctrl-flags ORs control flags as soon as
its sandbox exists (at the arming allocation). --dump-at saves the probe state page, sandbox header and trigger globals into the output.
The probe reads the D980/D9A0 result registers (+0x160..+0x174, which the stock getters 0x40c208f8
and 0x40c206c0 read) at readout end; z8-qemu does not model them and stops the VM, so exactly those
reads from probe code are logged and the VM resumed. Any other unknown access still fails the run.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import runpy
import sys

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import dgo_phase1_usb as host  # noqa: E402
from z8prores.package import Package  # noqa: E402

STATE = 0xA101B0000
TRIGGER = ((0xA03D47B68, 80),)
GATES = (('iso', 0xA03D47B68), ('ds_2200', 0xA03D74254), ('release', 0xA03D7C7A4), ('pool_sel', 0xA03F31A68))
RESULT_READ = re.compile(r'Z8_UNKNOWN cpu=\d+ pc=0x40b[ab][0-9a-f]{4} read addr=0x150d9(9[67]|b[67])[0-9a-f] size=4')

ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument('package', type=Path)
ap.add_argument('--z8-qemu', type=Path, required=True, help='z8-qemu checkout (tools/run_native.py)')
ap.add_argument('--trigger-at', type=float)
ap.add_argument('--ctrl-units', type=lambda v: int(v, 0))
ap.add_argument('--ctrl-flags', type=lambda v: int(v, 0), default=0)
ap.add_argument('--dump-at', type=float)
split = sys.argv.index('--')
a = ap.parse_args(sys.argv[1:split])
rest = sys.argv[split + 1:]
tools = a.z8_qemu / 'tools'
sys.path.insert(0, str(tools))
out = Path(rest[rest.index('--output') + 1])
main = Package(a.package.read_bytes()).eg[:-2]
firmware = out.with_name(out.name + '-main.bi')
firmware.write_bytes(main)
pinned = hashlib.sha256(main).hexdigest()

import full_guest, native_contact_replay, runtime  # noqa: E402


def verify(path):
    path = path.resolve()
    if hashlib.file_digest(path.open('rb'), 'sha256').hexdigest() != pinned:
        raise ValueError('MAIN differs from the probe package')
    return path, json.loads((a.z8_qemu / 'source-manifest.json').read_text())


def log(self):
    with self.log_path.open('r', encoding='utf-8', errors='replace') as f:
        f.seek(self._log_offset)
        text = f.read()
        self._log_offset = f.tell()
    kept = []
    for line in text.splitlines():
        if RESULT_READ.match(line):
            self.data.setdefault('probe_tolerated_mmio', []).append(line)
        else:
            kept.append(line)
    self._fault = self._fault or 'Z8_UNKNOWN' in '\n'.join(kept)
    return 'Z8_UNKNOWN' if self._fault else ''


guest, done = {}, set()
base_init = full_guest.Guest.__init__
base_dispatch = native_contact_replay.ContactReplay.dispatch


def init(self, *args, **kw):
    base_init(self, *args, **kw)
    guest['g'] = self


def resume_tolerated(g):
    command = g.qmp.command

    def wrapped(name, **kw):
        result = command(name, **kw)
        if name == 'query-status' and not result['running'] and result.get('status') == 'debug' \
                and g.data.get('probe_tolerated_mmio') and not g._fault:
            command('cont')
            g.data['probe_resumed'] = g.data.get('probe_resumed', 0) + 1
            result = command(name, **kw)
        return result
    g.qmp.command = wrapped


def u32(g, va):
    return int.from_bytes(g.read_bytes(va, 4), 'little')


def dispatch(self, qmp, vt):
    g = guest['g']
    if 'resume' not in done:
        resume_tolerated(g)
        done.add('resume')
    if a.trigger_at is not None and vt >= a.trigger_at and 'dump' not in done:
        record = g.data.setdefault('probe_trigger', dict(first=vt, writes=0))
        for va, value in TRIGGER:
            if u32(g, va) != value:
                g.wr(va, value)
                record['writes'] += 1
    sb = int.from_bytes(g.read_bytes(STATE, 8), 'little')
    if (a.ctrl_units is not None or a.ctrl_flags) and sb and 'ctrl' not in done:
        at = sb + host.LAYOUT['ctrl_offset']
        if a.ctrl_units is not None:
            g.wr(at + 0x14, a.ctrl_units)
        g.wr(at + 0x10, u32(g, at + 0x10) | a.ctrl_flags)
        done.add('ctrl')
        g.data['probe_ctrl'] = dict(at=vt, sandbox=hex(sb), units=u32(g, at + 0x14), flags=u32(g, at + 0x10))
    if a.dump_at is not None and vt >= a.dump_at and 'dump' not in done:
        (out / 'probe-state.bin').write_bytes(g.read_bytes(STATE, 0x200))
        record = dict(at=vt, sandbox=hex(sb), gates={name: u32(g, va) for name, va in GATES})
        if sb:
            (out / 'probe-sandbox.bin').write_bytes(g.read_bytes(sb, host.LAYOUT['vol38_offset']))
        done.add('dump')
        g.data['probe_dump'] = record
    return base_dispatch(self, qmp, vt)


runtime.verify = verify
full_guest.MAIN_SHA = pinned
full_guest.Guest.log = log
full_guest.Guest.__init__ = init
native_contact_replay.ContactReplay.dispatch = dispatch
sys.argv = [str(tools / 'run_native.py'), '--firmware', str(firmware)] + rest
runpy.run_path(str(tools / 'run_native.py'), run_name='__main__')
