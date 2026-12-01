# Z8 DGO v2 on C3.11

[vol38] Eleven of the fifteen sensor tables carry `060B=11`. [disasm] Stock code can select dual-stream tables and can request the D9A0 writer in particular frontend modes. [camera] The archived malformed still has a repeatable band every 11,892 active pixels. Its two tested interleaves fail the reference chart test. [inferred] The QEMU experiment can establish the wire sequence, restoration and the effect of fusing a supplied, registered pair on a firmware-written NEF. Same-exposure physical dual gain remains an open sensor question.

## Reproduction and provenance

```sh
uv run --offline --with capstone --with numpy python3 tools/re_dgo_facts.py
```

The reader checks the SHA-256 of each input, disassembles AArch64 at MAIN VA `0x40160000 + file offset`, maps initialized data from file `+0x4b13000` to `0xA02808000`, and removes DMA row padding before unpacking. All tables below use decimal mode identifiers. Sensor payloads and register addresses use hexadecimal.

| Tag | Evidence used here |
| --- | --- |
| [disasm] | Stock `z8-main-payload.bi`, SHA-256 prefix `2b43a31c`. Instructions, branch targets and initialized tables. |
| [vol38] | Archived resource 0x5c `z8_vol38_0x5c.bin`, 0xf2000 bytes, `bcd1206e`. |
| [camera] | Archived `f3/e0-rows0-1199.bin` (`842e096f`) and `dual/ref.bin` (`de168520`). Other physical observations are historical, from the supervisor brief and the Phase 1 design on `experiment/z8-dgo-phase1`. The two chart windows come from session `961e1681`. |
| [qemu] | Historical stock and Phase 1 observations, or explicitly identified source behavior in `z8-qemu/qemu/nikon-z8-lab.c`. Unit 1 ran offline against the four files. |
| [inferred] | Physical interpretation or a proposed v2 contract. Q1–Q3 below are acceptance tests for subsequent units. |

## Failure evidence and required behavior

| Lesson | Observed failure | One v2 invariant |
| --- | --- | --- |
| L1 | [camera] 04.10 armed on boot. 04.11 allocated roughly 80 MB, prepared a canary/shadow and failed 22–24 s after the first shot. | [inferred] Boot and STATUS are passive. No heap allocation, shadow, register write, unit start, SPI mutation or pixel access until an explicit configuration and the corresponding action. |
| L2 | [camera] 04.17 accepted retained sandbox magic after a watchdog restart and reused stale handles. | [inferred] Invalidate all handles, controls and ownership at each boot before admitting a request. A retained scalar epoch is the only state read across a warm reset. |
| L3 | [disasm] `0x40d2b8b8` takes the whole-cache path at 0x88000 bytes. [camera] A shadow copy took 49 ms in capture. A scalar analysis took 4.1 s and Live View timed out. | [inferred] Prepare packet data off the capture path. On the opted-in path allow one budgeted, row-bounded fusion pass with targeted cache maintenance. |
| L4 | [camera] Stopping stock SIF_1/PPC_1/OB_1 froze Live View with error `0xa001`. | [inferred] Preserve the whole EVF route. Stop only units acquired and started exclusively for this shot. |
| L5 | [camera] Early rearming lost a pending restore. Mid-SFLT replay disrupted capture. A PTP-task SPI call deadlocked the HAL lock. | [inferred] Make restoration a HAL-owned obligation independent of arming, fusion and host lifetime. |
| L6 | [camera] An unversioned layout broke the host parser. The old protocol admitted unchecked memory and calls. | [inferred] ABI 2 describes its sections and exposes fixed actions with range, ownership and access-width checks. |
| L7 | [camera] [qemu] DS 0x2200 was zero in Photo. Prior emulation armed late and lacked real Vol 38, wire, NEF and recovery evidence. | [inferred] Require Q1–Q3 with the real table, pre-shutter control, on-wire comparison, decoded output and a following stock shot. |
| L8 | [camera] D9A0 read as zero and the capture lost line alignment. | [inferred] Qualify any physical route using channel-specific evidence. Keep sensor mode, frontend mode, gain polarity and output readiness distinct. |

## Vol 38 sensor packets

[disasm] `0x41166d6c` indexes the command map at `0xA02A99E70 + 15*cmd + mode`. Commands 5, 9 and 0x26 have identity rows on C3.11. For 0x26, `0x411673d4` sends a common preamble through `0x41167a78`, then selects `+0xed140 + 0x200*mode` and the shared lengths at `+0xeef40`. The loop at `0x41167b90..0x41167bc0` loads an unsigned halfword, sends exactly that many bytes, advances the packet pointer, then loads the next length at a two-byte index. A zero ends the list. [vol38] Each of the 90 packet headers is `81 register_hi register_lo`. The 489 transmitted bytes occupy a 512-byte slot with 23 zero pad bytes. Cmd 5 uses `+0xe5810 + 0x1b0*mode`, lengths at `+0xe79d0`, 14 packets, 88 transmitted bytes, and 344 zero pad bytes.

[vol38] The table gives whole payloads or a byte-string key. HMAX is two little-endian 16-bit values in the 0601 payload. Across all modes, 0166 is `03ff7f00101410`. The two 016F values are F = `ff7f00101410` and G = `ff7f00101010`.

