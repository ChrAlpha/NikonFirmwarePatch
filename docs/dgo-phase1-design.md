# DGO Phase 1 probe

Experimental firmware for one question: can the Z8's IMX609AQJ read Stream 0 and a
full-resolution Stream 1 from the **same exposure**, with Stream 1 on the other conversion gain,
the way LUMIX S1II Dynamic Range Boost and the ZR dual-stream RAW do? The probe captures both
streams into DRAM on one still and leaves the analysis to the host. It is not a feature group,
is never released, and every shot that does not match the trigger is the stock code path.

Evidence labels: **[disasm]** C3.11 MAIN payload (`2b43a31c…`, base `0x40160000`),
**[vol38]** the camera's Resource 0x5c dump (`bcd1206e…`, Phase 0), **[qemu]** z8-qemu traces of
an unmodified C3.11 still, **[inferred]** reasoning without direct evidence.

## Trigger and safety

- Arms only for a still allocation (`0x410b47e8 → 0x410478ec`) with ISO code 80 (Lo 1.0, ISO 32)
  at `0xA03D47B68` (DS 0x07000201), a release mode other than C30/C120/C60/C15 (`0xA03D7C7A4`,
  DS 0x2126, values 3..6), the normal still pool selector (`0xA03F31A68` not 2/3, which select
  pools 0x43/0x49) and `[m + 0xE8] == 0` (the stock branch at `0x410b47f4`) **[disasm]**. DS 0x2200
  (`0xA03D74254`) is not a Photo flag: it reads 0 during a tethered Photo still on the camera and
  in z8-qemu. Once a sandbox exists (any USB status read creates it) every still allocation is
  recorded with the gate values and the reason it did not arm.
- RAM only: no NOR, EEPROM or settings writes. The Vol 38 pointer `0xA0496F6A0` points at the
  shadow only while the HAL builds commands 5 and 0x26 of the armed still.
- Stream 1 units are never added to the stock frontend masks, so stock completion never waits for
  them; they are stopped at SPI command 0x21 (readout end), before Live View reconfigures
  SIF_1/PPC_1 for instance 1 **[qemu]**, or earlier if any other frontend configuration arrives.
- The probe reads the D980/D9A0 result words when it stops the Stream 1 units, only after starting
  D9A0, and never touches a unit it did not configure.
- One probe shot at a time: from arming until its Bayer handoff, further still allocations (later
  burst frames) stay stock, and any frontend configuration other than the still's own ends the
  shot (Stream 1 stopped, sensor hooks inactive). Use single-frame release; a shot that never
  reaches the handoff is cleared by `release` over USB.
- The probe's Stream 1 buffer and Stream 0 copy (one stock still block each) stay allocated until
  the next still allocation of any kind or a USB release; the host tool releases after download.

## Hooks

| Site | Stock | Kind | Purpose |
| --- | --- | --- | --- |
| `0x410b47e8` | `bl 0x410478ec` | call | release previous buffers, arm, allocate S1/S0 copy |
| `0x410b2fcc` | `bl 0x40cae16c` | call | after the still configuration, configure and START Stream 1 units |
| `0x40cae4d4` | `str x22,[sp,#-0x30]!` | prologue | start SIF_1 with each stock SIF_0 start |
| `0x41166d6c` | `sub sp,sp,#0x40` | prologue | shadow for cmd 5/0x26, Stream 1 exposure for cmd 9, stop at 0x21 |
| `0x41177e0c` | `sub sp,sp,#0x80` | prologue | 0x0084 conversion gain, generic overrides, SPI log |
| `0x40ea99c8` | `stp x23,x22,[sp,#-0x30]!` | prologue | coverage scan, statistics, Stream 0 copy before SFLT |
| `0x407fe228` | `str x20,[sp,#-0x20]!` | prologue | Service Mode records for 0xF941 / 0xF942 |

No code branches to any `site + 4` **[disasm]**. The SPI transmitter copies the packet into
`0xA0497177C` under its lock before sending, so the probe passes a stack copy **[disasm]**.

## Sensor (IMX609AQJ, SPI8)

- Command 0x26 sends 90 packets per mode from `Vol38 + 0xED140 + mode * 0x200`; packet lengths
  are shared by all modes (`Vol38 + 0xEEF40`). The HAL maps its driver `[ctx]` to a mode through
  `0xA02AAA3D0` (u32[23]) in `0x411679dc` **[disasm]**. The z8-qemu HE still used driver 4, mode 2
  **[qemu]**; the probe records the mode of every probe shot, and stages 2 and 3 target the mode
  the last stage 1 shot recorded.
