#!/usr/bin/env python3
"""Host side of the DGO Phase 1 probe firmware: status, configuration, download, analysis.

USB traffic is limited to GetDeviceInfo, Open/CloseSession, Service Mode enter/exit (0x94FD
0xF001/0xF002) and the probe's own subcommands 0xF941 (read probe regions, camera memory) and 0xF942
(write the control block, poke memory, call a function). Serial numbers are never read. Requires
libusb-1.0.

  status                     sandbox control block and last-shot telemetry
  configure --stage N        0 arm and record only (firmware default), 1 plus Stream 1 block, canary,
                             analysis and receivers,
                             2 plus the stock donor sensor mode, 3 plus 1:1 Stream 1, twice HMAX,
                             mirrored exposure and CG flip; 2 and 3 target the last recorded sensor mode
  configure --set k=v ...    change control fields (see CTRL_FIELDS) on top of the camera values
  release                    return the retained Stream 0 / Stream 1 buffers to the camera
  dump --out DIR             download sandbox, Stream 1 and Stream 0 buffers, then release them
  reset                      after a restart: forget the previous boot's probe state (the state page
                             survives restarts), so the next read allocates a new sandbox
  peek ADDRESS LENGTH        read camera memory or MMIO (word-aligned) as hex, or into --out FILE
  poke ADDRESS HEX           write bytes (aligned words reach MMIO)
  call FUNCTION [ARG...]     call a camera function in the PTP task, print x0
  plan FILE                  load a lab plan (JSON, see PLAN_HELP); an empty object clears it
  log [--out FILE]           snapshot records of the last probe shot
  spi REG=HEX ... [--after REG [--repeat]]
                             send sensor register writes in the sensor tasks: before the HAL's next
                             command, or (live) after each packet to REG
  analyze DIR                offline: coverage, per-channel levels and the Stream 1 / Stream 0 ratio
"""
import argparse
import ctypes
import ctypes.util
import hashlib
import json
from pathlib import Path
import secrets
import struct
import sys

VID, PID, EP_OUT, EP_IN = 0x04B0, 0x0451, 0x02, 0x81
HDR = struct.Struct('<IHHI')
READ, WRITE, PEEK, WRITE_MAX = 0xF941, 0xF942, 0x1000, 0x1000
STATE_VA, STATE_RESET = 0xA101B0000, bytes(0x44) + b'\xff' * 4 + bytes(0x18)   # Z8DgoState up to d9a0, spi_cmd none
SANDBOX_MAGIC, CTRL_MAGIC, POKE_MAGIC, CALL_MAGIC, VERSION = b'Z8DGOSB1', b'Z8DGOCT1', b'Z8DGOPK1', b'Z8DGOCL1', 1

CTRL = struct.Struct('<8sIIIIBBBB4s2H3HBBi48s')
CTRL_FIELDS = ('magic', 'version', 'preset', 'flags', 'units', 'target_mode', 'donor_mode', 'cg_xor',
               'd9a0_ctl', 's1_window', 'hmax0', 'hmax1', 'd9a0_size0', 'd9a0_size1', 'd9a0_size2',
               'd9a0_param', 'pad0', 'shr1_delta', 'spi')
FLAGS = dict(disable=1, mirror_shr=2, mirror_gain=4, keep_s0=8, release=16, sensor=32, s1_block=64, canary=128,
             analyse=256, live=512)
UNITS = dict(ob1=0x20, d9a0=0x8000, sif1=0x10000, ppc1=0x20000, u40000=0x40000)
STATS = struct.Struct('<4IQ')
TELEMETRY = struct.Struct('<4I4I8Q3Q2I4I88s8s8s88s4H6I6I2H2H2B2B2I2I4B4I')
TELEMETRY_FIELDS = (
    'shot_seq', 'stage', 'preset', 'fail', 'iso', 'release_mode', 'driver', 'mode',
    't_arm', 't_cfg', 't_cmd9', 't_readout', 't_done', 't_inject', 't_restore', 't_analysed', 'e0_base', 's1_base', 's0_copy_base',
    'block_bytes', 'frame_offset', 'stride', 'rows', 'format', 'units_started',
    'd980_cfg', 'd980_fmt', 'd980_geom', 'd9a0_cfg', 'd9a0_size', 'd980_status', 'd9a0_status',
    'pgc', 'pgc_applied', 'fdg', 'fdg_applied', 'shr', 'shr_applied',
    'cg_0084', 'cg_0084_applied', 'sif1_starts', 'pad',
    'spi_packets', 's1_rows_written', 's1_first_row', 's1_last_row')