| Mode | Drivers | 060B | 3E19 | 18A3 | 39D3 | HMAX0 / HMAX1 | 016F | 010C | 012B |
| ---: | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | 0 | 01 | 11 | 0000 | 0000 | 292 / 823 | F | A | P |
| 1 | 1,2,3 | 00 | 00 | 0f0f | 0000 | 448 / 448 | F | A | Q |
| 2 | 4 | 00 | 00 | 0f0f | 0000 | 848 / 848 | F | A | Q |
| 3 | 5 | 11 | 11 | 0000 | 1010 | 403 / 403 | F | A | R |
| 4 | 6,8 | 11 | 11 | 0000 | 1010 | 403 / 403 | F | A | R |
| 5 | 7,9 | 11 | 11 | 0000 | 1010 | 448 / 448 | F | A | R |
| 6 | 10,14 | 11 | 11 | 0000 | 1010 | 301 / 301 | F | A | P |
| 7 | 11,15,17 | 11 | 11 | 0000 | 1010 | 301 / 301 | F | A | P |
| 8 | 12 | 11 | 11 | 0000 | 1010 | 448 / 448 | F | B | S |
| 9 | 13,18 | 11 | 11 | 0000 | 1010 | 448 / 448 | F | B | S |
| 10 | 16 | 11 | 11 | 0000 | 1010 | 448 / 448 | F | C | T |
| 11 | 19 | 11 | 11 | 0000 | 1010 | 292 / 292 | F | A | P |
| 12 | 20 | 00 | 00 | 0f0f | 0000 | 448 / 448 | F | A | Q |
| 13 | 21 | 11 | 11 | 0000 | 1010 | 292 / 292 | F | A | R |
| 14 | 22 | 11 | 11 | 0000 | 1010 | 292 / 292 | G | A | R |

```text
010C A  00000000000000010001000100000000000000010001000100
     B  076000f402ec1084007c0e101100007c025c102400040e8010
     C  0760007404ec108400fc0c10110000fc035c102400840c8010
012B P  fc00fc0000000000000000010001000100000000
     Q  f003ff0000000000000000010001000100000000
     R  fc00ff0000000000000000010001000100000000
     S  fc00ff00000000f4025c1024008c0d80100f0000
     T  fc00ff0000000074045c1024000c0c80100f0000
```

[vol38] Exact cmd 5 differences follow. Each line contains the bytes at the listed offsets in ascending order. The other 398 offsets are identical across all 15 slots. The reader also emits the payloads of all 64 differing cmd 0x26 packets grouped by mode.

```text
offsets   03 04 08 0d 0f 10 12 14 15 16 17 18 1d 1e 23 27 2b 2f 38 3c 3d 3e 44 45 46 47 4a 4b 4c 4d 50 51 52 57
m00       3c110c0c00800c7e01cc0112008815020001005d00002e027c03240168025d000000
m01       0b102c0c00180c7e01cc0102004cf50000000030f5002e027c032401680230f50000
m02       0b10440c00180c7e01cc0102004cf50000000030f5002e027c032401680230f50000
m03       0d001a0c01800e7e01640502004cf50000000030f5007201aa05ec00da0430f50020
m04       0d001a0c01800e7e01640502004cf50000000030f5007201aa05ec00da0430f50020
m05       0d001a0c00180c7502950402004cf50001000030f5007201aa05ec00da0430f50020
m06       1600040c0080067e01b2021a014cf50000006830f5007201aa05ec00da0430f50020
m07       1600040c00800671024b021a013c35030100583035037201aa05ec00da0430350320
m08       0d001a0c00180c85048d0302004cf50000000030f5007201aa05ec00da0430f50020
m09       0d001a0c00180c9d05010302004cf50001000030f5007201aa05ec00da0430f50020
m10       0d001a0c00180c5d07210202004cf50001000030f5007201aa05ec00da0430f50020
m11       2000040c0080047e01cc0118018815020000b23015027201aa05ec00da0430150220
m12       0b102c0c00180c7e01cc0102004cf50000000030f5002e027c032401680230f50020
m13       340018060080027e01200002014cf50000000030f5007201aa05ec00da0430f50020
m14       340008060080027e01200002014cf50000000030f5007201aa05ec00da0430f50020
```

[vol38] Mode 0 shares 3E19, 18A3 and both window payloads with mode 11, but differs in 060B, 39D3, HMAX1 and cmd 5. A window match alone cannot identify a second full-width image.

## Driver selection and stock clients

[disasm] `0x411679dc` reads the first word of its context, bounds it to unsigned 0..22 and returns `u32[driver]` from `0xA02AAA3D0` (otherwise 0xffff). The inverse is the Drivers column above. The table classifies a programmed driver. Reachability also depends on the upstream request.

[disasm] The primary writer is `0x41155c88`. `0x41155b7c` constructs a request, calls `0x411717f4` at `0x41155c78` and stores w0 through x19 = `0xA0496F278`. Its two direct callers are `0x40f55dac` (request at `0xA03BBBAE8`) and `0x41153ed4` (stack request). A second path writes the selected driver at `0x411588f8` to `0xA029BDCE8`. Copies of this entire 0x1a8-byte context to the primary overwrite its driver, at `0x411591bc`, `0x4115ff94` and `0x41160000`. At `0x41161fe8` another secondary-context initializer writes the constant 22. A watch limited to scalar stores to the primary misses these transitions.

[disasm] The selector switches on request word K at +0 using `0xA02A99778`. X is the word at +4, Y the word at +0xc. Indices below are HAL values. The direct primary writer always supplies Y=0, X=0 normally, or K=0/X=2 when its input byte +0x82 is set. The secondary writer takes K/X from its input +0/+4 and Y from +0x1c. The sensor builder can operate on either context.

