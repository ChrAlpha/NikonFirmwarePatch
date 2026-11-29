#!/usr/bin/env python3
# /// script
# requires-python = ">=3.12"
# dependencies = ["numpy==2.5.4", "scipy==1.18.1", "colour-science==0.4.7", "Pillow==12.3.0", "rawpy==0.27.1"]
# ///
"""Check on a Z8 that Log looks render as the compiler models their tables (photo-lut group).

  library OUT      Write a new library of diagnostic looks, all N-Log and ISP only (no CPU residual):
                   N-Log Reference (the N-Log encoding itself), N-Log Channel Probe (a different tone
                   curve per RGB channel, which one shared curve cannot render) and N-Log Split Tone (a
                   film look with teal shadows and warm highlights).
  analyse LIBRARY  Measure the captures against each look's model and print the evidence as JSON.

The N-Log Reference look is the measuring instrument: inverting its model on a capture gives the scene
input of that exposure, from which every other look's output is predicted and compared. No scene
calibration is assumed beyond what the compiler assumes.

Shooting (tripod, steady flicker-free light, the photo-lut firmware with this library loaded):
  camera   NEF lossless compressed + JPEG fine (large), FX, colour space sRGB, Active D-Lighting off,
           vignette control and diffraction compensation off, auto ISO off, aperture priority (A),
           matrix metering, manual focus, white balance PRE measured on the grey card.
  wedge/   An 18 % grey card filling the frame centre. For each look, ISO 400 with exposure
           compensation -5, -4, ... +3 EV; for N-Log Reference also compensation 0 at ISO 64, 1600 and
           6400. Keep each NEF next to its JPEG.
  chart/   A 24-patch ColorChecker, same light and framing for every look, ISO 400, compensation 0,
           shot in landscape, NEF beside each JPEG; pass the centres of its four corner patches
           (top-left first, clockwise, dark skin top-left) as --corners in the JPEG's stored pixels.

Analyse with the very library file the camera loaded: each JPEG names its look in its photo LUT XMP
(TransformSHA256); a capture without it was rendered natively and is reported, not used. Every look
must be ISP only. A frame stands for its compensation only if its actual exposure (t ISO / N^2) is
within 1/3 stop of that compensation applied to the reference's compensation 0 frame; of several, the
first by file name stands and the rest are listed unused. A region the model renders inside the 8-bit
range counts even if it clipped, with its error, and is named when the model renders it clear of the
range's ends. Gates: exposure (the reference is linear over the ISO 400 wedge and has a grey point
at ISO 64, 400, 1600 and 6400; no frame clips unexpectedly or shows a colour inside the 8-bit range
that the model's inversion cannot match; the offset from the compiler's grey is reported per ISO),
raw (along that wedge each channel of the reference's Log input is proportional to the same NEF raw
channel), channels (N-Log Channel Probe within dE00 2 of its model on average, every channel
permutation or single shared curve at least 3 worse) and split tone (N-Log Split Tone within dE00
p95 < 2), each of the last two on at least 5 wedge and 18 chart regions with none clipped. Each
linearity fits a channel (exposure: green) only on the frames whose scene the model resolves in it:
where the model is too flat to tell the channel from the value its exposure implies (a shoulder or
toe), that frame's channel is left out, and some input within 0.1 stop of proportional to its raw,
at the ratio the resolved frames give, only has to render the frame, a check that can contradict but
not confirm proportionality there, so the report lists those channels as unmeasured; a frame whose
search neither finds such an input nor misses by more than its resolution leaves the gate
incomplete. A grey point needs its frame resolved in green and in level (the scene, or its green
alone, a third of a stop brighter or darker must not render it too), and a look's wedge counts once
the reference's ISO 400 wedge is complete and fits its scale. A gate fails once the captures
contradict the model and what the contradiction rests on is complete: a clipped chart region at
once; a frame the model cannot match, a clipped wedge frame, a raw at odds with its JPEG beyond the
search's resolution, or a linearity out of its limits once the reference's ISO 400 wedge (with its
NEFs for raw) is; a look's statistics once its own part is too. It stays incomplete while a capture
it needs is missing or the captures cannot measure it (too few frames or regions inside the 8-bit
range, or resolved), each such reason listed as unmeasured. The verdict is go only with every
capture present. The best linear map from the chart's raw values to the reference's Log input is
reported as evidence: how the body composes white balance into M1 is not modelled, so it is no gate,
and the reference is not compared with an independent RAW development.
"""
import argparse
from dataclasses import dataclass, replace
import itertools
import json
from pathlib import Path
import re
import sys
import warnings

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
with warnings.catch_warnings():
    warnings.simplefilter('ignore')
    import colour
from z8photolut import fit, library as lib  # noqa: E402
from z8photolut.basis import BY_KEY  # noqa: E402

