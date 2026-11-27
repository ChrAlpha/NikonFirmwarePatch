#!/usr/bin/env python3
"""Execute photo LUT's photo-menu refresh dispatcher in Unicorn; no firmware or compiler (needs unicorn).

The dispatcher (callback data 0x4bf1690) calls the previous refresh owner, the stock 0x405d9808 or with
still-photo-tools pixel shift's psm_photo_refresh, then the photo LUT row, and returns the first result."""
import json
from pathlib import Path
import struct
import sys
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM, UC_HOOK_CODE
import unicorn.arm64_const as regs
from z8patch.compiled import load
from z8photolut.patcher import CODE, COLOUR_SITES, STOCK_REFRESH, fallbacks

REG = [getattr(regs, f'UC_ARM64_REG_X{i}') for i in range(31)]
RETURN, STACK = 0x50000200, 0x51008000


class PhotoMenuRefreshTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw, profile = load('photo-lut')
        cls.entries = {k: int(v['va'], 16) for k, v in profile['symbols'].items() if not k.startswith('$')}
        # Pixel shift's refresh entry from its reviewed record (its C unit need not be built here).
        units = json.loads((ROOT/'resources/compiled.json').read_text())['units']
        cls.psm = int(units['pixelshift']['symbols']['psm_photo_refresh']['va'], 16)

    def machine(self, previous):
        code, owners = fallbacks(self.raw, self.entries, {hook: None for *_, hook in COLOUR_SITES}, previous)
        self.assertEqual(owners, {} if previous == STOCK_REFRESH else {'z8_photo_lut_menu_refresh_base': hex(previous)})
        row = self.entries['z8_photo_lut_row_refresh']
        m = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        m.mem_map(CODE, 0x18000)
        m.mem_write(CODE, code)
        m.mem_write(row, bytes.fromhex('c0035fd6'))       # ret: the row refresh is observed, not run
        for page in {previous & ~0xFFF, RETURN & ~0xFFF}:
            m.mem_map(page, 0x1000)
        for at in (previous, RETURN):
            m.mem_write(at, bytes.fromhex('c0035fd6'))
        m.mem_map(STACK-0x8000, 0x10000)
        calls = []

        def callback(uc, address, size, user):
            # Callees follow the AAPCS64: x0..x18 are theirs to clobber.
            calls.append((address, uc.reg_read(REG[0])))
            for i in range(19):
                uc.reg_write(REG[i], 0xdead0000+i)
            uc.reg_write(REG[0], 0x2a if address == previous else 0x99)
        for at in (previous, row):
            m.hook_add(UC_HOOK_CODE, callback, begin=at, end=at)
        return m, calls, row

    def test_previous_refresh_then_photo_lut_row_with_the_previous_result(self):
        for previous in (STOCK_REFRESH, self.psm):
            for page in (0xa03002000, 0):
                with self.subTest(previous=hex(previous), page=page):
                    m, calls, row = self.machine(previous)
                    values = {i: 0x1111_0000_0000+i for i in range(31)}
                    values[0], values[30] = page, RETURN
                    for i, value in values.items():
                        m.reg_write(REG[i], value)
                    m.reg_write(regs.UC_ARM64_REG_SP, STACK)
                    m.emu_start(self.entries['z8_photo_lut_menu_refresh'], RETURN)
                    self.assertEqual(calls, [(previous, page), (row, page)])
                    self.assertEqual(m.reg_read(REG[0]), 0x2a)
                    self.assertEqual(m.reg_read(regs.UC_ARM64_REG_SP), STACK)
                    for i in range(19, 30):
                        self.assertEqual(m.reg_read(REG[i]), values[i], f'x{i}')


if __name__ == '__main__':
    unittest.main(verbosity=2)