GROUPS = dict(d9a0_size=4, d980_status=6, d9a0_status=6, pgc=2, pgc_applied=2, fdg=2, fdg_applied=2,
              shr=2, shr_applied=2)
FAIL = dict(s1_alloc=2, s0_alloc=4, tables=8, mode=16, e0=32, no_readout=64, d9a0=128)
GATE = struct.Struct('<8I')
GATE_FIELDS = ('still_allocs', 'armed_shots', 'last_skip', 'iso', 'ds_2200', 'release_mode', 'pool_sel', 'm_e8')
SKIP = {0: None, 1: 'busy', 2: 'no_buffer', 3: 'm_e8', 4: 'iso', 5: 'hsfc', 6: 'pool', 7: 'disabled'}
CHANNELS = ('R', 'Gr', 'Gb', 'B', 'B_pdaf')
SPI_LOG, SPI_ENTRY = 192, 32
SANDBOX_HEADER = struct.Struct('<8sII3Q2I4I256s')   # ..., log_used, queue_bytes, queue_sent, queue_when, pad, queue
POINTS = ('arm', 'cfg', 'units', 'started', 'sif', 'cmd', 'cmd21', 'sflt', 'stop', 'done', 'fe_other')
MARKS = dict(hook=0, s1=1, s0=2, d9a0=3)
ARG_MARK = 0xD60C0DE500000000
PLAN = struct.Struct('<4Q' + 'Q2I' * 16 + 'Q4I' * 16 + 'Q6Q2I' * 8 + '8Q')
LOG_RECORD = struct.Struct('<BBHIQ')   # point, snap, bytes, arg, t_us
PLAN_HELP = '''{"sif1_cfg": ADDR, "ppc1_cfg": ADDR, "ob1_cfg": ADDR, "sif1_start": ADDR,
 "snap": [{"addr": ADDR, "bytes": N, "points": [POINT...]}],                       up to 16
 "patch": [{"addr": ADDR, "keep": MASK, "set": BITS, "points": [...]}],            up to 16, u32 = (u32 & keep) | set
 "call": [{"fn": ADDR, "args": [ADDR...], "points": [...]}]}                       up to 8, x0 in call_ret
ADDR: integer, "0x..." or a value known during the shot, optionally "+OFFSET" (24 bits): "hook" (the hook
argument), "s1" / "s0" (frame starts), "d9a0" (the probe's D9A0 configuration).
POINT: ''' + ' '.join(POINTS)
HEADER = SANDBOX_HEADER.size
LAYOUT = dict(ctrl_bytes=CTRL.size, telemetry_bytes=TELEMETRY.size + 10 * STATS.size,
              spi_log_entry_bytes=SPI_ENTRY, plan_bytes=PLAN.size, plan_offset=HEADER, queue_offset=struct.calcsize('<8sII3Q2I'),
              ctrl_offset=HEADER + PLAN.size, gate_offset=HEADER + PLAN.size + CTRL.size,
              telemetry_offset=HEADER + PLAN.size + CTRL.size + GATE.size)
LAYOUT['spi_log_offset'] = LAYOUT['telemetry_offset'] + LAYOUT['telemetry_bytes']
LAYOUT['vol38_offset'] = LAYOUT['spi_log_offset'] + SPI_LOG * SPI_ENTRY
LAYOUT['sandbox_bytes'] = LAYOUT['vol38_offset'] + 0xF2000
CANARY = 0xD60C0DE5


def need(ok, message):
    if not ok:
        raise RuntimeError(message)


CMD26, CMD26_STRIDE, WINDOW = 0xED140, 0x200, 0x49   # Vol 38 cmd 0x26 tables, 0x012B data bytes


def stage0():
    """Firmware default: arm and record only; the sensor fields hold stage 3 with the sensor switch off."""
    return dict(magic=CTRL_MAGIC, version=VERSION, preset=0, flags=FLAGS['mirror_shr'] | FLAGS['mirror_gain'],
                units=0, target_mode=0, donor_mode=11, cg_xor=2, d9a0_ctl=0, s1_window=bytes(4),
                hmax0=0x248, hmax1=0x248, d9a0_size0=0, d9a0_size1=0, d9a0_size2=0, d9a0_param=0, pad0=0,
                shr1_delta=0, spi=bytes(48))