| K | Stock selection in `0x411717f4..0x41171960` [disasm] |
| ---: | --- |
| 0 | X=2 gives d4. Otherwise byte +0x20 enables the table `0xA02AAA930` indexed by word +0x24. Indices 0..3 give d5,3,3,3, higher values give d0. With byte +0x20 clear, byte +0x2c selects d1 if set, else w0 is the byte at +0x2d. The primary writer forwards input +0x70 to that last byte. |
| 1,3,4 and out-of-range | d0 |
| 2 | d20 |
| 5, Y=1 | X=5..8 gives d18,16,17,17 (`0xA02AAA940`), other X gives d17. |
| 5, Y=2 | X=4..8 gives d9,13,16,14,15 (`0xA02AAA650`), other X gives d15. |
| 5, Y=3 | X=8 gives d15, otherwise d7. Other Y for K=5 gives d0. |
| 6,7 | d21 and d22 respectively. |
| 8 | X=0 gives d2, X=4 gives d7, otherwise d14. |

[disasm] Stock clients give concrete witnesses. `0x41153b44 / 0x41153b58` and `0x41153dec / 0x41153e00` pass a preset ID to `0x411668ac`, then its record to `0x41158850`. Following the preset jump table at `0xA02A98340` and the selector yields the following results.

| Internal preset ID | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Driver | 0 | 7 | 15 | 9 | 13 | 16 | 14 | 14 | 18 | 16 | 17 |
| Sensor mode | 0 | 5 | 7 | 5 | 9 | 10 | 6 | 6 | 9 | 10 | 7 |

[disasm] The production callers at `0x40f5a880` and `0x40f5c3b8` translate descriptor class 1..8 through `0xA029DA170 = {1,2,3,4,5,6,0,8}` and subtype 1..6 through `0xA029D8ED0 = {1,2,3,2,2,3}`. The former reads its descriptor from a runtime record (one caller passes `0xA03BBA638` at `0x40f51018`). At `0x40f5a720` a separate worker-state value of 6 selects an alternate path. At `0x40f5444c..84`, a field value of 10 selects K=6, otherwise K=1, for `0x40f54544`. `0x40f5e76c..0x40f5e8e0` supplies a fixed K=6/X=10 record. These are stock paths to d21/m13. The fixed d22 store independently witnesses m14.

[disasm] Explicit branches/tables in these writers account for dual sensor modes **3, 5, 6, 7, 9, 10, 13 and 14**. For **4, 8 and 11**, the mapping table has d6/8, d12 and d19 respectively. The isolated byte-return arm permits values outside the explicit constants. A matching value in this table alone establishes neither a stock producer of that byte nor a user-facing preset. [camera] Historical Photo Live View and the tethered still logged d0/m0. The 4K30 frontend was dual-path, but the HAL cmd 5/0x26 capture on leaving Service Mode in movie Live View used m0. [qemu] The archived HE still used d4/m2. The records do not tie the remaining internal IDs to named menu resolution/FPS combinations or to a pair of same-exposure RAW outputs.

## D9A0, frontend routing and Live View

[disasm] The descriptors at `0xA0280D6A8` and `0xA0280D6E0` give controller 0x1a0 and writer 0x19e their respective bases `0x150C0000` and `0x150D9A00` at +8. `0x40cac3e0` resolves both device handles. The table evaluates the stock instructions with unit mask `u=0x8000`. Hardware names for individual clock nets are unavailable in MAIN.

| Controller address | C3.11 effect for D9A0 [disasm] |
| --- | --- |
| `150C0010` | Direct mask write at `40c1fbb0`. D9A0_CFG calls it at `40cac4a0` **before** writing device registers. [inferred] This behaves as a request for configuration access or clock enable. The instruction proves the mask write. |
| `150C0014` | Paired direct mask write at `40c1fbdc`. Global initialization finishes here with 0x4f04f including u. The separate HAL init at `41153848..58` then writes 0xc77f7f to +0x10, omitting u. |
| `150C0018` | Read/modify/write. `40c1fbb8` sets or clears the selected bits according to w2 bit 0. The init at `40c1fb50` writes 0x4f04f to +0x10, ORs that mask into +0x18, writes 0x17ff7f to +0/+4, **clears** 0x4f04f from +0x18 and writes it to +0x14. `40c1fbe4` repeats it. D9A0_RST instead ends with bit 15 set. |
| `150C0030` | Route selection, written at `40c1fd68`. Six config words (a,b,c,d,e,f) produce `((a&3)<<8) | ((b&3)<<6) | ((c&1)<<5) | ((d&1)<<4) | ((e&1)<<2) | (f&3)`. The seventh word's bit 0 goes to +0x2c. Bit 15 never appears in the route value. |
| `150C0034` | Encoded stop/reset request. `40cac45c` sets w1=u and tail-branches to `40c1fc78`. This computes `(u<<1)&0x18000 = 0x10000`, writes **0x8000** to +0x0c, ORs **0x8000** into +0x18, then writes **0x10000** to +0x34 at `40c1fcf8`. |
| `150C0060` | Configuration submission. D9A0_CFG finishes via `40cac510 → 40c20118`, writing 0x8000 after the writer registers are filled. |
| `150C0064` | Pre-start latch. `40c1fc40` writes `u & 0x7ff7f` here when nonzero, then the original u to **+0x08**. `40c1fc60` writes +0x64 alone. Ordinary STOP at `40c1fc6c` writes u to **+0x0c** alone. Neither START nor CFG clears +0x18. |

[disasm] `40c1fd70` selects one of ten parameter sets at +0x70..+0x134. `40c20108` stores one bit at +0x13c. From `40c20124` the driver reads status/interrupt masks at +0x200 through +0x320 and ORs or clears requested fields. These operations are distinct from the D9A0 config/launch sequence.

