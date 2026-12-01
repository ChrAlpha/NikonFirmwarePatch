"""Run Q1/Q2/Q3 on the local Z8 board model. All cards, sockets and evidence live under build/qemu/runs."""
import argparse
from collections import deque
from concurrent.futures import ProcessPoolExecutor
from contextlib import ExitStack
from dataclasses import asdict
from functools import cache
import hashlib
import io
import json
from pathlib import Path
import rawpy
from PIL import Image
import re
import runpy
import struct
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import numpy as np

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
LAB = ROOT.parents[1] / "references/z8-qemu/tools"
INPUT = ROOT.parent / "z8-photo-lut-runtime"
QEMU = ROOT / "build/qemu"
RUNS = QEMU / "runs"
MAIN = ROOT / "build/dgo2-qemu/main-dgo2.bi"
SEED = INPUT / "z8-main-payload.bi"
VOL = ROOT.parent / "z8-dgo-phase0/z8_vol38_0x5c.bin"
MAIN_SHA = "c7537380c06c135be1bde3d7c13f55f4eb84a093c7d51caaa5be6279e1b8f4e1"
sys.path[:0] = [str(ROOT), str(LAB)]
from tools import dgo2_host as d
import full_guest
import native_contact_replay
from native_inputs import CONTACTS
import service_serial8
import z8_global1_boundary_input as boundaries
from copy_card import copy_card
from extract_card_file import extract
from inspect_card_volume import catalog
from nef_ifds import image_ifds, require_lossless14

VOLUME, HCG = 0xa3f000000, 0xa3a000000
ISO, STILL, HAL, SFLT = 0xa03d47b68, 0x410b47e8, 0x41166d6c, 0x40ea99c8
SIF_WAIT, SIF_RETURN = 0x410b11d0, 0x410b11d4
SCENE = RUNS / "q3/scene"
TRACE = (0x41184e08, STILL, 0x41047478, 0x410b2fcc, HAL, 0x41155310, SFLT,
         0x40ba0000, 0x40e87c54, 0x40f54398)


@cache
def linked_trace_sites():
    # Trace the local notification before unrelated firmware traffic can exhaust
    # the plugin's per-PC limit on the shared stock posting routine.
    from z8dgo2.build import BASE, GUEST_TEXT, branch, compile_unit
    code, symbols = compile_unit(RUNS)
    with MAIN.open("rb") as f:
        f.seek(GUEST_TEXT - BASE)
        if f.read(len(code)) != code:
            raise ValueError("Trace symbols differ from the loaded raw MAIN")
    calls = [(GUEST_TEXT + 4*i, w) for i, (w,) in enumerate(struct.iter_unpack("<I", code))]
    (ret,) = [pc + 4 for pc, w in calls if w == branch(pc, GUEST_TEXT, True)]
    posts = [pc for pc, w in calls if w in (branch(pc, 0x40c002a0), branch(pc, 0x40c002a0, True))]
    return ret, symbols["dgo2_worker"], tuple(posts)


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def write_json(path, data):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
        json.dump(data, output, indent=2)
        output.write("\n")
    Path(output.name).replace(path)