def pack_ctrl(c):
    return CTRL.pack(*(c[k] for k in CTRL_FIELDS))


def parse_sandbox(raw):
    need(raw[:8] == SANDBOX_MAGIC and struct.unpack_from('<I', raw, 8)[0] == VERSION, 'Not a probe sandbox')
    need(struct.unpack_from('<I', raw, 12)[0] == LAYOUT['vol38_offset'], 'Sandbox layout differs from this tool')
    ctrl = dict(zip(CTRL_FIELDS, CTRL.unpack_from(raw, LAYOUT['ctrl_offset'])))
    gate = dict(zip(GATE_FIELDS, GATE.unpack_from(raw, LAYOUT['gate_offset'])))
    gate['last_skip'] = SKIP.get(gate['last_skip'], gate['last_skip'])
    values = list(TELEMETRY.unpack_from(raw, LAYOUT['telemetry_offset']))
    t = {}
    for name in TELEMETRY_FIELDS:
        n = GROUPS.get(name, 1)
        t[name] = values[:n] if n > 1 else values[0]
        del values[:n]
    at = LAYOUT['telemetry_offset'] + TELEMETRY.size
    stats = [STATS.unpack_from(raw, at + i * STATS.size) for i in range(10)]
    for k, (name, rows) in enumerate((('s0', stats[:5]), ('s1', stats[5:]))):
        t[name] = {c: dict(samples=s[0], min=s[1], max=s[2], saturated=s[3], mean=s[4] / s[0] if s[0] else None)
                   for c, s in zip(CHANNELS, rows)}
    t['fail_reasons'] = [k for k, v in FAIL.items() if t['fail'] & v]
    spi = []
    for i in range(min(t['spi_packets'], SPI_LOG)):
        cmd, length, seq, caller = struct.unpack_from('<BBHI', raw, LAYOUT['spi_log_offset'] + i * SPI_ENTRY)
        body = raw[LAYOUT['spi_log_offset'] + i * SPI_ENTRY + 8:][:min(length, 24)]
        spi.append(dict(cmd=cmd, seq=seq, len=length, caller=hex(caller), hex=body.hex()))
    if t['spi_packets'] > SPI_LOG and ctrl['flags'] & FLAGS['live']:      # a ring: oldest first
        first = t['spi_packets'] % SPI_LOG
        spi = spi[first:] + spi[:first]
    return ctrl, gate, t, spi


def value(v):
    """Plan address or argument: integer, '0x...' or the name of a value known during the shot."""
    if isinstance(v, str):
        name, _, off = v.partition('+')
        if name in MARKS:
            return ARG_MARK | int(off or '0', 0) << 8 | MARKS[name]
        return int(v, 0)
    return int(v)


def points(names):
    return sum(1 << POINTS.index(n) for n in names)


def point_names(mask):
    return [n for i, n in enumerate(POINTS) if mask >> i & 1]


def pack_plan(spec):
    snap, patch, call = spec.get('snap', []), spec.get('patch', []), spec.get('call', [])
    need(len(snap) <= 16 and len(patch) <= 16 and len(call) <= 8, 'Plan has too many entries')
    v = [value(spec.get(k, 0)) for k in ('sif1_cfg', 'ppc1_cfg', 'ob1_cfg', 'sif1_start')]
    for i in range(16):
        e = snap[i] if i < len(snap) else {}
        v += [value(e.get('addr', 0)), int(e.get('bytes', 0)), points(e.get('points', []))]
    for i in range(16):
        e = patch[i] if i < len(patch) else {}
        v += [value(e.get('addr', 0)), value(e.get('keep', 0xFFFFFFFF)), value(e.get('set', 0)),
              points(e.get('points', [])), 0]
    for i in range(8):
        e = call[i] if i < len(call) else {}
        args = [value(a) for a in e.get('args', [])]
        need(len(args) <= 6, 'A call takes at most 6 arguments')
        v += [value(e.get('fn', 0))] + args + [0] * (6 - len(args)) + [points(e.get('points', [])), 0]
    return PLAN.pack(*v, *[0] * 8)