REFERENCE, PROBE, SPLIT = 'N-Log Reference', 'N-Log Channel Probe', 'N-Log Split Tone'
NLOG = BY_KEY['n-log/bt2020']
GRID = 17                                   # identity residual: the smallest runtime grid
CENTRE = 0.2                                # wedge region: centre square, this fraction of the short side
PATCH = 0.3                                 # chart sample: this fraction of the patch pitch
USABLE = (4/255, 250/255)                   # display RGB range of a measurement away from the 8-bit ends
INSIDE = (8/255, 246/255)                   # a prediction this far inside makes a measurement outside a clip
# Hardware channel c applies the card's curve HYPOTHESES[name][c]: the identity, every permutation,
# and one shared curve.
HYPOTHESES = {''.join('RGB'[i] for i in p): p for p in itertools.permutations(range(3))}
HYPOTHESES.update(GGG=(1, 1, 1), RRR=(0, 0, 0), BBB=(2, 2, 2))
STILL_ISOS, WEDGE_ISO, WEDGE_BIASES = (64, 400, 1600, 6400), 400, tuple(range(-5, 4))
MIN_POINTS, CHART_POINTS = 5, 18                    # rendered-inside regions a look needs: wedge, chart
EXPOSURE_TOLERANCE = 1/3                            # stops between a frame's exposure and its compensation
LINEARITY_SLOPE, LINEARITY_RMS = 0.05, 0.1         # reference wedge: |slope - 1| and RMS, stops
MODEL_DE00, CHANNEL_MARGIN = 2.0, 3.0               # dE00 vs a look's model; probe: vs any other channel use


# ---- diagnostic looks --------------------------------------------------------
def cube_text(title, size, render):
    g = np.linspace(0, 1, size)
    b, gg, r = np.meshgrid(g, g, g, indexing='ij')
    code = np.stack([r.ravel(), gg.ravel(), b.ravel()], 1)
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')
        values = np.clip(render(code), 0, 1)
    return '\n'.join([f'TITLE "{title}"', f'LUT_3D_SIZE {size}',
                      *(' '.join(f'{v:.6f}' for v in row) for row in values)]).encode()+b'\n'


def split_tone(code):
    linear = np.maximum(colour.log_decoding(code, 'N-Log'), 0)
    grey = linear.mean(1, keepdims=True)
    graded = np.maximum(grey+1.25*(linear-grey), 0)*[1.06, 1.0, 0.92]
    display = np.clip(graded/(graded+0.6)*1.6, 0, 1)**(1/2.4)
    return display+(display.mean(1, keepdims=True)-0.45)*[0.16, 0.02, -0.16]


def diagnostic_cubes():
    return {REFERENCE: cube_text(REFERENCE, 2, lambda c: c),
            PROBE: cube_text(PROBE, 33, lambda c: c**np.array([0.75, 1.0, 1.4])),
            SPLIT: cube_text(SPLIT, 33, split_tone)}


def build_library():
    """The diagnostic looks, ISP only."""
    looks = []
    for name, raw in diagnostic_cubes().items():
        print(f'Compiling {name}...', file=sys.stderr, flush=True)
        looks.append(lib.look_from_cube(raw, source_name=f'{name}.cube', basis=NLOG.key, grid=GRID,
                                        fit_options=dict(isp_only=True)))
    return lib.Library(tuple(looks))


# ---- captures ----------------------------------------------------------------
@dataclass(frozen=True)
class Capture:
    name: str
    look: str               # the look the JPEG's XMP claims, '' when rendered natively
    iso: float
    exposure: float         # relative sensor exposure: t ISO / (100 N^2)
    bias: float             # exposure compensation, EV
    ycc: object = None      # mean 8-bit Y'CbCr per region, regions x 3, once read
    raw: object = None      # mean black-subtracted raw R, G, B per region, once read
    nef: object = None      # the NEF beside the JPEG, if any
    source: object = None   # (JPEG, chart corners or None) to read the means from, for a capture that can stand

    @property
    def paired(self):
        return self.raw is not None or self.nef is not None


def xmp_look(raw, ids):
    """The look a JPEG's photo LUT XMP claims as applied, '' if none."""
    claimed = re.search(rb'<photolut:Applied>True</photolut:Applied>', raw)
    digest = re.search(rb'<photolut:TransformSHA256>([0-9a-f]{64})</photolut:TransformSHA256>', raw)
    if not claimed or not digest:
        return ''
    if digest.group(1).decode() not in ids:
        raise ValueError('A capture claims a look that is not in this library: analyse with the library file '
                         'the camera loaded')
    return ids[digest.group(1).decode()]


def wedge_regions():
    return [(0.5-CENTRE/3, 0.5-CENTRE/2, 0.5+CENTRE/3, 0.5+CENTRE/2)]     # 3:2 frame: a centre square


def chart_quad(corners):
    """The four corner patch centres as given (top-left first, clockwise), checked: finite, not negative, a
    convex chart at least 40 pixels across."""
    quad = np.array(corners, float).reshape(4, 2)
    edges = np.roll(quad, -1, axis=0)-quad
    if not np.isfinite(quad).all() or (quad < 0).any():
        raise ValueError('--corners must lie inside the JPEG')
    if (fit._cross(edges, np.roll(edges, -1, axis=0)) <= 0).any() or np.linalg.norm(edges, axis=1).min() < 40:
        raise ValueError('--corners must be the top-left, top-right, bottom-right and bottom-left patch centres '
                         'of a chart at least 40 pixels across')
    return quad