[disasm] `40cac478` calls the writer accessors with the following fields. In stock config construction `410b28ac..410b299c` tests request bit 15 and requires at least one of request +0x108/+0x110 to build the geometry. It writes a horizontal term `ceil(request.u16[+0x128]/8)+25` and a vertical term `request.u16[+0x12a]+35` into the separate geometry block. Copying D980's width and height wholesale would lose those transformations.

| D9A0 register offset | Source and packing [disasm] |
| --- | --- |
| +00 | `40c204dc`, config word +0 selects value 2 for 3, 1 for 5, otherwise 0. |
| +04, +08 | `40c20500`, three halfwords via config pointer +0x18. First two are masked to 14 bits and placed low/high respectively. Third supplies low 14 bits at +08. |
| +0c, +10, +14 | `40c2052c`, inline config +4. First geometry pair places first halfword's low 14 bits high, second halfword low (all 16 bits). Second pair uses 14 bits each. +14 receives one control bit and an 8-bit field shifted left one. |
| +100,104,108,110,114,118,11c | `40c20574`, config +0x20. Widths are 16,8,1,8,2,2,2 bits respectively. |
| +120..13c or +140..15c, +10c | `40c205c4` translates four addresses from config +0x38 via `41185928` and stores low 32/high 4 bits. Config bank +0x34 selects the first bank for zero, second for nonzero. `40c2069c` submits bank bit 0 to +10c. |
| +160..174, +24 | `40c206c0` reads six result words, `40c20708` reads the low 14 bits at +24. `40c206ac` reads bank bit 0 at +10c. Config readback and result readback answer different questions. |

[disasm] Across all 81,807,709 bytes, the direct B/BL and literal 64-bit pointer scan finds no references to the dedicated START/STOP/RST wrappers at `40cac424/440/45c`. CFG has one direct caller at `40cae2a8`. Stock also has conditional geometry update (`40cae498`), bank update (`40cae5a0`), controls (`40cae358`), result (`40cae6fc`) and bank query (`40cae748`) paths. The general mask-based START at `40caddb8` and forced stop at `40caef1c` accept the bit. The wrapper-address search also checks the compiler’s MOVZ-low/MOVK-high form within the following sixteen instructions. It finds no materialization of any of these D9A0 wrappers. The 11 direct callers of the +0x18 toggle use 0x100000/0x200000 or select between those two. A direct-call census cannot exclude computed or indirect targets.

[disasm] There **are** stock producers of bit 15. `40e8d5c0` and its jump table at `0xA029CF9E8` yield `ff00/a700/1800` for frontend modes 7/8 at sub-index 0/1/2, `ff00/bf00` for 9/10/11 at 0/1, and `c700/8700` for 18/19 at 0/1. The sub-index-zero path at `40e8cd5c → 40e8cd88 → 40e8cdac` passes the result to the request builder (`40e8d6c0` stores it). `410b510c` zeroes five masks then intersects the request by class. For `0x422c0002`, frontend modes 7/8 permit bit 15 through `0xa700`, and 3/9/10/11/18/19 through `0xbf00`. The `0x405e` still mask and the `0x73f60` EVF mask exclude it. `40cae16c` ORs all five resulting words before testing bit 15 at `40cae1cc` and again at `40cae2a0`.

[camera] Archived Photo Live View read zeros from D9A0 **and D980**, and the probe did not observe D9A0 producing a second frame. [disasm] Stock initialization pulses the hold bit and releases it. A subsequent forced stop can leave it asserted, and the stock still config omits D9A0. [inferred] An idle/unselected writer, an asserted hold, or configuration access gated at the sample time are consistent explanations. These files contain no synchronized trace of +0x10/+0x14/+0x18, a clock-domain acknowledgement and D9A0 transfer at that read. An exact electrical cause or a missing clock-enable sequence cannot be proved from the all-zero sample. [qemu] The model retains selected 0x19e configuration fields and explicitly leaves +0x24 and +0x160..174 unsupported. It provides no physical readback evidence.

[disasm] `410b14d8` builds a 0x178-byte per-mode config. Its 19-way switch at `410b163c` and special mode 12 populate the route tuple starting at +0x5c. `410b18e8 → 40cad6d0` normalizes selector 4 to 1 in the first word and to 0 in the second, calls the controller init, writes the composite route, then programs ten parameter groups. Frontend mode **6** produces **0x121**, **7/8** produce **0x116**. The reader prints all nineteen routes. These identifiers belong to a different table from the Vol 38 modes.

| Stock EVF path order [camera] | Mask | Per-instance config and dispatch [disasm] |
| --- | ---: | --- |
| SIF_1 | 0x10000 | +0x338 → `40cabafc` |
| PPC_1 | 0x20000 | +0x20 → `40caacb4` |
| unit 0x40000 | 0x40000 | +0x828 → `40cafad4` |
| OB_1 | 0x20 | +0x570 → `40cac1f8` |
| unit 0x200 | 0x200 | +0x1f8 → `40cab048` |

[disasm] At `410b2fb0..2fcc` the config is `0xA047CAEE0 + instance*0x17a8`. [qemu] The historical HE still dispatches 0x401e on instance 0. Stock Live View uses its own instance 1 config at `0xA047CC688`, including SIF_1/PPC_1 (0x30000) and a subsequent 0x3f00 group. [camera] Photo Live View has a 2756×1836 SIF_1 window and route 0x121. The 4K30 observation has route 0x116 and SIF_0 at 4140×2344. The dispatch visits units in bit order, which by itself does not establish their physical ordering. [inferred] Stopping a stock producer leaves the downstream display path waiting for frames, consistent with the observed freeze and 0xa001. No experiment owns the EVF route by virtue of observing an idle register.

