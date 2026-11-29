"""Log look compiler (z8photolut/fit.py): firmware formats, a curve per channel, the analytic Jacobian, hard
limits, quantise-then-invert, the residual's accuracy and gradient gate, kernel parity, reports.

Needs numpy, scipy and colour-science (requirements-photo-lut-log.txt); skipped without them.
Set Z8_PHOTO_LUT_SLOW=1 to also compile real cubes from /workspaces/LumaForge/lumaforge-profiles
(not part of the repository; skipped when absent) at the production settings.
"""
import ctypes as C
from dataclasses import replace
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

try:
    import numpy as np
    import colour  # noqa: F401
    from z8photolut import fit
except ImportError:
    fit = None

from z8photolut import library as lib
from z8photolut.basis import BY_KEY
from z8photolut.cube import parse

ROOT = Path(__file__).resolve().parents[1]
SLOW = os.environ.get('Z8_PHOTO_LUT_SLOW') == '1'
PROFILES = Path('/workspaces/LumaForge/lumaforge-profiles/profiles')
PROVIA = PROFILES/'lut.lumaforge.flog2c-to-provia-65grid-v-1-00.v1/assets/flog2c-to-provia-65grid-v-1-00.cube'
TEAL = PROFILES/'lut.lumaforge.3410-film-teal-and-orange-logc3-rec709.v1/assets/3410-film-teal-and-orange.cube'


# A valid Q8 hue ring (rows by ring position) with a positive determinant whose output makes a second turn
# between neighbouring samples of any 32-per-segment scan: every output hue is reached twice.
TWICE_Q8 = [
    2134, -2134, 3831, -3831, 0, 0, 1148, 1148, 4167, 4167, 0, 0, 126, 126, 4256, 4256, 0, 0, -873, -873, 4103,
    4103, 0, 0, -1793, -1793, 3722, 3722, 0, 0, -2583, -2583, 3142, 3142, 0, 0, -3204, -3204, 2402, 2402, 0, 0,
    -3623, -3623, 1549, 1549, 0, 0, -3824, -3824, 636, 636, 0, 0, -5772, -4650, 253, -253, 0, 0, -12938, -7905,
    901, -901, 0, 0, -17587, -13678, 1282, -1282, 0, 0, 17588, 13677, -1204, 1204, 0, 0, 10992, 9851, -1102,
    1102, 0, 0, 6999, 3423, -450, 450, 0, 0, 5417, -5417, 743, -743, 0, 0, 5027, -5027, 1983, -1983, 0, 0, 4362,
    4362, 3081, 3081, 0, 0, 3466, 3466, 3979, 3979, 0, 0, 2395, 2395, 4630, 4630, 0, 0, 1214, 1214, 5004, 5004,
    0, 0, -6, -6, 5086, 5086, 0, 0, -1196, -1196, 4877, 4877, 0, 0, -2289, -2289, 4398, 4398, 0, 0, -3224,
    -3224, 3683, 3683, 0, 0, 3953, -3953, -2777, 2777, 0, 0, 4439, -4439, -1738, 1738, 0, 0, 4662, -4662, -628,
    628, 0, 0, 4614, -4614, 488, -488, 0, 0, 4307, -4307, 1547, -1547, 0, 0, 3765, -3765, 2488, -2488, 0, 0,
    3025, -3025, 3263, -3263, 0, 0
]


def film_cube(encoding, size=17):
    """A synthetic Log -> display look: decode, warm/saturated grade, filmic tone curve, BT.709 2.4 encode, then a
    luminance-dependent split tone (teal shadows, warm highlights) that per-hue ISP stages cannot represent."""
    import colour
    g = np.linspace(0, 1, size)
    b, gg, r = np.meshgrid(g, g, g, indexing='ij')
    code = np.stack([r.ravel(), gg.ravel(), b.ravel()], 1)
    linear = np.maximum(colour.log_decoding(code, encoding), 0)
    grey = linear.mean(1, keepdims=True)
    graded = np.maximum(grey+1.25*(linear-grey), 0)*[1.06, 1.0, 0.92]
    display = np.clip((graded/(graded+0.6))*1.6, 0, 1)**(1/2.4)
    display = np.clip(display+(display.mean(1, keepdims=True)-0.45)*[0.16, 0.02, -0.16], 0, 1)
    rows = [f'TITLE "{encoding} film"', f'LUT_3D_SIZE {size}'] + [' '.join(f'{v:.6f}' for v in row) for row in display]
    return ('\n'.join(rows)+'\n').encode()


