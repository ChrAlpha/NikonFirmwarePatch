#!/usr/bin/env python3
"""End-to-end Picture Control bypass, curve-only R equivalence, and 4-phase cache invalidation on real C3.11 ROM.

Opt in with Z8_PHOTO_LUT_ROM=/path/to/z8-main-payload.bi (not checked into the repo).
Executes the real C3.11 colour pre-builders, M1/M2 builders, curve builders, and live dispatcher unchanged:
  0x410550d4  Picture Control unpacker (0x8001 N-Log and all SDR Picture Controls -> RAW_IN)
  0x41112da8  Still S pre-builder (0x411143d4 -> 0x41128e84 -> 0x411141f8)
  0x41112da4  Live S pre-builder  (0x41114114 -> 0x41128e84 -> 0x411141f8)
  0x41112dcc  Full still_m (0x41113a2c: M1/M2/Ycc/Sharpen/Clarity, 0x411135f4 R packer, +0x61c M debug block)
  0x41112dc0  Full live_m  (0x411134f8: M1/M2/Ycc/Sharpen/Clarity, 0x411135f4 R packer)
  0x41112dd8  Full still_curve (0x41113e5c -> 0x4111a160 + +0x8a0 MakerNote R copy)
  0x41112dd0  Full live_curve  (0x41113d84 -> 0x4111a160 with 4-phase time-sliced sub-builders)
  0x40e93724  Native live_curve dispatcher (-> 0x41052d28 -> z8_photo_lut_live_curve_entry)
"""
import hashlib
import os
from pathlib import Path
import struct
import unittest

try:
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE, UC_HOOK_MEM_INVALID
    from unicorn import arm64_const as regs
except ImportError:
    Uc = None

from photo_lut_fixtures import CODE_BYTES, LIBRARY, PRIVATE_BYTES, STATE, desire, isp_look, isp_tables, native_code
from z8photolut import library as lib
from z8photolut.patcher import BASE, BUILD_CALLS, CODE, COLOUR_SITES, PROVIDER, branch

ROM_SHA256 = '2b43a31c9de838f84b12416de4348a7004e65be07f853ec56ec2b10f3a8e3853'
DEFAULT_CURVE_LUT = 0x440C6356
ROM_CAL_DEFAULT = 0x440C6348
ROM_PC_DEFAULT = 0x440C634B
MEMCPY = 0x4127A900
MEMSET = 0x4127AB40
STOP = 0x65000000
STACK = 0xA20080000
SUB_BUILDERS = (0x4111C880, 0x4111D384, 0x4111DD28, 0x4111EFF4)

# Realistic C3.11 address regions inside cpu_span / main_span.
PARAMS_M = 0xA03F33D08
PARAMS_C = 0xA03F34000
LIVE_PARAMS_M = 0xA03F330B8
LIVE_PARAMS_C = 0xA03F332E8
SETTINGS = 0xC427A71D8
RECORD = 0xC427A8000
PREV_RECORD = 0xC427A9000
NEXT_RECORD = 0xC427AA000
MAKERNOTE_DBG = 0xC427AB000
CTX_M = 0xA0436C568
HDR_C = 0xA044FC568
CTX_C = 0xA044FC580
LIVE_CTX_M = 0xA04088200
LIVE_HDR_C = 0xA04236240
LIVE_CTX_C = 0xA04236258
OUT_M = 0xA05000000
OUT_C = 0xA05010000
OUT_C_PTR = 0xA0500F000
WB_IN = 0xA05020000
CAL_B = 0xA05021000
LIVE_CALLER = 0xA06DA8F00
LIVE_VIEW = 0xA03B60000
LIVE_MSG_0 = 0xE3FF04800
LIVE_MSG_1 = 0xE3FF18800
HEAP_MSG = 0xA10D05190


def _make_settings(overrides=None, *, tone=0):
    """Build a 0x180-byte S struct initialized to C3.11 0x8001 Style 0 defaults, with optional overrides."""
    s = bytearray(0x180)
    struct.pack_into('<2H', s, 0x00, 0x400, 0x400)  # unity WB R/B gains
    struct.pack_into('<I', s, 0x0C, 0x8001 if tone == 1 else 0x0801)
    for off in range(0x10, 0x48, 4):
        struct.pack_into('<I', s, off, 0x80)
    struct.pack_into('<I', s, 0x38, 0xFF)           # neutral Hue / Monochrome filter off
    struct.pack_into('<H', s, 0x90, 0x90)           # raw ISO code
    struct.pack_into('<I', s, 0xBC, tone)           # 0 = SDR, 1 = N-Log
    if tone == 0:
        struct.pack_into('<H', s, 0xF6, 300)        # SDR pedestal (0x4418ecda/ecec row 0)
        struct.pack_into('<H', s, 0xFC, 191)
    struct.pack_into('<H', s, 0xF8, 0xFFFF)         # native exposure gain word at S+0xf8
    s[0xD7] = 1
    s[0xEA] = 12                                    # base ISO 400 index
    s[0x110] = 1                                    # verbatim Cpxs
    s[0x116] = 1                                    # zero YccOffset
    s[0x129] = 12                                   # neutral Saturation
    s[0x12C] = 12                                   # 0x8001 Sharpening
    s[0x12D] = 20                                   # 0x8001 Mid-range sharpening (0x14 = unity)
    s[0x12E] = 20                                   # 0x8001 Clarity (0x14 = unity)
    s[0x12F] = 6                                    # neutral Brightness
    s[0x130] = 16                                   # neutral Mono sat
    s[0x133] = 12                                   # unshifted ISO 400 index
    s[0x135] = 1
    if overrides:
        for off, fmt, val in overrides:
            struct.pack_into(fmt, s, off, val)
    return bytes(s)


PC_PROFILES = {
    'neutral_sdr': [],
    'auto_pc': [
        (0x0C, '<I', 0x0806), (0x24, '<I', 0x88), (0x38, '<I', 5), (0x40, '<I', 0x85),
        (0x110, '<B', 0), (0x111, '<B', 1), (0x114, '<B', 1), (0x116, '<B', 1), (0x117, '<B', 1),
        (0x11C, '<I', 2), (0x120, '<I', 2),
        (0x124, '<H', 128), (0x126, '<H', 0x20), (0x129, '<B', 15),
        (0x12C, '<B', 16), (0x12D, '<B', 22), (0x12E, '<B', 22),
        (0x12F, '<B', 8), (0x133, '<B', 18), (0x135, '<B', 6),
    ],
    'monochrome_red_sepia': [
        (0x0C, '<I', 0x0804), (0x24, '<I', 0x94), (0x38, '<I', 3), (0x44, '<I', 0x90),
        (0x10A, '<B', 1), (0x10C, '<B', 1), (0x10D, '<B', 1), (0x10E, '<B', 1), (0x10F, '<B', 1),
        (0x110, '<B', 0), (0x112, '<B', 1), (0x116, '<B', 0),
        (0x11C, '<I', 0x12), (0x120, '<I', 0x12),
        (0x12A, '<H', 4), (0x12C, '<B', 16), (0x12D, '<B', 22), (0x12E, '<B', 21),
        (0x130, '<B', 8), (0x133, '<B', 15),
    ],
    'creative_portrait_axes': [
        (0x0C, '<I', 0x1001), (0x24, '<I', 0x78), (0x38, '<I', 10), (0x40, '<I', 0x8A),
        (0x110, '<B', 0), (0x112, '<B', 1), (0x113, '<B', 1), (0x115, '<B', 1), (0x116, '<B', 0), (0x117, '<B', 1),
        (0x11C, '<I', 0x10), (0x120, '<I', 0x10),
        (0x126, '<h', -40), (0x129, '<B', 20), (0x12A, '<H', 6),
        (0x12C, '<B', 20), (0x12D, '<B', 26), (0x12E, '<B', 28),
        (0x12F, '<B', 3), (0x131, '<b', -12), (0x132, '<b', 18), (0x133, '<B', 22),
    ],
    'adobergb_adl_flexible_custom': [
        (0x0C, '<I', 0x02CF), (0x24, '<I', 0x90), (0x38, '<I', 18), (0x40, '<I', 0x92),
        (0x88, '<B', 1), (0x89, '<B', 1), (0x8E, '<B', 1), (0x94, '<B', 5),
        (0xA0, '<Q', 0x04030201), (0xA8, '<B', 0x17), (0xAA, '<H', 0x220),
        (0xAC, '<I', 1), (0xD0, '<I', 1),               # AdobeRGB
        (0xB0, '<I', 1),                                # Active D-Lighting span
        (0xC4, '<B', 1), (0xD6, '<B', 1),               # Custom 1D & 3-ch Flexible Color curves
        (0x110, '<B', 0), (0x116, '<B', 0), (0x117, '<B', 1),
        (0x11C, '<I', 3), (0x120, '<I', 3),
        (0x126, '<H', 60), (0x129, '<B', 4),
        (0x12C, '<B', 24), (0x12D, '<B', 28), (0x12E, '<B', 30),
        (0x12F, '<B', 10), (0x131, '<b', 10), (0x132, '<b', -8),
        (0x133, '<B', 24), (0x134, '<B', 1), (0x135, '<B', 6),
    ],
}