## Offline capture forensics

[camera] Each DMA row is 14,496 bytes. The first 14,490 encode 8,280 Bayer samples. Each seven-byte little-endian word contains four consecutive low-first 14-bit codes. All six pad bytes are zero in every one of the 1,200 f3 and 2,400 reference rows. Full-file DN percentiles (1/50/99) are 233/289/4190 and 1007/1016/1251 respectively.

[camera] Both comparisons use the first 1,200 native rows. Remove padding, flatten, and average adjacent groups of sixteen samples. Fit a width on rows 0–599 by maximizing the fraction of variance explained by 128 equal phase bins, searching 11,600..12,100 and 23,200..24,100 pixels in four-pixel steps. Keep the absolute phase and test on rows 600–1199. The two-bar test separately folds the full-resolution samples, splits successive candidate lines into even and odd lanes, and drops a line crossing the train/test boundary. It searches circular offset, polarity, reflection, and both native and width-proportional scale **only on the first half**. For each reference bar (columns [1880,2100), [5200,5300)), use its mean minus the brighter equal-width adjacent flank. Score the weaker bar, normalized by the profile's P99−P1 range. The second half uses the selected registration unchanged.

| File and folded width (active px) | Explained fraction, fit/test | Correlation of phase profiles | Held-out two-bar score, even/odd |
| --- | --- | ---: | --- |
| Reference 8,280 | .509 / .935 | .886 | .256 / .329 |
| f3 8,280 | .0004 / .0002 | −.377 | −.113 / −.023 |
| f3 11,668 / 23,336 (HMAX predictions rounded to groups of four) | .0009 / .0003 and .0019 / .0003 | −.200 and −.207 | −.055 / −.054 and −.066 / −.123 |
| f3 11,900 / 23,800 | .261 / .372 and .263 / .372 | −.329 and −.327 | −.062 / −.022 and −.032 / −.069 |
| f3 **11,892** | **.472 / .645** | **.9995** | −.025 / −.001 |
| f3 **23,784** | **.471 / .642** | **.9993** | .014 / −.006 |
| Reference 11,892 / 23,784 | <.001 in both halves | −.690 and −.788 | −.127 / −.112 and −.059 / −.242 |

[camera] At a separation of two native rows the four-pixel group means correlate at −0.2001 in f3 and +0.9980 in the reference. The 11,892 fold recovers a broad bright band and a long shelf near 303 DN. The 23,784 fold contains two copies. Neither interleave recovers the reference's two narrow features with comparable contrast. [vol38] Mode 0's timing ratio is 823/292 = 2.818493, predicting 23,337.12 active pixels at width 8,280. [camera] 23,784/8,280 = 2.872464, 1.915% higher. [inferred] The active payload exhibits line-length desynchronization relative to the native raster. The mismatch rules out an exact HMAX-only rescaling. Neither the packet-level SLVS-EC failure mechanism nor the interpretation of the two bands as two exposures/gains is identifiable from this DMA payload.

## Unit 2 implementation contract

The offline implementation is in `z8dgo2/src/`. Its builder emits `dgo2-unit.a64` for an isolated Unicorn address space. `tools/dgo2_host.py` reads ABI records, generates packed fixture planes and predicts SPI8 packet bytes. `tests/validate_dgo2.py` executes the linked CPU unit and separately observes the **unchanged** C3.11 HAL at the transmitter boundary. The readout and cancellation tests supply completion events to the state machine. Integration of the Service Mode commands, boot and HAL worker hooks and the installable overlay remains pending.

[inferred] Build `z8dgo2` as a separate overlay after the four upstream feature groups. Reuse the repository's pinned compiler, C-unit linker, `general_registers_only` and `verify_pair`. The feature catalogue and default builder have no dependency on this unit. Verify the upstream-only 04.08.p0 SHA-256 `73a151f7ce1f033a5eaadb44cfcf5e37c74bc250addc7841061a3a606fc4bab5` independently of the experimental build.

### Stock word contracts and boot

[disasm] Raw words below are four bytes in file order. [inferred] A call-site wrapper preserves the native arguments, result and return PC. A retained prologue hook executes the displaced word once and resumes at +4. Keep the native stack alignment, callee-save contract and condition flags wherever live. The builder rejects a mismatched stock word or an overlapping upstream edit before emitting an overlay.

| C3.11 VA | Bytes and displaced instruction [disasm] | v2 use [inferred] |
| --- | --- | --- |
| `41184e08` | `a19bee97` / `bl 0x40d2bc8c` | Clear the private root at section-1 activation, before the native ready signal. |
| `40f54308` | `c1aff297` / `bl 0x40c0020c` | Register the stock capture-sequence worker with one fixed restore notification. |
| `410b47e8` | `414cfe97` / `bl 0x410478ec` | Call the still allocator once. Preserve its returned E handle, recorded by stock at `410b47f0`. Gate on the real still. |
| `410b2fcc` | `68ecef97` / `bl 0x40cae16c` | Observe the actual instance/masks and defer to stock. Keep this a **one-word call site**. |
| `40cae4d4` | `f60f1df8` / `str x22,[sp,#-0x30]!` | Legacy per-unit-start dispatcher. Leave it stock. A second SIF_1 start has no place in Q1–Q3. |
| `41166d6c` | `ff0301d1` / `sub sp,sp,#0x40` | Bound a native HAL command and associate its packets with the current shot. |
| `41177e0c` | `ff0302d1` / `sub sp,sp,#0x80` | Substitute only a scoped, recognized packet before the stock transmitter copies it under its lock. |
| `41155310` | `ff0301d1` / `sub sp,sp,#0x40` | Observe completion of native readout-close including the acknowledgement wait and unwind. |
| `40ea99c8` | `f75bbda9` / `stp x23,x22,[sp,#-0x30]!` | Fuse before SFLT only for the current E handle and a completed, ready pair. Enclose the stock call when tracking SFLT activity. |
| `407fe228` | `f40f1ef8` / `str x20,[sp,#-0x20]!` | Route only the bounded v2 record protocol. All other lookups retain stock behavior. |

