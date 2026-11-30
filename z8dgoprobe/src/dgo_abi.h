/* SPDX-License-Identifier: GPL-3.0-or-later */
/* DGO Phase 1 probe: C3.11 addresses it relies on and the layout the host reads over USB.
 * Every native address below is cited in docs/dgo-phase1-design.md. */
#ifndef Z8_DGO_ABI_H
#define Z8_DGO_ABI_H

typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;
typedef unsigned long u64;
typedef signed int s32;

#define LOAD8(a)      (*(volatile const u8 *)(u64)(a))
#define LOAD16(a)     (*(volatile const u16 *)(u64)(a))
#define LOAD32(a)     (*(volatile const u32 *)(u64)(a))
#define LOAD64(a)     (*(volatile const u64 *)(u64)(a))
#define STORE32(a, v) (*(volatile u32 *)(u64)(a) = (u32)(v))
#define STORE64(a, v) (*(volatile u64 *)(u64)(a) = (u64)(v))

/* Code 0x40BA0000..0x40BB0000; zero page 0x40BB0000..0x40BB2000 copied by the text loader and
 * written through its RAM alias (VA - 0x40200000 + 0xA0F800000). */
#define DGO_STATE_VA        0xA101B0000ul

/* Native routines. */
#define FW_ALLOC            ((void *(*)(u32, u32))0x40d2c408ul)        /* size, heap 0 */
#define FW_CLOCK_US         ((void (*)(u64 *))0x40c7c778ul)
#define FW_POOL_ALLOC       ((u64 (*)(u32, u32, u32))0x41047478ul)    /* frame, pool, bytes -> E */
#define FW_STILL_FREE       ((void (*)(u64))0x41047b68ul)             /* E */
#define FW_SIF_CFG          ((void (*)(u32, u64))0x40cabafcul)
#define FW_SIF_START        ((void (*)(u32, u64))0x40cabf38ul)
#define FW_PPC_CFG          ((void (*)(u32, u64))0x40caacb4ul)
#define FW_OB_CFG           ((void (*)(u32, u64))0x40cac1f8ul)
#define FW_D9A0_CFG         ((void (*)(const void *))0x40cac478ul)
#define FW_150C_START       ((void (*)(u64, u32))0x40c1fc40ul)
#define FW_150C_STOP        ((void (*)(u64, u32))0x40c1fc6cul)
#define FW_PTP_SEND_RESP    ((void (*)(u64, u32, u32, const u32 *, u32))0x407df0d4ul)
#define FW_PTP_SEND_BULK    ((u32 (*)(u64, const void *, u32))0x40800af0ul)
#define FW_PTP_RX_PAYLOAD   ((const u8 *(*)(void))0x407defe4ul)
#define FW_SVC_RECEIVE      0x407fe0f8ul

/* Native globals. */
#define G_ISO_CODE          0xA03D47B68ul  /* u32, 80 = Lo 1.0 (ISO 32) */
#define G_DS_2200           0xA03D74254ul  /* u32 DS 0x2200, recorded: 0 in a tethered Photo still */
#define G_RELEASE_MODE      0xA03D7C7A4ul  /* u32, 3 C30, 4 C120, 5 C60, 6 C15 */
#define G_STILL_POOL_SEL    0xA03F31A68ul  /* u32, 2 -> pool 0x43, 3 -> pool 0x49, else 0x24 */
#define G_VOL38             0xA0496F6A0ul  /* u64 -> Resource 0x5c (Vol 38) in DRAM */
#define G_SENSOR_CTX        0xA0496F278ul
#define G_DRIVER_MODE       0xA02AAA3D0ul  /* u32[23] HAL driver -> sensor mode */
#define G_FE_STILL_CFG      0xA047CAEE0ul  /* frontend instance 0 configuration */
#define G_150C_START_OBJ    0xA02F21778ul  /* -> object used by the stock 150c START/STOP */

/* Vol 38 sensor tables: per mode, cmd 0x26 packets and cmd 5 PLL/PHY bytes. */
#define VOL38_BYTES         0x000F2000u
#define VOL38_CMD26         0x000ED140u
#define VOL38_CMD26_STRIDE  0x200u
#define VOL38_CMD5          0x000E5810u
#define VOL38_CMD5_STRIDE   0x1B0u
#define VOL38_MODES         15u
#define CMD26_012B          0x046u  /* 81 01 2b: Stream 1 subsampling, 4 bytes at +3 */
#define CMD26_0601          0x093u  /* 81 06 01: HMAX stream 0 / stream 1, LE16 each */