def chart_regions(corners, width, height):
    """24 patch squares (fractions of the frame) from the centres of the four corner patches, in the JPEG's
    stored pixel grid, through the projective map of the chart plane."""
    quad = chart_quad(corners)
    if (quad[:, 0] >= width).any() or (quad[:, 1] >= height).any():
        raise ValueError('--corners must lie inside the JPEG')
    # Homography from the unit square (patch columns 0..5 -> 0..1, rows 0..3 -> 0..1) to the corners.
    unit = np.array([[0, 0], [1, 0], [1, 1], [0, 1]], float)
    system = [row for (u, v), (x, y) in zip(unit, quad) for row in
              ([u, v, 1, 0, 0, 0, -u*x, -v*x], [0, 0, 0, u, v, 1, -u*y, -v*y])]
    h = np.append(np.linalg.solve(np.array(system), quad.ravel()), 1).reshape(3, 3)
    centres = np.array([[column/5, row/3, 1] for row in range(4) for column in range(6)]) @ h.T
    centres = centres[:, :2]/centres[:, 2:]
    half = PATCH*min(np.linalg.norm(centres[1]-centres[0]), np.linalg.norm(centres[6]-centres[0]))/2
    if (centres-half < 0).any() or (centres[:, 0]+half > width).any() or (centres[:, 1]+half > height).any():
        raise ValueError('--corners put chart patches outside the JPEG')
    return [((x-half)/width, (y-half)/height, (x+half)/width, (y+half)/height) for x, y in centres]


def region_means(image, channels, regions, reduce):
    height, width = image.shape[:2]
    out = []
    for x0, y0, x1, y1 in regions:
        area = (slice(int(y0*height), int(y1*height)), slice(int(x0*width), int(x1*width)))
        out.append(reduce(image[area], None if channels is None else channels[area]))
    return np.array(out, float)


def raw_means(nef, regions):
    """Mean black-subtracted raw R, G, B per region; the regions are fractions of the sensor's stored grid,
    which the JPEG shares."""
    import rawpy
    with rawpy.imread(str(nef)) as r:
        black = np.array(r.black_level_per_channel, float)
        index = {c: [i for i, d in enumerate(r.color_desc.decode()) if d == c] for c in 'RGB'}

        def reduce(values, colours):
            means = [(values[colours == k]-black[k]).mean() for k in range(4)]
            return [np.mean([means[k] for k in index[c]]) for c in 'RGB']
        return region_means(r.raw_image_visible.astype(float), r.raw_colors_visible, regions, reduce)


def read_capture(jpeg, ids, part, corners=None):
    """A capture of a part (wedge or chart) by its metadata: XMP look, ISO, compensation and exposure, its
    NEF's presence, and, if it names a slot with a valid exposure, where its region means are read from
    (measured() reads them only for the captures that stand). An exposure without a finite, positive shutter
    time, aperture and ISO is NaN, so the capture stands for no slot."""
    from PIL import Image
    look = xmp_look(jpeg.read_bytes(), ids)
    with Image.open(jpeg) as image:
        ifd = image.getexif().get_ifd(0x8769)
        t, number, iso, bias = (float(ifd.get(tag, np.nan)) for tag in (0x829a, 0x829d, 0x8827, 0x9204))
        valid = all(np.isfinite(v) and v > 0 for v in (t, number, iso))
        exposure = t*iso/(100*number**2) if valid else np.nan
        nef = next((p for p in (jpeg.with_suffix('.NEF'), jpeg.with_suffix('.nef')) if p.exists()), None)
        if not valid or (part, look, iso, round(bias, 1)) not in SLOTS:
            return Capture(jpeg.name, look, iso, exposure, bias, nef=nef)
    return Capture(jpeg.name, look, iso, exposure, bias, nef=nef, source=(jpeg, corners))


def measured(capture, nef):
    """The capture with its region means read from its JPEG (chart patches located in its own frame), and
    with nef from its NEF too."""
    import rawpy
    from PIL import Image
    if capture.source is None:
        return capture
    jpeg, corners = capture.source
    ycc, raw = capture.ycc, capture.raw
    with Image.open(jpeg) as image:
        regions = chart_regions(corners, *image.size) if corners else wedge_regions()
        if ycc is None:
            image.draft('YCbCr', image.size)
            if image.mode != 'YCbCr':
                raise ValueError(f'{jpeg.name}: not a Y\'CbCr JPEG')
            ycc = region_means(np.asarray(image), None, regions, lambda values, _: values.reshape(-1, 3).mean(0))
    if nef and raw is None and capture.nef is not None:
        try:
            raw = raw_means(capture.nef, regions)
        except (rawpy.LibRawError, OSError, ValueError) as error:
            raise ValueError(f'{capture.nef.name}: the reference\'s NEF cannot be read ({error})') from error
    return replace(capture, ycc=ycc, raw=raw)


def read_folder(folder, ids, part, corners=None):
    files = sorted(p for p in Path(folder).iterdir() if p.suffix.lower() in ('.jpg', '.jpeg'))
    if not files:
        raise ValueError(f'{folder} holds no JPEG captures')
    return [read_capture(p, ids, part, corners) for p in files]


# ---- analysis ----------------------------------------------------------------
def usable(display):
    return ((display >= USABLE[0]) & (display <= USABLE[1])).all(-1)


def models(library):
    """Each look's basis and tables. Only ISP-only looks (identity residual) are measured: any other grid
    runs the CPU pass, which the model of the tables does not describe."""
    for look in library.looks:
        if not look.isp or not look.identity:
            raise ValueError(f'{look.name!r} is not an ISP-only Log look; rebuild the library with this tool')
    return {l.name: (BY_KEY[l.basis], fit.tables_from_isp(l.isp, BY_KEY[l.basis])) for l in library.looks}