[disasm] The old blanket assertion about incoming edges to +4 is false. For a request type above 2, `410b1fd4` sets w20=0 and `410b1fd8` branches directly to **410b2fd0**. This path skips FE dispatch and must still unlock and return. This is the sole incoming edge to a listed +4 address across B/BL, B.cond, CBZ/CBNZ and TBZ/TBNZ. Keep the FE call at its original address so the error exit bypasses the wrapper.

[disasm] The section loader at `41184cf0` can skip the text copy when w20 is nonzero. Both section-1 paths reach `41184de4` (map) and then the ready notification. [inferred] Use a small fixed private writable DRAM root. Explicitly initialize it before that notification even on the skipped-copy path. Erase controls, current shot, packet scope, restore work, region extents, ownership and handles without following or freeing a retained pointer. Publish PASSIVE last. A separate private scalar generation in reserved DRAM outside the copied section increments on each activation. The host binds the epoch to the current VM/transport lifetime. A new VM starts a fresh session and discards queued operations from the old one. Unit 2 must exercise a poisoned retained root, the warm skipped-copy path and two consecutive epochs. Unit 3 must observe readiness before the first control access. No forensic heap or persistent allocation is required.

### ABI and memory access

[inferred] `DGO2_ABI_VERSION = 2`. Status is a 96-byte little-endian record. Offset and length pairs in the fixed header are the layout table. Readers validate magic, version, total length and both non-overlapping sections against their version before interpreting fields. Any change to this contract requires a version change. All fields below are u32 except where specified.

| Offset | Field(s) in order |
| --- | --- |
| 00 | 8-byte magic `Z8DGO2\0\0`, u16 version, u16 header bytes = 0x20, u32 total bytes = 0x60 |
| 10 | u64 boot epoch, u16 control offset = 0x20, u16 control length = 0x10, u16 telemetry offset = 0x30, u16 telemetry length = 0x30 |
| 20 | profile, observed driver, observed sensor mode, last accepted shot number |
| 30 | phase, reason, owned_units, restore_pending |
| 40 | successful restore count, TX observations, fused rows, preserved PDAF rows |
| 50 | u64 elapsed fusion ticks, last native HAL return code, complete pair ready (0/1) |

[inferred] Requests start with magic[8], u16 version, u16 opcode, u32 exact request size and u64 epoch. STATUS accepts epoch zero for discovery. Every other request matches the live epoch. The fixed actions are 0 STATUS (no body), 1 CONFIGURE (u32 profile), 2 ARM (u32 next shot number), 3 RELEASE (no body), 4 PEEK and 5 POKE. PEEK/POKE add u32 region, u32 count and u64 offset. Only POKE carries exactly count further bytes. Replies return the native transport result plus a v2 result (0 OK, 1 BAD_ABI, 2 STALE, 3 BUSY, 4 RANGE, 5 BAD_ACTION, 6 HAL_ERROR). STATUS is side-effect-free and snapshots both sections consistently. Profile 0 is the boot default, 1 requests a wire experiment, 2 requests the same experiment with fusion. RELEASE returns to profile 0 once cleanup completes. The shot number advances once per accepted ARM. An identical retry observes its existing outcome and cannot arm another frame.

[inferred] Reasons 0..7 are NONE, SKIP_ISO, SKIP_GATE, SKIP_MODE, ABORTED, NO_PAIR, RESTORE_FAILED and DONE. TX observation bits 0..3 record cmd 5, 0x26, 9 and register 0x0084 in the experimental pass, bits 4..7 record their stock replay. These mark a successful native transmitter return. The SPI8 device capture is the wire oracle. A successful STATUS returns the complete record and a successful PEEK returns exactly count bytes. Other actions carry their result only.

[inferred] The published status has no writable pointers. The host names a region and offset. Firmware resolves it from current-epoch descriptors. For each operation require `0 < count <= 4096`, `offset <= region_size` and `count <= region_size-offset` before address arithmetic. PEEK covers the registered stock volume, owned sample DRAM and named frontend observations. POKE covers configuration-time sandbox sample data and the one owned register below. Enforce the following fixed region table.

| Region | Admitted access |
| --- | --- |
| 1, fixture samples | [inferred] The exclusive HCG sandbox allocation, bounded by the allocated extent and live epoch. Sequential upload before ARM establishes completeness without a validity bitmap. A transfer reads or writes only sample bytes. No headers, handles, code or adjacent DRAM. |
| 2, stock Vol 38 | [inferred] Read-only exact extent of the resolved stock resource, validated at CONFIGURE. |
| 3, frontend | [inferred] Relative to `0x150C0000`, with exclusive end `0x150DE000`. Require an aligned single four-byte access and an explicitly named word. Reads cover controller +0x18/+0x30 and the owned D9A0 bank bit (+0x10c relative to `0x150D9A00`). The sole writable word is that bank bit, 0 or 1, with an idle exclusive D9A0 lease and both banks already bound to owned sample extents. |

