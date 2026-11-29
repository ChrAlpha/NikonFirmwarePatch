"""Each of a Log look's three RGB curves reaches its own MIPU R2yLut1 channel in pinned C3.11 code.

Opt in with Z8_PHOTO_LUT_ROM=/path/to/z8-main-payload.bi; the proprietary ROM is not a fixture in this
repository. Unicorn executes, unchanged, the three steps between the table the lane hooks serve and the
MIPU's curve RAM (only the builder's memcpy, 0x4127a900, is replaced by an exact copy):
  0x4111a50c..0x4111a6a0  the curve build's Log arm from the RGB hook's resume point: x8 = the served table,
                          x9 = the record tone (1, as a served build sets it), three 229-entry curves copied
                          into both banks of the build buffer x24
  0x40e84434              the MIPU parameter setup (called at 0x40e828c4 with that buffer): its per-bank,
                          per-channel curve pointers at +0x458..+0x480
  0x40ca01d0..0x40ca0260  ImpMipuStart's six SetRamR2yLut1Table(device, bank, channel, curve) calls
Native N-Log stores three identical curves, so only distinct curves show that no channel is swapped or
shared; physical rendering is checked by tools/check_photo_lut_log.py.
"""
import hashlib
import os
from pathlib import Path
import struct
import unittest

try:
    from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
    from unicorn import arm64_const as regs
except ImportError:
    Uc = None

from photo_lut_fixtures import isp_tables
from z8photolut import library as lib
from z8photolut.patcher import BASE

ROM_SHA256 = '2b43a31c9de838f84b12416de4348a7004e65be07f853ec56ec2b10f3a8e3853'
MEMCPY = 0x4127a900
RAM = 0xA20000000
TABLE, BUFFER, PARAMETERS, DEVICE, MIPU, STACK, STOP = (RAM+off for off in (
    0x0, 0x10000, 0x20000, 0x30000, 0x40000, 0xF0000, 0xFF000))
# SetRamR2yLut1Table's MIPU RAM per (bank, channel): 114 words of two 15-bit entries, then the last entry.
CURVE_RAM = {(0, 0): (0x4210, 0x43d8), (1, 0): (0x43dc, 0x45a4), (0, 1): (0x45b0, 0x4778),
             (1, 1): (0x477c, 0x4944), (0, 2): (0x4950, 0x4b18), (1, 2): (0x4b1c, 0x4ce4)}


@unittest.skipIf(Uc is None, 'Unicorn is required for the native curve checks')
class NativeCurveChannelTests(unittest.TestCase):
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

    def machine(self, isp):
        m = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        m.mem_map(BASE, (len(self.rom)+4095) & ~4095)
        m.mem_write(BASE, self.rom)
        m.mem_map(RAM, 0x100000)
        m.mem_write(TABLE, isp)
        m.mem_write(DEVICE+8, struct.pack('<Q', MIPU))

        def memcpy(uc, address, size, user):
            x0, x1, x2 = (uc.reg_read(getattr(regs, f'UC_ARM64_REG_X{i}')) for i in range(3))
            uc.mem_write(x0, bytes(uc.mem_read(x1, x2)))
            uc.reg_write(regs.UC_ARM64_REG_PC, uc.reg_read(regs.UC_ARM64_REG_X30))
        m.hook_add(UC_HOOK_CODE, memcpy, begin=MEMCPY, end=MEMCPY)
        return m

    def execute(self, m, start, end, **registers):
        m.reg_write(regs.UC_ARM64_REG_SP, STACK)
        m.reg_write(regs.UC_ARM64_REG_X30, STOP)
        for name, value in registers.items():
            m.reg_write(getattr(regs, f'UC_ARM64_REG_{name.upper()}'), value)
        m.emu_start(start, end, count=100000)
        self.assertEqual(m.reg_read(regs.UC_ARM64_REG_PC), end)

    def mipu_curve(self, m, bank, channel):
        words, last = CURVE_RAM[bank, channel]
        packed = struct.unpack('<114I', bytes(m.mem_read(MIPU+words, 0x1c8)))
        tail = struct.unpack('<I', bytes(m.mem_read(MIPU+last, 4)))[0]
        return tuple(v for w in packed for v in (w & 0x7fff, w >> 16 & 0x7fff))+(tail & 0x7fff,)

    def test_each_card_curve_reaches_its_own_channel_in_both_banks(self):
        tables = isp_tables()
        isp = lib.pack_isp(tables)
        curves = [tuple(tables['rgb'][c*229:(c+1)*229]) for c in range(3)]
        self.assertEqual(len(set(curves)), 3)
        m = self.machine(isp)
        self.execute(m, 0x4111a50c, 0x4111a6a0, x8=TABLE, x9=1, x24=BUFFER)
        self.execute(m, 0x40e84434, STOP, x0=BUFFER, x1=PARAMETERS)
        self.execute(m, 0x40ca01d0, 0x40ca0260, x19=PARAMETERS, x21=DEVICE)
        for bank in (0, 1):
            for channel in range(3):
                self.assertEqual(self.mipu_curve(m, bank, channel), curves[channel], (bank, channel))


if __name__ == '__main__':
    unittest.main()