def to_basis(x, source, target):
    """Scene input in one basis' curve units to another's (the compiler's camera-to-basis matrices)."""
    return x @ (fit.camera_to_basis(target) @ np.linalg.inv(fit.camera_to_basis(source))).T


def invert(tables, display, guess=None):
    """Scene inputs rendering these displays, which of them match within 1.5 codes, and which are the guess. A
    guess (one scene per display) seeds the inversion and stands wherever it matches better than where the
    inversion ends."""
    seeds = np.concatenate([fit.scene_samples(20000, 11, NLOG, fit.GREY),
                            np.repeat(fit.GREY*2.0**np.linspace(-9, 6, 600)[:, None], 3, 1),
                            *([] if guess is None else [guess])])
    x = fit.invert(tables, display, seeds)
    error, guessed = np.abs(fit.model(tables, x)-display).max(1), np.zeros(len(display), bool)
    if guess is not None:
        guess_error = np.abs(fit.model(tables, guess)-display).max(1)
        guessed = guess_error < error
        x[guessed], error[guessed] = guess[guessed], guess_error[guessed]
    return x, error < 1.5/255, guessed


def proportional(tables, display, scene, free, implied):
    """Whether an input renders the frame (display) within tolerance with its channels free anywhere within
    LINEARITY_RMS of implied and the rest at scene (log2 curve units): True where a coarse grid or a fine one finds
    one, False where the fine grid's least error clears the tolerance by more than the largest change of error
    between its neighbouring points (its empirical resolution, not a bound between them), and None between."""
    def errors(points):
        steps = np.linspace(-LINEARITY_RMS, LINEARITY_RMS, points)
        x = np.repeat(scene[None], points**len(free), 0)
        x[:, free] = implied[free]+np.array(list(itertools.product(steps, repeat=len(free))))
        return np.abs(fit.model(tables, 2.0**x)-display).max(1).reshape((points,)*len(free))
    if errors(9).min() < 1.5/255:
        return True
    fine = errors(33)
    if fine.min() < 1.5/255:
        return True
    between = max((np.abs(np.diff(fine, axis=axis)).max() for axis in range(len(free))), default=0.0)
    return False if fine.min()-between >= 1.5/255 else None


def percentiles(values):
    values = np.asarray(values, float)
    return dict(n=len(values), mean=float(values.mean()), p95=float(np.percentile(values, 95)), max=float(values.max()))