[inferred] These positive ranges exclude NOR, flash, EEPROM, PMIC, executable aliases, stock control state, DMA address registers and arbitrary calls. Fixed action IDs have no guest function address argument. Raw access to the whole MMIO aperture would allow retargeting a DMA writer. In Q1–Q3 the EVF remains stock, D9A0 has no lease, and the bank write is rejected. L6 tests include boundary crossing, wraparound, old epoch, unknown action, data presented as an address and an attempted DMA-register write.

### One shot, one restore obligation

[inferred] Externally visible phases in numeric order are 0 PASSIVE, 1 CONFIGURED, 2 ARMED, 3 READING, 4 RESTORING, 5 COMPLETE. A native failure with unfinished restore stays RESTORING with its return code. The capture control lock protects each state change and consistent STATUS reads. Drop it before any native call or frame loop. Configuration, release and a second shot cannot invalidate a buffer in use. On a gate miss, consume an outstanding arm and return to CONFIGURED. A completed shot retains telemetry in COMPLETE and is disarmed. RELEASE drops the configuration and owned buffers once native consumers retire. A new CONFIGURE requires a clean state and a fresh fixture for profile 2.

1. [inferred] CONFIGURE reads the real resource, verifies the table headers and builds the donor packet lists off-path (cmd 5 and 0x26 from m11, 88 + 489 bytes). Keep its native HMAX and windows. This one profile tests a documented stock dual layout without adding independent timing knobs. Only profile 2 prepares a full-pitch private HCG image. A failed configuration publishes no partial plan. [disasm] Native 5 and 0x26 use the same lengths for each mode.
2. [inferred] ARM selects exactly one still. Permit Lo 1.0 (ISO code 80 at `0xA03D47B68`), normal still pool (selector at `0xA03F31A68` outside 2/3), release code at `0xA03D7C7A4` outside 3..6, and `m[0xe8]==0`. On ISO 64, including a freshly booted PASSIVE camera, record SKIP_ISO in the fixed root and return the unmodified native handle. This sole diagnostic write needs no allocation, MMIO, SPI or frame access. An unrelated burst allocation cannot replace the active handle. Match the actual driver at the HAL boundary, allowing the observed d0/m0 or d4/m2 still path. Bind the stock volume, driver, shot and native exposure state for restore. The DS 0x2200 value is immaterial.
3. [inferred] On the owning capture/HAL task, retain the original Vol 38 pointer at all times. At the transmitter substitute the corresponding prepared packet only for a native packet start **and length** in that shot's m0/m2 cmd 5 or 0x26 list. Other traffic, including the common 0x26 preamble, passes through. Set restore_pending **before** the first modified transfer, including one which may partially fail. If stock supplies 0x26 after 5, use it. If the armed still reaches exposure cmd 9 with 5 sent and 0x26 outstanding, send one prepared 0x26 from the outer HAL boundary before exposure, then run 9. Within cmd 9, mirror PGC/FDG/SHR from stream 0 for stream 1 and flip bit 1 of the outgoing 0x0084 value. Preserve the stock values for restoration. [disasm] Exposure pairs occupy context +0x138/140, +0x13a/142 and +0x13c/144. [inferred] The bit flip is a wire experiment. The QEMU fixture supplies the known gain.
4. [disasm] `41155310` calls cmd 0x21 at `4115541c` with the **secondary** context, then waits at `41155434` and finishes native cleanup before returning. [inferred] Track end-of-readout by the active shot and owning task, including this secondary-context close. Checking only the primary context here can strand the restore. A return from the inner cmd 0x21 alone also precedes the stock wait.
5. [disasm] Stock registers worker object `0xA03BBB4E0` at `40f54308` with callback `40f54398` and mask `0xfff7f1ff`. Its receive loop at `40c00278..294` waits for subscribed bits and dispatches on the worker. The native callback itself reaches the sensor HAL (e.g. `40f560dc → 41155f8c → 41155310`). `40f58850` shows the normal event-post operation for this object. [inferred] Add only unsubscribed bit 9 (0x200) to this registration. The v2 wrapper consumes that private notification and forwards the original stock flags exactly once. RELEASE, transfer failure or readout completion can post a fixed restore wake to this worker. Only this worker sends restoration SPI. Exercise an abort with **no further native sensor commands**. Do not depend on a host being present to drain the obligation.
6. [inferred] On a normal shot wait for both native readout-close acknowledgement and the same shot’s SFLT handoff to finish. The last completion posts the wake. On abort, require stock cancellation to confirm quiescence and either confirm the handoff was cancelled or observe its completion. An error before readout starts can restore as soon as the modified HAL call unwinds. A host cancellation flag alone never establishes quiescence. The SFLT path only signals. In the worker, check the saved epoch/shot and drain an eligible restore before forwarding a new stock mode transition. Allow the stock completion/cancel events themselves to run. Never block this worker waiting for its own next notification. On the worker call native cmd 5, 0x26, and stock exposure cmd 9 if gain/exposure was changed, with mutation disabled and the saved same-epoch stock context. Stop only owned units. Clear pending only after all required native sends succeed. On failed replay keep the obligation, reject ARM/CONFIGURE and allow a later fixed restore wake to retry from stock cmd 5. The worker sleeps while a prerequisite is outstanding. Terminal success requires stock table/gain evidence on the wire.
7. [inferred] Treat `SIF_1 | PPC_1 | 0x40000 | OB_1 | 0x200 = 0x70220` as stock EVF ownership. The still D980 is stock too. A lease must establish exclusive ownership before configuration, across both instances. Record a successful start immediately on the matching epoch and shot. On unwind stop exactly that mask, retire only confirmed stopped bits, and preserve failures for retry. A zero register value never grants a lease. Q2/Q3 require no additional receiver start. Q3 uses an explicitly supplied HCG buffer with the same geometry and shot identity. A test of partial acquisition/release may exercise D9A0 alone. Recheck the subsequent stock still and EVF.