- Comparing all 15 modes, 21 registers in command 0x26 (for example `0x060B`, `0x061E`,
  `0x2389`, `0x2405..0x2B8C`, `0x39D3`, `0x12A3`, `0x3ABC..0x3ADA`) and bytes `+0x03..+0x08`,
  `+0x44..+0x4D` of the command 5 table (`Vol38 + 0xE5810 + mode * 0x1B0`) separate the 11
  dual-stream modes from the 4 single-stream ones **[vol38]**.
- On the camera, live view and the tethered still both use driver 0 = mode 0 (single stream,
  `0x060B = 01`, HMAX `0x0124`), and the still sends cmd 5 (PLL/PHY) but no cmd 0x26: the mode
  packets were sent for live view **[camera]**. Mode 11 is mode 0 with both streams (same Stream 0
  HMAX, same subsampled Stream 1 window) **[vol38]**, so the shadow copies mode 11's cmd 0x26 and
  cmd 5 tables over mode 0, sets the Stream 1 subsampling bytes of `0x012B` to `00 00 00 00`
  (1:1 **[inferred]**) and both `0x0601` line lengths to `0x0248` (twice mode 0 **[inferred]**).
  When the armed still sends cmd 5 for the target mode, the probe sends it from the shadow and
  follows it with cmd 0x26 (the stock order seen in z8-qemu); after the still, the stock cmd 5
  and cmd 0x26 are resent before the HAL's next sensor command, so live view returns to stock.
- Command 9 builds `0x0065..0x0068` = PGC0, PGC1 (little endian), `0x006C` = FDG0,
  `0x006E` = FDG1, `0x0084` = conversion-gain switch, `0x00E2..` = SHR0, `0x00E6..` = SHR1
  from ctx `+0x138 PGC0, +0x13a FDG0, +0x13c SHR0, +0x140 PGC1, +0x142 FDG1, +0x144 SHR1`
  **[disasm 0x41166f60..0x411679c0]**. `0x0084` comes from two threshold comparisons (bit 0 and
  bit 1); which bit is which stream and its polarity are **[inferred]** only.
- Stage 3 copies Stream 0's SHR/PGC/FDG to Stream 1 and xors the stock `0x0084` byte with
  `0x02`, so Stream 1 differs from Stream 0 only by that bit whatever its polarity is. The ratio
  measured on the host decides: about the HCG/LCG ratio means a second read of the same charge on
  the other conversion gain; about 1 means the bit is not that switch; near zero means the second
  read is destructive.

## Stages

Whether Stream 0 still reaches SIF_0 once the sensor runs a dual-stream table cannot be shown
statically (mode 5's Stream 0 descriptor is empty in Vol 38 and `0x18A3` takes both values in
single-stream modes), and a Stream 0 that never arrives would leave the stock still waiting on
D980. The experiment therefore adds one variable per stage, switched over USB without reflashing:

0. **Firmware default.** Arm and record only (gate record, telemetry, SPI log). The Stream 1 block
   (`s1_block`), its canary (`canary`), the pre-SFLT analysis (`analyse`), the Stream 0 copy
   (`keep_s0`) and the shadow (`sensor`) are separate control flags, captured when the shot arms;
   the shadow itself is built when the control is written.
1. Stream 1 receivers configured, started and stopped around the still, sensor stock. Units can
   also be enabled one by one (`--set units=`). On the camera the still completed and was written,
   but with no Stream 1 arriving Live View froze afterwards until the battery was removed
   **[camera]**.
2. Sensor on the stock donor mode 11 tables (its own subsampled Stream 1 and line length), no
   exposure or gain change, Stream 0 copy kept. Shows D9A0 receives a stock Stream 1. On the
   camera the mode 11 packets reached the sensor (`0x060B = 11`), Stream 0 and the still stayed
   intact, and D9A0 wrote nothing with SIF_1/PPC_1 on either instance 0's or instance 1's
   sub-configurations **[camera]**.
3. 1:1 Stream 1, twice HMAX, mirrored exposure and gain, CG bit flipped: the DGO question.