@unittest.skipIf(Uc is None, 'Unicorn is required for real-ROM PC bypass tests')
class RealRomPictureControlBypassTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        supplied = os.environ.get('Z8_PHOTO_LUT_ROM')
        if not supplied:
            raise unittest.SkipTest('Set Z8_PHOTO_LUT_ROM to the original C3.11 z8-main-payload.bi')
        path = Path(supplied)
        if not path.is_file():
            raise unittest.SkipTest(f'Z8_PHOTO_LUT_ROM is unavailable: {path}')
        cls.rom = path.read_bytes()
        observed = hashlib.sha256(cls.rom).hexdigest()
        if observed != ROM_SHA256:
            raise AssertionError(f'C3.11 payload SHA256 differs: {observed}')
        cls.code, cls.symbols, cls.metadata = native_code()

        style0_cpxs = struct.unpack_from('<Q', cls.rom, 0x442E0BD0 + 8 - BASE)[0]
        stock_t = dict(
            m1=list(struct.unpack_from('<9h', cls.rom, 0x441A0A4A + 2 * 0x12 - BASE)),
            m2=list(struct.unpack_from('<9h', cls.rom, 0x441A56A8 + 0x12 - BASE)),
            rgb=list(struct.unpack_from('<229H', cls.rom, 0x441A1010 - BASE)) * 3,
            nlg=list(struct.unpack_from('<229H', cls.rom, 0x441A2282 + 0x1CA - BASE)),
            cpxs=list(struct.unpack_from('<192h', cls.rom, style0_cpxs - BASE)),
        )
        cls.stock_look = lib.Look(
            'StockNLog', 17, lib.identity_samples(17), True, b'TITLE "StockNLog"\n', 'nlog.cube',
            'StockNLog', 2, (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), '', 'n-log/bt2020',
            lib.pack_isp(stock_t), dict(compiler='z8photolut.fit/2', grey=400.0),
        )

    def _machine(self, looks, selected, *, live=False):
        m = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        rom_bytes = bytearray(self.rom)
        # Install photo-lut compiled unit, 5 colour-chain hooks, and 4 BL build wrappers.
        rom_bytes[CODE - BASE : CODE - BASE + len(self.code)] = self.code
        for site, _, _, hook in COLOUR_SITES:
            rom_bytes[site - BASE : site - BASE + 4] = branch(site, self.symbols[f'z8_photo_lut_colour_{hook}'])
        for site, _, entry in BUILD_CALLS:
            rom_bytes[site - BASE : site - BASE + 4] = branch(site, self.symbols[entry], link=True)
        m.mem_map(BASE, (len(rom_bytes) + 4095) & ~4095)
        m.mem_write(BASE, bytes(rom_bytes))

        for at, size in [
            (LIBRARY, 0x40000),
            (STATE, PRIVATE_BYTES),
            (LIVE_VIEW, 0x1000),
            (0xA03D48000, 0x1000),
            (0xA03F33000, 0x2000),
            (0xA04088000, 0x2000),
            (0xA0436C000, 0x4000),
            (0xA044FC000, 0x6000),
            (0xA05000000, 0x40000),
            (0xA06DA8000, 0x1000),
            (0xC427A7000, 0x6000),
            (STOP, 0x1000),
            (0xA20000000, 0x100000),
        ]:
            m.mem_map(at, size)

        layout = self.metadata['runtime_layout']
        m.mem_write(STATE, struct.pack('<Q6I', 0x32545354554C385A, 4, layout['state_bytes'], 0, 256, 1, 0))
        m.mem_write(LIBRARY, lib.Library(looks).runtime())
        desire(m, layout, selected)

        m.mem_write(CAL_B, struct.pack('<9h', 16384, 0, 0, 0, 16384, 0, 0, 0, 16384))
        m.mem_write(WB_IN, struct.pack('<32H', *([0x400] * 32)))
        m.mem_write(WB_IN + 0x200, struct.pack('<387H', *([0x1234] * 387)))

        if live:
            m.mem_write(PARAMS_M + 0x00, struct.pack('<Q', WB_IN))
            m.mem_write(PARAMS_M + 0x10, struct.pack('<2Q', SETTINGS, CTX_M))
            m.mem_write(LIVE_CALLER, struct.pack('<Q', LIVE_VIEW))
            m.mem_write(LIVE_VIEW + 0x10, struct.pack('<I', 6))
            m.mem_write(LIVE_VIEW + 0x52, b'\x01')
            m.mem_write(LIVE_VIEW + 0x9E0, struct.pack('<Q', OUT_M + 0x9000))
            m.mem_write(OUT_C_PTR, struct.pack('<Q', OUT_C))
        else:
            m.mem_write(PARAMS_M, struct.pack('<7Q', WB_IN, WB_IN + 0x14, WB_IN + 0x20, 0, SETTINGS, WB_IN + 0x24, CTX_M))
            m.mem_write(OUT_C_PTR, struct.pack('<2Q', OUT_C, MAKERNOTE_DBG))
        m.mem_write(PARAMS_C + 0x00, struct.pack('<Q', HDR_C))
        m.mem_write(PARAMS_C + 0x08, struct.pack('<Q', RECORD))
        m.mem_write(PARAMS_C + 0x10, struct.pack('<Q', WB_IN + 0x100))
        m.mem_write(PARAMS_C + 0x18, struct.pack('<Q', WB_IN + 0x200))
        m.mem_write(PARAMS_C + 0x20, struct.pack('<Q', DEFAULT_CURVE_LUT))
        m.mem_write(PARAMS_C + 0x28, bytes([0 if live else 1]))
        m.mem_write(PARAMS_C + 0x2C, struct.pack('<I', 1 if live else 0))
        m.mem_write(PARAMS_C + 0x30, struct.pack('<Q', CTX_C))

        # Populate M1/M2 context pointers for direct sub-builder probes as well.
        m.mem_write(CTX_M + 0x00, struct.pack('<Q', WB_IN))
        m.mem_write(CTX_M + 0x08, struct.pack('<Q', WB_IN + 0x14))
        m.mem_write(CTX_M + 0x10, struct.pack('<Q', WB_IN + 0x20))
        m.mem_write(CTX_M + 0x18, struct.pack('<Q', WB_IN + 0x24))
        m.mem_write(CTX_M + 0x38, bytes([0]))
        m.mem_write(CTX_M + 0x40, struct.pack('<Q', SETTINGS))
        m.mem_write(CTX_M + 0x48, struct.pack('<Q', SETTINGS + 0x136))
        m.mem_write(CTX_M + 0x50, struct.pack('<Q', CAL_B))
        m.mem_write(CTX_M + 0x60, struct.pack('<Q', OUT_M + 0x500))
        m.mem_write(CTX_M + 0x70, struct.pack('<Q', OUT_M + 0x50))
        m.mem_write(CTX_M + 0x80, struct.pack('<Q', OUT_M + 0x114))
        m.mem_write(CTX_M + 0x88, struct.pack('<Q', OUT_M + 0x144))
        m.mem_write(CTX_M + 0x90, struct.pack('<Q', OUT_M + 0x144))
        m.mem_write(CTX_M + 0x98, struct.pack('<Q', OUT_M + 0x1D8))
        m.mem_write(CTX_M + 0xA0, struct.pack('<Q', OUT_M + 0x39C))
        m.mem_write(CTX_M + 0xA8, struct.pack('<Q', OUT_M + 0x484))
        m.mem_write(CTX_M + 0xB8, struct.pack('<Q', RECORD))
        m.mem_write(CTX_M + 0x328, struct.pack('<Q', 0x442DC540))
        m.mem_write(CTX_M + 0x448, bytes([1 if live else 0]))

        def hook_memcpy(uc, address, size, user):
            dst = uc.reg_read(regs.UC_ARM64_REG_X0)
            src = uc.reg_read(regs.UC_ARM64_REG_X1)
            n = uc.reg_read(regs.UC_ARM64_REG_X2)
            uc.mem_write(dst, bytes(uc.mem_read(src, n)))
            uc.reg_write(regs.UC_ARM64_REG_PC, uc.reg_read(regs.UC_ARM64_REG_X30))

        def hook_memset(uc, address, size, user):
            dst = uc.reg_read(regs.UC_ARM64_REG_X0)
            val = uc.reg_read(regs.UC_ARM64_REG_X1) & 0xFF
            n = uc.reg_read(regs.UC_ARM64_REG_X2)
            uc.mem_write(dst, bytes([val]) * n)
            uc.reg_write(regs.UC_ARM64_REG_PC, uc.reg_read(regs.UC_ARM64_REG_X30))

        def hook_unmapped(uc, access, addr, size, value, user):
            raise AssertionError(f'Unmapped memory access at pc={uc.reg_read(regs.UC_ARM64_REG_PC):#x} addr={addr:#x}')

        m.hook_add(UC_HOOK_CODE, hook_memcpy, begin=MEMCPY, end=MEMCPY)
        m.hook_add(UC_HOOK_CODE, hook_memset, begin=MEMSET, end=MEMSET)
        m.hook_add(UC_HOOK_MEM_INVALID, hook_unmapped)
        return m

    def _call(self, m, pc, *args, x20=None, check_canaries=False, limit=10_000_000):
        canaries = {i: 0x5150_1234_0000 + i for i in range(19, 30)}
        if check_canaries:
            for i, val in canaries.items():
                m.reg_write(getattr(regs, f'UC_ARM64_REG_X{i}'), val)
        if x20 is not None:
            m.reg_write(regs.UC_ARM64_REG_X20, x20)
            canaries[20] = x20
        for i, val in enumerate(args):
            m.reg_write(getattr(regs, f'UC_ARM64_REG_X{i}'), val)
        m.reg_write(regs.UC_ARM64_REG_SP, STACK)
        m.reg_write(regs.UC_ARM64_REG_X30, STOP)
        m.emu_start(pc, STOP, count=limit)
        self.assertEqual(m.reg_read(regs.UC_ARM64_REG_PC), STOP, f'function {pc:#x} did not return cleanly')
        if check_canaries:
            self.assertEqual(m.reg_read(regs.UC_ARM64_REG_SP), STACK, 'SP not preserved')
            for i, val in canaries.items():
                self.assertEqual(m.reg_read(getattr(regs, f'UC_ARM64_REG_X{i}')), val, f'x{i} not preserved')
        return m.reg_read(regs.UC_ARM64_REG_X0)

    def _map_extra(self, m):
        for at, size in [
            (0xA029C5000, 0xC000),
            (0xA03B6F000, 0x3000),
            (0xA03F40000, 0x20000),
            (0xA03FD9000, 0x2000),
            (0xA04236000, 0x4000),
            (0xA0433F000, 0x2000),
            (HEAP_MSG & ~0xFFF, 0x8000),
            (LIVE_MSG_0 & ~0xFFF, 0x20000),
        ]:
            m.mem_map(at, size)
        m.mem_write(0xA029CFE60, struct.pack('<5I', 1, 2, 3, 4, 1))

    def _build_full_pipeline(self, look, settings_bytes, *, selected, live=False, curve_offsets=None):
        """Execute full compiled M and curve entry wrappers and return (OUT_M, OUT_C, R, M_DBG, C_DBG).

        curve_offsets: the 0x44-byte array the still curve reads at parameters+0x10 (the S pre-builder's
        2x17 offsets at msg+0x14e8); the default fixture array is all zeros."""
        m = self._machine((look,), selected, live=live)
        self._map_extra(m)
        offsets_at = struct.unpack('<Q', m.mem_read(PARAMS_C + 0x10, 8))[0]
        if curve_offsets is not None:
            offsets_at = OUT_M + 0x7000
            m.mem_write(offsets_at, curve_offsets)
            m.mem_write(PARAMS_C + 0x10, struct.pack('<Q', offsets_at))
        m.mem_write(SETTINGS, settings_bytes)
        m.mem_write(OUT_M, bytes(0x600))
        m.mem_write(OUT_C, bytes(0x4000))
        m.mem_write(RECORD, b'\xb9' * 0x86)
        m.mem_write(PREV_RECORD, bytes(0x2C0))
        m.mem_write(NEXT_RECORD, bytes(0x2C0))
        m.mem_write(MAKERNOTE_DBG, b'\x5a' * 0xA00)

        if live:
            aux = OUT_M + 0x3000
            m.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, RECORD))
            m.mem_write(PARAMS_C + 0x28, b'\x01')
            m.mem_write(PARAMS_C + 0x2C, struct.pack('<I', 0))
            self._call(m, self.symbols['z8_photo_lut_live_m_entry'], PARAMS_M, aux,
                       x20=LIVE_CALLER, check_canaries=True)
            r_after_m = bytes(m.mem_read(RECORD, 0x86))
            self.assertEqual(bytes(m.mem_read(SETTINGS, len(settings_bytes))), settings_bytes)
            self._call(m, self.symbols['z8_photo_lut_live_curve_entry'], PARAMS_C, PREV_RECORD, NEXT_RECORD, OUT_C_PTR,
                       check_canaries=True)
            self.assertEqual(bytes(m.mem_read(RECORD, 0x86)), r_after_m)
            self.assertEqual(bytes(m.mem_read(SETTINGS, len(settings_bytes))), settings_bytes)
            return bytes(m.mem_read(OUT_M, 0x600)), bytes(m.mem_read(OUT_C, 0x4000)), r_after_m, b'', b''

        aux = OUT_M + 0x3000
        aux_words = (CAL_B, OUT_M, RECORD, OUT_M + 0x4000, OUT_M + 0x5000, OUT_M + 0x6000, 0, MAKERNOTE_DBG, 0, 0)
        m.mem_write(aux, struct.pack('<10Q', *aux_words))
        self._call(m, self.symbols['z8_photo_lut_still_m_entry'], PARAMS_M, OUT_M + 0x1000, aux, check_canaries=True)
        # Verify aux+0x38 (MAKERNOTE_DBG pointer) and S are restored verbatim after still_m_entry.
        self.assertEqual(struct.unpack('<Q', m.mem_read(aux + 0x38, 8))[0], MAKERNOTE_DBG)
        self.assertEqual(bytes(m.mem_read(SETTINGS, len(settings_bytes))), settings_bytes)
        r_after_m = bytes(m.mem_read(RECORD, 0x86))
        m_dbg = bytes(m.mem_read(MAKERNOTE_DBG + 0x61C, 0x280))

        self._call(m, self.symbols['z8_photo_lut_still_curve_entry'], PARAMS_C, PREV_RECORD, NEXT_RECORD, OUT_C_PTR,
                   check_canaries=True)
        self.assertEqual(struct.unpack('<Q', m.mem_read(PARAMS_C + 0x10, 8))[0], offsets_at)
        self.assertEqual(bytes(m.mem_read(RECORD, 0x86)), r_after_m)
        c_dbg = bytes(m.mem_read(MAKERNOTE_DBG + 0x8A0, 0x86))
        self.assertEqual(c_dbg, r_after_m)
        return bytes(m.mem_read(OUT_M, 0x600)), bytes(m.mem_read(OUT_C, 0x4000)), r_after_m, m_dbg, c_dbg

    def _run_c311_prebuilder(self, m, *, live, pc_code, tone_mode, d2=0x90, f8=0, c0_ext=0,
                             wb=(0x400, 0x400), wb_estimate=(0x400, 0x400), sliders=None, raw_words=None,
                             subject=(0, 0), color_space=0, adl=0, adl_amt=0, s_dst=SETTINGS):
        """Execute genuine C3.11 0x410550d4 PC unpacker + 0x41112da4/0x41112da8 S pre-builder into s_dst.

        wb is the applied R/B pair (S+0x00), wb_estimate the AWB analysis's pair (S+0x04); raw_words
        replace unpacked raw words by offset; subject is the still subject-analysis offset pair (raw+0xc4)."""
        pc_blk, raw_in, wb2 = 0xA05021800, 0xA05022000, 0xA05023000
        out_aux0, out_aux1, out_iso, x2_pre, out_aux2 = 0xA05026000, 0xA05027000, 0xA05028000, 0xA0502A000, 0xA0502B000
        m.mem_write(wb2, struct.pack('<8H', *wb, *wb_estimate, 0x400, 0x400, 0x400, 0x400))
        m.mem_write(0xA03F33838, struct.pack('<2Q', out_aux2 + 0x200, out_aux2 + 0x400))
        m.mem_write(0xA03F33B78, struct.pack('<2Q', out_aux2 + 0x200, out_aux2 + 0x400))

        blk = bytearray(0x200)
        for off in range(0x20, 0x70, 4):
            struct.pack_into('<I', blk, off, 0x80)
        struct.pack_into('<H', blk, 0x110, pc_code)
        if sliders:
            for off, val in sliders.items():
                struct.pack_into('<I', blk, off, val)
        m.mem_write(pc_blk, bytes(blk))
        m.mem_write(raw_in, bytes(0x200))
        self._call(m, 0x410550D4, pc_blk, raw_in, raw_in + 0x3C, raw_in + 0x54)

        raw = bytearray(m.mem_read(raw_in, 0x200))
        for off, val in (raw_words or {}).items():
            struct.pack_into('<I', raw, off, val)
        struct.pack_into('<2h', raw, 0xC4, *subject)
        struct.pack_into('<I', raw, 0xFC, tone_mode)
        struct.pack_into('<H', raw, 0xD2, d2)
        raw[0xF8] = f8
        struct.pack_into('<I', raw, 0x120, color_space)
        raw[0x130] = adl_amt
        struct.pack_into('<I', raw, 0x134, adl)
        struct.pack_into('<b', raw, 0x13C, c0_ext)
        struct.pack_into('<I', raw, 0x140, 1)
        m.mem_write(raw_in, bytes(raw))
        m.mem_write(s_dst, bytes(0x180))

        if live:
            m.mem_write(0xA03F33B50, struct.pack('<5Q', raw_in, wb2, ROM_CAL_DEFAULT, ROM_PC_DEFAULT, 0xA03FD9148))
            m.mem_write(x2_pre, struct.pack('<5Q', out_aux0, out_aux1, out_iso, s_dst, out_aux2))
            self._call(m, 0x41112DA4, 0xA03F33B50, 0xA03F33B78, x2_pre)
        else:
            m.mem_write(0xA03F337F8, struct.pack('<8Q', raw_in, wb2, ROM_CAL_DEFAULT, ROM_PC_DEFAULT,
                                                 DEFAULT_CURVE_LUT, DEFAULT_CURVE_LUT, out_aux2 + 0x600, 0xA0433F500))
            m.mem_write(x2_pre, struct.pack('<6Q', out_aux0, out_aux1, out_iso, s_dst, out_aux2, 0))
            self._call(m, 0x41112DA8, 0xA03F337F8, 0xA03F33838, x2_pre)
        return bytes(m.mem_read(s_dst, 0x180))

    def test_all_picture_controls_produce_bit_identical_mipu_outputs_and_preserve_native_metadata(self):
        t = isp_tables(m1=[1050, -30, 12, -10, 1020, 14, 5, -18, 1040])
        t['cpxs'] = [253, -28, -19, 252, 26, 50] * 32
        look = lib.Look('Split', 17, lib.identity_samples(17), True, b'TITLE "Split"\n', 'split.cube', 'Split', 2,
                        (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), '', 'n-log/bt2020', lib.pack_isp(t),
                        dict(compiler='z8photolut.fit/2', grey=400.0))

        for live in (False, True):
            base_s = _make_settings(PC_PROFILES['neutral_sdr'])
            _, _, off_base_r, off_base_mdbg, off_base_cdbg = self._build_full_pipeline(
                look, base_s, selected=0, live=live)
            base_m, base_c, on_base_r, on_base_mdbg, on_base_cdbg = self._build_full_pipeline(
                look, base_s, selected=1, live=live)
            self.assertEqual(on_base_r, off_base_r, f'live={live} neutral_sdr R differed vs Off')
            if not live:
                self.assertEqual(on_base_mdbg, off_base_mdbg, 'still M debug +0x61c differed vs Off')
                self.assertEqual(on_base_cdbg, off_base_cdbg, 'still curve MakerNote +0x8a0 differed vs Off')
                base_buf = base_c[0x87C:]
                self.assertEqual(struct.unpack_from('<229H', base_buf, 0xDB0), tuple(t['rgb'][:229]))
                self.assertEqual(struct.unpack_from('<229H', base_buf, 0xF7A), tuple(t['rgb'][229:458]))
                self.assertEqual(struct.unpack_from('<229H', base_buf, 0x130E), tuple(t['rgb'][458:687]))

            for name, overrides in PC_PROFILES.items():
                if name == 'neutral_sdr':
                    continue
                with self.subTest(live=live, picture_control=name):
                    sdr_s = _make_settings(overrides)
                    _, _, off_r, off_mdbg, off_cdbg = self._build_full_pipeline(look, sdr_s, selected=0, live=live)
                    got_m, got_c, on_r, on_mdbg, on_cdbg = self._build_full_pipeline(look, sdr_s, selected=1, live=live)
                    self.assertEqual(got_m, base_m, f'OUT_M leaked under {name} (live={live})')
                    self.assertEqual(got_c, base_c, f'OUT_C leaked under {name} (live={live})')
                    # B1 oracle: compare full 0x86-byte R and both MakerNote debug blocks against independent Off run!
                    self.assertEqual(on_r, off_r, f'Restored R differed from independent Off run under {name}')
                    if not live:
                        self.assertEqual(on_mdbg, off_mdbg, f'Still M +0x61c debug leaked N-Log bytes under {name}')
                        self.assertEqual(on_cdbg, off_cdbg, f'Still +0x8a0 MakerNote leaked N-Log bytes under {name}')

    def test_genuine_c311_0x8001_prebuilder_parity_across_iso_shifts_and_extended_low_iso(self):
        exposures = {
            'base_iso400': dict(d2=0x90, f8=0, c0_ext=0, wb=(0x400, 0x400)),
            'extended_low_iso_wb': dict(d2=0x48, f8=0, c0_ext=3, wb=(0x580, 0x420)),
            'shifted_f3_wb': dict(d2=0x98, f8=3, c0_ext=0, wb=(0x400, 0x400)),
            'shifted_f7_wb': dict(d2=0x98, f8=7, c0_ext=0, wb=(0x400, 0x400)),
            'shifted_iso_f8_wb': dict(d2=0x98, f8=8, c0_ext=2, wb=(0x620, 0x400)),
        }
        sdr_arms = {
            'vivid_adl_adobergb': dict(
                pc_code=0x0803,
                sliders={0x20: 0x82, 0x24: 0x90, 0x28: 0x8C, 0x2C: 0x8C, 0x30: 0x88, 0x4C: 0x84},
                color_space=1, adl=3, adl_amt=12,
            ),
            'vivid_no_adl': dict(
                pc_code=0x0803,
                sliders={0x20: 0x82, 0x24: 0x90, 0x28: 0x8C, 0x2C: 0x8C, 0x30: 0x88, 0x4C: 0x84},
                color_space=0, adl=0, adl_amt=0,
            ),
            'monochrome_sepia': dict(
                pc_code=0x0804,
                sliders={0x24: 0x94, 0x28: 0x8E, 0x30: 0x8A, 0x48: 0x83, 0x50: 0x90},
                color_space=0, adl=0, adl_amt=0,
            ),
            'auto_pc': dict(
                pc_code=0x0806,
                sliders={0x24: 0x88},
                color_space=0, adl=0, adl_amt=0,
            ),
            'flexible_color_0x0020': dict(
                pc_code=0x0020,
                sliders={0x24: 0x8C, 0x28: 0x86, 0x2C: 0x84},
                color_space=1, adl=2, adl_amt=12,
            ),
        }
        for live in (False, True):
            for exp_name, exp_kw in exposures.items():
                m_8001 = self._machine((self.stock_look,), 0, live=live)
                self._map_extra(m_8001)
                # The reference's AWB analysis agrees with the applied white balance (VF6).
                s_8001 = self._run_c311_prebuilder(m_8001, live=live, pc_code=0x8001, tone_mode=1,
                                                   wb_estimate=exp_kw['wb'], **exp_kw)
                ref_m, ref_c, _, _, _ = self._build_full_pipeline(self.stock_look, s_8001, selected=0, live=live)

                for arm_name, arm_kw in sdr_arms.items():
                    with self.subTest(live=live, exposure=exp_name, arm=arm_name):
                        m_pre = self._machine((self.stock_look,), 0, live=live)
                        self._map_extra(m_pre)
                        s_sdr = self._run_c311_prebuilder(m_pre, live=live, tone_mode=0, **exp_kw, **arm_kw)
                        _, _, off_r, off_mdbg, off_cdbg = self._build_full_pipeline(
                            self.stock_look, s_sdr, selected=0, live=live)
                        got_m, got_c, on_r, on_mdbg, on_cdbg = self._build_full_pipeline(
                            self.stock_look, s_sdr, selected=1, live=live)
                        self.assertEqual(got_m, ref_m, f'Served OUT_M != genuine 0x8001 ({exp_name}, {arm_name})')
                        self.assertEqual(got_c, ref_c, f'Served OUT_C != genuine 0x8001 ({exp_name}, {arm_name})')
                        self.assertEqual(on_r, off_r)
                        if not live:
                            self.assertEqual(on_mdbg, off_mdbg)
                            self.assertEqual(on_cdbg, off_cdbg)

    def test_camera_picture_controls_and_scene_analysis_do_not_reach_served_still(self):
        # The camera's own still S pre-builder inputs, as its ShotInfo debug block (+0x258) logged them on the
        # 04.08.q1 Phase 0 chart frames (WB Preset 948/731 throughout): raw Picture Control code and low bytes of
        # raw words +0x04..+0x50, the AWB analysis's R/B pair (S+0x04) and the subject offsets (raw+0xc4 ->
        # S+0x15c, and as 2x17 offsets the still curve's parameters+0x10). Camera codes 0x0001/0x02cf/0x064d take
        # the S pre-builder branches at 0x411294c4/0x4112971c that the synthetic 0x08xx codes above never reach.
        def words(code, low):
            return {0: code, **{4 + 4 * i: v for i, v in enumerate(low)}}
        standard = (0x80, 0x8C, 0x88, 0x84, 0x80, 0x80, 0x80, 0x80, 0x80, 0x80) + (0xFF,) * 9
        arms = {
            'standard_l3': dict(raw=words(0x0001, (0xFF,) + standard), estimate=(951, 694), subject=(0, 0)),
            'standard_l1': dict(raw=words(0x0001, (0xFF,) + standard), estimate=(985, 715), subject=(0, -2)),
            'auto_l3': dict(raw=words(0x02CF, (0xFF,) * 7 + (0x80, 0x80) + (0xFF,) * 5 + (0x80,) * 6),
                            estimate=(992, 791), subject=(1, -5)),
            'monochrome_l3': dict(raw=words(0x064D, (0xFF, 0x80, 0x8C, 0x88, 0x84, 0x80, 0x80, 0x80, 0x80,
                                                     0xFF, 0xFF, 0x80, 0x80) + (0xFF,) * 7),
                                  estimate=(940, 696), subject=(0, 0)),
        }
        m_8001 = self._machine((self.stock_look,), 0)
        self._map_extra(m_8001)
        s_8001 = self._run_c311_prebuilder(m_8001, live=False, pc_code=0x8001, tone_mode=1, wb=(948, 731),
                                           wb_estimate=(948, 731))
        ref_m, ref_c, _, _, _ = self._build_full_pipeline(self.stock_look, s_8001, selected=0)
        native = set()
        for name, arm in arms.items():
            with self.subTest(arm=name):
                m_pre = self._machine((self.stock_look,), 0)
                self._map_extra(m_pre)
                s_sdr = self._run_c311_prebuilder(m_pre, live=False, pc_code=0x0001, tone_mode=0, wb=(948, 731),
                                                  wb_estimate=arm['estimate'], raw_words=arm['raw'],
                                                  subject=arm['subject'])
                self.assertEqual(struct.unpack_from('<2h', s_sdr, 0x15C), arm['subject'])
                offsets = struct.pack('<34h', *([arm['subject'][0]] * 17 + [arm['subject'][1]] * 17))
                off_m, off_c, off_r, off_mdbg, off_cdbg = self._build_full_pipeline(
                    self.stock_look, s_sdr, selected=0, curve_offsets=offsets)
                native.add((off_m, off_c))
                got_m, got_c, on_r, on_mdbg, on_cdbg = self._build_full_pipeline(
                    self.stock_look, s_sdr, selected=1, curve_offsets=offsets)
                self.assertEqual(got_m, ref_m, f'Served OUT_M != genuine 0x8001 under {name}')
                self.assertEqual(got_c, ref_c, f'Served OUT_C != genuine 0x8001 under {name}')
                self.assertEqual((on_r, on_mdbg, on_cdbg), (off_r, off_mdbg, off_cdbg))
        self.assertEqual(len(native), len(arms), 'the native builds must differ, or the arms test nothing')

    def test_live_curve_cache_invalidation_4phase_slices_message_rotation_and_return_to_off(self):
        t1 = isp_tables(m1=[1024, 0, 0, 0, 1024, 0, 0, 0, 1024])
        t1['cpxs'] = [250, -20, 15, 255, 8, -12] * 32
        t2 = isp_tables(m1=[980, 20, 0, 0, 1024, 0, 0, 0, 1060])
        t2['rgb'] = [min(32736, v + 320) for v in t2['rgb']]
        t2['nlg'] = [(g + 4) >> 3 for g in t2['rgb'][229:458]]
        t2['cpxs'] = [235, 30, -25, 265, -10, 22] * 32
        look1 = lib.Look('Look1', 17, lib.identity_samples(17), True, b'TITLE "Look1"\n', 'l1.cube', 'Look1', 2,
                         (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), '', 'n-log/bt2020', lib.pack_isp(t1),
                         dict(compiler='z8photolut.fit/2', grey=400.0))
        look2 = lib.Look('Look2', 17, lib.identity_samples(17), True, b'TITLE "Look2"\n', 'l2.cube', 'Look2', 2,
                         (0.0, 0.0, 0.0), (1.0, 1.0, 1.0), '', 'n-log/bt2020', lib.pack_isp(t2),
                         dict(compiler='z8photolut.fit/2', grey=400.0))

        m_pre = self._machine((look1, look2), 0, live=True)
        self._map_extra(m_pre)
        auto_s = self._run_c311_prebuilder(
            m_pre, live=True, pc_code=0x0806, tone_mode=0, sliders={0x24: 0x88}, d2=0x90, f8=0)

        _, expected_off_c, _, _, _ = self._build_full_pipeline(look1, auto_s, selected=0, live=True)
        _, expected_look1_c, _, _, _ = self._build_full_pipeline(look1, auto_s, selected=1, live=True)
        _, expected_look2_c, _, _, _ = self._build_full_pipeline(look2, auto_s, selected=1, live=True)

        m = self._machine((look1, look2), 0, live=True)
        self._map_extra(m)
        layout = self.metadata['runtime_layout']
        calls = []
        for sub_pc in SUB_BUILDERS:
            m.hook_add(UC_HOOK_CODE, lambda uc, pc, sz, u: calls.append(SUB_BUILDERS.index(pc) + 1),
                       begin=sub_pc, end=sub_pc)

        messages = (LIVE_MSG_0, LIVE_MSG_1, HEAP_MSG)
        for msg in messages:
            m.mem_write(msg + 0x10, struct.pack('<Q', LIVE_VIEW))
            m.mem_write(msg + 0x98, auto_s)
        m.mem_write(OUT_C, bytes(0x4000))
        m.mem_write(PREV_RECORD, bytes(0x2C0))
        m.mem_write(NEXT_RECORD, bytes(0x2C0))

        step_idx = 0

        def live_step(selected, gate, phase, *, run_m=True):
            nonlocal step_idx
            msg = messages[step_idx % len(messages)]
            step_idx += 1
            calls.clear()
            desire(m, layout, selected)
            s_addr, r_addr = msg + 0x98, msg + 0x1FE0
            m.mem_write(s_addr, auto_s)
            if run_m:
                m.mem_write(PARAMS_M + 0x00, struct.pack('<Q', WB_IN))
                m.mem_write(PARAMS_M + 0x10, struct.pack('<2Q', s_addr, CTX_M))
                aux = OUT_M + 0x3000
                m.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, r_addr))
                self._call(m, self.symbols['z8_photo_lut_live_m_entry'], PARAMS_M, aux, x20=LIVE_CALLER)
                self.assertEqual(bytes(m.mem_read(s_addr, len(auto_s))), auto_s)
            m.mem_write(PARAMS_C + 0x08, struct.pack('<Q', r_addr))
            m.mem_write(PARAMS_C + 0x28, bytes([gate]))
            m.mem_write(PARAMS_C + 0x2C, struct.pack('<I', phase))
            r_before_c = bytes(m.mem_read(r_addr, 0x86))
            self._call(m, self.symbols['z8_photo_lut_live_curve_entry'], PARAMS_C, PREV_RECORD, NEXT_RECORD, OUT_C_PTR)
            self.assertEqual(m.mem_read(PARAMS_C + 0x28, 1)[0], gate)
            self.assertEqual(struct.unpack('<I', m.mem_read(PARAMS_C + 0x2C, 4))[0], phase)
            self.assertEqual(bytes(m.mem_read(r_addr, 0x86)), r_before_c)
            m.mem_write(PREV_RECORD, bytes(m.mem_read(NEXT_RECORD, 0x2C0)))
            return list(calls), bytes(m.mem_read(OUT_C, 0x4000))

        # 1. Initial native Off build before any look is selected.
        ran, out0 = live_step(0, 1, 0)
        self.assertEqual(ran, [1, 2, 3, 4])
        self.assertEqual(out0[:0x3C64], expected_off_c[:0x3C64])

        # 2. Off -> Look 1 on phase 1: must run all 4 sub-builders atomically and match Look 1.
        ran, out1 = live_step(1, 0, 1)
        self.assertEqual(ran, [1, 2, 3, 4])
        self.assertEqual(out1, expected_look1_c)

        # 3. Steady-state Look 1 across phases 2, 3, 4 with message rotation: single slice, zero dirty flags!
        for ph in (2, 3, 4):
            ran, out_steady = live_step(1, 0, ph)
            self.assertEqual(ran, [ph])
            self.assertEqual(out_steady[0x3C64:0x3C92], bytes(0x2E), f'Spurious steady-state cache miss on phase {ph}')
            self.assertEqual(out_steady[:0x3C64], expected_look1_c[:0x3C64])

        # 4. Look 1 -> Look 2 on phase 1: all 4 sub-builders run, matching fresh Look 2 across all 0x4000 bytes.
        ran, out2 = live_step(2, 0, 1)
        self.assertEqual(ran, [1, 2, 3, 4])
        self.assertEqual(out2, expected_look2_c)

        # 5. Look 2 -> Look 1 on phase 3, then Look 1 -> Off on phase 2: all 0x4000 bytes match initial Off!
        ran, out1_again = live_step(1, 0, 3)
        self.assertEqual(ran, [1, 2, 3, 4])
        self.assertEqual(out1_again, expected_look1_c)

        ran, out_off = live_step(0, 0, 2)
        self.assertEqual(ran, [1, 2, 3, 4])
        self.assertEqual(out_off, out0, 'Return to Off did not match initial native Off across all 0x4000 bytes')

        # 6. Curve-only Look 1 -> Off (live_curve runs before live_m on the same message!), followed by steady frames.
        live_step(1, 0, 1)
        step_idx -= 1  # reuse the message whose R was just restored by live_m_entry
        ran_co, out_off_co = live_step(0, 0, 4, run_m=False)
        self.assertEqual(ran_co, [1, 2, 3, 4])
        self.assertEqual(out_off_co, out0, 'Curve-only Look -> Off corrupted OUT_C')
        for ph in (1, 2, 3, 4):
            _, out_after = live_step(0, 0, ph)
            self.assertEqual(out_after[:0x3C64], out0[:0x3C64])

    def test_live_history_matches_off_when_builds_skip_local_contrast(self):
        # 0x4112bc90 leaves ctx_m+0x39a..0x3a1 (R+0x7e..0x85) from the previous build when live S+0xd7 and
        # S+0xd8 are both 0. Over a sequence without any reset, a served camera must keep exactly the native
        # history of one that never served (restored R and ctx_m), match genuine 0x8001 output, and replay
        # each previous update curve-only with the effective R its full served build used.
        def ret_zero(uc, address, size, user):
            uc.reg_write(regs.UC_ARM64_REG_X0, 0)
            uc.reg_write(regs.UC_ARM64_REG_PC, uc.reg_read(regs.UC_ARM64_REG_X30))

        def machine(selected):
            m = self._machine((self.stock_look,), selected, live=True)
            self._map_extra(m)
            for helper in (0x40E42678, 0x410544B8):
                m.hook_add(UC_HOOK_CODE, ret_zero, begin=helper, end=helper)
            m.effective = []
            m.hook_add(UC_HOOK_CODE, lambda uc, a, sz, u: m.effective.append(bytes(uc.mem_read(
                struct.unpack('<Q', uc.mem_read(uc.reg_read(regs.UC_ARM64_REG_X0) + 0x98, 8))[0], 0x86))),
                begin=0x4111A160, end=0x4111A160)
            return m

        pre, off, nat, srv = machine(0), machine(0), machine(0), machine(1)
        aux, ctx = OUT_M + 0x3000, LIVE_CTX_M + 0x39A

        def settings(pc, tone, d2, f8, adl, d7, d8, e5):
            s = bytearray(self._run_c311_prebuilder(
                pre, live=True, pc_code=pc, tone_mode=tone, d2=d2, f8=f8, wb=(0x550, 0x400),
                sliders=None if tone else {0x24: 0x88, 0x28: 0x78, 0x30: 0x88}, color_space=0 if tone else 1,
                adl=0 if tone else adl, adl_amt=0 if tone or not adl else 12, s_dst=SETTINGS))
            s[0xD7], s[0xD8], s[0xE5] = d7, d8, e5
            return bytes(s)

        def build(m, s, served):
            m.mem_write(LIVE_MSG_1 + 0x98, s)
            m.mem_write(PARAMS_M, struct.pack('<Q', WB_IN))
            m.mem_write(PARAMS_M + 0x10, struct.pack('<2Q', LIVE_MSG_1 + 0x98, LIVE_CTX_M))
            m.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, LIVE_MSG_1 + 0x1FE0))
            m.mem_write(OUT_M, bytes(0x600))
            m.mem_write(OUT_C, bytes(0x4000))
            self._call(m, self.symbols['z8_photo_lut_live_m_entry'] if served else 0x41112DC0, PARAMS_M, aux,
                       x20=LIVE_CALLER)
            r = bytes(m.mem_read(LIVE_MSG_1 + 0x1FE0, 0x86))
            m.mem_write(PARAMS_C + 0x08, struct.pack('<Q', LIVE_MSG_1 + 0x1FE0))
            m.mem_write(PARAMS_C + 0x28, b'\x01')
            m.mem_write(PARAMS_C + 0x2C, struct.pack('<I', 0))
            self._call(m, self.symbols['z8_photo_lut_live_curve_entry'] if served else 0x41112DD0,
                       PARAMS_C, PREV_RECORD, NEXT_RECORD, OUT_C_PTR)
            return (bytes(m.mem_read(OUT_M, 0x600)), bytes(m.mem_read(OUT_C, 0x4000)), r,
                    bytes(m.mem_read(ctx, 8)), m.effective[-1])

        sequence = [  # (pc, d2, f8, adl, d7, d8, e5): local contrast written, skipped, written, skipped twice...
            (0x0803, 0x98, 7, 3, 1, 0, 3), (0x0806, 0x160, 0, 0, 0, 0, 1), (0x0020, 0x48, 15, 2, 0, 1, 7),
            (0x0804, 0xF8, 3, 0, 0, 0, 4), (0x02CF, 0x210, 19, 5, 0, 0, 0), (0x0801, 0x90, 0, 0, 1, 1, 6),
        ]
        previous = None
        for step, (pc, d2, f8, adl, d7, d8, e5) in enumerate(sequence):
            with self.subTest(step=step, pc=hex(pc), d7=d7, d8=d8):
                s_sdr = settings(pc, 0, d2, f8, adl, d7, d8, e5)
                _, _, off_r, off_ctx, _ = build(off, s_sdr, False)
                nat_m, nat_c, _, _, _ = build(nat, settings(0x8001, 1, d2, f8, 0, d7, d8, e5), False)
                srv_m, srv_c, srv_r, srv_ctx, srv_eff = build(srv, s_sdr, True)
                self.assertEqual((srv_m, srv_c), (nat_m, nat_c), 'served build differs from genuine 0x8001')
                self.assertEqual(srv_r, off_r, 'restored R differs from a camera that never served')
                self.assertEqual(srv_ctx, off_ctx, 'ctx_m+0x39a..0x3a1 kept N-Log history')
                if previous:
                    msg_s, msg_r, msg_eff = previous
                    srv.mem_write(LIVE_MSG_0 + 0x10, struct.pack('<Q', LIVE_VIEW))
                    srv.mem_write(LIVE_MSG_0 + 0x98, msg_s)
                    srv.mem_write(LIVE_MSG_0 + 0x1FE0, msg_r)
                    srv.mem_write(LIVE_MSG_0 + 0x20E0, bytes(0x4000))
                    srv.mem_write(LIVE_VIEW + 0x9E0, struct.pack('<Q', OUT_M + 0x9000))
                    srv.mem_write(OUT_M + 0x9500, struct.pack('<Q', WB_IN + 0xC0))
                    srv.mem_write(LIVE_VIEW + 0x10, struct.pack('<I', 6))
                    srv.mem_write(0xA03B6FF3C, struct.pack('<I', 0))
                    srv.mem_write(0xA03B6F17C, struct.pack('<I', 0))
                    srv.mem_write(0xA03B6F034, b'\x00')
                    self._call(srv, 0x40E93724, LIVE_MSG_0)
                    self.assertEqual(srv.effective[-1], msg_eff, 'curve-only replay used another effective R')
                    self.assertEqual(bytes(srv.mem_read(LIVE_MSG_0 + 0x1FE0, 0x86)), msg_r)
                previous = (s_sdr, srv_r, srv_eff)

    def test_curve_only_address_independence_changed_inputs_and_movie_mode_transition(self):
        look = isp_look('CurveOnly', m1=[990, 18, -6, 4, 1024, 0, 0, -10, 1050])
        m = self._machine((look,), 1, live=True)
        self._map_extra(m)

        # Stub the two unrelated native helper calls inside 0x40e93724 / 0x41052d28 to return 0 cleanly.
        def ret_zero(uc, address, size, user):
            uc.reg_write(regs.UC_ARM64_REG_X0, 0)
            uc.reg_write(regs.UC_ARM64_REG_PC, uc.reg_read(regs.UC_ARM64_REG_X30))

        for helper in (0x40E42678, 0x410544B8):
            m.hook_add(UC_HOOK_CODE, ret_zero, begin=helper, end=helper)

        observed_r = []

        def observe_curve_r(uc, address, size, user):
            r_ptr = struct.unpack('<Q', uc.mem_read(uc.reg_read(regs.UC_ARM64_REG_X0) + 0x98, 8))[0]
            observed_r.append(bytes(uc.mem_read(r_ptr, 0x86)))

        m.hook_add(UC_HOOK_CODE, observe_curve_r, begin=0x4111A160, end=0x4111A160)

        auto_s = self._run_c311_prebuilder(
            m, live=True, pc_code=0x0806, tone_mode=0, sliders={0x24: 0x88}, d2=0x90, f8=0)
        aux = OUT_M + 0x3000
        m.mem_write(PARAMS_M + 0x00, struct.pack('<Q', WB_IN))
        m.mem_write(PARAMS_M + 0x10, struct.pack('<2Q', SETTINGS, CTX_M))
        m.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, RECORD))
        self._call(m, self.symbols['z8_photo_lut_live_m_entry'], PARAMS_M, aux, x20=LIVE_CALLER)
        r_sdr = bytes(m.mem_read(RECORD, 0x86))

        # --- B2a: Curve-only copied R at a different address produces bit-identical R and OUT_C ---
        outputs = []
        observed_r.clear()
        for r_addr in (RECORD, RECORD + 0x200):
            m.mem_write(r_addr, r_sdr)
            m.mem_write(PARAMS_C + 0x08, struct.pack('<Q', r_addr))
            m.mem_write(PARAMS_C + 0x28, b'\x01')
            m.mem_write(PARAMS_C + 0x2C, struct.pack('<I', 0))
            m.mem_write(OUT_C, bytes(0x4000))
            self._call(m, self.symbols['z8_photo_lut_live_curve_entry'], PARAMS_C, PREV_RECORD, NEXT_RECORD, OUT_C_PTR)
            outputs.append(bytes(m.mem_read(OUT_C, 0x4000)))
            self.assertEqual(bytes(m.mem_read(r_addr, 0x86)), r_sdr)
        self.assertEqual(observed_r[0], observed_r[1], 'Curve-only R depended on record address')
        self.assertEqual(outputs[0], outputs[1], 'Curve-only OUT_C differed when R moved to another address')

        # --- B2b: Curve-only via real dispatcher 0x40e93724 across (f8=0,3,7,8) x (adl=0,3) & sharpening ---
        for f8_val in (0, 3, 7, 8):
            for adl_val in (0, 3):
                with self.subTest(curve_only_f8=f8_val, curve_only_adl=adl_val):
                    m_gt = self._machine((look,), 1, live=True)
                    self._map_extra(m_gt)
                    for helper in (0x40E42678, 0x410544B8):
                        m_gt.hook_add(UC_HOOK_CODE, ret_zero, begin=helper, end=helper)
                    changed_s = self._run_c311_prebuilder(
                        m_gt, live=True, pc_code=0x0803, tone_mode=0,
                        sliders={0x24: 0x94, 0x28: 0x90, 0x2C: 0x8E, 0x30: 0x88},
                        d2=0x98, f8=f8_val, adl=adl_val, adl_amt=12 if adl_val else 0,
                        wb=(0x580, 0x400), s_dst=LIVE_MSG_1 + 0x98,
                    )
                    m_gt.mem_write(LIVE_PARAMS_M + 0x00, struct.pack('<Q', WB_IN))
                    m_gt.mem_write(LIVE_PARAMS_M + 0x10, struct.pack('<2Q', LIVE_MSG_1 + 0x98, LIVE_CTX_M))
                    m_gt.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, LIVE_MSG_1 + 0x1FE0))
                    self._call(m_gt, self.symbols['z8_photo_lut_live_m_entry'], LIVE_PARAMS_M, aux, x20=LIVE_CALLER)
                    changed_r_sdr = bytes(m_gt.mem_read(LIVE_MSG_1 + 0x1FE0, 0x86))
                    for mach in (m_gt, m):
                        mach.mem_write(0xA03B6FF3C, struct.pack('<I', 0))
                        mach.mem_write(0xA03B6F17C, struct.pack('<I', 0))
                        mach.mem_write(0xA03B6F034, b'\x00')
                        mach.mem_write(LIVE_MSG_1 + 0x10, struct.pack('<Q', LIVE_VIEW))
                        mach.mem_write(LIVE_MSG_1 + 0x98, changed_s)
                        mach.mem_write(LIVE_MSG_1 + 0x1FE0, changed_r_sdr)
                        mach.mem_write(LIVE_MSG_1 + 0x20E0, bytes(0x4000))
                        mach.mem_write(LIVE_VIEW + 0x9E0, struct.pack('<Q', OUT_M + 0x9000))
                        mach.mem_write(OUT_M + 0x9000 + 0x500, struct.pack('<Q', WB_IN + 0xC0))
                        mach.mem_write(LIVE_VIEW + 0x10, struct.pack('<I', 6))
                    observed_gt_r = []
                    m_gt.hook_add(
                        UC_HOOK_CODE,
                        lambda uc, a, sz, u: observed_gt_r.append(
                            bytes(uc.mem_read(struct.unpack('<Q', uc.mem_read(uc.reg_read(regs.UC_ARM64_REG_X0) + 0x98, 8))[0], 0x86))),
                        begin=0x4111A160, end=0x4111A160,
                    )
                    self._call(m_gt, 0x40E93724, LIVE_MSG_1)
                    expected_changed_out_c = bytes(m_gt.mem_read(LIVE_MSG_1 + 0x20E0, 0x4000))

                    # Run ONLY 0x40e93724 on `m` (whose last M build was auto_s at ISO 400!) with LIVE_MSG_1.
                    observed_r.clear()
                    self._call(m, 0x40E93724, LIVE_MSG_1)
                    self.assertEqual(observed_r[-1], observed_gt_r[-1])
                    self.assertEqual(bytes(m.mem_read(LIVE_MSG_1 + 0x1FE0, 0x86)), changed_r_sdr)
                    self.assertEqual(bytes(m.mem_read(LIVE_MSG_1 + 0x20E0, 0x4000)), expected_changed_out_c)

        # --- B2c: High-ISO curve-only scheduled phase-2 cache path (nlog_iso >= 49 -> R+0x7c > 0) ---
        m_hi_ref = self._machine((look,), 1, live=True)
        m_hi_rep = self._machine((look,), 1, live=True)
        for mach in (m_hi_ref, m_hi_rep):
            self._map_extra(mach)
            for helper in (0x40E42678, 0x410544B8):
                mach.hook_add(UC_HOOK_CODE, ret_zero, begin=helper, end=helper)
            mach.mem_write(LIVE_MSG_1 + 0x10, struct.pack('<Q', LIVE_VIEW))
            mach.mem_write(LIVE_VIEW + 0x9E0, struct.pack('<Q', OUT_M + 0x9000))
            mach.mem_write(OUT_M + 0x9500, struct.pack('<Q', WB_IN + 0xC0))
            mach.mem_write(LIVE_VIEW + 0x10, struct.pack('<I', 6))
        high_s = self._run_c311_prebuilder(
            m_hi_ref, live=True, pc_code=0x0803, tone_mode=0, d2=0xF8, f8=7,
            wb=(0x580, 0x420), s_dst=LIVE_MSG_1 + 0x98,
        )
        for mach in (m_hi_ref, m_hi_rep):
            mach.mem_write(LIVE_MSG_1 + 0x98, high_s)
            mach.mem_write(LIVE_PARAMS_M, struct.pack('<4Q', WB_IN, 0, LIVE_MSG_1 + 0x98, LIVE_CTX_M))
            mach.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, LIVE_MSG_1 + 0x1FE0))
            self._call(mach, self.symbols['z8_photo_lut_live_m_entry'], LIVE_PARAMS_M, aux, x20=LIVE_CALLER)
            high_r = bytes(mach.mem_read(LIVE_MSG_1 + 0x1FE0, 0x86))
            mach.mem_write(0xA03B6FF3C, struct.pack('<I', 0))
            mach.mem_write(0xA03B6F17C, struct.pack('<I', 0))
            mach.mem_write(0xA03B6F034, b'\x00')
            mach.mem_write(LIVE_MSG_1 + 0x20E0, bytes(0x4000))
            self._call(mach, 0x40E93724, LIVE_MSG_1)
        # Overwrite m_hi_rep's saved M snapshot with a lower-ISO Auto M build, then dispatch scheduled phase 2!
        low_s = self._run_c311_prebuilder(
            m_hi_rep, live=True, pc_code=0x0806, tone_mode=0, d2=0x90, f8=0, s_dst=LIVE_MSG_0 + 0x98)
        m_hi_rep.mem_write(LIVE_PARAMS_M, struct.pack('<4Q', WB_IN, 0, LIVE_MSG_0 + 0x98, LIVE_CTX_M))
        m_hi_rep.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, LIVE_MSG_0 + 0x1FE0))
        self._call(m_hi_rep, self.symbols['z8_photo_lut_live_m_entry'], LIVE_PARAMS_M, aux, x20=LIVE_CALLER)
        for mach in (m_hi_ref, m_hi_rep):
            slot = struct.unpack('<I', mach.mem_read(0xA03B6FF3C, 4))[0]
            mach.mem_write(0xA03B6F17C + 0x2C0 * slot, struct.pack('<I', 2))
            mach.mem_write(0xA03B6F034, b'\x01')
            mach.mem_write(LIVE_MSG_1 + 0x98, high_s)
            mach.mem_write(LIVE_MSG_1 + 0x1FE0, high_r)
            self._call(mach, 0x40E93724, LIVE_MSG_1)
        ref_hi_c = bytes(m_hi_ref.mem_read(LIVE_MSG_1 + 0x20E0, 0x4000))
        rep_hi_c = bytes(m_hi_rep.mem_read(LIVE_MSG_1 + 0x20E0, 0x4000))
        self.assertEqual(rep_hi_c, ref_hi_c, 'High-ISO scheduled phase-2 curve-only path mismatched R+0x7c cache')
        self.assertEqual(rep_hi_c[0x3C64:0x3C92], bytes(0x2E))

        # --- B2d: Flexible Color (0x0020, S+0x48..0x73) + S+0x74/0x78 + d7=1,e5=3 (R+0x72=3, R+0x7e/0x82=0x0400) ---
        flex_s = bytearray(self._run_c311_prebuilder(
            m_hi_ref, live=True, pc_code=0x0020, tone_mode=0, d2=0x160, f8=15,
            wb=(0x550, 0x400), adl=3, adl_amt=12, s_dst=LIVE_MSG_1 + 0x98,
        ))
        flex_s[0xD7] = 1
        flex_s[0xD8] = 0
        flex_s[0xE5] = 3
        struct.pack_into('<2I', flex_s, 0x74, 0x84, 0x7C)
        flex_s = bytes(flex_s)
        for mach in (m_hi_ref, m_hi_rep):
            mach.mem_write(LIVE_MSG_1 + 0x98, flex_s)
            mach.mem_write(LIVE_PARAMS_M, struct.pack('<4Q', WB_IN, 0, LIVE_MSG_1 + 0x98, LIVE_CTX_M))
            mach.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, LIVE_MSG_1 + 0x1FE0))
            self._call(mach, self.symbols['z8_photo_lut_live_m_entry'], LIVE_PARAMS_M, aux, x20=LIVE_CALLER)
            flex_r = bytes(mach.mem_read(LIVE_MSG_1 + 0x1FE0, 0x86))
            mach.mem_write(0xA03B6FF3C, struct.pack('<I', 0))
            mach.mem_write(0xA03B6F17C, struct.pack('<I', 0))
            mach.mem_write(0xA03B6F034, b'\x00')
            mach.mem_write(LIVE_MSG_1 + 0x20E0, bytes(0x4000))
            self._call(mach, 0x40E93724, LIVE_MSG_1)
        # Overwrite m_hi_rep's M snapshot with d7=0, e5=0 Auto PC, then test full rebuild + scheduled phases 3 & 4!
        stale_d7_0 = bytearray(low_s)
        stale_d7_0[0xD7] = 0
        stale_d7_0[0xE5] = 0
        m_hi_rep.mem_write(LIVE_MSG_0 + 0x98, bytes(stale_d7_0))
        m_hi_rep.mem_write(LIVE_PARAMS_M, struct.pack('<4Q', WB_IN, 0, LIVE_MSG_0 + 0x98, LIVE_CTX_M))
        m_hi_rep.mem_write(aux, struct.pack('<3Q', CAL_B, OUT_M, LIVE_MSG_0 + 0x1FE0))
        self._call(m_hi_rep, self.symbols['z8_photo_lut_live_m_entry'], LIVE_PARAMS_M, aux, x20=LIVE_CALLER)
        for ph in (0, 3, 4):
            for mach in (m_hi_ref, m_hi_rep):
                slot = struct.unpack('<I', mach.mem_read(0xA03B6FF3C, 4))[0]
                mach.mem_write(0xA03B6F17C + 0x2C0 * slot, struct.pack('<I', ph))
                mach.mem_write(0xA03B6F034, bytes([0 if ph == 0 else 1]))
                if ph == 0:
                    mach.mem_write(LIVE_MSG_1 + 0x20E0, bytes(0x4000))
                mach.mem_write(LIVE_MSG_1 + 0x98, flex_s)
                mach.mem_write(LIVE_MSG_1 + 0x1FE0, flex_r)
                self._call(mach, 0x40E93724, LIVE_MSG_1)
            ref_flex_c = bytes(m_hi_ref.mem_read(LIVE_MSG_1 + 0x20E0, 0x4000))
            rep_flex_c = bytes(m_hi_rep.mem_read(LIVE_MSG_1 + 0x20E0, 0x4000))
            self.assertEqual(rep_flex_c, ref_flex_c, f'Flexible Color / d7=1,e5=3 curve-only phase {ph} mismatched')
            if ph != 0:
                self.assertEqual(rep_flex_c[0x3C64:0x3C92], bytes(0x2E))

        # --- B3: Switching view to SDR movie mode 7 without live_m returns to native on first curve-only frame ---
        m_movie_ref = self._machine((look,), 0, live=True)
        self._map_extra(m_movie_ref)
        m_movie_ref.hook_add(UC_HOOK_CODE, ret_zero, begin=0x40E42678, end=0x40E42678)
        m_movie_ref.hook_add(UC_HOOK_CODE, ret_zero, begin=0x410544B8, end=0x410544B8)
        m_movie_ref.mem_write(0xA03B6F17C, struct.pack('<I', 0))
        m_movie_ref.mem_write(0xA03B6F034, b'\x00')
        m_movie_ref.mem_write(LIVE_MSG_1 + 0x10, struct.pack('<Q', LIVE_VIEW))
        m_movie_ref.mem_write(LIVE_MSG_1 + 0x98, changed_s)
        m_movie_ref.mem_write(LIVE_MSG_1 + 0x1FE0, changed_r_sdr)
        m_movie_ref.mem_write(LIVE_MSG_1 + 0x20E0, bytes(0x4000))
        m_movie_ref.mem_write(LIVE_VIEW + 0x9E0, struct.pack('<Q', OUT_M + 0x9000))
        m_movie_ref.mem_write(OUT_M + 0x9000 + 0x500, struct.pack('<Q', WB_IN + 0xC0))
        m_movie_ref.mem_write(LIVE_VIEW + 0x10, struct.pack('<I', 7))
        self._call(m_movie_ref, 0x40E93724, LIVE_MSG_1)
        expected_movie_sdr_out_c = bytes(m_movie_ref.mem_read(LIVE_MSG_1 + 0x20E0, 0x4000))

        # On `m` (where photo lane 1 is currently active and curve_active == 1!), set steady-state phase 2
        # (`[0xA03B6F17C] = 2`, `[0xA03B6F034] = 1` -> gate=0, phase=2) and switch LIVE_VIEW mode 6 -> 7!
        m.mem_write(0xA03B6F17C, struct.pack('<I', 2))
        m.mem_write(0xA03B6F034, b'\x01')
        m.mem_write(LIVE_VIEW + 0x10, struct.pack('<I', 7))
        observed_r.clear()
        self._call(m, 0x40E93724, LIVE_MSG_1)
        self.assertEqual(observed_r[-1][0x31], 0, 'Movie mode 7 curve-only frame leaked photo N-Log tone=1')
        self.assertEqual(struct.unpack('<Q', m.mem_read(PROVIDER + 0x38 + 0x08, 8))[0], 0)
        got_movie_out_c = bytes(m.mem_read(LIVE_MSG_1 + 0x20E0, 0x4000))
        self.assertEqual(got_movie_out_c[:0x3C64], expected_movie_sdr_out_c[:0x3C64],
                         'Movie mode 7 curve-only transition did not rebuild all 4 slices to native movie SDR')
        self.assertTrue(any(got_movie_out_c[0x3C64:0x3C92]),
                        'Movie mode 7 transition from N-Log must flag MIPU curve DMA dirty bits')


if __name__ == '__main__':
    unittest.main()