/* Frontend unit bits (stock dispatcher 0x40cae16c). */
#define FE_SIF0  0x00002u
#define FE_D980  0x04000u
#define FE_OB1   0x00020u
#define FE_D9A0  0x08000u
#define FE_SIF1  0x10000u
#define FE_PPC1  0x20000u

#define DGO_TRIGGER_ISO     80u
#define DGO_RAW_POOL        0x24u
#define DGO_CANARY          0xD60C0DE5u
#define DGO_SVC_READ        0xF941u
#define DGO_SVC_WRITE       0xF942u
#define DGO_PEEK_MAX        0x1000u   /* region 4: bytes per request */
#define DGO_WRITE_MAX       0x1000u   /* 0xF942 payload bytes */
#define DGO_LOG_BYTES       0x80000u  /* snapshot log (region 5) */
#define DGO_QUEUE_BYTES     0x100u    /* SPI packets sent in the HAL task before its next sensor command */

#define DGO_SANDBOX_MAGIC   0x3142534F4744385Aul /* "Z8DGOSB1" */
#define DGO_CTRL_MAGIC      0x3154434F4744385Aul /* "Z8DGOCT1" */
#define DGO_POKE_MAGIC      0x314B504F4744385Aul /* "Z8DGOPK1" */
#define DGO_CALL_MAGIC      0x314C434F4744385Aul /* "Z8DGOCL1" */
#define DGO_ABI_VERSION     1u

/* Z8DgoCtrl.flags */
#define CTRL_DISABLE        (1u << 0)  /* every shot stays stock */
#define CTRL_MIRROR_SHR     (1u << 1)  /* SHR1 = SHR0 + shr1_delta */
#define CTRL_MIRROR_GAIN    (1u << 2)  /* PGC1 = PGC0, FDG1 = FDG0 */
#define CTRL_KEEP_S0        (1u << 3)  /* copy Stream 0 before SFLT into a retained buffer */
#define CTRL_RELEASE        (1u << 4)  /* write-only: free retained buffers now */
#define CTRL_SENSOR         (1u << 5)  /* build the shadow, apply cmd 9 and SPI changes; off = stock sensor */
#define CTRL_S1_BLOCK       (1u << 6)  /* allocate a Stream 1 block from the still pool when arming */
#define CTRL_CANARY         (1u << 7)  /* fill that block with the canary when arming */
#define CTRL_ANALYSE        (1u << 8)  /* canary scan and statistics before SFLT */
#define CTRL_LIVE           (1u << 9)  /* outside probe shots too: cmd 9 mirror, CG xor, SPI overrides, ring log */

typedef struct {
    u16 reg;
    u8  len;        /* 1..4 data bytes after 81 <reg_hi> <reg_lo>; 0 = unused slot */
    u8  cmd;        /* spi command index, 0xFF = any */
    u8  val[4];
} Z8DgoSpiOverride;

typedef struct {
    u64 magic;
    u32 version;
    u32 preset;         /* experiment stage or sweep label, recorded with each shot */
    u32 flags;
    u32 units;          /* FE_* Stream 1 units configured and started by the probe */
    u8  target_mode;    /* sensor mode the still must use for the probe to arm */
    u8  donor_mode;     /* dual-stream mode whose cmd 0x26 / cmd 5 tables replace it */
    u8  cg_xor;         /* xored into the stock 0x0084 conversion-gain byte */
    u8  d9a0_ctl;       /* D9A0 +0x14 bit 0 */
    u8  s1_window[4];   /* 0x012B bytes 0..3; 0 0 0 0 = 1:1 */
    u16 hmax[2];        /* 0x0601 stream 0 / stream 1; 0 keeps the donor value */
    u16 d9a0_size[3];   /* D9A0 +0x04/+0x08 source halfwords; all 0 = D980 geometry */
    u8  d9a0_param;     /* D9A0 +0x14 bits 1..8 */
    u8  pad0;
    s32 shr1_delta;
    Z8DgoSpiOverride spi[6];
} Z8DgoCtrl;