def parse_lab(raw):
    """Sandbox and log addresses, log fill and the plan as loaded."""
    _, _, _, me, state, log, log_bytes, log_used, queue_bytes, queue_sent, queue_when, _, _ = \
        SANDBOX_HEADER.unpack_from(raw)
    v = list(PLAN.unpack_from(raw, LAYOUT['plan_offset']))
    plan = dict(zip(('sif1_cfg', 'ppc1_cfg', 'ob1_cfg', 'sif1_start'), map(hex, v[:4])))
    del v[:4]
    plan['snap'] = [dict(addr=hex(a), bytes=n, points=point_names(m))
                    for a, n, m in (v[3 * i:3 * i + 3] for i in range(16)) if m]
    del v[:48]
    plan['patch'] = [dict(addr=hex(a), keep=hex(k), set=hex(s), points=point_names(m))
                     for a, k, s, m, _ in (v[5 * i:5 * i + 5] for i in range(16)) if m]
    del v[:80]
    calls = [v[9 * i:9 * i + 9] for i in range(8)]
    rets = v[72:80]
    plan['call'] = [dict(fn=hex(c[0]), args=list(map(hex, c[1:7])), points=point_names(c[7]), ret=hex(r))
                    for c, r in zip(calls, rets) if c[7]]
    return dict(sandbox=hex(me), state=hex(state), log=hex(log), log_bytes=log_bytes, log_used=log_used,
                queue_bytes=queue_bytes, queue_sent=queue_sent, queue_when=hex(queue_when), plan=plan)


def parse_log(raw):
    out, at = [], 0
    while at + LOG_RECORD.size <= len(raw):
        point, snap, n, arg, t_us = LOG_RECORD.unpack_from(raw, at)
        data = raw[at + LOG_RECORD.size:at + LOG_RECORD.size + n]
        out.append(dict(point=POINTS[point] if point < len(POINTS) else point, snap=snap, arg=arg, t_us=t_us,
                        hex=data.hex(' ', 4)))
        at += LOG_RECORD.size + (n + 7 & ~7)
    return out


def describe(ctrl, gate, t, spi):
    c = dict(ctrl, magic=ctrl['magic'].decode(), s1_window=ctrl['s1_window'].hex(), spi=ctrl['spi'].hex(),
             flags=[k for k, v in FLAGS.items() if ctrl['flags'] & v], units=[k for k, v in UNITS.items() if ctrl['units'] & v])
    out = {k: (v.hex() if isinstance(v, bytes) else v) for k, v in t.items()}
    out['units_started'] = [k for k, v in UNITS.items() if t['units_started'] & v]
    for k in ('e0_base', 's1_base', 's0_copy_base'):
        out[k] = hex(t[k])
    return dict(ctrl=c, gate=gate, telemetry=out, spi_log=spi)


