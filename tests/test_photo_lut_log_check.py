"""tools/check_photo_lut_log.py on captures rendered from the looks' own models.

Needs numpy, scipy and colour-science; the JPEG and command-line checks also need Pillow. A camera that
renders each look as its tables model, from raw values linear in the scene, must pass every gate; one
that swaps or shares curve channels, clips, develops non-linearly or changes gain with ISO must be
reported as such, and missing captures, or captures that cannot measure a gate, leave the verdict
incomplete.
"""
from dataclasses import replace
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

try:
    import numpy as np
    from z8photolut import fit
except ImportError:
    fit = None

ROOT = Path(__file__).resolve().parents[1]
SLOW = os.environ.get('Z8_PHOTO_LUT_SLOW') == '1'
sys.path.insert(0, str(ROOT/'tools'))


@unittest.skipIf(fit is None, 'numpy, scipy and colour-science are needed to compile Log looks')
class LogCheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import check_photo_lut_log as check
        from z8photolut import library as lib
        cls.check, cls.lib = check, lib
        options = dict(samples=1500, iterations=25, isp_only=True)
        cls.library = lib.Library(tuple(
            lib.look_from_cube(raw, source_name=f'{name}.cube', basis=check.NLOG.key, grid=17, fit_options=options)
            for name, raw in check.diagnostic_cubes().items()))
        cls.models = check.models(cls.library)
        cls.card = np.array([1.0, 1.0, 1.0])*fit.GREY*2.0**-0.3      # the card's scene input at bias 0
        cls.chart = fit.scene_samples(40, 3, check.NLOG, fit.GREY)[:24]
        cls.sensor = np.array([[1.9, 0.8, 0.3], [0.5, 2.1, 0.4], [0.2, 0.7, 1.7]])   # scene input -> raw

    def capture(self, look, scene, iso=400, bias=0.0, curves=(0, 1, 2), gain=1.0, name='frame', raw_power=1.0):
        """What a camera renders for a look with its curve channels as given: mean Y'CbCr and raw per region."""
        basis, (m1, own, m2, rows) = self.models[look]
        light = np.atleast_2d(scene)*2.0**bias
        x = self.check.to_basis(light*gain, self.check.NLOG, basis)
        display = np.clip(fit.model((m1, own[list(curves)], m2, rows), x), 0, 1)*255
        y = display @ np.array([0.299, 0.587, 0.114])
        ycc = np.stack([y, (display[:, 2]-y)/1.772+128, (display[:, 0]-y)/1.402+128], 1)
        return self.check.Capture(name, look, iso, 2.0**bias, bias, ycc, (light @ self.sensor.T)**raw_power)

    def shoot(self, probe_curves=(0, 1, 2), iso_gain=None, isos=(64, 1600, 6400), edit=None, chart=True,
              chart_edit=None, card=None, **raw):
        check, card = self.check, self.card if card is None else card
        wedge = [self.capture(look, card, bias=b, curves=probe_curves if look == check.PROBE else (0, 1, 2),
                              name=f'{look} {b:+d}', **raw)
                 for look in (check.REFERENCE, check.PROBE, check.SPLIT) for b in range(-5, 4)]
        wedge += [self.capture(check.REFERENCE, card, iso=iso, gain=(iso_gain or {}).get(iso, 1.0),
                               name=f'ISO {iso}', **raw) for iso in isos]
        charts = [self.capture(look, self.chart, curves=probe_curves if look == check.PROBE else (0, 1, 2), **raw)
                  for look in (check.REFERENCE, check.PROBE, check.SPLIT)] if chart else []
        # An edit returns the capture as the camera wrote it, or None for a capture not taken.
        return check.analyse(self.library, [c for c in map(edit or (lambda c: c), wedge) if c],
                             [c for c in map(chart_edit or (lambda c: c), charts) if c])

    def white(self, capture):
        return replace(capture, ycc=np.array([[255.0, 128.0, 128.0]]))

    def test_a_camera_that_renders_the_model_passes(self):
        report = self.shoot()
        self.assertEqual(report['verdict'], 'go', report['gates'])
        self.assertEqual(report['native_captures'], [])
        for iso in ('64', '400', '1600', '6400'):
            self.assertAlmostEqual(report['reference'][iso]['stops_from_compiler_grey'], -0.3, delta=0.02)
        self.assertLess(report['grey_spread_stops'], 0.02)
        self.assertAlmostEqual(report['reference']['400']['slope'], 1.0, delta=0.01)
        probe = report['wedge'][self.check.PROBE]
        self.assertLess(probe['de00']['mean'], 0.3)
        self.assertEqual(next(iter(probe['hypotheses'])), 'RGB')
        self.assertGreater(probe['margin'], 2*self.check.CHANNEL_MARGIN)
        self.assertLess(report['chart'][self.check.SPLIT]['de00']['p95'], 0.5)
        np.testing.assert_allclose(report['raw_wedge']['slope'], 1.0, atol=0.01)
        self.assertLess(report['raw_chart_relative_rms'], 0.01)
        self.assertEqual((report['missing'], report['gates']), ([], dict(exposure=True, raw=True, channels=True,
                                                                         split_tone=True)))

    def test_swapped_or_shared_curve_channels_fail_the_channel_gate(self):
        for curves, name in (((2, 1, 0), 'BGR'), ((1, 1, 1), 'GGG')):
            report = self.shoot(probe_curves=curves)
            self.assertIs(report['gates']['channels'], False)
            self.assertEqual(report['verdict'], 'no-go')
            self.assertEqual(next(iter(report['wedge'][self.check.PROBE]['hypotheses'])), name)

    def test_an_iso_dependent_develop_gain_is_measured(self):
        report = self.shoot(iso_gain={6400: 2.0**-0.4})
        self.assertAlmostEqual(report['reference']['6400']['stops_from_compiler_grey'], -0.7, delta=0.02)
        self.assertAlmostEqual(report['grey_spread_stops'], 0.4, delta=0.03)

    def test_a_develop_not_linear_in_raw_fails_the_raw_gate(self):
        report = self.shoot(raw_power=1.15)
        self.assertGreater(min(abs(s-1) for s in report['raw_wedge']['slope']), self.check.LINEARITY_SLOPE)
        self.assertEqual((report['gates']['raw'], report['verdict']), (False, 'no-go'))
        # One channel off at one exposure: its own fit leaves a residual, whatever green does.
        report = self.shoot(edit=lambda c: replace(c, raw=c.raw*[4.0, 1.0, 1.0]) if c.name == 'N-Log Reference +0'
                            else c)
        self.assertGreater(report['raw_wedge']['rms_stops'][0], self.check.LINEARITY_RMS)
        self.assertIs(report['gates']['raw'], False)

    def test_channels_the_model_cannot_resolve_are_checked_by_their_raw(self):
        # A card 1.7 stops under the compiler's grey, written in whole 8-bit codes: down the toe some channels
        # render alike over more than 0.1 stop. They stay out of the fits, and the gates still hold.
        check = self.check

        def codes(c):
            return replace(c, ycc=np.round(c.ycc))
        card = np.array([1.07, 1.0, 0.93])*fit.GREY*2.0**-1.7
        report = self.shoot(card=card, edit=codes)
        unresolved = report['reference']['400']['unresolved']
        self.assertTrue(unresolved)
        self.assertEqual(report['verdict'], 'go', report['gates'])
        self.assertTrue(any(u.startswith('raw proportionality in channels the model does not resolve')
                            for u in report['unmeasured']))
        # Wherever the toe falls, proportional raw renders within tolerance of its JPEG, even where the few frames
        # that resolve a channel there put its ratio several hundredths of a stop off.
        for tint, stops in (((1.07, 1.0, 0.93), 0.25), ((1.07, 1.0, 0.93), 1.25), ((1.2, 1.0, 0.8), 0.0),
                            ((0.9, 1.0, 1.15), -1.7), ((0.9, 1.0, 1.15), -2.7)):
            faithful = self.shoot(card=np.array(tint)*fit.GREY*2.0**stops, edit=codes)
            self.assertEqual((faithful['raw_wedge']['unmatched'], faithful['verdict']), ([], 'go'), (tint, stops))
        # A raw that the JPEG shows is off contradicts it: the brightest of those channels (the toe's least flat) a
        # quarter off fails the raw gate.
        name, channel = unresolved[-1]['capture'], 'RGB'.index(unresolved[-1]['channels'][0])
        def quartered(c):
            return replace(codes(c), raw=c.raw*np.where(np.arange(3) == channel, 0.25, 1.0)) if c.name == name \
                else codes(c)
        report = self.shoot(card=card, edit=quartered)
        self.assertEqual((report['raw_wedge']['unmatched'], report['gates']['raw']), ([name], False))
        # Each frame keeps its own finding, whatever its name: a later faithful frame of the same name hides nothing.
        report = self.shoot(card=card, edit=lambda c: replace(quartered(c), name=name)
                            if c.name == f'{check.REFERENCE} +3' else quartered(c))
        self.assertEqual((report['raw_wedge']['unmatched'], report['gates']['raw']), ([name], False))
        # The ratio it is judged by comes from the whole wedge's NEFs: with another of them missing it waits.
        other = f'{check.REFERENCE} +3' if name != f'{check.REFERENCE} +3' else f'{check.REFERENCE} +2'
        report = self.shoot(card=card, edit=lambda c: replace(quartered(c), raw=None) if c.name == other
                            else quartered(c))
        self.assertEqual((report['gates']['raw'], report['verdict']), (None, 'incomplete'))

    def test_the_proportional_search_matches_misses_or_cannot_tell(self):
        # Models whose error grows away from one input of the first of two free channels, by 255 codes a stop or by
        # 25.5 (as steep as the reference renders). A match 0.0125 stop off the implied input, between the coarse
        # grid's points, is found; a least error 1 % over the tolerance between the fine grid's points is within
        # its resolution, so undecided; one 0.4 code over it, beyond that resolution, is a miss, as is an input
        # whose only match lies 0.2 stop off.
        def model(centre, floor, slope):
            return lambda tables, x: np.stack([slope*np.abs(np.log2(x[:, 0])-centre)+floor, 0*x[:, 1], 0*x[:, 2]], 1)
        free, scene, proportional = np.array([0, 2]), np.zeros(3), self.check.proportional
        for centre, floor, slope, implied, expected in ((0.0125, 0.0, 1.0, 0.0, True),
                                                        (0.003, 1.01*1.5/255, 1.0, 0.0, None),
                                                        (0.003, 1.9/255, 0.1, 0.0, False),
                                                        (0.0, 0.0, 1.0, -0.2, False)):
            with mock.patch.object(fit, 'model', model(centre, floor, slope)):
                self.assertIs(proportional(None, np.zeros(3), scene, free, scene+implied), expected, (centre, floor))
        # A frame the search cannot tell leaves the raw gate incomplete, naming it.
        check, search = self.check, self.check.proportional
        card = np.array([1.07, 1.0, 0.93])*fit.GREY*2.0**-1.7

        def undecided(tables, display, scene, free, implied):
            return None if len(free) else search(tables, display, scene, free, implied)
        with mock.patch.object(check, 'proportional', undecided):
            report = self.shoot(card=card, edit=lambda c: replace(c, ycc=np.round(c.ycc)))
        self.assertTrue(report['raw_wedge']['inconclusive'])
        self.assertEqual((report['gates']['raw'], report['verdict']), (None, 'incomplete'))
        self.assertIn('raw: within its resolution the search neither finds nor excludes',
                      ' '.join(report['unmeasured']))

    def test_captures_that_cannot_measure_a_gate_leave_it_incomplete(self):
        # Four stops under the compiler's grey too few frames resolve red for its raw fit; 2.6 stops over it too few
        # split tone frames render inside the 8-bit range. Nothing contradicts the model: incomplete, saying why.
        for stops, gate, reason in ((-4.0, 'raw', 'raw: fewer than 5'),
                                    (2.6, 'split_tone', f'{self.check.SPLIT}: fewer than 5 wedge regions')):
            report = self.shoot(card=np.array([1.07, 1.0, 0.93])*fit.GREY*2.0**stops,
                                edit=lambda c: replace(c, ycc=np.round(c.ycc)))
            self.assertEqual((report['gates'][gate], report['missing'], report['verdict']), (None, [], 'incomplete'))
            self.assertTrue(any(r.startswith(reason) for r in report['unmeasured']), report['unmeasured'])
        # A frame whose unresolved channels all have their fits is still checked: a quarter off fails the raw gate.
        card = np.array([1.07, 1.0, 0.93])*fit.GREY*2.0**-4.0

        def codes(c):
            return replace(c, ycc=np.round(c.ycc))
        report = self.shoot(card=card, edit=codes)
        fitted = {n for n, s in zip('RGB', report['raw_wedge']['slope']) if s is not None}
        name, channel = next((u['capture'], u['channels'][0]) for u in report['reference']['400']['unresolved']
                             if set(u['channels']) <= fitted)
        report = self.shoot(card=card, edit=lambda c: replace(codes(c), raw=c.raw*np.where(
            np.arange(3) == 'RGB'.index(channel), 0.25, 1.0)) if c.name == name else codes(c))
        self.assertEqual((report['raw_wedge']['unmatched'], report['gates']['raw']), ([name], False))

    def test_a_grey_point_needs_its_frame_resolved_in_green(self):
        # An ISO 6400 frame matched only by the scene its exposure implies (the retry's seed itself) resolves no
        # channel, so it measures no grey point: the exposure gate is unmeasured, not passed.
        check = self.check
        target = fit.jpeg_display(self.capture(check.REFERENCE, self.card, iso=6400).ycc)
        invert = check.invert

        def seed_only(tables, display, guess=None):
            if len(display) == 1 and np.allclose(display, target):
                hit = np.full(1, guess is not None)
                return (invert(tables, display)[0] if guess is None else guess), hit, hit
            return invert(tables, display, guess)
        with mock.patch.object(check, 'invert', seed_only):
            report = self.shoot()
        self.assertEqual(report['reference']['6400']['unresolved'], [dict(capture='ISO 6400', channels='RGB')])
        self.assertNotIn('stops_from_compiler_grey', report['reference']['6400'])
        self.assertEqual((report['gates']['exposure'], report['verdict']), (None, 'incomplete'))
        self.assertIn('exposure: no grey point at ISO 6400', ' '.join(report['unmeasured']))

    def test_a_contradiction_fails_a_gate_whatever_else_is_missing(self):
        # A reference frame no scene renders fails exposure without ISO 6400; a clipped split tone chart fails the
        # look without one of its wedge frames.
        check = self.check
        report = self.shoot(isos=(64, 1600), edit=lambda c: replace(c, ycc=np.array([[8.0, 128.0, 128.0]]))
                            if c.name == 'N-Log Reference +1' else c)
        self.assertEqual((report['gates']['exposure'], report['verdict']), (False, 'no-go'))
        report = self.shoot(edit=lambda c: None if c.name == f'{check.SPLIT} +1' else c,
                            chart_edit=lambda c: replace(c, ycc=np.tile([255.0, 128, 128], (24, 1)))
                            if c.look == check.SPLIT else c)
        self.assertEqual((report['gates']['split_tone'], report['verdict']), (False, 'no-go'))
        # A look's wedge only contradicts it once the reference's ISO 400 wedge settles its scenes: with just the
        # reference's compensation 0 frame the same split tone wedge leaves the gate incomplete.

        def off(c):
            return replace(c, ycc=c.ycc+[6.0, 0, 0]) if c.look == check.SPLIT else c
        self.assertIs(self.shoot(edit=off)['gates']['split_tone'], False)
        report = self.shoot(edit=lambda c: None if c.look == check.REFERENCE and c.iso == 400 and c.bias else off(c))
        self.assertEqual((report['gates']['split_tone'], report['verdict']), (None, 'incomplete'))
        # Nor does a part still missing one of its own frames: its dE00 percentiles are not yet those of the wedge.
        report = self.shoot(edit=lambda c: None if c.name == f'{check.SPLIT} -5' else off(c))
        self.assertEqual((report['gates']['split_tone'], report['verdict']), (None, 'incomplete'))
        # Likewise what the reference's ISO 400 wedge calibrates: exposures 6 % of a stop per stop off the labels, a
        # clipped ISO 64 frame (its expected rendering comes from that wedge's scale), or a raw developed
        # non-linearly fail it over the whole wedge, not yet over one missing a frame.
        def stretched(c):
            return replace(c, exposure=c.exposure*2.0**(0.06*c.bias)) if c.look == check.REFERENCE else c

        def short(edit):
            return lambda c: None if c.name == f'{check.REFERENCE} -5' else edit(c)
        for gate, options in (('exposure', dict(edit=stretched)),
                              ('exposure', dict(edit=lambda c: self.white(c) if c.name == 'ISO 64' else c)),
                              ('raw', dict(raw_power=1.15))):
            self.assertIs(self.shoot(**options)['gates'][gate], False)
            report = self.shoot(**dict(options, edit=short(options.get('edit', lambda c: c))))
            self.assertEqual((report['gates'][gate], report['verdict']), (None, 'incomplete'))

    def test_missing_captures_leave_the_verdict_incomplete(self):
        check = self.check
        wedge = [self.capture(check.REFERENCE, self.card, bias=b) for b in range(-5, 4)]
        report = check.analyse(self.library, wedge)
        self.assertEqual((report['gates'], report['verdict']),
                         (dict(exposure=None, raw=None, channels=None, split_tone=None), 'incomplete'))
        # Still ISOs other than the four named ones do not stand in for them.
        for isos in ((64, 1600), (100, 200, 3200)):
            report = self.shoot(isos=isos)
            self.assertIsNone(report['gates']['exposure'])
            self.assertIn(dict(part='wedge', look=check.REFERENCE, iso=6400, bias=0, lacks='JPEG'), report['missing'])
            self.assertEqual(report['verdict'], 'incomplete')
        # Without NEFs the raw gate, without the chart the colour gates cannot be decided; any missing capture
        # keeps the verdict from go.
        report = self.shoot(edit=lambda c: replace(c, raw=None))
        self.assertIn(dict(part='wedge', look=check.REFERENCE, iso=400, bias=-5, lacks='NEF'), report['missing'])
        self.assertEqual((report['gates']['raw'], report['gates']['exposure']), (None, True))
        report = self.shoot(chart_edit=lambda c: replace(c, raw=None))
        self.assertEqual((report['missing'], report['gates']['raw'], report['verdict']),
                         ([dict(part='chart', look=check.REFERENCE, iso=400, bias=0, lacks='NEF')], None, 'incomplete'))
        report = self.shoot(chart=False)
        self.assertEqual((report['gates']['channels'], report['gates']['split_tone'], report['verdict']),
                         (None, None, 'incomplete'))
        # Without the reference's wedge the looks have no scene: incomplete, not a failure of the camera.
        report = self.shoot(edit=lambda c: None if c.look == check.REFERENCE and c.iso == 400 else c)
        self.assertEqual((report['gates']['channels'], report['gates']['split_tone'], report['verdict']),
                         (None, None, 'incomplete'))

    def test_each_slot_takes_one_capture_of_its_own_look_iso_and_exposure(self):
        # An extra reference chart at another ISO, first by name and white, neither stands nor counts.
        check = self.check
        wedge = [self.capture(look, self.card, bias=b, name=f'{look} {b:+d}') for look in (check.REFERENCE,
                 check.PROBE, check.SPLIT) for b in range(-5, 4)]
        wedge += [self.capture(check.REFERENCE, self.card, iso=iso, name=f'ISO {iso}') for iso in (64, 1600, 6400)]
        chart = [self.capture(look, self.chart, name=look) for look in (check.REFERENCE, check.PROBE, check.SPLIT)]
        stray = replace(self.capture(check.REFERENCE, self.chart, iso=1600, name='0000'), ycc=np.full((24, 3), 255.0))
        report = check.analyse(self.library, wedge, [stray, *chart])
        self.assertEqual((report['unused_captures'], report['verdict']), (['0000'], 'go'))

    def test_retakes_and_optional_nefs_do_not_choose_the_standing_capture(self):
        check = self.check
        # A black probe chart named first stands although a later good one has an NEF: only the reference's
        # ISO 400 slots prefer a capture with its NEF.
        chart = [self.capture(look, self.chart, name=look) for look in (check.REFERENCE, check.PROBE, check.SPLIT)]
        black = replace(chart[1], name='0000', ycc=np.tile([0.0, 128, 128], (24, 1)), raw=None)
        wedge = [self.capture(look, self.card, bias=b, name=f'{look} {b:+d}') for look in (check.REFERENCE,
                 check.PROBE, check.SPLIT) for b in range(-5, 4)]
        wedge += [self.capture(check.REFERENCE, self.card, iso=iso, name=f'ISO {iso}') for iso in (64, 1600, 6400)]
        report = check.analyse(self.library, wedge, [black, *chart])
        self.assertEqual((report['unused_captures'], report['gates']['channels']), ([check.PROBE], False))
        # An unpaired reference retake one stop longer, or one with no valid exposure, named first, neither
        # stands nor sets the exposures.
        retake = replace(self.capture(check.REFERENCE, self.card, bias=1, name='0000'), bias=0.0, raw=None)
        unknown = replace(self.capture(check.REFERENCE, self.card, name='0001'), exposure=np.nan)
        report = check.analyse(self.library, [retake, unknown, *wedge], chart)
        self.assertEqual((report['unused_captures'], report['missing'], report['verdict']),
                         (['0000', '0001'], [], 'go'))

    def test_clipping_is_judged_per_channel_and_end(self):
        predicted = np.array([[6.84, 21.6, 63.71], [201.0, 178.8, 7.24], [5.0, 120.0, 249.0]])/255
        measured = np.array([[7.99, 21.32, 0.82], [254.9, 178.8, 7.24], [3.0, 120.0, 251.0]])/255
        np.testing.assert_array_equal(self.check.clipped(predicted, measured),
                                      [[False, False, True], [True, False, False], [False, False, False]])

    def test_compensation_labels_need_their_exposures(self):
        # Every probe and split frame actually exposed like compensation 0: their labels are no wedge.
        check = self.check
        report = self.shoot(edit=lambda c: replace(c, ycc=self.capture(c.look, self.card).ycc, exposure=1.0)
                            if c.look in (check.PROBE, check.SPLIT) else c)
        self.assertIn(dict(part='wedge', look=check.SPLIT, iso=400, bias=3, lacks='exposure'), report['missing'])
        self.assertEqual((report['gates']['channels'], report['gates']['split_tone'], report['verdict']),
                         (None, None, 'incomplete'))

    def test_clipped_captures_count_against_the_look(self):
        check = self.check
        for look in (check.PROBE, check.SPLIT):
            report = self.shoot(edit=lambda c: self.white(c) if c.look == look and c.bias != 0 else c)
            self.assertIs(report['gates']['channels' if look == check.PROBE else 'split_tone'], False)
            # Only the frames the model renders inside the 8-bit range count, each named with its channels.
            clipped = report['wedge'][look]['clipped']
            self.assertLessEqual({c['capture'] for c in clipped}, {f'{look} {b:+d}' for b in range(-5, 4) if b})
            self.assertGreaterEqual(len(clipped), self.check.MIN_POINTS)
            self.assertTrue(all(c['region'] == 0 and c['channels'] for c in clipped))
            self.assertEqual(report['verdict'], 'no-go')
        # A reference frame inside the 8-bit range that no scene input renders (darker than N-Log black).
        report = self.shoot(edit=lambda c: replace(c, ycc=np.array([[8.0, 128.0, 128.0]]))
                            if c.name == 'N-Log Reference +1' else c)
        self.assertEqual((report['reference']['400']['unmatched'], report['gates']['exposure']),
                         (['N-Log Reference +1'], False))
        # One clipped chart patch fails the look however good the rest is.
        report = self.shoot(chart_edit=lambda c: replace(c, ycc=np.where(np.arange(24)[:, None] == 7, [255.0, 128, 128],
                                                                          c.ycc)) if c.look == check.SPLIT else c)
        self.assertEqual(report['chart'][check.SPLIT]['clipped'], [dict(capture='frame', region=7, channels='RGB')])
        self.assertIs(report['gates']['split_tone'], False)
        # A reference frame clipping where its exposure renders inside the 8-bit range fails the exposure gate.
        report = self.shoot(edit=lambda c: self.white(c) if c.name == 'ISO 64' else c)
        self.assertEqual(report['reference']['64']['unexpected_clipping'], ['ISO 64'])
        self.assertIs(report['gates']['exposure'], False)

    def test_only_isp_only_looks_are_measured(self):
        looks = list(self.library.looks)
        looks[1] = replace(looks[1], samples=self.lib.look_from_cube(
            b'LUT_3D_SIZE 2\n'+b''.join(f'{r} {g} {b}\n'.encode() for b in (0, 1) for g in (0, 1) for r in (0, 1)),
            source_name='identity.cube', grid=17).samples[:-2]+b'\0\0', identity=False)
        with self.assertRaisesRegex(ValueError, 'not an ISP-only'):
            self.check.analyse(self.lib.Library(tuple(looks)), [])

    def test_chart_patches_follow_the_chart_plane(self):
        # A chart seen in perspective: the patch centres come from the projective map of its corners.
        h = np.array([[3000.0, 400.0, 1500.0], [-300.0, 2200.0, 1200.0], [0.12, 0.08, 1.0]])
        grid = np.array([[column/5, row/3, 1] for row in range(4) for column in range(6)]) @ h.T
        centres = grid[:, :2]/grid[:, 2:]
        corners = centres[[0, 5, 23, 18]].ravel()
        regions = np.array(self.check.chart_regions(corners, 8256, 5504))
        np.testing.assert_allclose((regions[:, :2]+regions[:, 2:])/2*[8256, 5504], centres, atol=1e-6)
        for bad in (corners[[0, 1]*4], np.r_[-10, corners[1:]], corners.reshape(4, 2)[[1, 0, 3, 2]].ravel(),
                    np.r_[corners[:7], np.nan]):
            with self.assertRaisesRegex(ValueError, 'corners'):
                self.check.chart_regions(bad, 8256, 5504)
        # Patch centres inside the frame whose sample squares are not.
        with self.assertRaisesRegex(ValueError, 'outside the JPEG'):
            self.check.chart_regions([1, 30, 550, 31, 550, 370, 1, 372], 600, 400)

    def test_jpeg_captures_are_read_with_their_look_and_exposure(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('Pillow is needed to write and read JPEG captures')
        look = self.library.looks[1]
        xmp = (b'<x:xmpmeta xmlns:x="adobe:ns:meta/"><rdf:RDF><rdf:Description>'
               b'<photolut:Applied>True</photolut:Applied><photolut:TransformSHA256>'+look.id.hex().encode() +
               b'</photolut:TransformSHA256></rdf:Description></rdf:RDF></x:xmpmeta>')
        image = Image.new('YCbCr', (300, 200), (120, 110, 150))
        exif = Image.Exif()
        exif.get_ifd(0x8769).update({0x829a: 1/125, 0x829d: 8.0, 0x8827: 400, 0x9204: -1.0})
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'DSC_0001.JPG'
            buffer = io.BytesIO()
            image.save(buffer, 'JPEG', quality=100, subsampling=0, exif=exif, xmp=xmp)
            path.write_bytes(buffer.getvalue())
            ids = {l.id.hex(): l.name for l in self.library.looks}
            capture = self.check.read_capture(path, ids, 'wedge')
            self.assertEqual((capture.look, capture.iso, capture.bias), (look.name, 400.0, -1.0))
            self.assertAlmostEqual(capture.exposure, 4/(125*64))
            self.assertIsNone(capture.ycc)
            np.testing.assert_allclose(self.check.measured(capture, False).ycc, [[120, 110, 150]], atol=1)
            self.assertIsNone(capture.raw)
            # The command line: a lone capture is evidence, but incomplete (exit 2); bad corners are an error.
            library = Path(folder)/'looks.bin'
            self.lib.write(library, self.library, mode='create')
            tool = [sys.executable, '-B', str(ROOT/'tools/check_photo_lut_log.py'), 'analyse', str(library)]
            run = subprocess.run([*tool, '--wedge', folder, '--output', str(Path(folder)/'evidence.json')],
                                 capture_output=True, text=True)
            self.assertEqual(run.returncode, 2, run.stderr)
            self.assertIn('"verdict": "incomplete"', (Path(folder)/'evidence.json').read_text())
            run = subprocess.run([*tool, '--wedge', folder, '--chart', folder, '--corners', '0,0,0,0,0,0,0,0'],
                                 capture_output=True, text=True)
            self.assertEqual((run.returncode, run.stderr.startswith('ERROR: ')), (2, True), run.stderr)
            # Only what a gate reads is decoded: a stray JPEG without EXIF, or a broken NEF beside a probe
            # frame, is no error; a broken NEF of a reference ISO 400 frame standing for its slot is.
            Image.new('RGB', (30, 20)).save(Path(folder)/'stray.jpg')
            (Path(folder)/'DSC_0001.NEF').write_bytes(b'not a raw file')
            self.assertEqual([c.look for c in self.check.read_folder(Path(folder), ids, 'wedge')], [look.name, ''])
            reference = self.library.looks[0]
            path.write_bytes(buffer.getvalue().replace(look.id.hex().encode(), reference.id.hex().encode()))
            capture = self.check.read_capture(path, ids, 'wedge')
            self.assertTrue(capture.paired)
            with self.assertRaisesRegex(ValueError, "DSC_0001.NEF: the reference's NEF cannot be read"):
                self.check.measured(capture, True)
            # A frame naming no slot (here, as a chart at -1 EV) is never read; a zero aperture is no exposure.
            self.assertIsNone(self.check.read_capture(path, ids, 'chart').source)
            exif.get_ifd(0x8769)[0x829d] = 0.0
            zero = io.BytesIO()
            image.save(zero, 'JPEG', quality=100, subsampling=0, exif=exif, xmp=xmp.replace(
                look.id.hex().encode(), reference.id.hex().encode()))
            path.write_bytes(zero.getvalue())
            # The reference frame with no exposure stands for no slot, so its broken NEF is not read either.
            capture = self.check.read_capture(path, ids, 'wedge')
            self.assertTrue(np.isnan(capture.exposure) and capture.source is None)
            path.write_bytes(buffer.getvalue().replace(b'True', b'Fals'))
            self.assertEqual(self.check.read_capture(path, ids, 'wedge').look, '')


@unittest.skipUnless(fit is not None and SLOW, 'set Z8_PHOTO_LUT_SLOW=1 to build the production diagnostic library')
class ProductionLibraryTests(LogCheckTests):
    """Every check above, and the highlight shoulder, on the library the tool writes for the camera."""
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.library = cls.check.build_library()
        cls.models = cls.check.models(cls.library)

    def test_a_grey_point_on_the_shoulder_is_unmeasured(self):
        # The production reference renders scenes 0.76 stop apart as the first ISO 6400 JPEG, and greens 0.4 stop
        # apart (red and blue alike) as the second: each inversion matches, but the frame resolves neither the grey's
        # level nor its green, so the exposure gate is unmeasured.
        for ycc in ([233.0, 127.0, 128.0], [232.0, 127.0, 127.0]):
            report = self.shoot(edit=lambda c: replace(c, ycc=np.array([ycc])) if c.name == 'ISO 6400' else c)
            self.assertNotIn('stops_from_compiler_grey', report['reference']['6400'])
            self.assertEqual((report['gates']['exposure'], report['verdict']), (None, 'incomplete'))
            self.assertIn('exposure: no grey point at ISO 6400', ' '.join(report['unmeasured']))

    def test_near_misses_of_the_coarse_grid_are_found(self):
        # Production frames whose free channels the coarse grid misses by about 1.5009 codes, beside an input
        # within 1.4999 (a frame of the toe, red and blue free), and two whose only matches lie in another basin
        # than the coarse grid's best point (green and blue free, renders constructed 1.498 codes off).
        check, reference = self.check, self.models[self.check.REFERENCE][1]
        self.assertTrue(check.proportional(
            reference, np.full(3, 37/255), np.array([3.2139219074898677, 3.2377660313177734, 3.2482732640696463]),
            np.array([0, 2]), np.array([3.1539821310159653, 3.1556106234423478, 2.6067238002785804])))
        for level, hue, offset in ((260, [1, 1, 1], [0.0625, -0.0375]), (4000, [0.93, 1, 1.07], [0.0125, 0.0125])):
            centre = np.log2(level*np.array(hue))
            match = centre.copy()
            match[1:] += offset
            render = lambda x: fit.model(reference, 2.0**x[None])[0]
            tangents = [(render(match+step)-render(match-step))/2e-5 for step in np.eye(3)[1:]*1e-5]
            display = render(match)+np.sign(np.cross(*tangents))*1.498/255
            self.assertTrue(check.proportional(reference, display, centre, np.array([1, 2]), centre), level)

    def test_an_unmatched_frame_waits_for_the_reference_wedge(self):
        # The +3 frame of this bracket (written in whole codes, actually 0.32 stop long) only matches from the scene
        # the whole ISO 400 reference wedge implies: without its -3 frame the retry misses, and the verdict waits.
        check = self.check

        def frame(look, bias, shift=0.0, iso=400, name=None):
            card = np.array([1710.501674, 1651.808061, 1377.889223])
            capture = self.capture(look, card*2.0**shift, iso=iso, bias=bias, name=name or f'{look} {bias:+d}')
            return replace(capture, ycc=np.round(capture.ycc), exposure=2.0**(bias+shift))
        wedge = [frame(check.REFERENCE, b, 0.32 if b == 3 else 0.0) for b in range(-5, 4)]
        wedge += [frame(check.PROBE, b) for b in range(-5, 4)] + [frame(check.SPLIT, b, -0.32) for b in range(-5, 4)]
        wedge += [frame(check.REFERENCE, 0, iso=iso, name=f'ISO {iso}') for iso in (64, 1600, 6400)]
        chart = [self.capture(look, self.chart, name=look) for look in (check.REFERENCE, check.PROBE, check.SPLIT)]
        self.assertEqual(check.analyse(self.library, wedge, chart)['verdict'], 'go')
        report = check.analyse(self.library, [c for c in wedge if c.name != f'{check.REFERENCE} -3'], chart)
        self.assertEqual(report['reference']['400']['unmatched'], [f'{check.REFERENCE} +3'])
        self.assertEqual((report['gates']['exposure'], report['verdict']), (None, 'incomplete'))

    def test_a_faithful_wedge_up_the_highlight_shoulder_passes(self):
        # A bright card whose +3 frame lies on the production reference's highlight shoulder, its actual exposure
        # 0.32 stop long (within the tolerance) and the split tone's 0.32 short: rendered exactly by the model and
        # with raw values proportional to the scene, it must pass. The model does not resolve that +3 scene, so
        # it measures no exposure relation.
        check = self.check

        def frame(look, bias, shift=0.0, iso=400, name=None):
            card = np.array([2977.25, 3369.409, 3683.067])*2.0**shift
            capture = self.capture(look, card, iso=iso, bias=bias, name=name or f'{look} {bias:+d}')
            return replace(capture, exposure=2.0**(bias+shift))
        wedge = [frame(check.REFERENCE, b, 0.32 if b == 3 else 0.0) for b in range(-5, 4)]
        wedge += [frame(check.PROBE, b) for b in range(-5, 4)] + [frame(check.SPLIT, b, -0.32) for b in range(-5, 4)]
        wedge += [frame(check.REFERENCE, 0, iso=iso, name=f'ISO {iso}') for iso in (64, 1600, 6400)]
        chart = [self.capture(look, self.chart, name=look) for look in (check.REFERENCE, check.PROBE, check.SPLIT)]
        report = check.analyse(self.library, wedge, chart)
        self.assertEqual(report['verdict'], 'go', report['gates'])
        unresolved = {u['capture']: u['channels'] for u in report['reference']['400']['unresolved']}
        self.assertIn('N-Log Reference +3', unresolved)
        self.assertIn('N-Log Reference +3', next(u for u in report['unmeasured']
                                                 if u.startswith('raw proportionality')))
        # The +3 raw a quarter off in a channel the model does not resolve there still fails the raw gate.
        channel = 'RGB'.index(unresolved['N-Log Reference +3'][0])
        wedge = [replace(c, raw=c.raw*np.where(np.arange(3) == channel, 0.25, 1.0)) if c.name == 'N-Log Reference +3'
                 else c for c in wedge]
        report = check.analyse(self.library, wedge, chart)
        self.assertEqual((report['raw_wedge']['unmatched'], report['gates']['raw']), (['N-Log Reference +3'], False))


if __name__ == '__main__':
    unittest.main()