/* Probe's copy of the stock D9A0 configuration consumed by 0x40cac478. */
typedef struct {
    u32 format;         /* +0x00 */
    u16 crop[4];        /* +0x04 -> +0x0c, +0x10 */
    u32 crop_en;        /* +0x0c -> +0x14 bit 0 */
    u8  crop_param;     /* +0x10 -> +0x14 bits 1..8 */
    u8  pad0[7];
    u64 size;           /* +0x18 pointer -> +0x04, +0x08 */
    u8  ctl[12];        /* +0x20 -> +0x100..+0x11c */
    u8  pad1[8];
    u32 bank;           /* +0x34 */
    u64 addr[4];        /* +0x38 */
} Z8DgoD9a0Cfg;

typedef struct {
    u32 samples, min, max, saturated;
    u64 sum;
} Z8DgoStats;

/* Why the last trigger did not arm, or what failed after arming. */
#define FAIL_S1_ALLOC   (1u << 1)
#define FAIL_S0_ALLOC   (1u << 2)
#define FAIL_TABLES     (1u << 3)  /* donor/target packet headers differ */
#define FAIL_MODE       (1u << 4)  /* HAL still mode != target_mode: sensor left stock */
#define FAIL_E0         (1u << 5)  /* pre-SFLT buffer is not the armed one */
#define FAIL_NO_READOUT (1u << 6)  /* pre-SFLT reached without cmd 0x21 */
#define FAIL_D9A0       (1u << 7)  /* D980 configuration not mappable: no Stream 1 unit started */

typedef struct {
    u32 shot_seq, stage, preset, fail;
    u32 iso, release_mode, driver, mode;
    u64 t_arm, t_cfg, t_cmd9, t_readout, t_done, t_inject, t_restore, t_analysed;
    u64 e0_base, s1_base, s0_copy_base;
    u32 block_bytes, frame_offset;     /* D980 address - block base */
    u32 stride, rows, format, units_started;
    u8  d980_cfg[0x58];
    u8  d980_fmt[8], d980_geom[8];
    Z8DgoD9a0Cfg d9a0_cfg;
    u16 d9a0_size[4];
    u32 d980_status[6], d9a0_status[6]; /* +0x160..+0x174 when the Stream 1 units stop */
    u16 pgc[2], pgc_applied[2];
    u8  fdg[2], fdg_applied[2];
    u32 shr[2], shr_applied[2];
    u8  cg_0084, cg_0084_applied, sif1_starts, pad;
    u32 spi_packets, s1_rows_written, s1_first_row, s1_last_row;
    Z8DgoStats s0[5], s1[5];            /* R, Gr, Gb, B, B on PDAF rows (y % 12 == 5) */
} Z8DgoTelemetry;

#define DGO_SPI_LOG 192u
typedef struct {
    u8 cmd, len;        /* cmd 0xFF: sent outside the command builder (live) */
    u16 seq;
    u32 caller;         /* return address of the transmitter's caller, low 32 bits */
    u8 bytes[24];
} Z8DgoSpiLog;

/* Last still allocation the probe saw (kept while a sandbox exists), armed or not. */
#define SKIP_BUSY       1u  /* a probe shot is still in flight */
#define SKIP_NO_BUFFER  2u  /* the stock allocation failed */
#define SKIP_M_E8       3u  /* [m + 0xe8] set: the stock alternative still path */
#define SKIP_ISO        4u
#define SKIP_HSFC       5u  /* release mode C30/C120/C60/C15 */
#define SKIP_POOL       6u  /* still pool selector 2/3 */
#define SKIP_DISABLED   7u
typedef struct {
    u32 still_allocs, armed_shots, last_skip;
    u32 iso, ds_2200, release_mode, pool_sel, m_e8;
} Z8DgoGate;

/* Lab plan, written by the host with pokes: unit sub-configurations, and patches, calls and
 * snapshots run at hook points of an armed shot. Cleared at boot. */
#define P_ARM       0   /* still allocation, armed */
#define P_CFG       1   /* still frontend configuration, after the stock one */
#define P_UNITS     2   /* before the probe configures its units (D9A0 copy built) */
#define P_STARTED   3   /* after the probe started its units */
#define P_SIF       4   /* each stock frontend start, after SIF_1's */
#define P_CMD       5   /* after each sensor command (arg = command) */
#define P_CMD21     6   /* command 0x21, before the units stop */
#define P_SFLT      7   /* Bayer handoff, before the units stop */
#define P_STOP      8   /* before the units stop */
#define P_DONE      9   /* Bayer handoff, after the analysis */
#define P_FE_OTHER  10  /* another frontend configuration during the shot, before the stock one (arg = mask) */
#define DGO_POINTS  11
/* A plan address or argument DGO_ARG_MARK | offset << 8 | k is a value known during the shot plus a
 * 24-bit offset; k: 0 hook argument, 1 S1 frame, 2 S0 frame, 3 the probe's D9A0 configuration. */