class Ptp:
    """Minimal PTP-over-USB client (libusb-1.0 via ctypes)."""

    def __init__(self, timeout_ms=20000):
        name = ctypes.util.find_library('usb-1.0')
        need(name, 'libusb-1.0 not found')
        lib = self.lib = ctypes.CDLL(name)
        lib.libusb_init.argtypes = [ctypes.POINTER(ctypes.c_void_p)]
        lib.libusb_open_device_with_vid_pid.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_uint16]
        lib.libusb_open_device_with_vid_pid.restype = ctypes.c_void_p
        for fn in ('libusb_close', 'libusb_exit'):
            getattr(lib, fn).argtypes = [ctypes.c_void_p]
        for fn in ('libusb_kernel_driver_active', 'libusb_claim_interface', 'libusb_release_interface'):
            getattr(lib, fn).argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.libusb_bulk_transfer.argtypes = [ctypes.c_void_p, ctypes.c_ubyte, ctypes.c_void_p, ctypes.c_int,
                                             ctypes.POINTER(ctypes.c_int), ctypes.c_uint]
        self.timeout = timeout_ms
        self.ctx, self.handle, self.tid, self.rx = ctypes.c_void_p(), None, 0, bytearray()
        self.session = self.service = False

    def __enter__(self):
        try:
            return self.open()
        except Exception:
            self.__exit__(None, None, None)
            raise

    def open(self):
        need(self.lib.libusb_init(ctypes.byref(self.ctx)) == 0, 'libusb_init failed')
        self.handle = self.lib.libusb_open_device_with_vid_pid(self.ctx, VID, PID)
        need(self.handle, 'Nikon Z8 (04b0:0451) not found or permission denied')
        need(self.lib.libusb_kernel_driver_active(self.handle, 0) != 1, 'Interface 0 is owned by a kernel driver')
        need(self.lib.libusb_claim_interface(self.handle, 0) == 0, 'Cannot claim interface 0')
        _, code, _ = self.transact(0x1001, (), data_in=True)
        need(code == 0x2001, f'GetDeviceInfo 0x{code:04x}')
        _, code, _ = self.transact(0x1002, (secrets.randbelow(0x7FFFFFFE) + 1,))
        need(code in (0x2001, 0x201E), f'OpenSession 0x{code:04x}')   # 0x201E: a session is already open
        self.session = True
        _, code, p = self.transact(0x94FD, (0xF001, 0, 0, 0, 0))
        need(code == 0x2001 and p and p[0] in (0x2001, 0x201E), 'Service Mode entry refused')
        self.service = True
        return self

    def __exit__(self, *exc):
        try:
            if self.service:
                self.transact(0x94FD, (0xF002, 0, 0, 0, 0))
            if self.session:
                self.transact(0x1003, ())
        finally:
            self.service = self.session = False
            if self.handle:
                self.lib.libusb_release_interface(self.handle, 0)
                self.lib.libusb_close(self.handle)
                self.handle = None
            if self.ctx:
                self.lib.libusb_exit(self.ctx)
                self.ctx = ctypes.c_void_p()

    def bulk(self, endpoint, data=None, size=0):
        buf = (ctypes.c_ubyte * (len(data) if data is not None else size)).from_buffer_copy(data) if data is not None \
            else (ctypes.c_ubyte * size)()
        done = ctypes.c_int(0)
        rc = self.lib.libusb_bulk_transfer(self.handle, endpoint, ctypes.cast(buf, ctypes.c_void_p), len(buf),
                                           ctypes.byref(done), self.timeout)
        need(rc == 0, f'USB bulk transfer failed ({rc})')
        return bytes(buf[:done.value])

    def container(self, tid):
        while len(self.rx) < 12:
            self.rx += self.bulk(EP_IN, size=1 << 20)
        length, kind, code, got = HDR.unpack_from(self.rx)
        need(kind in (2, 3) and got == tid and length >= 12, f'Unexpected PTP container {kind}/{got}')
        while len(self.rx) < length:
            self.rx += self.bulk(EP_IN, size=min(1 << 20, length - len(self.rx) + 512))
        payload = bytes(self.rx[12:length])
        del self.rx[:length]
        return kind, code, payload

    def transact(self, opcode, params, data_in=False, data_out=None):
        self.tid += 1
        body = struct.pack(f'<{len(params)}I', *params)
        self.bulk(EP_OUT, HDR.pack(12 + len(body), 1, opcode, self.tid) + body)
        if data_out is not None:
            self.bulk(EP_OUT, HDR.pack(12 + len(data_out), 2, opcode, self.tid) + data_out)
        kind, code, payload = self.container(self.tid)
        data = b''
        if kind == 2:
            data = payload
            kind, code, payload = self.container(self.tid)
        need(kind == 3, 'Missing PTP response')
        return data, code, struct.unpack(f'<{len(payload) // 4}I', payload)

    def region(self, region, length, out=None, chunk=0x7FFFF0, start=0, high=0):
        """Read [start, start + length) of a probe region; chunks keep 12 + n off USB packet multiples."""
        data, pos, end = bytearray(), start, start + length
        while pos < end:
            n = min(chunk, end - pos)
            if (12 + n) % 512 == 0:
                n -= 4
            got, code, p = self.transact(0x94FF, (READ, region, pos, n, high), data_in=True)
            need(code == 0x2001 and p and p[0] == 0x2001 and len(got) == n,
                 f'Region {region} read at {pos:#x} refused (0x{p[0] if p else 0:04x})')
            if out:
                out.write(got)
            else:
                data += got
            pos += n
        return bytes(data)

    def peek(self, address, length):
        """Camera memory or MMIO, word-aligned, through region 4 (at most PEEK bytes per request)."""
        need(not (address | length) & 3, 'peek needs a word-aligned address and length')
        data = bytearray()
        while len(data) < length:
            at = address + len(data)
            n = min(PEEK, length - len(data), 0x100000000 - (at & 0xFFFFFFFF))
            data += self.region(4, n, chunk=PEEK, start=at & 0xFFFFFFFF, high=at >> 32)
        return bytes(data)

    def total(self, region):
        """Region size, from the refusal of a deliberately empty read."""
        _, code, p = self.transact(0x94FF, (READ, region, 0, 0, 0), data_in=True)
        return p[1] if p and p[0] == 0x201D else 0

    def sandbox(self):
        return parse_sandbox(self.region(0, LAYOUT['vol38_offset']))

    def stage(self, number):
        """Stage 1 adds the Stream 1 receivers, 2 the stock donor sensor mode, 3 the DGO sensor
        settings; 2 and 3 keep a Stream 0 copy and target the sensor mode of the last probe shot."""
        ctrl = dict(stage0(), preset=number)
        if number >= 1:
            ctrl['units'] = sum(UNITS.values())
            ctrl['flags'] |= FLAGS['s1_block'] | FLAGS['canary'] | FLAGS['analyse']
        if number >= 2:
            _, _, t, _ = self.sandbox()
            need(t['shot_seq'] and t['mode'] < 15, 'Take a stage 0 or 1 shot first: the still sensor mode is not known yet')
            ctrl['target_mode'] = t['mode']
            ctrl['flags'] |= FLAGS['sensor'] | FLAGS['keep_s0']
        if number == 2:
            at = CMD26 + ctrl['donor_mode'] * CMD26_STRIDE + WINDOW
            ctrl.update(s1_window=self.region(3, 4, start=at), hmax0=0, hmax1=0, cg_xor=0,
                        flags=ctrl['flags'] & ~(FLAGS['mirror_shr'] | FLAGS['mirror_gain']))
        return ctrl

    def write(self, payload):
        _, code, p = self.transact(0x94FE, (WRITE, len(payload), 0, 0, 0), data_out=payload)
        need(code == 0x2001 and p and p[0] == 0x2001,
             'Write refused (0x%04x, %s)' % (p[0] if p else 0, ' '.join('%#x' % v for v in p[1:3])))
        return p

    def write_ctrl(self, ctrl):
        """Returns the microseconds the camera spent building the sensor shadow (0 without one)."""
        return self.write(pack_ctrl(ctrl))[2]

    def poke(self, address, data):
        step = WRITE_MAX - 32
        for at in range(0, len(data), step):
            chunk = data[at:at + step]
            self.write(POKE_MAGIC + struct.pack('<QII', address + at, len(chunk), 0) + chunk)

    def call(self, fn, *args):
        need(len(args) <= 6, 'A call takes at most 6 arguments')
        p = self.write(CALL_MAGIC + struct.pack('<7Q', fn, *args, *[0] * (6 - len(args))))
        return p[1] | p[2] << 32

    def lab(self):
        return parse_lab(self.region(0, LAYOUT['vol38_offset']))

    def queue_spi(self, writes, after=0, repeat=False):
        """(register, bytes) pairs as SPI8 packets 81 <reg> <data>, sent in the sensor tasks: before the
        HAL's next sensor command, or (live) after the next packet to register `after`, every such packet
        with `repeat`; the length goes last so the camera never sees a partial queue."""
        q = b''.join(bytes([3 + len(d), 0x81, r >> 8, r & 0xFF]) + bytes(d) for r, d in writes)
        need(len(q) <= 256, 'SPI queue holds 256 bytes')
        at = int(self.lab()['sandbox'], 16) + LAYOUT['queue_offset']
        self.poke(at, struct.pack('<I', 0))
        self.poke(at + 16, q.ljust((len(q) + 3) & ~3, b'\0'))
        self.poke(at + 8, struct.pack('<I', after | (0x10000 if repeat else 0) if after else 0))
        self.poke(at, struct.pack('<I', len(q)))

    def write_plan(self, spec):
        self.poke(int(self.lab()['sandbox'], 16) + LAYOUT['plan_offset'], pack_plan(spec))

    def read_log(self):
        n = self.total(5)
        return parse_log(self.region(5, n)) if n else []