@unittest.skipIf(fit is None, 'numpy, scipy and colour-science are needed to compile Log looks')
class CompilerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.basis = BY_KEY['s-log3/s-gamut3.cine']
        cls.raw = film_cube('S-Log3')
        cls.options = dict(samples=2500, iterations=25)
        cls.look = lib.look_from_cube(cls.raw, source_name='slog3-film.cube', basis=cls.basis.key, grid=33,
                                      fit_options=cls.options)

    def test_tables_are_firmware_integers_with_a_curve_per_channel(self):
        tables = lib.unpack_isp(self.look.isp)
        curves = np.array(tables['rgb']).reshape(3, 229)
        self.assertTrue((np.diff(curves, axis=1) >= 0).all())
        self.assertLessEqual(curves.max(), lib.CURVE_LIMIT)
        self.assertEqual(tables['nlg'], tuple((v+4) >> 3 for v in curves[1]))
        m1, own, m2, rows = fit.tables_from_isp(self.look.isp, self.basis)
        self.assertGreaterEqual(fit.ring_determinant(rows), fit.RING_LIMIT)
        self.assertLess(fit.condition(m2), fit.MATRIX_LIMIT)
        # The look tints neutrals (teal shadows, warm highlights): only distinct curves render that, as the
        # same tables with one shared curve show on a neutral wedge.
        self.assertGreater(np.abs(curves[[0, 2]]-curves[1]).max(), 32*20)
        target = fit.Target(parse(self.raw), self.basis, 400.0)
        wedge = fit.gradient_ramps(self.basis, 400.0)['neutral']

        def error(curves):
            return fit.delta_e(np.clip(fit.model((m1, curves, m2, rows), wedge), 0, 1), target(wedge)).mean()
        self.assertLess(error(own), 0.6)
        self.assertGreater(error(own[[1, 1, 1]]), 5*error(own))

    def test_compiling_is_deterministic_and_the_report_holds(self):
        again = lib.look_from_cube(self.raw, source_name='slog3-film.cube', basis=self.basis.key, grid=33,
                                   fit_options=self.options)
        self.assertEqual((again.isp, again.samples, again.fit), (self.look.isp, self.look.samples, self.look.fit))
        self.assertEqual(fit.verify_look(self.look)['final_de00'], self.look.fit['report']['final_de00'])
        self.assertEqual((self.look.fit['compiler'], self.look.fit['isp_only']), ('z8photolut.fit/2', False))
        report = self.look.fit['report']
        self.assertLess(report['isp_de00'][0], 1.0)
        self.assertLess(report['isp_de00'][2], 3.0)
        self.assertGreater(report['banding'][0], 0.5)
        self.assertLessEqual(report['banding'][1], report['banding'][0]+fit.BANDING_ALLOWANCE)
        self.assertEqual(report['cpxs_min_det'], round(fit.ring_determinant(fit.tables_from_isp(self.look.isp,
                                                                                                 self.basis)[3]), 3))
        library = lib.Library((self.look,))
        self.assertEqual(lib.decode(library.encode(), deep=True).looks[0].fit, self.look.fit)

    def test_objective_jacobian_matches_finite_differences(self):
        target = fit.Target(parse(self.raw), self.basis, 400.0)
        residuals, jacobian = fit.objective(target, fit.scene_samples(300, 5, self.basis, 400.0), 3.0)
        theta = fit.initial(target)+np.random.default_rng(0).normal(0, 0.05, fit.DENSE+192)
        analytic, base = jacobian(theta), residuals(theta)
        for j in range(len(theta)):
            step = 1e-6*max(1.0, abs(theta[j]))
            probe = theta.copy()
            probe[j] += step
            column = (residuals(probe)-base)/step
            np.testing.assert_allclose(analytic[:, j], column, atol=2e-3*max(1.0, np.abs(column).max()), err_msg=str(j))

    def test_a_residual_is_kept_only_if_it_improves_the_jpeg_without_banding(self):
        quantised = fit.tables_from_isp(self.look.isp, self.basis)
        shift = np.array([0.02, 0.0, -0.02])
        target = lambda x: np.clip(fit.model(quantised, x)+shift, 0, 1)                         # noqa: E731
        validation, ramps = fit.scene_samples(2500, 4, self.basis, 400.0), fit.gradient_ramps(self.basis, 400.0)
        nodes = fit.node_rgb(17)
        exact = np.round(np.clip(nodes+shift, 0, 1)*65535).astype('<u2')
        self.assertTrue(fit.keep_residual(quantised, exact.tobytes(), 17, target, validation, ramps))
        self.assertFalse(fit.keep_residual(quantised, lib.identity_samples(17), 17, target, validation, ramps))
        # The same correction with a bump at a sky node: still far more accurate than none, and the largest
        # step over all gradients rises less than the allowance, but the sky's own largest step rises more.
        bumped = exact.copy()
        node = np.argmin(np.abs(nodes-np.clip(fit.model(quantised, ramps['sky'][1638:1639]), 0, 1)).max(1))
        bumped[node] = np.round(np.clip(nodes[node]+shift+0.1, 0, 1)*65535)
        steps = fit.gradient_steps(quantised, bumped.tobytes(), 17, ramps)
        self.assertLess(max(s[1] for s in steps.values())-max(s[0] for s in steps.values()), fit.BANDING_ALLOWANCE)
        self.assertGreater(steps['sky'][1]-steps['sky'][0], fit.BANDING_ALLOWANCE)
        produced, wanted = fit.jpeg_input(fit.model(quantised, validation)), target(validation)

        def tail(samples):
            return np.percentile(fit.delta_e(fit.jpeg_display(fit.jpeg_path(samples, 17, produced)), wanted),
                                 (50, 95, 99))
        self.assertTrue((tail(bumped.tobytes()) < tail(lib.identity_samples(17))).all())
        self.assertFalse(fit.keep_residual(quantised, bumped.tobytes(), 17, target, validation, ramps))
        with self.assertRaisesRegex(ValueError, 'one-code step'):
            fit.gradient_steps(quantised, exact.tobytes(), 17, dict(sparse=ramps['neutral'][::1024]))

    def test_isp_only_uses_the_identity_residual(self):
        look = lib.look_from_cube(self.raw, source_name='slog3-film.cube', basis=self.basis.key, grid=17,
                                  fit_options=dict(samples=800, iterations=3, isp_only=True))
        report = look.fit['report']
        self.assertTrue(look.identity and look.fit['isp_only'])
        self.assertEqual((report['final_de00'], report['slope'], report['banding'][0], report['reachable']),
                         (report['isp_de00'], [1.0, 1.0], report['banding'][1], None))
        lib.decode(lib.Library((look,)).encode(), deep=True)

    def test_tables_steeper_than_the_look_are_refused(self):
        # A curve that jumps 300 codes at grey: each 8-bit step stays one code, so only the comparison with
        # the look itself between neighbouring gradient samples shows it.
        m1, curves, m2, rows = fit.tables_from_isp(self.look.isp, self.basis)
        target, ramps = fit.Target(parse(self.raw), self.basis, 400.0), fit.gradient_ramps(self.basis, 400.0)
        steep = curves.copy()
        steep[:, np.searchsorted(fit.GRID, 400):] += 300
        steep = np.maximum.accumulate(np.minimum(steep, 1022.9), axis=1)
        self.assertLess(max(fit.steepening((m1, curves, m2, rows), target, ramps).values()), 0.5)
        self.assertGreater(fit.steepening((m1, steep, m2, rows), target, ramps)['neutral'], fit.STEP_LIMIT)
        with mock.patch.object(fit, 'quantise', return_value=(self.look.isp, (m1, steep, m2, rows))):
            with self.assertRaisesRegex(ValueError, 'steepen the (neutral|hue) gradient'):
                fit.compile_look(parse(self.raw), self.basis, samples=800, iterations=1)
        # Every knot but black lifted towards white: a toe too steep in the curves' own input steps, which the
        # gradients sampled in stops (none below -7 EV) do not resolve.
        knots = np.array([np.interp(fit.KNOTS, np.arange(229), c) for c in curves])
        knots[:, 1:] += (1023-knots[:, 1:])*100/1023
        toe = np.maximum.accumulate(np.round(32*knots @ fit.SPREAD.T)/32, axis=1)
        excess = fit.steepening((m1, toe, m2, rows), target, ramps)
        self.assertLess(max(v for k, v in excess.items() if k != 'codes'), fit.STEP_LIMIT)
        self.assertGreater(excess['codes'], fit.STEP_LIMIT)

    def test_tables_outside_the_hard_limits_are_refused(self):
        m1, curves, m2, rows = fit.tables_from_isp(self.look.isp, self.basis)
        folded = rows.copy()
        folded[5, :4] = [-0.5, 0.0, 0.0, 1.0]
        with self.assertRaisesRegex(ValueError, 'folds colours'):
            fit.check_tables((m1, curves, m2, folded))
        # Node matrices rotating once around the ring: positive determinant everywhere, but every output hue
        # is reached twice.
        turn = 2*np.pi*np.arange(32)/32
        twice = np.stack([np.cos(turn), -np.sin(turn), np.sin(turn), np.cos(turn), 0*turn, 0*turn], 1)
        self.assertGreater(fit.ring_determinant(twice), 1.0)
        aliased = np.array(TWICE_Q8, float).reshape(32, 6)/256
        self.assertGreater(fit.ring_determinant(aliased), fit.RING_LIMIT)
        for ring in (twice, aliased):
            with self.assertRaisesRegex(ValueError, '2 times'):
                fit.check_tables((m1, curves, m2, ring))
        with self.assertRaisesRegex(ValueError, 'nearly folds'):
            fit.check_tables((m1, curves, m2, np.zeros((32, 6))))
        for matrices in ((m1, np.diag([1.0, 1.0, 1e-3])), (np.zeros((3, 3)), m2), (m1, np.zeros((3, 3)))):
            with self.assertRaisesRegex(ValueError, 'ill-conditioned'):
                fit.check_tables((matrices[0], curves, matrices[1], rows))
        fit.check_tables((m1, curves, m2, rows))
        self.assertEqual(fit.ring_winding(rows), 1)

    def test_ring_determinant_is_exact_on_both_sides_of_every_node(self):
        # Against the Jacobian of cpxs() itself by central differences at 200,000 hues: the exact minimum is
        # never above any sample and the samples approach it.
        rng = np.random.default_rng(488)
        hue = np.linspace(0, 2*np.pi, 200000, endpoint=False)
        u, v, h = np.cos(hue), np.sin(hue), 1e-7

        def chroma(u, v, rows):
            return fit.cpxs(np.stack([np.zeros_like(u), u, v], 1), rows)[:, 1:]
        for _ in range(5):
            rows = np.tile([1.0, 0, 0, 1.0, 0, 0], (32, 1))
            rows[:, :4] += rng.integers(-20, 21, (32, 4))/256
            du = (chroma(u+h, v, rows)-chroma(u-h, v, rows))/(2*h)
            dv = (chroma(u, v+h, rows)-chroma(u, v-h, rows))/(2*h)
            sampled = (du[:, 0]*dv[:, 1]-du[:, 1]*dv[:, 0]).min()
            exact = fit.ring_determinant(rows)
            self.assertLessEqual(exact, sampled+1e-6)
            self.assertGreater(exact, sampled-2e-3)

    def test_records_of_the_previous_compiler_still_decode_and_verify(self):
        # The fields of a fit/1 record, with this look's values for them (same definitions).
        fields, report_fields = lib.FIT_RECORDS['z8photolut.fit/1']
        record = {k: self.look.fit[k] for k in fields}
        record.update(compiler='z8photolut.fit/1', report={k: self.look.fit['report'][k] for k in report_fields})
        old = replace(self.look, fit=record)
        self.assertEqual(lib.decode(lib.Library((old,)).encode(), deep=True).looks[0].fit, old.fit)
        for bad in (dict(old.fit, compiler='z8photolut.fit/9'), dict(self.look.fit, compiler='z8photolut.fit/1')):
            with self.assertRaisesRegex(ValueError, 'fit'):
                lib.decode(lib.Library((replace(self.look, fit=bad),)).encode())

    def test_residual_inverts_the_quantised_model(self):
        quantised = fit.tables_from_isp(self.look.isp, self.basis)
        target = fit.Target(parse(self.raw), self.basis, 400.0)
        nodes = fit.node_rgb(9)
        xs = fit.invert(quantised, nodes, fit.scene_samples(20000, 7, self.basis, 400.0))
        reached = np.abs(fit.model(quantised, xs)-nodes).max(1) < 0.5/255
        self.assertGreater(reached.mean(), 0.3)
        samples, _ = fit.residual_grid(quantised, target, 9, fit.scene_samples(20000, 7, self.basis, 400.0))
        grid = np.frombuffer(samples, '<u2').reshape(-1, 3)/65535
        # R(y) = y + T(x*) - P(x*): T o P^-1 where y is reached, a continuous near-identity elsewhere.
        np.testing.assert_allclose(grid, np.clip(nodes+target(xs)-fit.model(quantised, xs), 0, 1), atol=1/65535)
        np.testing.assert_allclose(grid[reached], np.clip(target(xs[reached]), 0, 1), atol=0.5/255+1/65535)

    def test_m1_base_composes_with_the_upstream_calibration(self):
        # For S-Log3 the basis is S-Gamut3.Cine: an identity basis-space M1 is upstream's own base, and the
        # camera-to-basis matrix is its calibrated product for this camera.
        np.testing.assert_allclose(fit.base_from_fit(np.eye(3), self.basis), fit.M1_BASE_SLOG3, atol=1e-12)
        np.testing.assert_allclose(fit.camera_to_basis(self.basis), fit.M1_BODY_SLOG3, atol=1e-12)
        logc = BY_KEY['arri-logc3/awg3']
        m = np.array([[0.9, 0.1, 0.0], [0.05, 1.1, -0.15], [0.0, -0.1, 1.1]])
        np.testing.assert_allclose(fit.fit_from_base(fit.base_from_fit(m, logc), logc), m, atol=1e-12)
        report = self.look.fit['report']
        base = np.array(lib.unpack_isp(self.look.isp)['m1']).reshape(3, 3)
        expected = np.round(base @ np.linalg.inv(fit.M1_BASE_SLOG3) @ fit.M1_BODY_SLOG3).astype(int)
        self.assertEqual(report['m1_target_q10'], [int(v) for v in expected.ravel()])

    def test_grey_point_moves_exposure(self):
        brighter = fit.Target(parse(self.raw), self.basis, 200.0)
        x = np.array([[400.0, 400.0, 400.0]])
        self.assertGreater(brighter(x)[0, 1], fit.Target(parse(self.raw), self.basis, 400.0)(x)[0, 1])
        with self.assertRaisesRegex(ValueError, 'Grey point'):
            fit.compile_look(parse(self.raw), self.basis, grey=10)

    def test_kernel_matches_the_firmware_c(self):
        with tempfile.TemporaryDirectory() as folder:
            so = Path(folder)/'lut.so'
            subprocess.run(['cc', '-std=c11', '-O2', '-shared', '-fPIC', str(ROOT/'z8photolut/src/lut.c'), '-o', str(so)],
                           check=True)
            native = C.CDLL(str(so))

            class Surface(C.Structure):
                _fields_ = [('y', C.c_void_p), ('uv', C.c_void_p), ('y_bytes', C.c_uint64), ('uv_bytes', C.c_uint64),
                            ('width', C.c_uint32), ('height', C.c_uint32), ('y_stride', C.c_uint32),
                            ('uv_stride', C.c_uint32), ('uv_divisor', C.c_uint32)]

            class Look(C.Structure):
                _fields_ = [('samples', C.c_void_p), ('grid', C.c_uint32), ('identity', C.c_uint32), ('strength', C.c_uint32)]
            samples, _ = fit.residual_grid(fit.tables_from_isp(self.look.isp, self.basis),
                                           fit.Target(parse(self.raw), self.basis, 400.0), 33,
                                           fit.scene_samples(20000, 7, self.basis, 400.0))
            self.assertNotEqual(samples, lib.identity_samples(33))
            table = C.create_string_buffer(samples)
            look = Look(C.cast(table, C.c_void_p), 33, 0, 256)
            ycc = np.random.default_rng(3).integers(0, 256, (300, 3))
            mine = fit.kernel(samples, 33, ycc)
            for value, expected in zip(ycc, mine):
                y = C.create_string_buffer(bytes([value[0]])*4)
                uv = C.create_string_buffer(bytes([value[1], value[2]]))
                surface = Surface(C.cast(y, C.c_void_p), C.cast(uv, C.c_void_p), 4, 2, 2, 2, 2, 2, 2)
                self.assertEqual(native.z8_lut_surface(C.byref(surface), C.byref(look)), 0)
                self.assertEqual([y.raw[0], uv.raw[0], uv.raw[1]], list(expected))

    def test_coarse_residual_that_hurts_becomes_identity(self):
        flat = lib.look_from_cube(film_cube('S-Log3', 5), source_name='slog3-film.cube', basis=self.basis.key, grid=17,
                                  fit_options=dict(samples=800, iterations=3))
        if flat.identity:
            self.assertEqual(flat.fit['report']['slope'], [1.0, 1.0])
        produced = fit.jpeg_input(np.array([[0.2, 0.4, 0.6]]))
        self.assertEqual(fit.jpeg_path(lib.identity_samples(17), 17, produced).tolist(), produced.tolist())