#define DGO_ARG_MARK 0xD60C0DE500000000ul
typedef struct { u64 addr; u32 bytes; u32 points; } Z8DgoSnap;                  /* bytes: words, up to 0xFFFC */
typedef struct { u64 addr; u32 keep; u32 set; u32 points; u32 pad; } Z8DgoPatch;   /* u32 = (u32 & keep) | set */
typedef struct { u64 fn; u64 args[6]; u32 points; u32 pad; } Z8DgoCall;
typedef struct {
    u64 sif1_cfg, ppc1_cfg, ob1_cfg, sif1_start;   /* 0: instance 0's +0x338 / +0x20 / +0x570, start + 0x48 */
    Z8DgoSnap snap[16];
    Z8DgoPatch patch[16];
    Z8DgoCall call[8];
    u64 call_ret[8];
} Z8DgoPlan;
typedef struct { u8 point, snap; u16 bytes; u32 arg; u64 t_us; } Z8DgoLogRecord;   /* + data, 8-aligned */

typedef struct {
    u64 magic;
    u32 version, header_bytes;
    u64 self, state, log;
    u32 log_bytes, log_used;
    u32 queue_bytes, queue_sent;      /* queue: { u8 length, packet bytes } ..., length set last by the host */
    u32 queue_when;                   /* 0: before the next sensor command; else after a packet to register
                                         bits 0..15, kept for every such packet with bit 16 */
    u32 pad1;
    u8  queue[DGO_QUEUE_BYTES];
    Z8DgoPlan plan;
    Z8DgoCtrl ctrl;
    Z8DgoGate gate;
    Z8DgoTelemetry telem;
    Z8DgoSpiLog spi_log[DGO_SPI_LOG];
    u8 vol38[VOL38_BYTES];
} Z8DgoSandbox;

typedef struct {
    Z8DgoSandbox *sb;
    u64 e0, e1, e0_copy;        /* stock still handle and the two retained probe handles */
    u64 s1_frame, s0_copy;      /* frame addresses inside e1 / e0_copy */
    u32 armed;                  /* 0 idle, 1 capturing, 2 readout ended */
    u32 shot_flags;             /* control flags captured when the shot armed */
    u32 shadow_ok;              /* the shadow matches the control block */
    u32 sensor_ok;              /* shadow tables valid for the HAL's mode */
    u32 units;                  /* Stream 1 units started on this shot */
    u32 spi_cmd;                /* command being built on the sensor context, 0xFFFFFFFF none */
    u32 sensor_applied;         /* shadow tables sent to the sensor on this shot */
    u32 restore_pending;        /* stock tables to resend before the next sensor command */
    Z8DgoD9a0Cfg d9a0;          /* must outlive 0x40cac478 only, kept for telemetry */
    u16 d9a0_size[4];
    u64 svc_read[6], svc_write[6];
    u32 peek[DGO_PEEK_MAX / 4];     /* region 4 words, copied by the CPU before the bulk send */
} Z8DgoState;

_Static_assert(sizeof(Z8DgoSpiOverride) == 8, "override");
_Static_assert(sizeof(Z8DgoCtrl) == 96, "ctrl");
_Static_assert(sizeof(Z8DgoGate) == 32, "gate");
_Static_assert(sizeof(Z8DgoD9a0Cfg) == 0x58, "D9A0 configuration ends where D980 starts");
_Static_assert(__builtin_offsetof(Z8DgoD9a0Cfg, size) == 0x18 && __builtin_offsetof(Z8DgoD9a0Cfg, ctl) == 0x20 &&
               __builtin_offsetof(Z8DgoD9a0Cfg, bank) == 0x34 && __builtin_offsetof(Z8DgoD9a0Cfg, addr) == 0x38,
               "D9A0 field offsets used by 0x40cac478");
_Static_assert(sizeof(Z8DgoState) <= 0x2000, "state page");

#endif
