#!/usr/bin/env python3
"""Execute photo LUT's colour-chain hooks in Unicorn; no firmware or compiler (needs unicorn).

The five recording colour-chain sites enter z8_photo_lut_colour_*: a build that a provider lane names takes
the lane's table, every other build continues at the hook's fallback slot. The slots are filled as
z8photolut.patcher composes them: the stock instruction, or with log-colour a branch to its lg_*_hook (the
reviewed log unit, executed here too). Without a served lane each hook must leave exactly the state the
previous owner alone leaves."""
import itertools
from pathlib import Path
import struct
import sys
import unittest

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from unicorn import Uc, UC_ARCH_ARM64, UC_MODE_ARM
from unicorn.arm64_const import UC_ARM64_REG_NZCV, UC_ARM64_REG_SP
import unicorn.arm64_const as regs
from z8patch.compiled import load
from z8log.patcher import LG_CODE, LG_DATA, DATA, LOG_TYPE
from z8photolut.patcher import CODE, COLOUR_SITES, PROVIDER, STOCK_REFRESH, fallbacks

REG = [getattr(regs, f'UC_ARM64_REG_X{i}') for i in range(31)]
LOG_HOOKS = dict(rgb='lg_rgb_hook', nlg='lg_nlg_hook', m2='lg_m2_hook', m1='lg_m1_hook', cpxs='lg_cpxs_hook')
SITE = {hook: (site, resume) for site, _, resume, hook in COLOUR_SITES}
# Build contexts of lane 0 (still develop), lane 1 (live view) and any other build.
CTX = dict(still=(0xA10300000, 0xA10300400), live=(0xA10300200, 0xA10300600), other=(0xA10300800, 0xA10300A00))
STOCK_RECORD = 0xA10300C00          # [ctx+0x98] for the Cpxs site: tone byte at +0x31
TABLES = dict(still=dict(rgb=0x40B70000, nlg=0x40B71000, m2=0x40B72000, m1=0x40B73000, cpxs=0x40B74000),
              live=dict(rgb=0x40B75000, nlg=0x40B76000, m2=0x40B77000, m1=0x40B78000, cpxs=0x40B79000))
LANES = ('still', 'live')
LOG = dict(rgb=('LG_RGB1', 'LG_RGB2'), nlg=('LG_NLG1', 'LG_NLG2'), m2=('LG_M2_1', 'LG_M2_2'), m1=('LG_M1_1', 'LG_M1_2'),
           cpxs=('LG_CPXS1', 'LG_CPXS2'))
STOCK_X8, STOCK_X9_M2, STOCK_X14 = 0x441A1010, 0x441A56A8, 0x441A0A4A
# RGB and NLG continuations set the flags again (4111A514 cmp) or call (4111A6E0 bl) before any use.
FLAGS_KEPT = ('m2', 'm1', 'cpxs')


def log_table(hook, log_type):
    return LG_DATA+DATA[LOG[hook][log_type-1]]


class Machine:
    def __init__(self, code, log_code):
        self.uc = Uc(UC_ARCH_ARM64, UC_MODE_ARM)
        self.uc.mem_map(CODE, 0x18000)
        self.uc.mem_write(CODE, code)
        self.uc.mem_map(LG_CODE, 0x8000)
        self.uc.mem_write(LG_CODE, log_code)
        self.uc.mem_map(0x41116000, 0x5000)               # continuations: never executed past the first instruction
        self.uc.mem_map(LOG_TYPE & ~0xFFF, 0x1000)
        self.uc.mem_map(PROVIDER, 0x1000)
        for i, name in enumerate(LANES):
            self.uc.mem_write(PROVIDER+0x38*i, struct.pack('<2Q', *CTX[name]))
        self.uc.mem_map(0xA10300000, 0x1000)
        self.uc.mem_map(0xA20000000, 0x10000)             # stack

    def run(self, entry, hook, values, log_type, tables_ok=True, cpxs_tone=None):
        self.uc.mem_write(LOG_TYPE, bytes([log_type]))
        for i, name in enumerate(LANES):
            t = TABLES[name]
            self.uc.mem_write(PROVIDER+0x38*i+0x10, struct.pack('<5Q', t['rgb'], t['nlg'], t['m2'], t['m1'], t['cpxs'])
                              if tables_ok else bytes(40))
        start = {i: 0x1111_0000_0000 + i for i in range(31)}
        start.update(values)
        if cpxs_tone is not None:
            context = start[19]
            self.uc.mem_write(STOCK_RECORD, bytes(0x40))
            self.uc.mem_write(STOCK_RECORD+0x31, bytes([cpxs_tone]))
            self.uc.mem_write(context+0x98, struct.pack('<Q', STOCK_RECORD))
            self.uc.mem_write(context+0xB0, struct.pack('<Q', 0x441A66AC))
            self.uc.mem_write(context+0x28, b'\x5a')
        for i, v in start.items():
            self.uc.reg_write(REG[i], v)
        self.uc.reg_write(UC_ARM64_REG_SP, 0xA20008000)
        self.uc.reg_write(UC_ARM64_REG_NZCV, 0x60000000)
        self.uc.emu_start(entry, SITE[hook][1])
        out = {i: self.uc.reg_read(REG[i]) for i in range(31)}
        cpxs = struct.unpack('<Q', self.uc.mem_read(start[19]+0xB0, 8))[0] if cpxs_tone is not None else None
        return start, out, self.uc.reg_read(UC_ARM64_REG_SP), self.uc.reg_read(UC_ARM64_REG_NZCV), cpxs


class ColourChainTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        code, profile = load('photo-lut')
        cls.entries = {k: int(v['va'], 16) for k, v in profile['symbols'].items() if not k.startswith('$')}
        cls.log_code, log = load('log')
        cls.log_entries = {k: int(v['va'], 16) for k, v in log['symbols'].items()}
        # As composed without and with log-colour.
        cls.code = {False: fallbacks(code, cls.entries, dict.fromkeys(SITE), STOCK_REFRESH)[0],
                    True: fallbacks(code, cls.entries, {h: cls.log_entries[e] for h, e in LOG_HOOKS.items()}, STOCK_REFRESH)[0]}

    def outcome(self, log, entry, hook, values, log_type, tables_ok=True, cpxs_tone=None):
        return Machine(self.code[log], self.log_code).run(entry, hook, values, log_type, tables_ok, cpxs_tone)

    def check(self, hook, values, served_lane, log_condition, outputs, cpxs_tone=None):
        """For every composition and Log type: a served lane gives its table; otherwise the result equals the
        previous owner's alone: lg_*_hook with log-colour (Log table when its condition holds), else stock."""
        for log, log_type, tables_ok in itertools.product((False, True), (0, 1, 2, 3, 0xFF), (False, True)):
            label = (hook, log, log_type, tables_ok, values, cpxs_tone)
            start, out, sp, nzcv, cpxs = self.outcome(log, self.entries[f'z8_photo_lut_colour_{hook}'], hook, values, log_type,
                                                      tables_ok, cpxs_tone)
            self.assertEqual(sp, 0xA20008000, label)
            lane = served_lane if tables_ok else None
            if lane is None and log:
                # Exactly the state log-colour's hook leaves on its own.
                owner = self.outcome(log, self.log_entries[LOG_HOOKS[hook]], hook, values, log_type, tables_ok, cpxs_tone)
                self.assertEqual((out, sp, nzcv, cpxs), owner[1:], label)
            if hook in FLAGS_KEPT:
                self.assertEqual(nzcv, 0x60000000, label)
            log_choice = log and log_condition and log_type in (1, 2)
            expected = outputs(TABLES[lane][hook] if lane else log_table(hook, log_type) if log_choice else None)
            if hook == 'cpxs':
                self.assertEqual(cpxs, expected, label)
                self.assertEqual(out[21] & 0xFFFFFFFF, 0x5A, label)
                expected = {}
            for i in range(31):
                if i in expected:
                    self.assertEqual(out[i], expected[i], (label, f'x{i}'))
                elif not (lane is None and log and hook == 'nlg' and i in (9, 10)):
                    # lg_nlg_hook uses x9, x10 (dead after the site), as checked against it above.
                    if not (hook == 'cpxs' and i == 21):
                        self.assertEqual(out[i], start[i], (label, f'x{i} clobbered'))

    def test_rgb(self):
        for ctx, tone in itertools.product(CTX, (0, 1, 2)):
            self.check('rgb', {8: 0xFFFF0000_00000000 | STOCK_X8, 9: tone, 19: CTX[ctx][1]}, ctx if ctx != 'other' else None,
                       tone == 1, lambda table: {8: table or STOCK_X8})

    def test_nlg(self):
        for ctx, tone in itertools.product(CTX, (0, 1, 2, 3)):
            stock = tone*0x1CA + 0x441A2282
            self.check('nlg', {2: 0x1CA, 9: tone, 10: 0x441A2282, 19: CTX[ctx][1]}, ctx if ctx != 'other' else None,
                       tone == 1, lambda table, stock=stock: {1: table or stock})

    def test_m2(self):
        for ctx, row in itertools.product(CTX, (0, 1, 2)):
            def outputs(table, row=row):
                base = table-0x12 if table else STOCK_X9_M2
                return {9: base, 11: row*0x12+base}
            self.check('m2', {8: row, 9: STOCK_X9_M2, 11: 0x12, 19: CTX[ctx][0]},
                       ctx if ctx != 'other' and row == 1 else None, row == 1, outputs)

    def test_m1(self):
        for ctx, selector in itertools.product(CTX, (0, 1, 2)):
            self.check('m1', {11: selector, 13: 2, 14: 0xFFFF0000_00000000 | STOCK_X14, 19: CTX[ctx][0]},
                       ctx if ctx != 'other' and selector == 1 else None, selector == 1,
                       lambda table: {14: table-0x24 if table else STOCK_X14})

    def test_cpxs(self):
        for ctx, tone in itertools.product(CTX, (0, 1, 2)):
            self.check('cpxs', {19: CTX[ctx][1]}, ctx if ctx != 'other' else None, tone == 1,
                       lambda table: table or 0x441A66AC, cpxs_tone=tone)

    def test_fallback_slots_follow_the_site_owner(self):
        for hook, (site, resume) in SITE.items():
            at = self.entries[f'z8_photo_lut_colour_{hook}_fallback']-CODE
            word, = struct.unpack_from('<I', self.code[True], at)
            target = at+CODE+4*(((word & 0x3FFFFFF) ^ 0x2000000)-0x2000000)
            self.assertEqual((word >> 26, target), (0b000101, self.log_entries[LOG_HOOKS[hook]]), hook)
            stock = next(w for s, w, _, h in COLOUR_SITES if h == hook)
            self.assertEqual(self.code[False][at:at+4], bytes.fromhex(stock), hook)


if __name__ == '__main__':
    unittest.main()