@unittest.skipIf(fit is None, 'numpy, scipy and colour-science are needed to compile Log looks')
class ToolkitTests(unittest.TestCase):
    def test_the_released_files_compile_and_check_log_looks(self):
        # Exactly the toolkit ZIP's files: everything the compiler and the camera check read must ship.
        sys.path.insert(0, str(ROOT))
        from tools.check_release import SOURCE_FILES
        with tempfile.TemporaryDirectory() as folder:
            for name in SOURCE_FILES:
                (Path(folder)/name).parent.mkdir(parents=True, exist_ok=True)
                (Path(folder)/name).write_bytes((ROOT/name).read_bytes())
            for command in (['-c', 'import z8photolut.fit'], ['tools/check_photo_lut_log.py', '--help'],
                            ['photo_lut.py', 'library', 'add', '--help']):
                run = subprocess.run([sys.executable, '-B', *command], cwd=folder, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)


@unittest.skipUnless(fit is not None and SLOW and PROVIA.exists() and TEAL.exists(),
                     'set Z8_PHOTO_LUT_SLOW=1 with the LumaForge cubes')
class RealCubeTests(unittest.TestCase):
    def test_a_neutral_film_look_at_production_settings(self):
        look = lib.look_from_cube(PROVIA.read_bytes(), source_name=PROVIA.name, basis='f-log2/f-gamut-c', grid=33)
        report = look.fit['report']
        self.assertLess(report['isp_de00'][0], 1.3)
        self.assertLess(report['isp_de00'][1], 3.3)
        # A neutral look needs no per-channel tone: the channel spread penalty keeps the curves together.
        curves = np.array(lib.unpack_isp(look.isp)['rgb']).reshape(3, 229)
        self.assertLess(np.abs(curves[[0, 2]]-curves[1]).max(), 32*30)
        self.assertLessEqual(report['banding'][1], report['banding'][0]+fit.BANDING_ALLOWANCE)
        raw = lib.Library((look,)).encode()
        self.assertEqual(struct.unpack_from('<2H', raw, 64+20), (1, 4))
        lib.decode(raw, deep=True)

    def test_a_split_tone_look_at_production_settings(self):
        # z8photolut.fit/1 (one shared curve) reached ISP only dE00 1.29 / 5.04 / 8.52 on this cube.
        look = lib.look_from_cube(TEAL.read_bytes(), source_name=TEAL.name, basis='arri-logc3/awg3', grid=33)
        report = look.fit['report']
        self.assertLess(report['isp_de00'][0], 0.9)
        self.assertLess(report['isp_de00'][1], 3.5)
        self.assertLess(report['isp_de00'][2], 5.5)
        self.assertLessEqual(report['banding'][1], report['banding'][0]+fit.BANDING_ALLOWANCE)
        lib.decode(lib.Library((look,)).encode(), deep=True)


if __name__ == '__main__':
    unittest.main()