On the camera a still with any dual-stream table set delivers no usable Stream 0: with mode 11's
cmd 0x26 and cmd 5 tables D980 writes nothing (the Stream 0 copy is byte-identical to the previous
shot), and with mode 0's tables plus `0x060B = 11` D980 receives lines about 23,800 pixels long
instead of 8280 **[camera]**. The movie mode (4K30) runs both streams through the frontend: SIF_0 on
a 4140×2344 window and SIF_1 on the 2756×1836 Live View window, routing `0x150C0030 = 0x116`
against `0x121` in Photo Live View, with different SIF_0 lane and line registers **[camera]**: the
frontend is set up for two streams only by the per-mode setup `0x410b14d8 → 0x40cad6d0`.

On the camera, bulk work in the capture path hung the shot until the watchdog restarted the camera
about 20 s later: a full-block canary fill followed by the firmware cache clean, and copying the
0xF2000-byte Vol 38 shadow in the still allocation hook, with or without the cache clean
**[camera]**. From 0x88000 bytes the firmware range routines `0x40d2b8b8` and `0x40d2b9c8` switch to
whole-cache maintenance (`0x4016f368(7)`) **[disasm]**. The probe therefore builds the shadow when
the control is written, needs no cache maintenance for it (the HAL reads it with the CPU), and
maintains only the still memory lines it touches.

`tools/dgo_phase1_usb.py configure --stage N` writes the stage. A watchdog restart keeps DRAM
**[camera]** and the heap returns the sandbox's block again **[inferred]**, so the first status read
after it shows the hung shot's gate, telemetry and SPI log, with the control back at stage 0. A
frozen Live View needs the battery removed. Either way ISO 64 or higher shoots stock afterwards.

## Frontend (EXPEED 7)

- The stock dispatcher `0x40cae16c` pairs Stream 0/1 units: SIF `0x2/0x10000` with the same
  sub-configuration `cfg + 0x338`, PPC `0x4/0x20000` with `cfg + 0x20`, OB `0x10/0x20` with
  `cfg + 0x570`, D980 `0x4000` with `cfg + 0x640`, D9A0 `0x8000` with `cfg + 0x5E8` **[disasm]**.
- A stock still configures instance 0 (`0xA047CAEE0`) with `0x401E` and starts it through
  `0x40cadd74 → 0x40c1fc40([0xA02F21778], mask)`. Live View configures instance 0 with SIF_0/PPC_0
  (`0x6`), instance 1 (`0xA047CC688`) with SIF_1/PPC_1 (`0x30000`, its own sub-configurations
  `+0x338` and `+0x20`) and then `0x3F00`, and stops SIF_1/PPC_1 before the still **[qemu]**.
  Neither still nor Live View configures D9A0 **[qemu]**.
- On the camera in Live View, SIF_0 (`0x150C8000`) still holds the full still window (8280×5520)
  while SIF_1 (`0x150CB000`) receives a 2756×1836 frame, and the two carry different per-lane
  values from `+0x900` **[camera]**: Live View arrives through SIF_1 **[inferred: on its own
  lanes]**. The D980/D9A0 registers read back as zero **[camera]**. The frontend device table at
  `0xA02F21000` gives each unit's MMIO base (SIF_0 `[+0x58]`, SIF_1 `[+0x60]`).