def unpack(row):
    groups = np.frombuffer(row, np.uint8, count=d.WIDTH * 7 // 4).reshape(-1, 7).astype(np.uint64)
    words = sum(groups[:, i] << (8 * i) for i in range(7))
    return np.column_stack([(words >> shift) & 16383 for shift in (0, 14, 28, 42)]).astype("<u2").ravel()


def scene():
    dest = SCENE
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as temp:
        staged = Path(temp)
        low_path, high_path = staged / "lcg-1024.nz9raw", staged / "hcg.p14"
        with low_path.open("wb") as lo, high_path.open("wb") as hi:
            lo.write(struct.pack("<8s6I", b"NZ9RAW1", d.WIDTH, d.HEIGHT, 14, 0, 1024, 16383))
            cache = {}
            for low, high, _ in d.fixture_rows(d.WIDTH, d.HEIGHT, d.PITCH):
                if low not in cache:
                    cache[low] = unpack(low).tobytes()
                lo.write(cache[low])
                hi.write(high)
        hashes = {path.name: digest(path) for path in (low_path, high_path)}
        for path in (low_path, high_path):
            path.replace(dest / path.name)
    write_json(dest / "inputs.json", hashes)


def state(g, name):
    return json.loads(g.qmp.command("qom-get", path="/machine", property=name))


def fixed_iso_contacts(out, iso64):
    """Drive the camera's manual ISO menu and its two-stage EX shutter."""
    original = json.loads((LAB / "native-he-live-contacts.json").read_text())
    setup, shooting = original[:80], []
    start = original[80]["at"]
    if original[80]["value"] != "23.6=0" or original[95]["value"] != "0":
        raise ValueError("Unexpected native menu or shutter sequence")

    def buttons(at, actions):
        for action in actions:
            prop, key = CONTACTS[action]
            for delay, level in ((0, 0), (.25, 1)):
                shooting.append(dict(at=at + delay, property=prop, value=f"{key}={level}"))
            at += .8
        return at

    def shutter(at):
        shooting.extend(dict(row, at=at + row["at"] - start) for row in original[80:96])
        return at + original[95]["at"] - start

    # RAW recording is selected. Turn Auto ISO off, then choose the actual
    # metering sensitivity from the ISO list that opens on 100.
    first = buttons(start, ["down", "right", "down", "right", "up", "right"] +
                    ["up"] * (2 if iso64 else 5) + ["ok", "left"])
    released = shutter(first)
    if iso64:
        shooting.extend(dict(row, at=row["at"] + first - start) for row in original[96:104])
        second_setup = first + 82 - start
    else:
        # Return to the Photo tab and its last item, ISO sensitivity settings.
        second = buttons(released + 3, ["menu", "left", "left", "left", "right", "right", "right",
                                         "down", "down", "down", "ok", "left"])
        shutter(second)
        second_setup = second + 7.55
    paths = [out / "native-setup.json", out / "manual-iso-contacts.json"]
    for path, rows in zip(paths, (setup, shooting)):
        write_json(path, rows)
    return paths, (first + 7.55, second_setup), shooting[-1]["at"] + 8


class Experiment:
    def __init__(self, case, out):
        self.case, self.out = case, out
        self.native = case in ("q1", "q2", "q1-stock", "native-stock", "q3-live")
        self.overlay = case not in ("q1-stock", "native-stock", "lossless-stock")
        self.setup_times = ()
        self.last_sample = 0.
        self.start = time.monotonic()
        self.log = {"case": case, "main_sha256": digest(MAIN if self.overlay else SEED),
                    "volume_sha256": digest(VOL), "samples": [], "settings": []}
        self.first = self.second = False
        self.g = None

    def status(self):
        raw = self.g.read_bytes(d.CAPTURE, 96)
        return asdict(d.decode_status(raw)) if self.overlay and raw[:8] == d.MAGIC else None

    def sample(self, label):
        g = self.g
        raw, lcd = state(g, "raw-pipeline-state"), state(g, "engine1548-scanout-state")
        row = dict(label=label, wall_s=time.monotonic() - self.start, vt_s=state(g, "runtime-clock-state")["virtual_ns"] / 1e9,
                   iso=g.rd(ISO), volume=hex(int.from_bytes(g.read_bytes(d.VOL38_POINTER, 8), "little")),
                   status=self.status(), raw_frames=raw["frames"], lcd_frames=lcd["frames"],
                   spi_batches=len(g.data.get("serial8_write_peer", {}).get("transfers", [])))
        if self.native:
            he = state(g, "engine152c-he-still-state")
            row.update(jobs=he["jobs"], acks=he["acks"], stop_acks=he["stop_acks"])
        self.log["samples"].append(row)
        return row

    def configure(self, second=False):
        g = self.g
        if g.qmp.command("query-status")["running"]:
            raise ValueError("Publish capture inputs with the VM stopped")
        before = self.sample("before-follow-up" if second else "pre-shutter")
        if not second:
            g.wr(d.VOL38_POINTER, VOLUME & 0xffffffff)
            g.wr(d.VOL38_POINTER + 4, VOLUME >> 32)
            actual = g.read_bytes(VOLUME, d.VOLUME_SIZE)
            if hashlib.sha256(actual).hexdigest() != d.VOL38_SHA:
                raise ValueError("Loaded Vol 38 differs from the real resource")
        if not self.native:
            g.wr(ISO, 80)  # Lossless single-shot fixture. Native EX uses its ISO menu.
        arm = (self.case == "q1" and second) or (self.case in ("q2", "q3", "q3-live") and not second)
        if arm:
            fixture = None
            if self.case in ("q3", "q3-live"):
                path = RUNS / "q3/scene/hcg.p14"
                fixture = d.Fixture(HCG, path.stat().st_size, d.WIDTH, d.HEIGHT, d.PITCH, digest(path))
            status = d.qmp_status(g)
            d.qmp_arm(g, status.epoch, status.shot + 1, fixture)
        after = self.sample("follow-up-configured" if second else "configured")
        self.log["settings"].append(dict(before=before, after=after, armed=arm))
        if second:
            self.second = True
        else:
            self.first = True
        write_json(self.out / "observations.json", self.log)

    def tick(self):
        now = time.monotonic()
        if now - self.last_sample < .35:
            return
        self.last_sample = now
        g = self.g
        row = self.sample("poll")
        if self.native and not self.second and row["vt_s"] >= self.setup_times[int(self.first)]:
            g.qmp.command("stop")
            try:
                self.configure(second=self.first)
            finally:
                g.qmp.command("cont")
        if len(self.log["samples"]) % 10 == 0:
            write_json(self.out / "progress.json", row)

    def run(self):
        ex = self
        stock_guest = full_guest.Guest

        class Guest(stock_guest):
            def __enter__(g):
                # The board boots the verified stock kernel seed and maps the selected raw MAIN via its loader.
                idx = g.command.index(f"loader,file={SEED},addr=0x40160000,force-raw=on,cpu-num=0")
                image = MAIN if ex.overlay else SEED
                g.command[idx] = f"loader,file={image},addr=0x40160000,force-raw=on,cpu-num=0"
                g.command += ["-device", f"loader,file={VOL},addr={VOLUME:#x},force-raw=on"]
                if ex.case in ("q3", "q3-live"):
                    g.command += ["-device", f"loader,file={RUNS/'q3/scene/hcg.p14'},addr={HCG:#x},force-raw=on"]
                ret, worker, posts = linked_trace_sites()
                calls = (*TRACE, ret, worker, *posts)
                if ex.case in ("q3-live", "native-stock"):
                    calls += (SIF_WAIT, SIF_RETURN)
                g.command += ["-plugin", f"{QEMU/'libz8trace.so'},out={g.out/'trace.jsonl'},limit=100000,per_site=20000,calls=" +
                              ":".join(hex(pc) for pc in calls)]
                g.data.update(command=g.command, firmware_sha256=digest(image), kernel_seed_sha256=digest(SEED))
                super().__enter__()
                # A full-frame device operation can occupy the QMP dispatcher for more than 3 host seconds.
                g.qmp.sock.settimeout(30)
                ex.g = g
                with image.open("rb") as main:
                    main.seek(0x41184e08 - 0x40160000)
                    if g.read_bytes(0x41184e08, 4) != main.read(4):
                        raise ValueError("Loader boot hook differs from selected raw MAIN")
                if not ex.native:
                    original = g.qmp.command
                    def command(name, **kw):
                        if name == "qom-set" and kw.get("property") == "capture-gpio-input" and not ex.first:
                            ex.configure()
                        return original(name, **kw)
                    g.qmp.command = command
                return g

            def read_bytes(g, address, size):
                if size < 1024:
                    return super().read_bytes(address, size)
                # Large, stopped-VM QTest reads use a buffered line, including the HCG readback.
                g.qt.sendall(f"read {address:#x} {size:#x}\n".encode())
                with g.qt.makefile("rb") as reader:
                    reply = reader.readline()
                if not reply.startswith(b"OK 0x"):
                    raise ValueError(f"QTest read failed at {address:#x}")
                data = bytes.fromhex(reply[5:].decode())
                if len(data) != size:
                    raise ValueError("Short QTest read")
                return data

            def __exit__(g, *args):
                try:
                    if g.qmp and g.proc.poll() is None:
                        g.qmp.command("stop")
                        ex.sample("final")
                        if ex.first:
                            ex.log["final_volume_sha256"] = hashlib.sha256(g.read_bytes(VOLUME, d.VOLUME_SIZE)).hexdigest()
                        if ex.case in ("q3", "q3-live") and ex.first:
                            path = ex.out / "hcg-readback.p14"
                            g.qmp.command("pmemsave", val=HCG, size=d.PITCH * d.HEIGHT, filename=str(path))
                            ex.log["final_hcg_sha256"] = digest(path)
                finally:
                    super().__exit__(*args)

        class NativeWirePeer(service_serial8.WritePeer):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                if self.channel == 8:
                    # Real tables drive up to 12 exposure packets every 30 Hz preview frame.
                    # Cover the 32-second bound-to-end window and two stills, including replay.
                    self.record.update(limit_batches=16384, limit_words=262144)

        tick = boundaries.Peer.tick
        def observe(peer):
            result = tick(peer)
            self.tick()
            return result
        output = self.out / "guest"
        card = self.out / "card.raw" if self.native else output / "capture-card.raw"
        raw = SCENE / "lcg-1024.nz9raw"
        argv = ["--firmware", str(SEED), "--qemu", str(QEMU / "qemu-system-aarch64"), "--raw", str(raw), "--output", str(output)]
        source = INPUT / "blank-card.raw"
        if self.native:
            copy_card(source, card)
            script = LAB / "run_native.py"
            contacts, self.setup_times, end = fixed_iso_contacts(self.out, self.case in ("q1", "q1-stock"))
            argv += ["--card", str(card), "--mcu", str(INPUT / "ex2070_030000.bi"), "--mcu-pins", "G1=1:G13=1:G14=1:G15=1",
                     "--contact-replay", str(contacts[0]), "--seconds", "3600", "--virtual-seconds", str(end),
                     "--experimental-he-still", "--experimental-preparation-profile",
                     "--experimental-capture-selector5", "--experimental-timed-single", "--experimental-shared221",
                     "--experimental-boundary-inputs", "--experimental-sensor-source-clock", "--experimental-yuv-channels",
                     "--experimental-movie-selector16", "--experimental-he-live-preview"]
        else:
            script = LAB / "capture.py"
            profile = json.loads((LAB / "lossless-capture-profile.json").read_text())
            argv += ["--card-template", str(source), "--seconds", "1200", "--settle", "12",
                     "--menu-actions", ",".join(profile["menu_actions"]), *profile["experimental_flags"]]
        with ExitStack() as ctx:
            ctx.enter_context(patch.object(full_guest, "Guest", Guest))
            if self.native:
                ctx.enter_context(patch.object(service_serial8, "WritePeer", NativeWirePeer))
                # The upstream dispatcher validates each contact program (1..128 actions).
                # Boot/menu setup finishes before the first exposure program starts.
                replay = native_contact_replay.ContactReplay
                class Contacts:
                    def __init__(self, setup):
                        self.parts = (replay(setup), replay(contacts[1]))
                        self.actions = [row for part in self.parts for row in part.actions]

                    @property
                    def next(self):
                        return sum(part.next for part in self.parts)

                    def dispatch(self, qmp, vt):
                        return [row for part in self.parts for row in part.dispatch(qmp, vt)]
                ctx.enter_context(patch.object(native_contact_replay, "ContactReplay", Contacts))
            ctx.enter_context(patch.object(boundaries.Peer, "tick", observe))
            ctx.enter_context(patch.object(sys, "argv", [str(script), *argv]))
            runpy.run_path(str(script), run_name="__main__")
        self.log["wall_s"] = time.monotonic() - self.start
        self.log["card"] = str(card)


def handoff_clock(run, done):
    """Bracket plugin PCs with the native launcher's published QMP virtual clock samples."""
    guest = run / "guest"
    trace, live = guest / "trace.jsonl", guest / "native-live.json"
    records, pending = [], []
    observed_pcs = {hex(SFLT), "0x40ba0000", hex(linked_trace_sites()[0]), "0x40e87c54", hex(SIF_WAIT), hex(SIF_RETURN)}
    last_clock, serial, offset = None, 0, 0
    recent = deque(maxlen=2)
    while not done.wait(.05):
        try:
            clock = json.loads(live.read_bytes())["runtime-clock-state"]["virtual_ns"] / 1e9
            with trace.open("rb") as stream:
                stream.seek(offset)
                lines = stream.readlines()
                if lines and not lines[-1].endswith(b"\n"):
                    lines.pop()
                events = [json.loads(line) for line in lines]
                offset += sum(map(len, lines))
        except (FileNotFoundError, json.JSONDecodeError):
            if (guest / "result.json").exists():
                break
            continue
        if clock != last_clock:
            serial += 1
            for index, after in pending[:]:
                if serial >= after:
                    records[index]["vt_upper_s"] = clock
                    pending.remove((index, after))
            last_clock = clock
        for event in events:
            if event.get("pc") in observed_pcs:
                records.append(dict(pc=event["pc"], host_us=event["host_us"], args=event["args"],
                                    vt_lower_s=recent[0] if recent else None, vt_upper_s=None))
                # The just-published QMP sample may have been collected before this PC.
                pending.append((len(records) - 1, serial + 2))
        if not recent or recent[-1] != clock:
            recent.append(clock)
        if (guest / "result.json").exists():
            break
    write_json(run / "handoff-clock.json", records)


def case_directory(case):
    return RUNS / ({"q1-stock": "q1/baseline", "native-stock": "q2/baseline", "lossless-stock": "q3/baseline", "q3-live": "q3/live"}.get(case, case))


def run_case(case):
    directory = case_directory(case)
    directory.mkdir(parents=True, exist_ok=True)
    attempt = Path(tempfile.mkdtemp(prefix="run-", dir=directory))
    tempfile.tempdir = str(RUNS)
    ex = Experiment(case, attempt)
    done = threading.Event()
    observer = None
    if case in ("q3-live", "native-stock"):
        observer = threading.Thread(target=handoff_clock, args=(attempt, done))
        observer.start()
    try:
        ex.run()
    finally:
        done.set()
        if observer:
            observer.join()
        write_json(attempt / "observations.json", ex.log)
        (directory / "latest").write_text(attempt.name + "\n")
    return attempt


def latest(directory):
    return directory / (directory / "latest").read_text().strip()


def actual_packets(rows):
    """Reassemble the returned serial-last-tx halfwords using the native request boundaries."""
    packets, pending = [], bytearray()
    start = 0
    for index, r in enumerate(rows):
        data = bytes.fromhex(r["tx_container_hex"])
        if (not r["tx_matches_original"] or r["position"] != len(pending) or len(data) != 2 * r["count"]
                or any(data[1::2]) or data[::2].hex() != r["expected_wire_hex"]):
            raise ValueError("Incomplete or inconsistent SPI8 wire evidence")
        pending.extend(data[::2])
        if len(pending) == r["request_words"]:
            packets.append((start, bytes(pending)))
            pending.clear()
            start = index + 1
    return packets, len(pending)


def locate(packets, sequence, start=0):
    for i in range(start, len(packets) - len(sequence) + 1):
        if packets[i:i + len(sequence)] == sequence:
            return i
    return None


# C3.11 d4/m2 cmd 9 packet walker: register addresses of one complete exposure.
EXPOSURE_REGS = (0x65, 0x6b, 0x84, 0xe2, 0xe6, 0x184a, 0x19b2, 0x68b, 0x3ec0, 0x1501, 0x1581, 0x3e0b)


def capture_wire(packets, volume, mode, start=0):
    five, modes = (d.mode_packets(volume, mode, c) for c in (5, 0x26))
    a = locate(packets, five, start)
    exposure, b, c = [], None, None
    if a is not None:
        after_five = a + len(five)
        for i in range(after_five, len(packets) - len(EXPOSURE_REGS) + 1):
            group = packets[i:i+len(EXPOSURE_REGS)]
            if tuple(int.from_bytes(p[1:3], "big") for p in group) == EXPOSURE_REGS:
                exposure, c = group, i
                break
        # Continuous m0 stills can reach 9 without a native 0x26.
        b = locate(packets[:c], modes, after_five)
    end = c + len(exposure) if c is not None else None
    return dict(indices=[a, b, c], cmd5_matches=len(five) if a is not None else 0,
                preamble_matches=int(b is not None), cmd26_matches=len(modes) - 1 if b is not None else 0,
                exposure_hex=[p.hex() for p in exposure], end=end,
                sequence_hex=[p.hex() for p in packets[a:end]] if end is not None else [])


def read_case(run):
    guest = run / "guest"
    evidence = json.loads((run / "observations.json").read_text())
    result = json.loads((guest / "result.json").read_text())
    ret, worker, posts = linked_trace_sites()
    capture_pcs = {hex(pc) for pc in (*TRACE, ret, worker, *posts, SIF_WAIT, SIF_RETURN)}
    with (guest / "trace.jsonl").open() as stream:
        calls = [e for line in stream if (e := json.loads(line)).get("pc") in capture_pcs]
    return run, evidence, result, calls


def pci_files(card):
    with card.open("rb") as f:
        boot = f.read(512)
    base = struct.unpack_from("<I", boot, 454)[0] * 512
    return base, [f for f in catalog(card, base)["files"] if f["path"].lower().endswith(".nef")]


def extracted(card, name, target, base):
    # Re-audits re-read the stopped card and retain the original extraction receipt.
    if target.exists():
        with tempfile.TemporaryDirectory(dir=target.parent) as folder:
            fresh = extract(card, name, Path(folder) / target.name, base)
        if fresh["sha256"] != digest(target):
            raise ValueError("Archived NEF differs from the stopped card")
    else:
        extract(card, name, target, base)
    return json.loads(target.with_suffix(".NEF.extraction.json").read_text())


def metadata(path):
    fields = ("-Model", "-ISO", "-ISOExpansion", "-ISO2", "-ISOExpansion2", "-AutoISO", "-NEFCompression")
    return json.loads(subprocess.check_output(["exiftool", "-j", "-G1", "-s", *fields, str(path)], text=True))[0]


def card_images(run, case):
    card = run / ("guest/capture-card.raw" if case in ("q3", "lossless-stock") else "card.raw")
    base, files = pci_files(card)
    items = []
    for f in files:
        path = run / Path(f["path"]).name
        receipt = extracted(card, f["path"], path, base)
        data = path.read_bytes()
        raw = next(r["tags"] for r in image_ifds(data) if r["tags"].get(262) == [32803])
        strips = hashlib.sha256()
        for offset, length in zip(raw[273], raw[279], strict=True):
            if length <= 0 or offset + length > len(data):
                raise ValueError("RAW strip falls outside the extracted file")
            strips.update(data[offset:offset + length])
        items.append(dict(name=f["path"], path=str(path.relative_to(RUNS)), size=f["bytes"],
                          sha256=receipt["sha256"], raw_strip_sha256=strips.hexdigest(),
                          meta={k: v for k, v in metadata(path).items() if k != "SourceFile"}))
    return items


def preview_timing(obs, result):
    samples = obs["samples"]
    full = next((r for r in samples if r.get("jobs", 0) >= 1 and r.get("stop_acks", 0) >= 1), None)
    if full is None:
        return None
    ready = next((r for r in samples if r["vt_s"] > full["vt_s"] and r["raw_frames"] > full["raw_frames"]
                  and r["lcd_frames"] > full["lcd_frames"]), None)
    second = next((r for r in samples if r.get("stop_acks", 0) >= 2), None)
    second_preview = next((r for r in samples if second and r["vt_s"] > second["vt_s"] and
                           r["raw_frames"] > second["raw_frames"] and r["lcd_frames"] > second["lcd_frames"]), None)
    native = result.get("native_samples", [])
    if ready is None:
        return None
    retired = next((i for i, r in enumerate(native)
                    if r.get("capture_completed_jobs") == 1 and r.get("capture_retired") and
                    r["raw-pipeline-state"]["frames"] > full["raw_frames"] and
                    r["engine1548-scanout-state"]["frames"] > full["lcd_frames"]), None)
    if retired is None:
        return None
    recovered = next((r for r in native if second and r.get("capture_completed_jobs") == 2 and
                      r.get("capture_ready") and r["raw-pipeline-state"]["frames"] > second["raw_frames"]
                      and r["engine1548-scanout-state"]["frames"] > second["lcd_frames"]), None)
    return dict(first_ack_vt_s=full["vt_s"], first_post_ack_preview_vt_s=ready["vt_s"],
                first_post_ack_preview_wall_s=ready["wall_s"], raw_frames_at_ack=full["raw_frames"],
                raw_frames_at_preview=ready["raw_frames"], lcd_frames_at_preview=ready["lcd_frames"],
                ready_vt_window_s=[native[i]["runtime-clock-state"]["virtual_ns"] / 1e9
                                   for i in (max(0, retired - 1), retired)],
                second_shot_ack_vt_s=second["vt_s"] if second else None,
                following_native_ready_vt_s=recovered["runtime-clock-state"]["virtual_ns"] / 1e9 if recovered else None,
                following_stock_preview_vt_s=second_preview["vt_s"] if second_preview else None)


def preview_buffers(result):
    """Guest-programmed Y/UV spans, including every observed slot of the preview rings."""
    spans = set()
    for sample in result.get("native_samples", []):
        for output in sample["raw-pipeline-state"].get("outputs", []):
            size = output["height"] * output["stride"]
            if size:
                spans.add((output["y"], size))
                spans.add((output["uv"], size // 2 if output["format"] == "NV12" else size))
    return sorted(spans)


def still_events(trace, post_pcs):
    starts = [i for i, e in enumerate(trace) if e["pc"] == hex(STILL)]
    shots = []
    for start, stop in zip(starts, starts[1:] + [len(trace)]):
        events = trace[start:stop]
        observed = []
        for entry in events:
            if entry["pc"] == hex(HAL) and int(entry["args"][0], 16) in (5, 9, 0x11, 0x12, 0x1f, 0x20, 0x21, 0x26):
                observed.append(dict(cmd=int(entry["args"][0], 16), ctx=entry["args"][1],
                                     lr=entry["link"], host_us=entry["host_us"]))
        shots.append(dict(explicit_close_host_us=[e["host_us"] for e in events if e["pc"] == "0x41155310"],
                          sflt_host_us=[e["host_us"] for e in events if e["pc"] == hex(SFLT)],
                          consumer_host_us=[e["host_us"] for e in events if e["pc"] == "0x40e87c54"],
                          restore_post_host_us=[e["host_us"] for e in events if e["pc"] in post_pcs
                                                and e["args"][:2] == ["0xa03bbb4e0", "0x200"]],
                          sensor=observed))
    return shots


def summary(run):
    run, obs, result, trace = read_case(run)
    expected = full_guest.MAIN_SHA if obs["case"] in ("q1-stock", "native-stock", "lossless-stock") else MAIN_SHA
    if obs["main_sha256"] != expected or result["firmware_sha256"] != expected:
        raise ValueError("Board evidence names an unexpected MAIN")
    setting = obs["settings"]
    samples = obs["samples"]
    rows = result.get("serial8_write_peer", {}).get("transfers", [])
    wire_packets, tail = actual_packets(rows)
    contacts = [r["delivered_at"] for r in result.get("delivered_contacts", [])
                if r["property"] == "capture-gpio-input" and r["value"] == "3"]
    if not contacts:
        contacts = [r["virtual_seconds"] for r in result.get("shutter_inputs", []) if r["full"]]
    boundaries = []
    for contact, change in zip(contacts, setting, strict=True):
        before = [r for r in samples if change["after"]["vt_s"] <= r["vt_s"] < contact]
        boundaries.append((before[-1] if before else change["after"])["spi_batches"])
    segments = [[packet for index, packet in wire_packets if start <= index < end]
                for start, end in zip(boundaries, boundaries[1:] + [len(rows)])]
    vol = VOL.read_bytes()
    tagged = obs["case"] in ("q2", "q3", "q3-live")
    groups = []
    stock_mode = None
    for i, packets in enumerate(segments):
        if tagged and i == 0:
            group = capture_wire(packets, vol, 11)
            stock_mode = samples[-1]["status"]["mode"]
        else:
            groups_by_mode = [(m, capture_wire(packets, vol, m)) for m in (0, 2)]
            candidates = [(m, g) for m, g in groups_by_mode if g["end"] is not None]
            if len(candidates) != 1:
                raise ValueError(f"Expected one complete stock d0/m0 or d4/m2 sequence, found {[m for m,_ in candidates]}")
            mode, group = candidates[0]
            if stock_mode is None:
                stock_mode = mode
        groups.append(group)
    replay = None
    final_status = samples[-1]["status"]
    _, worker, posts = linked_trace_sites()
    post_pcs = {hex(pc) for pc in posts}
    trace_arg = next(arg for arg in result["command"] if arg.startswith(str(QEMU / "libz8trace.so") + ","))
    traced = trace_arg.split("calls=")[1].split(":")
    wakes = [e for e in trace if e["pc"] in post_pcs and e["args"][:2] == ["0xa03bbb4e0", "0x200"]]
    dispatches = [e for e in trace if e["pc"] == hex(worker) and int(e["args"][0], 16) & 0x200]
    if tagged and wakes and final_status["restores"] and groups and groups[0]["end"] is not None:
        receipt = next(r for r in samples if r["status"] and r["status"]["restores"])
        before_completion = [p for index, p in wire_packets if boundaries[0] <= index < receipt["spi_batches"]]
        replay = capture_wire(before_completion, vol, stock_mode, groups[0]["end"])
    faults = [line for line in (run / "guest/stderr.log").open(errors="replace") if "Z8_UNKNOWN" in line]
    phases = []
    for r in samples:
        s = r.get("status")
        if s and (not phases or phases[-1]["status"] != s):
            phases.append(dict(vt_s=r["vt_s"], wall_s=r["wall_s"], status=s))
    kernel = [e["host_us"] for e in trace if e["pc"] == "0x40ba0000"]
    returns = {e["link"] for e in trace if e["pc"] == "0x40ba0000"}
    ret = [e["host_us"] for e in trace if e["pc"] in returns]
    fusion_wall = (ret[0] - kernel[0]) / 1e6 if len(ret) == len(kernel) == 1 else None
    end = samples[-1]
    status = end["status"]
    return dict(case=obs["case"], run=str(run.relative_to(RUNS)), main_sha256=obs["main_sha256"],
                qemu_sha256=result["qemu_sha256"], trace_plugin_sha256=digest(QEMU / "libz8trace.so"), trace_pcs=traced,
                runtime_clock=result["runtime_profile"]["clock"], native_mcu=result.get("native_mcu", False),
                mcu_sha256=result.get("mcu_sha256"), fixture_sha256=result["raw_sha256"],
                preview_buffer_spans=preview_buffers(result), stock_mode=stock_mode,
                wall_s=obs.get("wall_s", end["wall_s"]), virtual_s=end["vt_s"], unknown_count=len(faults),
                first_fault=faults[0].strip() if faults else None, guest_error=result["error"],
                guest_checks=len(result["checks"]), failed_guest_checks=[r["name"] for r in result["checks"] if not r["passed"]],
                unexpected_stop=bool(result.get("unexpected_native_stop")), owned_qemu_stopped=result["owned_qemu_stopped"],
                boot=next((r["status"] for r in samples if r["status"]), None), settings=setting,
                final=status, status_transitions=phases, raw_frames=end["raw_frames"], lcd_frames=end["lcd_frames"],
                volume_sha256=obs.get("final_volume_sha256"), hcg_readback_sha256=obs.get("final_hcg_sha256"), volume_pointer=end["volume"],
                pointer_stable=bool(setting) and all(r["volume"] == hex(VOLUME) for r in samples
                    if r["wall_s"] >= setting[0]["after"]["wall_s"]),
                exposure_wire=groups, replay_wire=replay, lifecycle=still_events(trace, post_pcs), spi_batches=len(rows),
                spi_packets=len(wire_packets), post_window_partial_bytes=tail, wire_source="serial8_write_peer.transfers[].tx_container_hex",
                boot_hook_calls=sum(e["pc"] == "0x41184e08" for e in trace),
                stock_worker_callbacks=sum(e["pc"] == "0x40f54398" for e in trace),
                still_allocations=sum(e["pc"] == hex(STILL) for e in trace),
                stock_still_pool_calls=sum(e["pc"] == "0x41047478" and e["link"] == "0x410479c8" for e in trace),
                overlay_pool_calls=sum(e["pc"] == "0x41047478" and 0x40ba0000 <= int(e["link"], 16) < 0x40bb0000 for e in trace),
                evf_fe_dispatches=sum(e["pc"] == "0x410b2fcc" and e["args"][0] == "0xa047cc688" for e in trace),
                still_fe_dispatches=sum(e["pc"] == "0x410b2fcc" and e["args"][0] == "0xa047caee0" for e in trace),
                sflt_calls=sum(e["pc"] == hex(SFLT) for e in trace), fusion_kernel_calls=len(kernel),
                fusion_wall_s=fusion_wall, fusion_ticks=status["fusion_ticks"] if status else 0,
                fusion_guest_s=status["fusion_ticks"] / 24e6 if status else 0,
                worker_restore_wakes=len(wakes) if post_pcs.issubset(traced) else None, restore_posts=wakes,
                worker_bit9_dispatches=dispatches if hex(worker) in traced else None,
                full_contact_vt_s=contacts,
                handoff_clock=json.loads((run / "handoff-clock.json").read_bytes()) if (run / "handoff-clock.json").exists() else [],
                preview=preview_timing(obs, result), he_jobs=end.get("jobs"), he_acks=end.get("acks"),
                he_stop_acks=end.get("stop_acks"), card_files=card_images(run, obs["case"]))


def decode_nef(run, fused):
    path = run / "DSC_0001.NEF"
    data = path.read_bytes()
    ifds = image_ifds(data)
    t = next(r["tags"] for r in ifds if r["tags"].get(262) == [32803])
    linear = subprocess.check_output(["exiftool", "-b", "-NEFLinearizationTable", str(path)])
    require_lossless14(t, linear)
    completion = re.compile(r"Z8_1540_FRAME_PASS source=([0-9a-f]+) target=([0-9a-f]+) "
                         r"bytes=(\d+) frame=(\d+) fnv64=([0-9a-f]+); F0 lossless14, bit8 completion,")
    with (run / "guest/stderr.log").open() as stream:
        (job,) = [m.groups() for line in stream if (m := completion.match(line))]
    fingerprint = 14695981039346656037
    for start, length in zip(t[273], t[279], strict=True):
        for byte in memoryview(data)[start:start + length]:
            fingerprint = ((fingerprint ^ byte) * 1099511628211) & 0xffffffffffffffff
    engine = dict(source=job[0], target=job[1], bytes=int(job[2]), frame=int(job[3]), fnv64=job[4],
                  matches_strip=(sum(t[279]) == int(job[2]) and fingerprint == int(job[4], 16)))
    previews = []
    for row in ifds:
        tags = row["tags"]
        if 513 in tags:
            start, n = tags[513][0], tags[514][0]
            with Image.open(io.BytesIO(data[start:start + n])) as image:
                image.load()
                previews.append(dict(size=list(image.size), format=image.format, bytes=n))
    snapshot = run / "guest/engine151-raw-side-target.bin"
    producer = np.memmap(snapshot, mode="r", dtype=np.uint8,
                         shape=(d.HEIGHT, d.PITCH))
    masks = {name: [0, 0] for name in ("saturated", "highlight_equality", "motion_guard_equality", "anomaly",
                                      "deep_shadows", "packing_boundary", "pdaf")}
    wrong = producer_wrong = changed = original_wrong = 0
    hashes = hashlib.sha256()
    x = np.arange(d.WIDTH)
    cache = {}
    with rawpy.imread(str(path)) as raw:
        decoded = raw.raw_image
        if decoded.shape != (d.HEIGHT, d.WIDTH):
            raise ValueError(f"Unexpected NEF geometry {decoded.shape}")
        pattern = raw.raw_pattern.tolist()
        for y, (lo, hi, expect) in enumerate(d.fixture_rows(d.WIDTH, d.HEIGHT, d.PITCH)):
            key = (lo, hi, expect)
            if key not in cache:
                l, h, e = (unpack(r).astype(np.int32) for r in (lo, hi, expect))
                cache[key] = l, h, e
            l, h, oracle = cache[key]
            expected = oracle if fused else l
            mismatch = decoded[y] != expected
            wrong += int(mismatch.sum())
            changed += int(np.count_nonzero(oracle != l))
            original_wrong += int(np.count_nonzero(decoded[y] != l))
            producer_wrong += int(np.count_nonzero(unpack(producer[y]) != decoded[y]))
            hashes.update(decoded[y].tobytes())
            pred = 4 * np.maximum(l - 1024, 0)
            groups = dict(saturated=(h - 1024 >= 14847), highlight_equality=(h - 1024 == 14847),
                          motion_guard_equality=np.abs(np.maximum(h - 1024, 0) - pred) == np.maximum(64, (pred + 7) // 8),
                          anomaly=(d.HEIGHT // 3 <= y < 2 * d.HEIGHT // 3) & (x >= d.WIDTH // 2) & (x < 2 * d.WIDTH // 3),
                          deep_shadows=(x >= len(d.EDGE_PAIRS)) & (x < d.WIDTH // 3),
                          packing_boundary=(x % 4 == 0) | (x % 4 == 3), pdaf=np.full(d.WIDTH, y % 12 == 5))
            for name, mask in groups.items():
                masks[name][0] += int(mask.sum())
                masks[name][1] += int(np.count_nonzero(mismatch & mask))
    pad = producer[:, d.WIDTH // 4 * 7:].tobytes()
    return dict(samples=d.WIDTH * d.HEIGHT, shape=[d.HEIGHT, d.WIDTH], cfa_pattern=pattern,
                tiff_compression=t[259][0], bits=t[258][0], strip_bytes=t[279], f0_header_hex=linear[:10].hex(), engine1540=engine,
                rawpy=rawpy.__version__, decoded_sha256=hashes.hexdigest(), oracle_mismatches=wrong,
                decoded_vs_lcg=original_wrong, oracle_vs_lcg=changed, producer_vs_decoded=producer_wrong,
                padding_bytes=len(pad), nonzero_padding_bytes=sum(v != 0 for v in pad), padding_sha256=hashlib.sha256(pad).hexdigest(),
                classes={k: dict(samples=v[0], mismatches=v[1]) for k, v in masks.items()}, previews=previews)


def wire_comparison(probe, control):
    ref = [bytes.fromhex(p) for p in control["exposure_wire"][0]["exposure_hex"]]
    oracle = d.wire_oracle(VOL.read_bytes(), control["stock_mode"], ref)
    audit = {}
    for key, g in (("experimental", probe["exposure_wire"][0]), ("restore", probe["replay_wire"])):
        if not g:
            audit[key] = None
            continue
        want = oracle[key][9]
        seen = [bytes.fromhex(p) for p in g["exposure_hex"]]
        match = sum(a == b for a, b in zip(seen, want))
        audit[key] = dict(cmd5=g["cmd5_matches"], preamble=g["preamble_matches"], cmd26=g["cmd26_matches"],
                          cmd9=match, cmd9_expected=len(want), cmd9_received=len(seen),
                          cg0084=next((p[3] for p in seen if p[:3] == b"\x81\x00\x84"), None),
                          exact=bool(g["cmd5_matches"] == 14 and g["preamble_matches"] == 1 and g["cmd26_matches"] == 90
                                     and seen == want))
    return audit

def restored(run):
    s = run["final"]
    return bool(s and s["phase"] == 5 and s["reason"] == 7 and s["restore_pending"] == 0 and
                s["restores"] == 1 and s["last_hal_rc"] == 0 and s["tx_seen"] == 0xff and s["owned_units"] == 0 and
                run["worker_restore_wakes"] == len(run["worker_bit9_dispatches"] or []) == 1 and
                run["restore_posts"][0]["host_us"] < run["worker_bit9_dispatches"][0]["host_us"])


def stock_followup(run, control):
    files = run["card_files"]
    expected = control["card_files"]
    return (len(files) == len(expected) == 2 and files[-1]["meta"].get("ExifIFD:ISO") == 64 and
            all(r["native_mcu"] and r["runtime_clock"] == "icount0-sleep" for r in (run, control)) and
            files[-1]["meta"].get("Nikon:AutoISO") == expected[-1]["meta"].get("Nikon:AutoISO") == "Off" and
            files[-1]["raw_strip_sha256"] == expected[-1]["raw_strip_sha256"] and
            run["exposure_wire"][-1]["sequence_hex"] == control["exposure_wire"][-1]["sequence_hex"] and
            run["he_jobs"] == run["he_acks"] == run["he_stop_acks"] == 2 and
            min(run["evf_fe_dispatches"], control["evf_fe_dispatches"]) > 0 and
            all(r["preview"] and r["preview"]["following_stock_preview_vt_s"] and r["preview"]["following_native_ready_vt_s"]
                for r in (run, control)))


def continuous_close(run):
    first, followup = run["lifecycle"]
    post = first["restore_post_host_us"]
    if len(post) != 1 or followup["restore_post_host_us"]:
        return False
    open_gate = [r["host_us"] for r in first["sensor"]
                 if r["cmd"] == 0x20 and r["ctx"] == "0xa0496f278" and r["host_us"] < post[0]]
    close = [r["host_us"] for r in first["sensor"]
             if r["cmd"] == 0x1f and r["ctx"] == "0xa029bdce8" and r["lr"] == "0x41161794" and r["host_us"] < post[0]]
    handoff = first["consumer_host_us"]
    retired = any(row["status"]["phase"] == 5 and row["status"]["restore_pending"] == 0
                  and row["vt_s"] < run["full_contact_vt_s"][1] for row in run["status_transitions"])
    return (retired and len(open_gate) == len(close) == len(handoff) == 1 and open_gate[0] < close[0]
            and handoff[0] < post[0] and not any(t < post[0] for t in first["explicit_close_host_us"]))


def live_timing(run):
    events = run["handoff_clock"]
    handoff = next(e for e in events if e["pc"] == hex(SFLT))
    shot = run["lifecycle"][0]["sensor"]
    opened = next(r["host_us"] for r in shot if r["cmd"] == 0x20)
    closed = next(r["host_us"] for r in shot if r["cmd"] == 0x1f and r["lr"] == "0x41161794" and r["host_us"] > opened)
    (wait,) = [e for e in events if e["pc"] == hex(SIF_WAIT) and opened < e["host_us"] < closed]
    returned = next(e for e in events if e["pc"] == hex(SIF_RETURN) and e["host_us"] > wait["host_us"])
    if wait["args"][:2] != ["0xa047bffb8", "0x800000"] or int(wait["args"][3], 16) != 3000:
        raise ValueError("Expected the native SIF_1 event and its 3,000-tick timeout")
    deadline = [wait[k] + 3 for k in ("vt_lower_s", "vt_upper_s")]
    ready = run["preview"]["ready_vt_window_s"]
    first, following = run["full_contact_vt_s"]
    return dict(sif_wait_pc=hex(SIF_WAIT), object=wait["args"][0], mask=wait["args"][1], timeout_ticks=3000,
                sif_wait_vt_s=[wait["vt_lower_s"], wait["vt_upper_s"]],
                sif_return_vt_s=[returned["vt_lower_s"], returned["vt_upper_s"]], sif_return=int(returned["args"][0], 16),
                native_deadline_vt_s=deadline, sif_slack_lower_s=deadline[0] - returned["vt_upper_s"],
                preview_slack_lower_s=deadline[0] - ready[1], ready_vt_s=ready,
                handoff_to_ready_vt_window_s=[ready[0] - handoff["vt_upper_s"], ready[1] - handoff["vt_lower_s"]],
                full_contact_to_preview_vt_s=ready[1] - first, preview_to_next_full_contact_vt_s=following - ready[1])


def record(case, results):
    primary = results[case]
    stock = results[{"q1": "q1-stock", "q2": "native-stock", "q3": "lossless-stock"}[case]]
    observed = [primary, stock]
    report = {"scenario": case.upper(), "experiment": primary, "stock_control": stock}
    checks = dict(cold_passive=primary["boot_hook_calls"] == 1 and primary["boot"] == asdict(d.Status(1)),
                  no_new_pool_allocation=primary["overlay_pool_calls"] == 0 and
                    primary["stock_still_pool_calls"] == stock["stock_still_pool_calls"] == primary["still_allocations"],
                  complete_card_files=bool(primary["card_files"]),
                  matching_scene=primary["fixture_sha256"] == stock["fixture_sha256"] == digest(SCENE / "lcg-1024.nz9raw"))
    if case == "q1":
        controls = primary["exposure_wire"]
        baseline = stock["exposure_wire"]
        checks.update(iso64_both=len(primary["card_files"]) == 2 and all(r["after"]["iso"] == 104 for r in primary["settings"]) and
                      all(f["meta"].get("ExifIFD:ISO") == 64 and f["meta"].get("Nikon:AutoISO") == "Off"
                          for r in (primary, stock) for f in r["card_files"]),
                      first_passive_skip=(primary["settings"][0]["after"]["status"]["phase"] == 0 and
                          any(r["status"]["phase"] == 0 and r["status"]["reason"] == 1
                              for r in primary["status_transitions"])),
                      outstanding_arm_consumed=(primary["settings"][1]["after"]["status"]["phase"] == 2 and
                                                primary["final"]["phase"] == 1 and primary["final"]["reason"] == 1),
                      zero_mutations=all(row["status"][k] == 0 for row in primary["status_transitions"]
                                         for k in ("tx_seen", "restores", "restore_pending", "owned_units", "fused_rows")),
                      stock_wire=len(controls) == len(baseline) == 2 and all(
                          a["cmd5_matches"] == 14 and bool(a["exposure_hex"]) and a["sequence_hex"] == b["sequence_hex"]
                          for a, b in zip(controls, baseline)),
                      stock_frontend=all(primary[k] == stock[k] for k in ("still_fe_dispatches", "evf_fe_dispatches")),
                      matching_raw_strips=[f["raw_strip_sha256"] for f in primary["card_files"]] ==
                                          [f["raw_strip_sha256"] for f in stock["card_files"]],
                      post_shot_recovery=stock_followup(primary, stock))
    else:
        wire = wire_comparison(primary, stock)
        report["wire_comparison"] = wire
        cg = [group.get("cg0084") if group else None for group in wire.values()]
        configured = primary["settings"][0]["after"]
        checks.update(armed_before_shutter=configured["status"]["phase"] == 2 and configured["iso"] == 80
                      and configured["vt_s"] < primary["full_contact_vt_s"][0],
                      full_wire=all(group and group["exact"] for group in wire.values()),
                      gain_bit_flip=None not in cg and (cg[0] ^ cg[1]) == 2,
                      user_iso_lo1=(primary["card_files"][0]["meta"].get("ExifIFD:ISO") == 32 and
                                    primary["card_files"][0]["meta"].get("Nikon:ISOExpansion") == "Lo 1.0"),
                      worker_restored=restored(primary))
        if case == "q2":
            checks["post_shot_recovery"] = stock_followup(primary, stock)
            checks["deferred_worker_close"] = continuous_close(primary)
            checks["sensor_only"] = primary["fusion_kernel_calls"] == 0 and primary["sflt_calls"] == 2
            checks["manual_iso"] = all(r["card_files"][0]["meta"].get("Nikon:AutoISO") == "Off"
                                       and r["card_files"][0]["meta"].get("ExifIFD:ISO") == 32 for r in (primary, stock))
        else:
            dec, ref = (decode_nef(RUNS / r["run"], flag) for r, flag in ((primary, True), (stock, False)))
            report["decode"], report["stock_decode"] = dec, ref
            live, live_ref = results["q3-live"], results["native-stock"]
            observed.extend((live, live_ref))
            report["live_experiment"], report["live_stock_control"] = live, live_ref
            checks.update(lossless_metadata=primary["card_files"][0]["meta"].get("Nikon:NEFCompression") == "Lossless",
                          engine1540_to_card=all(r["engine1540"]["matches_strip"] and r["engine1540"]["frame"] == 1
                                                 for r in (dec, ref)),
                          full_decodes=dec["samples"] == ref["samples"] == 45705600 and
                          dec["oracle_mismatches"] == ref["oracle_mismatches"] == 0 and
                          dec["decoded_vs_lcg"] == dec["oracle_vs_lcg"] > 0,
                          all_edge_cases=all(v["samples"] > 0 and v["mismatches"] == 0 for v in dec["classes"].values()),
                          producer_matches=dec["producer_vs_decoded"] == ref["producer_vs_decoded"] == 0,
                          padding=dec["padding_bytes"] == 33120 and dec["padding_sha256"] == ref["padding_sha256"],
                          cfa=dec["cfa_pattern"] == ref["cfa_pattern"] == [[0, 1], [3, 2]],
                          jpeg_previews=sorted(row["size"] for row in dec["previews"] if row["format"] == "JPEG") ==
                                        [[160, 120], [1620, 1080], [8256, 5504]],
                          full_fusion=primary["fusion_kernel_calls"] == 1 and primary["final"]["fused_rows"] == 5060 and
                                      primary["final"]["pdaf_rows"] == 460 and primary["fusion_ticks"] > 0 and
                                      primary["fusion_wall_s"] > 0,
                          identical_hcg_readbacks=primary["hcg_readback_sha256"] == live["hcg_readback_sha256"] == digest(SCENE / "hcg.p14"),
                          exclusive_preview=bool(live["preview_buffer_spans"]) and all(
                              addr + size <= HCG or HCG + d.PITCH * d.HEIGHT <= addr
                              for addr, size in live["preview_buffer_spans"]),
                          live_fusion=live["fusion_kernel_calls"] == 1 and live["sflt_calls"] == 2
                                      and live["final"]["fused_rows"] == 5060 and restored(live) and continuous_close(live),
                          native_live_followup=stock_followup(live, live_ref))
            paired, baseline = live_timing(live), live_timing(live_ref)
            added_upper = paired["handoff_to_ready_vt_window_s"][1] - baseline["handoff_to_ready_vt_window_s"][0]
            report["preview_timing"] = dict(fused=paired, stock=baseline, added_handoff_to_ready_upper_s=added_upper,
                stock_slack_after_added_latency_s=baseline["preview_slack_lower_s"] - added_upper,
                endpoint="Photo mode 6, stock ready byte set, HE STOP acknowledged, RAW and LCD advancing")
            checks["native_live_slack"] = (baseline["preview_slack_lower_s"] > added_upper and all(
                r["sif_return"] == 1 and min(r["sif_slack_lower_s"], r["preview_slack_lower_s"],
                                              r["preview_to_next_full_contact_vt_s"]) > 0 for r in (paired, baseline)))
    checks.update(guest_checks=all(r["guest_checks"] and not r["failed_guest_checks"] for r in observed),
                  zero_unknown=all(r["unknown_count"] == 0 and r["guest_error"] is None
                                   and not r["unexpected_stop"] and r["owned_qemu_stopped"] for r in observed),
                  real_vol38=all(r["volume_sha256"] == d.VOL38_SHA and r["pointer_stable"] for r in observed))
    report["checks"] = checks
    report["passed"] = all(checks.values())
    report["warm_restart"] = "Cold boot and same-VM shots on this board. Retained-RAM skipped-copy restart was exercised in Unit 2b Unicorn."
    write_json(RUNS / case / "report.json", report)
    return report


GROUPS = {"q1": ("q1", "q1-stock"), "q2": ("q2", "native-stock"),
          "q3": ("q3", "lossless-stock", "q3-live", "native-stock")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", nargs="?", choices=(*GROUPS, "audit"),
                        help="Run one scenario with its controls, or re-audit the latest stopped cards")
    args = parser.parse_args()
    if digest(MAIN) != MAIN_SHA or digest(VOL) != d.VOL38_SHA:
        raise ValueError("Expected the D2 raw MAIN and real Vol 38")
    RUNS.mkdir(parents=True, exist_ok=True)
    tempfile.tempdir = str(RUNS)
    selected = [args.scenario] if args.scenario in GROUPS else list(GROUPS)
    cases = list(dict.fromkeys(r for group in selected for r in GROUPS[group]))
    results, errors = {}, {}
    with ExitStack() as stack:
        if args.scenario == "audit":
            tasks = {}
        else:
            scene()
            pool = stack.enter_context(ProcessPoolExecutor(max_workers=3))
            tasks = {name: pool.submit(run_case, name) for name in cases}
        for name in cases:
            directory = case_directory(name)
            try:
                run = tasks[name].result() if tasks else latest(directory)
                results[name] = summary(run)
            except Exception as exc:
                path = str(latest(directory)) if (directory / "latest").exists() else None
                errors[name] = dict(error=str(exc), run=path)
    passed = True
    for case in selected:
        try:
            missing = {r: errors[r] for r in GROUPS[case] if r in errors}
            if missing:
                raise RuntimeError(missing)
            report = record(case, results)
        except Exception as exc:
            report = dict(scenario=case, passed=False, error=str(exc),
                          evidence={r: results.get(r) for r in GROUPS[case]})
            write_json(RUNS / case / "report.json", report)
        print(case, "PASS" if report["passed"] else "FAIL", RUNS / case / "report.json", flush=True)
        passed &= report["passed"]
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