def rounded(value):
    """The report as printed: measurements to four decimals (the gates decide on full precision)."""
    if isinstance(value, dict):
        return {k: rounded(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [rounded(v) for v in value]
    return round(value, 4) if isinstance(value, float) else value


# The captures the gates need, as part, look, ISO and compensation: on the wedge every look at WEDGE_ISO over
# WEDGE_BIASES and the reference at compensation 0 at every STILL_ISOS; on the chart every look at WEDGE_ISO and
# compensation 0. The reference's ISO 400 wedge and chart need their NEFs.
SLOTS = ([('wedge', look, WEDGE_ISO, b) for look in (REFERENCE, PROBE, SPLIT) for b in WEDGE_BIASES]
         + [('wedge', REFERENCE, iso, 0) for iso in STILL_ISOS if iso != WEDGE_ISO]
         + [('chart', look, WEDGE_ISO, 0) for look in (REFERENCE, PROBE, SPLIT)])


def assign(wedge, chart):
    """The capture standing for each slot, and what each empty slot lacks: a JPEG of its look, ISO and
    compensation; one whose actual exposure (t ISO / N^2) is within EXPOSURE_TOLERANCE stops of that
    compensation applied to the exposure of the reference's compensation 0 frame standing for the same part
    and ISO; or, for the reference's ISO 400 slots, its NEF. Of several qualifying captures the first by file
    name stands; only a slot that needs a NEF prefers the first with one."""
    def pick(candidates, nef):
        paired = [c for c in candidates if c.paired]
        return (paired if nef and paired else candidates)[0] if candidates else None
    captures = dict(wedge=sorted(wedge, key=lambda c: c.name), chart=sorted(chart, key=lambda c: c.name))

    def labelled(part, look, iso, bias):
        return [c for c in captures[part] if c.look == look and c.iso == iso and round(c.bias, 1) == bias
                and np.isfinite(c.exposure) and c.exposure > 0]
    anchor = {(part, iso): pick(labelled(part, REFERENCE, iso, 0), iso == WEDGE_ISO)
              for part, iso in {(slot[0], slot[2]) for slot in SLOTS}}
    filled, missing = {}, []
    for slot in SLOTS:
        part, look, iso, bias = slot
        base, nef = anchor[part, iso], look == REFERENCE and iso == WEDGE_ISO
        named = [c for c in captures[part] if c.look == look and c.iso == iso and round(c.bias, 1) == bias]
        exposed = [c for c in labelled(*slot)
                   if base and abs(np.log2(c.exposure/base.exposure)-bias) <= EXPOSURE_TOLERANCE]
        if exposed:
            filled[slot] = pick(exposed, nef)
        lacks = ('JPEG' if not named else 'exposure' if not exposed else
                 'NEF' if nef and not filled[slot].paired else None)
        if lacks:
            missing.append(dict(part=part, look=look, iso=iso, bias=bias, lacks=lacks))
    return filled, missing


def clipped(predicted, measured):
    """Per region and channel: measured at an 8-bit end of the usable range that the model renders the
    channel clear of (INSIDE)."""
    return ((measured < USABLE[0]) & (predicted >= INSIDE[0])) | ((measured > USABLE[1]) & (predicted <= INSIDE[1]))


def reference_scene(captures, tables):
    """Per ISO: the wedge's scene input per unit exposure and its linearity, each channel fitted on the frames
    whose scene the model resolves in that channel, and the grey point; the frames the model cannot match, the
    channels of matched frames it does not resolve, and the frames that clipped although their exposure renders
    inside the 8-bit range (judged by the ISO's own frames, or the ISO 400 wedge's for an ISO without a usable
    one). Also each matched capture with its scene input and the channels of it the model resolves."""
    frames = {iso: [c for c in captures if c.iso == iso] for iso in sorted({c.iso for c in captures})}
    out, scale, inferred, measured = {}, {}, [], {}

    def per_exposure(display, h, ok, x):
        # The scene input per unit exposure that renders the matched frames best, so the frames where the model is
        # steep tell it most, starting from the median of their inverted inputs.
        from scipy.optimize import least_squares
        start = np.median(np.log2(np.maximum(x[ok], 1e-9)/h[ok, None]), axis=0)
        return 2.0**least_squares(lambda e: (fit.model(tables, 2.0**e*h[ok, None])-display[ok]).ravel(), start).x
    for iso, shots in frames.items():
        display, h = np.array([fit.jpeg_display(c.ycc)[0] for c in shots]), np.array([c.exposure for c in shots])
        measured[iso] = display, h, *invert(tables, display)[:2]
    first = {iso: per_exposure(d, h, usable(d) & r, x) for iso, (d, h, x, r) in measured.items()
             if (usable(d) & r).any()}
    for iso, shots in frames.items():
        display, h, x, reached = measured[iso]
        resolved = np.repeat((usable(display) & reached)[:, None], 3, 1)
        # A frame in range the inversion missed gets another start: the scene its exposure implies. Where that
        # scene itself stands, the frame follows the exposure relation but measures nothing about it.
        retry, base, rows = usable(display) & ~reached, first.get(iso, first.get(WEDGE_ISO)), []
        if retry.any() and base is not None:
            again, hit, guessed = invert(tables, display[retry], base[None, :]*h[retry, None])
            rows = np.flatnonzero(retry)[hit]
            x[rows], reached[rows], resolved[rows] = again[hit], True, ~guessed[hit, None]
        ok = usable(display) & reached
        # Where the model is too flat to tell scenes apart (a highlight shoulder, a toe), a channel can lie off the
        # exposure relation while the frame renders within tolerance with the exposure's values in place of every
        # such channel: there the frame follows the model but measures nothing about the relation.
        if ok.any():
            scale[iso] = per_exposure(display, h, ok, x) if len(rows) else first[iso]
            implied = scale[iso][None, :]*h[:, None]
            off = resolved & (np.abs(np.log2(np.maximum(x, 1e-9)/implied)) > LINEARITY_RMS)
            agrees = np.abs(fit.model(tables, np.where(off, implied, x))-display).max(1) < 1.5/255
            resolved &= ~(off & agrees[:, None])
        measured[iso] = display, h, x, ok, reached, resolved
        inferred += [(c, value, r) for c, value, r, good in zip(shots, x, resolved, ok) if good]
    for iso, shots in frames.items():
        display, h, x, ok, reached, resolved = measured[iso]
        # A frame inside the 8-bit range that the inversion cannot match within its tolerance, even with the
        # scene its exposure implies among the seeds: the camera does not follow the model.
        entry = dict(frames=len(shots), usable=int(ok.sum()), resolved=[int(n) for n in resolved.sum(0)],
                     unmatched=[c.name for c, shown, good in zip(shots, usable(display), reached)
                                if shown and not good],
                     unresolved=[dict(capture=c.name, channels=''.join(n for n, r in zip('RGB', rows) if not r))
                                 for c, good, rows in zip(shots, ok, resolved) if good and not rows.all()])
        if iso in scale or WEDGE_ISO in scale:
            expected = np.clip(fit.model(tables, scale.get(iso, scale.get(WEDGE_ISO))[None, :]*h[:, None]), 0, 1)
            entry['unexpected_clipping'] = [c.name for c, lost in zip(shots, clipped(expected, display).any(1))
                                            if lost]
        green = resolved[:, 1]
        if green.sum() >= MIN_POINTS:
            slope, offset = np.polyfit(np.log2(h[green]), np.log2(x[green, 1]), 1)
            rms = np.sqrt(np.mean((np.log2(x[green, 1])-(slope*np.log2(h[green])+offset))**2))
            entry.update(slope=float(slope), rms_stops=float(rms))
        # The grey point needs a compensation 0 frame the model resolves in green, in level and in green alone: the
        # scene, or its green, a third of a stop (the exposure tolerance) up or down must not render it too.
        zero = [i for i, c in enumerate(shots) if round(c.bias, 1) == 0 and resolved[i, 1]]
        if zero:
            i = zero[0]
            g0 = np.where(resolved[i], x[i], scale[iso]*h[i])
            steps = np.array([[-1, -1, -1], [1, 1, 1], [0, -1, 0], [0, 1, 0]])*EXPOSURE_TOLERANCE
            if (np.abs(fit.model(tables, g0[None, :]*2.0**steps)-display[i]).max(1) >= 1.5/255).all():
                entry.update(grey_point=[float(v) for v in g0],
                             stops_from_compiler_grey=float(np.log2(g0[1]/fit.GREY)))
        out[str(int(iso))] = entry
    return out, scale, inferred


def compare_look(basis, tables, scene, reference_basis, hypotheses):
    """dE00 of the capture regions the look's model renders inside the 8-bit range, for each channel
    hypothesis given; a region that clipped there anyway counts, with its error. Every region with a channel
    clipped that the model renders clear of that end is named with those channels. scene: (capture, scene
    input per region in the reference basis, NaN where unknown)."""
    m1, curves, m2, rows = tables
    errors, losses = {name: [] for name in hypotheses}, []
    for capture, x in scene:
        known = np.isfinite(x).all(1)
        measured = fit.jpeg_display(capture.ycc)[known]
        x = to_basis(x[known], reference_basis, basis)
        predicted = {n: np.clip(fit.model((m1, curves[list(p)], m2, rows), x), 0, 1) for n, p in hypotheses.items()}
        inside = usable(predicted['RGB'])
        lost = clipped(predicted['RGB'], measured)
        for region, channels in zip(np.flatnonzero(known), lost):
            if channels.any():
                losses.append(dict(capture=capture.name, region=int(region),
                                   channels=''.join(c for c, l in zip('RGB', channels) if l)))
        for name in hypotheses:
            errors[name].extend(fit.delta_e(measured[inside], predicted[name][inside]))
    result = dict(de00=percentiles(errors['RGB']) if errors['RGB'] else None, clipped=losses)
    if errors['RGB'] and len(hypotheses) > 1:
        mean = {n: float(np.mean(errors[n])) for n in sorted(hypotheses, key=lambda n: np.mean(errors[n]))}
        result.update(hypotheses=mean, margin=min(v for n, v in mean.items() if n != 'RGB')-mean['RGB'])
    return result


def analyse(library, wedge, chart=()):
    """The evidence and gates, at full precision (main() prints it rounded)."""
    looks = models(library)
    for name in (REFERENCE, PROBE, SPLIT):
        if name not in looks:
            raise ValueError(f'The library has no {name!r} look')
    reference_basis, reference = looks[REFERENCE]

    def compare(name, scene):
        # Only the probe's curves tell the channel hypotheses apart; every other look is checked as rendered.
        return compare_look(*looks[name], scene, reference_basis, HYPOTHESES if name == PROBE else dict(RGB=(0, 1, 2)))
    filled, missing = assign(wedge, chart)
    standing = {id(c) for c in filled.values()}
    filled = {slot: measured(c, slot[1] == REFERENCE and slot[2] == WEDGE_ISO) for slot, c in filled.items()}
    report = dict(library_id=library.id.hex(), native_captures=[c.name for c in (*wedge, *chart) if not c.look],
                  unused_captures=[c.name for c in (*wedge, *chart) if c.look and id(c) not in standing],
                  missing=missing, unmeasured=['comparison of the chart with an independent RAW development'])

    def slots(part, look, iso=WEDGE_ISO):
        return [filled[slot] for slot in SLOTS if slot[:3] == (part, look, iso) and slot in filled]
    references = [c for slot, c in filled.items() if slot[:2] == ('wedge', REFERENCE)]
    report['reference'], scale, inferred = reference_scene(references, reference)
    grey = [e['stops_from_compiler_grey'] for e in report['reference'].values() if 'stops_from_compiler_grey' in e]
    report['grey_spread_stops'] = max(grey)-min(grey) if grey else None
    # Every wedge capture's scene input: the reference's input per unit exposure at ISO 400.
    if WEDGE_ISO in scale:
        report['wedge'] = {name: compare(name, [(c, scale[WEDGE_ISO][None, :]*c.exposure)
                                                for c in slots('wedge', name)]) for name in (REFERENCE, PROBE, SPLIT)}
    chart_reference = slots('chart', REFERENCE)
    if chart_reference:
        r = chart_reference[0]
        x, reached, _ = invert(reference, fit.jpeg_display(r.ycc))
        reached &= usable(fit.jpeg_display(r.ycc))
        per_exposure = np.where(reached[:, None], x/r.exposure, np.nan)
        report['chart_reference_patches_reached'] = int(reached.sum())
        report['chart'] = {name: compare(name, [(c, per_exposure*c.exposure) for c in slots('chart', name)])
                           for name in (PROBE, SPLIT)}
        if r.raw is not None and reached.sum() >= 6:
            # Across colours the camera's Log input should be one linear map of the raw values (white
            # balance and matrix): the relative residual of the best such map.
            matrix = np.linalg.lstsq(r.raw[reached], x[reached], rcond=None)[0]
            spread = np.linalg.norm(r.raw[reached] @ matrix-x[reached], axis=1)/np.linalg.norm(x[reached], axis=1)
            report['raw_chart_relative_rms'] = float(np.sqrt(np.mean(spread**2)))
    raw = [(c, x, resolved) for c, x, resolved in inferred if c.iso == WEDGE_ISO and c.raw is not None]
    if len(raw) >= MIN_POINTS:
        # Along the ISO 400 wedge each channel of the Log input should be proportional to the same raw channel
        # (slope 1 in stops), whatever the shutter and aperture actually delivered: fitted on the frames that
        # resolve the channel, and on the others checked by rendering the input their raw implies.
        captures, resolved = [c for c, *_ in raw], np.array([r for *_, r in raw])
        signal = np.log2(np.maximum(np.array([c.raw[0] for c in captures]), 1e-9))
        scene = np.log2(np.maximum(np.array([x for _, x, _ in raw]), 1e-9))
        fits = [np.polyfit(signal[r, k], scene[r, k], 1) if r.sum() >= MIN_POINTS else None
                for k, r in enumerate(resolved.T)]
        report['raw_wedge'] = dict(
            captures=len(raw), resolved=[int(n) for n in resolved.sum(0)],
            slope=[None if f is None else float(f[0]) for f in fits],
            rms_stops=[None if f is None else float(np.sqrt(np.mean((scene[r, k]-np.polyval(f, signal[r, k]))**2)))
                       for k, (f, r) in enumerate(zip(fits, resolved.T))])
        # A channel the model does not resolve contradicts proportionality where no input within the gate's own
        # tolerance (LINEARITY_RMS) of proportional to its raw, at the ratio of the resolved frames (median
        # scene/raw), renders the frame within tolerance, and is undecided where the search can tell neither; a
        # frame is checked once each channel it leaves unresolved has its fit.
        fitted = np.array([f is not None for f in fits])
        ratio = np.array([np.median(scene[r, k]-signal[r, k]) if r.any() else 0.0 for k, r in enumerate(resolved.T)])
        checked = (resolved | fitted).all(1)
        found = [(c.name, proportional(reference, fit.jpeg_display(c.ycc)[0], s, np.flatnonzero(~r), a))
                 for c, s, a, r, check in zip(captures, scene, signal+ratio, resolved, checked) if check]
        report['raw_wedge'].update(unmatched=[n for n, f in found if f is False],
                                   inconclusive=[n for n, f in found if f is None])
        # Where the JPEG does not resolve a channel it cannot show the input following the raw, only contradict it.
        flat = [c.name+' '+''.join(n for n, r in zip('RGB', rows) if not r)
                for c, rows, check in zip(captures, resolved, checked) if check and not rows.all()]
        if flat:
            report['unmeasured'].append('raw proportionality in channels the model does not resolve (only checked '
                                        'for a contradiction): '+', '.join(flat))
    report['gates'], unmeasured = gates(report)
    report['unmeasured'] += unmeasured
    values = list(report['gates'].values())
    report['verdict'] = ('no-go' if False in values else 'incomplete' if None in values or report['missing']
                         else 'go')
    return report


def gates(report):
    """True / False per gate, and why each undecided one is unmeasured. A gate is False as soon as the captures
    present contradict the model, else None while a capture it needs is missing or the captures cannot measure it
    (too few frames or regions the model renders inside the 8-bit range, or resolves)."""
    def lacks(look, part, isos=STILL_ISOS, what=('JPEG', 'exposure')):
        return any(m['look'] == look and m['part'] == part and m['iso'] in isos and m['lacks'] in what
                   for m in report['missing'])
    # A contradiction decides once what it rests on is complete: a clipped chart region (the reference chart sets its
    # scenes) at once; what the reference's ISO 400 wedge calibrates (its scale and so the scene an unmatched frame's
    # inversion is retried from and a wedge frame's expected clipping, its raw ratio, its linearities) once that
    # wedge is; a look's statistics once its own part is too.
    reference, unmeasured = report['reference'], []
    wedge, every = reference.get(str(WEDGE_ISO), {}), ('JPEG', 'exposure', 'NEF')
    if not lacks(REFERENCE, 'wedge', (WEDGE_ISO,)) and (
            any(e['unmatched'] or e.get('unexpected_clipping') for e in reference.values()) or 'slope' in wedge
            and (abs(wedge['slope']-1) > LINEARITY_SLOPE or wedge['rms_stops'] > LINEARITY_RMS)):
        exposure = False
    elif lacks(REFERENCE, 'wedge'):
        exposure = None
    elif 'slope' in wedge and all('stops_from_compiler_grey' in reference[str(iso)] for iso in STILL_ISOS):
        exposure = True
    else:
        exposure = None
        if 'slope' not in wedge:
            unmeasured.append(f'exposure: fewer than {MIN_POINTS} ISO {WEDGE_ISO} reference frames the model renders '
                              'inside the 8-bit range and resolves in green')
        unmeasured += [f'exposure: no grey point at ISO {iso}, its compensation 0 frame is outside the 8-bit range '
                       'or the model does not resolve it there' for iso in STILL_ISOS
                       if 'stops_from_compiler_grey' not in reference[str(iso)]]
    r = report.get('raw_wedge')
    fits = [(s, e) for s, e in zip(r['slope'], r['rms_stops']) if s is not None] if r else []
    if r and not lacks(REFERENCE, 'wedge', (WEDGE_ISO,), every) and (
            r['unmatched'] or any(abs(s-1) > LINEARITY_SLOPE or e > LINEARITY_RMS for s, e in fits)):
        raw = False
    elif lacks(REFERENCE, 'wedge', (WEDGE_ISO,), every) or lacks(REFERENCE, 'chart', what=every):
        raw = None
    else:
        raw = True if len(fits) == 3 and not r['inconclusive'] else None
        if len(fits) < 3:
            short = '' if not r else ' and resolves in '+', '.join(n for n, s in zip('RGB', r['slope']) if s is None)
            unmeasured.append(f'raw: fewer than {MIN_POINTS} ISO {WEDGE_ISO} reference frames with their NEF the '
                              f'model renders inside the 8-bit range{short}')
        if r and r['inconclusive']:
            unmeasured.append('raw: within its resolution the search neither finds nor excludes an input '
                              'proportional to the raw of '+', '.join(r['inconclusive']))

    def holds(look, test):
        # The look's wedge and chart must each render enough regions within the limits and clip none the model
        # renders inside the 8-bit range; their scenes come from the reference's ISO 400 wedge and chart, and the
        # wedge's are only settled once the reference's ISO 400 wedge is complete and fits its scale. A clipped
        # region fails the look at once, a complete part with enough regions out of the limits too.
        scaled = not lacks(REFERENCE, 'wedge', (WEDGE_ISO,)) and wedge.get('usable', 0) >= MIN_POINTS
        results = [(part, report.get(part, {}).get(look), need) for part, need in (('wedge', MIN_POINTS),
                                                                                   ('chart', CHART_POINTS))
                   if part == 'chart' or scaled]
        enough = [(part, r) for part, r, need in results if r and r['de00'] and r['de00']['n'] >= need]
        if any(r and r['clipped'] for _, r, _ in results) or not all(test(r) for part, r in enough
                                                                     if not lacks(look, part)):
            return False
        if (lacks(look, 'wedge') or lacks(look, 'chart') or lacks(REFERENCE, 'wedge', (WEDGE_ISO,))
                or lacks(REFERENCE, 'chart')):
            return None
        if len(enough) == 2:
            return True
        if not scaled:
            unmeasured.append(f'{look}: the wedge\'s scenes rest on fewer than {MIN_POINTS} ISO {WEDGE_ISO} reference '
                              'frames inside the 8-bit range')
        unmeasured.extend(f'{look}: fewer than {need} {part} regions the model renders inside the 8-bit range'
                          for part, r, need in results if not (r and r['de00'] and r['de00']['n'] >= need))
    # The probe's curves differ enough to tell every permutation and a shared curve apart.
    channels = holds(PROBE, lambda r: r['de00']['mean'] <= MODEL_DE00 and r['margin'] >= CHANNEL_MARGIN)
    split_tone = holds(SPLIT, lambda r: r['de00']['p95'] < MODEL_DE00)
    return dict(exposure=exposure, raw=raw, channels=channels, split_tone=split_tone), unmeasured


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    c = commands.add_parser('library', help='Write a new library of ISP-only diagnostic looks')
    c.add_argument('output', type=Path)
    c = commands.add_parser('analyse', help='Compare captures with the looks\' models; exit 0 go, 1 no-go, '
                            '2 incomplete')
    c.add_argument('library', type=Path)
    c.add_argument('--wedge', type=Path, required=True, help='Folder of grey-card JPEGs (with their NEFs)')
    c.add_argument('--chart', type=Path, help='Folder of ColorChecker JPEGs')
    c.add_argument('--corners', help='x,y of the top-left, top-right, bottom-right and bottom-left patch centres, '
                   'in the JPEG\'s stored pixels (landscape, before EXIF rotation)')
    c.add_argument('--output', type=Path, help='New JSON evidence file; existing files are never replaced')
    a = parser.parse_args()
    try:
        if a.command == 'library':
            library = build_library()
            lib.write(a.output, library, mode='create')
            print(json.dumps(dict(library=str(a.output), library_id=library.id.hex(),
                                  looks=[dict(name=l.name, id=l.id.hex(), isp_de00=l.fit['report']['isp_de00'])
                                         for l in library.looks],
                                  next_step=f'photo_lut.py library card {a.output} CARD_ROOT'), indent=2))
            return 0
        library = lib.read(a.library)
        ids = {l.id.hex(): l.name for l in library.looks}
        if bool(a.chart) != bool(a.corners):
            raise ValueError('--chart needs --corners')
        corners = [float(v) for v in a.corners.split(',')] if a.corners else None
        if corners is not None:
            if len(corners) != 8:
                raise ValueError('--corners needs eight numbers')
            chart_quad(corners)
        chart = read_folder(a.chart, ids, 'chart', corners) if a.chart else ()
        report = analyse(library, read_folder(a.wedge, ids, 'wedge'), chart)
        encoded = json.dumps(rounded(report), indent=2)+'\n'
        if a.output:
            with a.output.open('x') as destination:
                destination.write(encoded)
        print(encoded, end='')
        return dict(go=0, **{'no-go': 1}, incomplete=2)[report['verdict']]
    except (OSError, ValueError) as error:
        parser.exit(2, 'ERROR: '+str(error)+'\n')


if __name__ == '__main__':
    raise SystemExit(main())