- The probe configures SIF_1, PPC_1 and OB_1 with the stock configurators on instance 0's
  sub-configurations unless the plan names others, D9A0 with the stock `0x40cac478` on its own
  configuration, starts the control's units with `0x40c1fc40`, starts SIF_1
  (`0x40cabf38(0x10000, start + 0x48)` or the plan's start) with each stock SIF_0 start and stops
  them with `0x40c1fc6c`.
- D9A0's writers differ from D980's: `+0x04 = h1 << 16 | h0`, `+0x08 = h2`, and an extra
  `+0x0C/+0x10/+0x14` block shaped like D980's geometry **[disasm 0x40c204dc..0x40c206a8]**.
  The probe fills that block with D980's geometry (width, x, height, y), `+0x04/+0x08` with
  `width << 16 | x` and the height, copies D980's control bytes and bank, and maps D980's
  addresses by offset into its own block **[inferred]**; `d9a0_size`, `d9a0_ctl` and
  `d9a0_param` override these over USB. The raw D980 configuration and the words it points at are
  recorded for review.

## Capture analysis in the camera

Only what is read is touched: eight canary words per row, written when D9A0 is configured; before
SFLT the probe counts rows whose canary changed, collects per-channel statistics (R, Gr, Gb, B and
blue on `y % 12 == 5` phase-detect rows) on rows `y % 32` in {0, 1} of both streams after
invalidating just those rows, and copies those Stream 0 rows (`[[step + 0x18] + 0x3A0]`, the armed
handle **[disasm 0x40ea99d8]**).

## USB (Service Mode)

After `0x94FD / 0xF001`, two subcommands exist besides the stock table (`0x440EC590`, which
contains neither):

- `0x94FF / 0xF941 (region, offset, length)`, direction 1: region 0 sandbox header (addresses, plan,
  control, telemetry, SPI log), 1 Stream 1 block, 2 Stream 0 copy, 3 the stock Vol 38, 4 any address
  (the fourth parameter holds bits 32..63; word-aligned, at most 4 KiB per request, read by the CPU
  word by word so MMIO works too), 5 the snapshot log. The check function refuses out-of-range
  requests (and any request while a shot is in progress) with `0x201D` and the region size; data
  goes through the stock bulk sender `0x40800AF0`.
- `0x94FE / 0xF942 (length)`, direction 0 with the stock receiver `0x407FE0F8`: a payload of at
  most 4 KiB (length in the first parameter, read at `0x407DEFE4()` as the stock `0xF004` reads it),
  chosen by its magic. `Z8DGOCT1`: one 96-byte control block replaces the sandbox control and,
  with `sensor`, rebuilds the shadow; the response reports the build time in microseconds; the
  `release` flag frees the retained buffers and is not stored. `Z8DGOPK1`: writes bytes to any
  address (aligned words as word stores, so MMIO too). `Z8DGOCL1`: calls a function with six
  arguments in the PTP task and reports x0. A rejected payload reports its first word. Both
  subcommands refuse while a shot is being captured.

The lab plan in the sandbox header, loaded with pokes and cleared at boot, makes experiments
possible without reflashing: SIF_1/PPC_1/OB_1 sub-configurations and the SIF_1 start object, and
up to 16 patches (`u32 = (u32 & keep) | set`), 8 calls and 16 snapshots run at hook points of the
armed shot (allocation, still configuration, before and after the probe units, each frontend
start, each sensor command, command 0x21, the Bayer handoff before and after the analysis, the
unit stop, and any other frontend configuration during the shot). Addresses and arguments may name
values known only during the shot (the hook argument, the Stream 0/1 frames, the probe's D9A0
configuration) plus an offset. Snapshots are CPU word reads appended to a 512 KiB log with the
point, the hook's argument and a timestamp.

Sensor commands can only be sent from the HAL task: a PTP-task call of the SPI transmitter
`0x41177e0c` deadlocked and the watchdog restarted the camera **[camera]**. In movie Live View the
HAL's command builder only runs cmd 5 and cmd 0x26 (mode 0 tables), on every Service Mode exit, and
exposure goes to the sensor outside it **[camera]**. The control flag `live` applies the cmd 9
mirror to every sensor command outside probe shots, and the CG xor and the SPI overrides to every
packet the transmitter sends, logging each with its caller in a ring. A 256-byte queue of SPI
packets written by the host is sent in the sensor tasks: before the HAL's next sensor command, or
after the next (or, repeating, every) packet to a chosen register.

`tools/dgo_phase1_usb.py` implements `status`, `configure`, `release`, `dump`, `peek`, `poke`,
`call`, `plan`, `log`, `spi` and `analyze`.

## Build and validation

```
python -B z8dgoprobe/build.py Z_8_0311.bin --version 04.10 --output build/dgo-04.10.d0
python -B tests/validate_dgo_probe.py --stock Z_8_0311.bin [--vol38 z8_vol38_0x5c.bin]
```

`tests/qemu_dgo_probe.py` runs a built package in z8-qemu (`run_native.py`), can hold the Lo 1.0
ISO code during the replayed still and can set control units and flags when the probe arms. It completed an ISO 64 still untouched and a Lo 1.0
stage 1 probe still: arm, D9A0 configured from the stock
D980 configuration (8280×5520, stride 14496, format 5, frame at the block base), Stream 1 started,
SIF_1 started twice, stopped at command 0x21, analysis and Stream 0 copy, stock handoff. z8-qemu
does not model the D980/D9A0 result registers the probe reads when it stops the units; the harness resumes
after exactly those reads.

The build compiles `z8dgoprobe/src/unit.c` (general registers only) into `0x40BA0000`, keeps
`0x40BB0000..0x40BB2000` as zero state (RAM alias `0xA101B0000`), builds the four feature groups
with the same identity and verifies that package with `verify.py`, then requires the probe package to
differ from it only in the probe code, the seven hook words, the text loader boundary and the EG
CRC. The validation runs the built probe in Unicorn with native callees as recording stubs.