### Integer packed-14 fusion

[inferred] `fuse_packed14_dgo(lcg, hcg, width, height, pitch)` operates in place on the completed LCG Bayer plane before stock SFLT. Unit 2 takes the stock E/frame address from the capture descriptor, checks the E handle at `[[step+0x18]+0x3a0]`, epoch, shot, complete source, CFA registration, identical geometry and sufficient disjoint extents **before** the first store. A failed precondition leaves the whole frame stock. Row zero is the uncropped sensor row. V2 supports the measured 8,280×5,520, pitch 14,496 format for full capture, and smaller four-pixel-aligned test crops at the same origin. Preserve padding including the final row's six bytes.

[inferred] Use unsigned 64-bit integer registers for all unpacking, arithmetic and repacking. Assemble exactly seven byte loads into a word `Σ byte[i] << (8*i)`. Sample j is `(word >> (14*j)) & 16383`. Emit exactly seven bytes of the assembled result. Keep the entire row byte-for-byte when `y % 12 == 5`, including all Bayer components. For the known QEMU pair use black levels 1024/1024 DN, white 16383 and HCG:LCG gain 4:1. These constants define the synthetic test pair. Physical gain and black levels require separate calibration.

```text
l = max(LCG_code, 1024) - 1024
h = max(HCG_code, 1024) - 1024
pred = l << 2
delta = max(h, pred) - min(h, pred)
tolerance = max(64, (pred + 7) >> 3)
if h >= 14847 or delta > tolerance:
    out = LCG_code
else:
    out = min(16383, 1024 + ((h * 16384 + 32768) >> 16))
```

[inferred] The highlight splice is 512 DN below HCG white after black subtraction. At the threshold choose original LCG. The guard permits a 1/8 mismatch with a 64-HCG-DN noise floor. Equality passes. The Q16 reciprocal rounds to the nearest LCG-domain DN, with ties up. The fallback preserves the original code even below black. An oracle must include HCG saturation, equality on both thresholds, a motion patch, deep-shadow steps, packing group boundaries, untouched padding and whole PDAF rows. For example L=1040/H=1104 gives 1044, L=1040/H=1280 returns 1040, and a PDAF row keeps 1040 for both.

[inferred] Establish exclusive ownership and complete producer DMA for both input planes. Clean/invalidate previously CPU-written lines before handing buffers to DMA, then prevent CPU writes until completion. For each accessed input row perform targeted `dc civac` on the enclosing 64-byte lines and a completion barrier before CPU reads. For each modified output row do `dc civac` on its enclosing lines and complete the barrier before stock takes the frame. Adjacent 14,496-byte rows share boundary cache lines. The whole-frame lease prevents another producer from dirtying them during maintenance. Skip work on preserved rows. No whole-cache helper or 80 MB shadow copy runs here.

[inferred] Admit fusion only after a full-size benchmark through the native handoff on the target QEMU build, with both source buffers, per-row maintenance and stock consumer enabled. Record stock-only versus fused handoff-to-Live-View times, ticks for all 45,705,600 samples, completion and next-shot evidence. For each paired run use the observed native LV wait deadline and compare the added latency against the time remaining at the baseline LV-ready event. A pass requires positive remaining slack on the fused run and an actual following frame. Report guest timing and wall time separately. Fix the maximum rows at entry. After the first output store the loop has no missing-data, deadline or cancellation exit that could publish a half-fused image. Cancellation during the pass defers release until handoff. A unit-crop benchmark or the 4.1 s historic timeout cannot establish a safe full-frame budget. Profile 1 remains independent of pixel processing.

### Acceptance through the normal entry points

| Test | Required observation [inferred] |
| --- | --- |
| Q1 | Boot with a real Vol 38 available. STATUS leaves Stage 0 passive. An ISO 64 shot from PASSIVE exercises the native still allocation, records SKIP_ISO in the fixed root, yields stock output and matches baseline allocation, SPI and frontend counts. Repeat with an outstanding ARM to verify its gate miss. |
| Q2 | Before shutter, inject the hash-checked real volume into guest DRAM, resolve it through the stock pointer and configure/arm Lo 1.0. Compare SPI8 wire bytes, order and lengths for cmd 5, the 0x26 preamble and all 90 packets, cmd 9 and 0x0084 against the offline oracle. Verify stock table/gain replay, stock pointer, empty ownership and post-shot EVF. Exercise release/abort without a later sensor command and retained-RAM restart. |
| Q3 | Feed the paired synthetic LCG/HCG scene, with HCG ownership explicitly identified in the record. Run the guest fusion and the real C3.11 writer. Extract the lossless 14-bit NEF from the virtual card, verify dimensions/CFA/encoding and compare **all** decoded samples to the independent integer oracle, including the anomaly and PDAF rows. Follow with a stock shot and compare it to baseline. |
| Build and evidence | Pin both overlay builds to the same compiler and verify byte identity, declared edits, `verify_pair`, integer-only experimental text, zero unexpected QEMU faults, and the four-feature upstream hash. Keep native return codes, wire captures, post-shot state and decoded-file evidence separate. Modelled HCG input and host TX observation cannot substitute for a physical sensor output or the SPI8 wire trace. |