def set_fields(ctrl, assignments):
    for item in assignments:
        key, _, value = item.partition('=')
        need(key in CTRL_FIELDS and key not in ('magic', 'version', 'pad0'), 'Unknown control field: ' + key)
        if key == 'flags':
            ctrl[key] = sum(FLAGS[f] for f in value.split(',') if f)
        elif key == 'units':
            ctrl[key] = sum(UNITS[u] for u in value.split(',') if u)
        elif key in ('s1_window', 'spi'):
            raw = bytes.fromhex(value)
            need(len(raw) == len(ctrl[key]), f'{key} needs {len(ctrl[key])} bytes')
            ctrl[key] = raw
        else:
            ctrl[key] = int(value, 0)
    return ctrl


def sha256(path):
    return hashlib.file_digest(path.open('rb'), 'sha256').hexdigest()


def unpack_row(raw, width):
    out = []
    for g in range(width // 4):
        v = int.from_bytes(raw[7 * g:7 * g + 7], 'little')
        out += [v & 0x3FFF, v >> 14 & 0x3FFF, v >> 28 & 0x3FFF, v >> 42 & 0x3FFF]
    return out


def canary_row_written(block, at, stride):
    for k in range(8):
        q = k * (stride // 8 - 1) // 7
        index = at // 8 + q
        word = struct.unpack_from('<Q', block, at + 8 * q)[0]
        if word != ((CANARY ^ index) & 0xFFFFFFFF) << 32 | ((~CANARY ^ index) & 0xFFFFFFFF):
            return True
    return False


def analyze(folder, black=1008, step=16, tile=64):
    """Coverage of Stream 1 and its level relative to Stream 0 on sampled rows of both frames."""
    raw = (folder / 'sandbox.bin').read_bytes()
    t = parse_sandbox(raw)[2]
    stride, rows, width, off = t['stride'], t['rows'], struct.unpack_from('<H', t['d9a0_cfg'], 4)[0], t['frame_offset']
    need(stride and rows and width, 'The shot recorded no frame geometry')
    s1 = (folder / 's1-block.bin').read_bytes()
    s0_path = folder / 's0-block.bin'
    s0 = s0_path.read_bytes() if s0_path.is_file() else None
    written = [y for y in range(rows) if canary_row_written(s1, off + y * stride, stride)]
    report = dict(frame=dict(width=width, rows=rows, stride=stride, format=t['format']),
                  s1_rows_written=len(written), s1_first_row=written[0] if written else None,
                  s1_last_row=written[-1] if written else None, firmware_rows_written=t['s1_rows_written'])
    if not written or s0 is None:
        return report
    pairs = {c: [] for c in ('R', 'Gr', 'Gb', 'B')}
    sat = [0, 0]
    total = 0
    for y in range(0, rows - 1, step):
        if y not in written or y + 1 not in written:
            continue
        rows0 = [unpack_row(s0[off + (y + d) * stride:], width) for d in (0, 1)]
        rows1 = [unpack_row(s1[off + (y + d) * stride:], width) for d in (0, 1)]
        for x in range(0, width - tile + 1, tile):
            for d, names in ((0, ('R', 'Gr')), (1, ('Gb', 'B'))):
                for phase, name in enumerate(names):
                    a = rows0[d][x + phase:x + tile:2]
                    b = rows1[d][x + phase:x + tile:2]
                    pairs[name].append((sum(a) / len(a) - black, sum(b) / len(b) - black, max(a), max(b)))
        for r0, r1 in zip(rows0, rows1):
            sat[0] += sum(v >= 16300 for v in r0)
            sat[1] += sum(v >= 16300 for v in r1)
            total += len(r0)
    channels = {}
    for name, items in pairs.items():
        usable = sorted(b / a for a, b, ma, mb in items if a > 64 and ma < 15000 and mb < 15000)
        mean0 = [a for a, _, _, _ in items]
        mean1 = [b for _, b, _, _ in items]
        n = len(items)
        m0, m1 = sum(mean0) / n, sum(mean1) / n
        cov = sum((p - m0) * (q - m1) for p, q in zip(mean0, mean1))
        var0 = sum((p - m0) ** 2 for p in mean0)
        var1 = sum((q - m1) ** 2 for q in mean1)
        channels[name] = dict(tiles=n, usable_tiles=len(usable),
                              ratio_s1_over_s0=usable[len(usable) // 2] if usable else None,
                              ratio_p10_p90=[usable[len(usable) // 10], usable[9 * len(usable) // 10]] if len(usable) >= 10 else None,
                              mean_above_black=[m0, m1],
                              correlation=cov / (var0 * var1) ** 0.5 if var0 and var1 else None)
    report.update(black=black, sampled_rows_every=step, tile=tile, channels=channels,
                  saturated_fraction=[s / total for s in sat] if total else None)
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='command', required=True)
    sub.add_parser('status')
    c = sub.add_parser('configure')
    c.add_argument('--stage', type=int, choices=(0, 1, 2, 3), help='Start from an experiment stage instead of the camera values')
    c.add_argument('--set', action='append', default=[], metavar='FIELD=VALUE')
    sub.add_parser('release')
    sub.add_parser('reset')
    k = sub.add_parser('peek')
    k.add_argument('address', type=lambda v: int(v, 0))
    k.add_argument('length', type=lambda v: int(v, 0))
    k.add_argument('--out', type=Path)
    o = sub.add_parser('poke')
    o.add_argument('address', type=lambda v: int(v, 0))
    o.add_argument('data', type=bytes.fromhex)
    f = sub.add_parser('call')
    f.add_argument('fn', type=lambda v: int(v, 0))
    f.add_argument('args', nargs='*', type=lambda v: int(v, 0))
    n = sub.add_parser('plan', epilog=PLAN_HELP, formatter_class=argparse.RawDescriptionHelpFormatter)
    n.add_argument('file', type=Path)
    q = sub.add_parser('spi')
    q.add_argument('writes', nargs='*', metavar='REG=HEX')
    q.add_argument('--after', type=lambda v: int(v, 0), default=0)
    q.add_argument('--repeat', action='store_true')
    g = sub.add_parser('log')
    g.add_argument('--out', type=Path)
    d = sub.add_parser('dump')
    d.add_argument('--out', type=Path, required=True)
    d.add_argument('--keep', action='store_true', help='Leave the buffers in the camera')
    z = sub.add_parser('analyze')
    z.add_argument('folder', type=Path)
    z.add_argument('--black', type=int, default=1008)
    a = ap.parse_args()
    if a.command == 'analyze':
        print(json.dumps(analyze(a.folder, a.black), indent=2))
        return
    with Ptp() as ptp:
        if a.command == 'status':
            print(json.dumps(dict(describe(*ptp.sandbox()), lab=ptp.lab()), indent=2))
        elif a.command == 'reset':
            ptp.poke(STATE_VA, STATE_RESET)
            print(json.dumps(ptp.lab(), indent=2))
        elif a.command == 'poke':
            ptp.poke(a.address, a.data)
        elif a.command == 'call':
            print(hex(ptp.call(a.fn, *a.args)))
        elif a.command == 'plan':
            ptp.write_plan(json.loads(a.file.read_text()))
            print(json.dumps(ptp.lab()['plan'], indent=2))
        elif a.command == 'spi':
            ptp.queue_spi([(int(r, 0), bytes.fromhex(d)) for r, _, d in (w.partition('=') for w in a.writes)],
                          a.after, a.repeat)
            print(json.dumps({k: v for k, v in ptp.lab().items() if k.startswith('queue')}))
        elif a.command == 'log':
            records = ptp.read_log()
            if a.out:
                a.out.write_text(json.dumps(records, indent=1) + '\n')
            print(json.dumps(records if not a.out else dict(records=len(records), out=str(a.out)), indent=1))
        elif a.command == 'peek':
            data = ptp.peek(a.address, a.length)
            if a.out:
                a.out.write_bytes(data)
            else:
                for i in range(0, len(data), 16):
                    print('%011x  %s' % (a.address + i, data[i:i + 16].hex(' ', 4)))
        elif a.command in ('configure', 'release'):
            ctrl = ptp.sandbox()[0]
            if a.command == 'release':
                ctrl['flags'] |= FLAGS['release']
            else:
                ctrl = set_fields(ptp.stage(a.stage) if a.stage is not None else ctrl, a.set)
            shadow_us = ptp.write_ctrl(ctrl)
            print(json.dumps(dict(describe(*ptp.sandbox())['ctrl'], shadow_us=shadow_us), indent=2))
        elif a.command == 'dump':
            need(not a.out.exists(), 'Output directory exists')
            a.out.mkdir(parents=True)
            raw = ptp.region(0, LAYOUT['vol38_offset'])
            (a.out / 'sandbox.bin').write_bytes(raw)
            ctrl, gate, t, spi = parse_sandbox(raw)
            files = {'sandbox.bin': sha256(a.out / 'sandbox.bin')}
            for region, name in ((1, 's1-block.bin'), (2, 's0-block.bin')):
                size = ptp.total(region)
                if size:
                    with (a.out / name).open('xb') as f:
                        ptp.region(region, size, out=f)
                    files[name] = sha256(a.out / name)
            if not a.keep:
                ctrl['flags'] |= FLAGS['release']
                ptp.write_ctrl(ctrl)
            (a.out / 'dump.json').write_text(json.dumps(dict(describe(ctrl, gate, t, spi), files=files,
                                                             released=not a.keep), indent=2) + '\n')
            print(json.dumps(dict(out=str(a.out), files=files, shot_seq=t['shot_seq'], fail=t['fail_reasons']), indent=2))


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError) as e:
        raise SystemExit('ERROR: ' + str(e))
