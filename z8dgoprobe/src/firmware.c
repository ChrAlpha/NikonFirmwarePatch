/* SPDX-License-Identifier: GPL-3.0-or-later */
/* DGO Phase 1 probe: one Lo 1.0 (ISO 32) still reads Stream 0 and a full-resolution Stream 1
 * from the same exposure into DRAM for USB analysis. Every other shot is stock. */
#include "dgo_abi.h"

extern u64 original_410478ec(u32 frame, u64 m);
extern void original_40cae16c(u64 cfg);
extern void dgo_orig_40cae4d4(u64 start);
extern u32 dgo_orig_41166d6c(u32 cmd, void *ctx);
extern u32 dgo_orig_41177e0c(const u8 *data, u32 len);
extern u64 dgo_orig_40ea99c8(u64 step);
extern u64 dgo_orig_407fe228(u32 subcmd);

/* The linker accepts no external symbols besides original_<address>; the compiler may still emit
 * these for struct copies. */
void *memset(void *dst, int c, unsigned long n)
{
    u8 *p = dst;
    while (n--) {
        *p++ = (u8)c;
        __asm__ volatile("" ::: "memory");
    }
    return dst;
}

void *memcpy(void *dst, const void *src, unsigned long n)
{
    u8 *d = dst;
    const u8 *s = src;
    if (!(((u64)d | (u64)s | n) & 7ul)) {
        for (; n; n -= 8, d += 8, s += 8) {
            *(u64 *)d = *(const u64 *)s;
            __asm__ volatile("" ::: "memory");
        }
        return dst;
    }
    while (n--) {
        *d++ = *s++;
        __asm__ volatile("" ::: "memory");
    }
    return dst;
}

static Z8DgoState *state(void)
{
    return (Z8DgoState *)DGO_STATE_VA;
}

static u32 armed(const Z8DgoState *st)
{
    return __atomic_load_n(&st->armed, __ATOMIC_ACQUIRE);
}

static void set_armed(Z8DgoState *st, u32 value)
{
    __atomic_store_n(&st->armed, value, __ATOMIC_RELEASE);
}

static u64 now_us(void)
{
    u64 t = 0;
    FW_CLOCK_US(&t);
    return t;
}

static u32 cfg_mask(u64 cfg)
{
    return LOAD32(cfg) | LOAD32(cfg + 4) | LOAD32(cfg + 8) | LOAD32(cfg + 12) | LOAD32(cfg + 16);
}

/* Still handle E: [E + 8] -> { u64 base, u32 bytes } (stock 0x410479dc..0x410479e8). */
static u64 block_base(u64 e)
{
    return LOAD64(LOAD64(e + 8));
}

static u32 block_bytes(u64 e)
{
    return LOAD32(LOAD64(e + 8) + 8);
}

/* Stage 0: arm and record only; no buffer, canary, analysis, shadow or Stream 1 unit. The sensor
 * fields already hold stage 3 (1:1 Stream 1, twice HMAX, mirrored exposure, CG bit flip). */
static void stage0(Z8DgoCtrl *c)
{
    memset(c, 0, sizeof(*c));
    c->magic = DGO_CTRL_MAGIC;
    c->version = DGO_ABI_VERSION;
    c->flags = CTRL_MIRROR_SHR | CTRL_MIRROR_GAIN;
    c->target_mode = 0;                 /* live view and tethered still (camera: driver 0) */
    c->donor_mode = 11;                 /* mode 0 with both streams: same Stream 0 HMAX 0x0124 */
    c->cg_xor = 0x02;
    c->hmax[0] = 0x0248;
    c->hmax[1] = 0x0248;
}

static Z8DgoSandbox *sandbox(Z8DgoState *st)
{
    if (st->sb)
        return st->sb;
    u64 raw = (u64)FW_ALLOC(sizeof(Z8DgoSandbox) + 64u, 0);
    if (!raw)
        return 0;
    u64 log = (u64)FW_ALLOC(DGO_LOG_BYTES, 0);
    Z8DgoSandbox *sb = (Z8DgoSandbox *)((raw + 63ul) & ~63ul);
    /* A watchdog restart keeps DRAM and the heap returns the same blocks, so the gate, telemetry,
     * SPI log and snapshot log of a shot that hung stay readable after the restart; the control
     * returns to stage 0 and the plan is cleared. */
    if (sb->magic != DGO_SANDBOX_MAGIC || sb->version != DGO_ABI_VERSION ||
        sb->header_bytes != __builtin_offsetof(Z8DgoSandbox, vol38)) {
        memset(sb, 0, __builtin_offsetof(Z8DgoSandbox, vol38));
        sb->magic = DGO_SANDBOX_MAGIC;
        sb->version = DGO_ABI_VERSION;
        sb->header_bytes = __builtin_offsetof(Z8DgoSandbox, vol38);
    }
    if (sb->log != log)
        sb->log_used = 0;
    sb->self = (u64)sb;
    sb->state = (u64)st;
    sb->log = log;
    sb->log_bytes = log ? DGO_LOG_BYTES : 0;
    memset(&sb->plan, 0, sizeof(sb->plan));
    sb->queue_bytes = 0;
    stage0(&sb->ctrl);
    st->spi_cmd = 0xFFFFFFFFu;
    st->sb = sb;
    return sb;
}

/* Result words (+0x160..+0x174, read by the stock getters 0x40c208f8 / 0x40c206c0) of D980 and the
 * D9A0 the probe started; a unit the probe did not configure is never touched. */
static void read_status(u32 out[6], u64 mmio)
{
    for (u32 i = 0; i < 6; i++)
        out[i] = LOAD32(mmio + 0x160 + 4 * i);
}

static u64 lab_value(const Z8DgoState *st, u64 v, u64 hook)
{
    if ((v & ~0xFFFFFFFFul) != DGO_ARG_MARK)
        return v;
    const Z8DgoTelemetry *t = &st->sb->telem;
    u64 off = (v >> 8) & 0xFFFFFFul;
    switch (v & 0xFF) {
    case 0: return hook + off;
    case 1: return st->s1_frame + off;
    case 2: return t->e0_base + t->frame_offset + off;
    case 3: return (u64)&st->d9a0 + off;
    }
    return 0;
}

/* Run the plan at one hook point: patches, then calls, then snapshots (CPU word reads, so MMIO
 * works) appended to the log. */
static void lab(Z8DgoState *st, u32 point, u64 hook, u32 arg)
{
    Z8DgoSandbox *sb = st->sb;
    if (!sb)
        return;
    Z8DgoPlan *p = &sb->plan;
    u32 bit = 1u << point;
    for (u32 i = 0; i < 16; i++) {
        const Z8DgoPatch *q = &p->patch[i];
        if (q->points & bit) {
            u64 a = lab_value(st, q->addr, hook);
            STORE32(a, (LOAD32(a) & q->keep) | q->set);
        }
    }
    for (u32 i = 0; i < 8; i++) {
        const Z8DgoCall *c = &p->call[i];
        if (c->points & bit) {
            u64 a[6];
            for (u32 j = 0; j < 6; j++)
                a[j] = lab_value(st, c->args[j], hook);
            p->call_ret[i] = ((u64 (*)(u64, u64, u64, u64, u64, u64))c->fn)(a[0], a[1], a[2], a[3], a[4], a[5]);
        }
    }
    for (u32 i = 0; i < 16; i++) {
        const Z8DgoSnap *n = &p->snap[i];
        if (!(n->points & bit))
            continue;
        u32 bytes = n->bytes & 0xFFFCu, need = sizeof(Z8DgoLogRecord) + ((bytes + 7u) & ~7u);
        if (sb->log_used + need > sb->log_bytes)
            continue;
        u64 a = lab_value(st, n->addr, hook);
        Z8DgoLogRecord *r = (Z8DgoLogRecord *)(sb->log + sb->log_used);
        r->point = (u8)point;
        r->snap = (u8)i;
        r->bytes = (u16)bytes;
        r->arg = arg;
        r->t_us = now_us();
        u32 *d = (u32 *)(r + 1);
        for (u32 w = 0; w < bytes / 4; w++)
            d[w] = LOAD32(a + 4 * w);
        sb->log_used += need;
    }
}

static void stop_units(Z8DgoState *st)
{
    if (st->units) {
        lab(st, P_STOP, 0, st->units);
        if ((st->units & FE_D9A0) && st->sb) {
            read_status(st->sb->telem.d980_status, 0x150D9800ul);
            read_status(st->sb->telem.d9a0_status, 0x150D9A00ul);
        }
        FW_150C_STOP(LOAD64(G_150C_START_OBJ), st->units);
        st->units = 0;
    }
}

static void release(Z8DgoState *st)
{
    stop_units(st);
    set_armed(st, 0);
    if (st->e1)
        FW_STILL_FREE(st->e1);
    if (st->e0_copy)
        FW_STILL_FREE(st->e0_copy);
    st->e0 = st->e1 = st->e0_copy = st->s1_frame = st->s0_copy = 0;
    st->shot_flags = st->sensor_ok = 0;
    if (st->sb)
        st->sb->telem.s1_base = st->sb->telem.s0_copy_base = 0;
}

static u64 canary(u64 index)
{
    return ((u64)(DGO_CANARY ^ (u32)index) << 32) | (u32)(~DGO_CANARY ^ (u32)index);
}

/* Clean and invalidate the data cache lines of [at, at + bytes), for DMA-written still memory. The
 * firmware's range routines (0x40d2b8b8, 0x40d2b9c8) switch to whole-cache maintenance from 0x88000
 * bytes, which hangs a still in flight until the watchdog restarts the camera, so the probe
 * maintains only the lines it reads or writes. */
static void civac(u64 at, u64 bytes)
{
    for (u64 p = at & ~63ul; p < at + bytes; p += 64)
        __asm__ volatile("dc civac, %0" :: "r"(p) : "memory");
    __asm__ volatile("dsb sy" ::: "memory");
}

/* Eight canary words per frame row, at the positions scan_canary reads. */
static u64 probe_word(u32 words, u32 k)
{
    return (u64)k * (words - 1) / 7;
}

static void fill_canary(Z8DgoState *st, const Z8DgoTelemetry *t)
{
    u32 words = t->stride / 8;
    for (u32 y = 0; y < t->rows; y++) {
        u64 at = st->s1_frame + (u64)y * t->stride, index = (at - t->s1_base) / 8;
        for (u32 k = 0; k < 8; k++) {
            u64 q = probe_word(words, k);
            ((u64 *)at)[q] = canary(index + q);
            __asm__ volatile("dc civac, %0" :: "r"(at + 8 * q) : "memory");
        }
    }
    __asm__ volatile("dsb sy" ::: "memory");
}

/* Shadow of Vol 38 whose target mode carries the donor's dual-stream tables, a 1:1 Stream 1 and
 * the requested line length, built when the control block is written so the capture path does no
 * bulk work. Returns 0 when a packet header differs from the dumped layout. The HAL reads the
 * tables with the CPU, so the shadow needs no cache maintenance. */
static u32 build_shadow(Z8DgoSandbox *sb, u64 vol38)
{
    const Z8DgoCtrl *c = &sb->ctrl;
    if (c->target_mode >= VOL38_MODES || c->donor_mode >= VOL38_MODES)
        return 0;
    memcpy(sb->vol38, (const void *)vol38, VOL38_BYTES);
    u8 *t = sb->vol38 + VOL38_CMD26 + c->target_mode * VOL38_CMD26_STRIDE;
    if (c->donor_mode != c->target_mode) {
        memcpy(t, sb->vol38 + VOL38_CMD26 + c->donor_mode * VOL38_CMD26_STRIDE, VOL38_CMD26_STRIDE);
        memcpy(sb->vol38 + VOL38_CMD5 + c->target_mode * VOL38_CMD5_STRIDE,
               sb->vol38 + VOL38_CMD5 + c->donor_mode * VOL38_CMD5_STRIDE, VOL38_CMD5_STRIDE);
    }
    if (t[CMD26_012B] != 0x81 || t[CMD26_012B + 1] != 0x01 || t[CMD26_012B + 2] != 0x2B ||
        t[CMD26_0601] != 0x81 || t[CMD26_0601 + 1] != 0x06 || t[CMD26_0601 + 2] != 0x01)
        return 0;
    memcpy(t + CMD26_012B + 3, c->s1_window, 4);
    for (u32 s = 0; s < 2; s++) {
        if (c->hmax[s]) {
            t[CMD26_0601 + 3 + 2 * s] = (u8)c->hmax[s];
            t[CMD26_0601 + 4 + 2 * s] = (u8)(c->hmax[s] >> 8);
        }
    }
    return 1;
}

/* 1. 0x410b47e8 `bl 0x410478ec`: stock still Bayer buffer allocation. While a probe shot is in
 * flight (later frames of a burst) nothing changes; otherwise the previous probe buffers return to
 * the pool and a Lo 1.0 still outside the HSFC modes and pools arms the probe. Once a sandbox exists
 * every allocation is recorded with the reason it did not arm. */
u64 z8_dgo_still_alloc(u32 frame, u64 m)
{
    Z8DgoState *st = state();
    u32 busy = armed(st);
    if (!busy)
        release(st);
    u64 e0 = original_410478ec(frame, m);
    u32 iso = LOAD32(G_ISO_CODE), rel = LOAD32(G_RELEASE_MODE), pool = LOAD32(G_STILL_POOL_SEL);
    u32 e8 = e0 && m ? LOAD8(m + 0xE8) : 0;
    u32 skip = busy ? SKIP_BUSY : !e0 || !m ? SKIP_NO_BUFFER : e8 ? SKIP_M_E8 :
               iso != DGO_TRIGGER_ISO ? SKIP_ISO : rel >= 3 && rel <= 6 ? SKIP_HSFC :
               pool == 2 || pool == 3 ? SKIP_POOL : 0;
    Z8DgoSandbox *sb = skip ? st->sb : sandbox(st);
    if (!sb)
        return e0;
    Z8DgoGate *g = &sb->gate;
    g->still_allocs++;
    g->iso = iso;
    g->ds_2200 = LOAD32(G_DS_2200);
    g->release_mode = rel;
    g->pool_sel = pool;
    g->m_e8 = e8;
    if (!skip && (sb->ctrl.flags & CTRL_DISABLE))
        skip = SKIP_DISABLED;
    g->last_skip = skip;
    if (skip)
        return e0;
    g->armed_shots++;

    Z8DgoTelemetry *t = &sb->telem;
    u32 seq = t->shot_seq;
    memset(t, 0, sizeof(*t));
    memset(sb->spi_log, 0, sizeof(sb->spi_log));
    t->shot_seq = seq;
    t->stage = 1;
    t->preset = sb->ctrl.preset;
    t->iso = iso;
    t->release_mode = rel;
    t->t_arm = now_us();
    t->e0_base = block_base(e0);
    t->block_bytes = block_bytes(e0);
    t->s1_first_row = t->s1_last_row = 0xFFFFFFFFu;

    u32 flags = sb->ctrl.flags;
    if (flags & CTRL_S1_BLOCK) {
        st->e1 = FW_POOL_ALLOC(1, DGO_RAW_POOL, t->block_bytes);
        if (st->e1)
            t->s1_base = block_base(st->e1);
        else
            t->fail |= FAIL_S1_ALLOC;
    }
    if (flags & CTRL_KEEP_S0) {
        st->e0_copy = FW_POOL_ALLOC(1, DGO_RAW_POOL, t->block_bytes);
        if (st->e0_copy)
            t->s0_copy_base = block_base(st->e0_copy);
        else
            t->fail |= FAIL_S0_ALLOC;
    }
    if ((flags & CTRL_SENSOR) && !st->shadow_ok)
        t->fail |= FAIL_TABLES;
    st->shot_flags = flags;
    st->e0 = e0;
    st->spi_cmd = 0xFFFFFFFFu;
    set_armed(st, 1);
    sb->log_used = 0;
    lab(st, P_ARM, m, frame);
    return e0;
}

/* Stock D980 configuration at cfg + 0x640 (0x40cac6e4): format and geometry pointers at
 * +0x08/+0x10, control bytes at +0x18 (stride at +0x22), bank at +0x2c, four addresses at +0x30.
 * Records the frame geometry; 0 when the frame is not inside the armed still block. */
static u32 record_d980(Z8DgoState *st, Z8DgoTelemetry *t, u64 d980)
{
    u64 fmt = LOAD64(d980 + 0x08), geom = LOAD64(d980 + 0x10), frame = LOAD64(d980 + 0x30);
    memcpy(t->d980_cfg, (const void *)d980, sizeof(t->d980_cfg));
    if (!fmt || !geom || frame < t->e0_base || frame >= t->e0_base + t->block_bytes)
        return 0;
    memcpy(t->d980_fmt, (const void *)fmt, 8);
    memcpy(t->d980_geom, (const void *)geom, 8);
    t->format = LOAD32(fmt);
    t->frame_offset = (u32)(frame - t->e0_base);
    t->stride = LOAD16(d980 + 0x22);
    t->rows = LOAD16(geom + 4);
    if (t->s0_copy_base)
        st->s0_copy = t->s0_copy_base + t->frame_offset;
    return 1;
}

/* Stream 1 copy of that configuration for 0x40cac478: crop = D980 geometry, size words from D980
 * (or the control block), control bytes and bank copied, addresses mapped by offset into the Stream 1
 * block. */
static u32 build_d9a0(Z8DgoState *st, Z8DgoTelemetry *t, u64 d980)
{
    Z8DgoD9a0Cfg *d = &st->d9a0;
    const Z8DgoCtrl *c = &st->sb->ctrl;
    u64 geom = LOAD64(d980 + 0x10), base = t->e0_base, end = base + t->block_bytes;
    memset(d, 0, sizeof(*d));
    d->format = t->format;
    for (u32 i = 0; i < 4; i++)
        d->crop[i] = LOAD16(geom + 2 * i);            /* width, x, height, y */
    d->crop_en = c->d9a0_ctl & 1u;
    d->crop_param = c->d9a0_param;
    if (c->d9a0_size[0] | c->d9a0_size[1] | c->d9a0_size[2]) {
        for (u32 i = 0; i < 3; i++)
            st->d9a0_size[i] = c->d9a0_size[i];
    } else {
        st->d9a0_size[0] = d->crop[1];                /* +0x04 = width << 16 | x, as D980 */
        st->d9a0_size[1] = d->crop[0];
        st->d9a0_size[2] = d->crop[2];                /* +0x08 = height */
    }
    st->d9a0_size[3] = 0;
    d->size = (u64)st->d9a0_size;
    memcpy(d->ctl, (const void *)(d980 + 0x18), sizeof(d->ctl));
    d->bank = LOAD32(d980 + 0x2C);
    for (u32 i = 0; i < 4; i++) {
        u64 a = LOAD64(d980 + 0x30 + 8 * i);
        if (!a)
            continue;
        if (a < base || a >= end)
            return 0;
        d->addr[i] = t->s1_base + (a - base);
    }
    st->s1_frame = d->addr[0];
    t->d9a0_cfg = *d;
    for (u32 i = 0; i < 4; i++)
        t->d9a0_size[i] = st->d9a0_size[i];
    return 1;
}

/* 2. 0x410b2fcc `bl 0x40cae16c`: frontend configuration of one instance. After the stock still
 * configuration the probe configures and starts the Stream 1 units itself, outside the stock
 * masks, so stock completion never waits for them. Any other configuration while armed (Live View
 * restart, the next frame of a burst, an abandoned capture) ends the probe shot first. */
void z8_dgo_frontend_cfg(u64 cfg)
{
    Z8DgoState *st = state();
    u32 mask = cfg_mask(cfg);
    u32 still = cfg == G_FE_STILL_CFG && (mask & FE_D980);
    if (armed(st) && !still)
        lab(st, P_FE_OTHER, cfg, mask);
    if (st->units || (armed(st) == 1 && !still)) {
        stop_units(st);
        set_armed(st, 2);
    }
    original_40cae16c(cfg);
    if (armed(st) != 1 || !still)
        return;

    Z8DgoTelemetry *t = &st->sb->telem;
    const Z8DgoPlan *p = &st->sb->plan;
    u32 want = st->sb->ctrl.units;
    lab(st, P_CFG, cfg, mask);
    t->stage = 2;
    t->t_cfg = now_us();
    u32 frame = record_d980(st, t, cfg + 0x640);
    if ((want & FE_D9A0) && (!frame || !st->e1 || !build_d9a0(st, t, cfg + 0x640))) {
        t->fail |= FAIL_D9A0;
        want = 0;
    }
    lab(st, P_UNITS, cfg, want);
    if (want & FE_SIF1)
        FW_SIF_CFG(FE_SIF1, p->sif1_cfg ? p->sif1_cfg : cfg + 0x338);
    if (want & FE_PPC1)
        FW_PPC_CFG(FE_PPC1, p->ppc1_cfg ? p->ppc1_cfg : cfg + 0x20);
    if (want & FE_OB1)
        FW_OB_CFG(FE_OB1, p->ob1_cfg ? p->ob1_cfg : cfg + 0x570);
    if ((want & FE_D9A0) && (st->shot_flags & CTRL_CANARY))
        fill_canary(st, t);
    if (want & FE_D9A0)
        FW_D9A0_CFG(&st->d9a0);
    if (want)
        FW_150C_START(LOAD64(G_150C_START_OBJ), want);
    st->units = want;
    t->units_started = want;
    lab(st, P_STARTED, cfg, want);
}

/* 3. 0x40cae4d4: frontend start. SIF_1 starts with every stock SIF_0 start of the armed still. */
void z8_dgo_frontend_start(u64 start)
{
    dgo_orig_40cae4d4(start);
    Z8DgoState *st = state();
    if (armed(st) != 1)
        return;
    if ((st->units & FE_SIF1) && (cfg_mask(start) & FE_SIF0)) {
        u64 s1 = st->sb->plan.sif1_start;
        FW_SIF_START(FE_SIF1, s1 ? s1 : start + 0x48);
        st->sb->telem.sif1_starts++;
    }
    lab(st, P_SIF, start, cfg_mask(start));
}

/* cmd 9 with Stream 1 exposure and gain mirrored from Stream 0 as the control asks; the HAL's own
 * values are restored afterwards. ctx: +0x138 PGC0, +0x13a FDG0, +0x13c SHR0, +0x140 PGC1,
 * +0x142 FDG1, +0x144 SHR1. */
static u32 cmd9(Z8DgoState *st, u8 *ctx, u32 mirror)
{
    Z8DgoSandbox *sb = st->sb;
    Z8DgoTelemetry *t = &sb->telem;
    u8 saved[0x10];
    t->pgc[0] = *(u16 *)(ctx + 0x138);
    t->pgc[1] = *(u16 *)(ctx + 0x140);
    t->fdg[0] = ctx[0x13A];
    t->fdg[1] = ctx[0x142];
    t->shr[0] = *(u32 *)(ctx + 0x13C);
    t->shr[1] = *(u32 *)(ctx + 0x144);
    if (mirror) {
        memcpy(saved, ctx + 0x138, sizeof(saved));
        if (sb->ctrl.flags & CTRL_MIRROR_GAIN) {
            *(u16 *)(ctx + 0x140) = t->pgc[0];
            ctx[0x142] = t->fdg[0];
        }
        if (sb->ctrl.flags & CTRL_MIRROR_SHR)
            *(u32 *)(ctx + 0x144) = (u32)((s32)t->shr[0] + sb->ctrl.shr1_delta) & 0xFFFFFFu;
    }
    t->pgc_applied[0] = *(u16 *)(ctx + 0x138);
    t->pgc_applied[1] = *(u16 *)(ctx + 0x140);
    t->fdg_applied[0] = ctx[0x13A];
    t->fdg_applied[1] = ctx[0x142];
    t->shr_applied[0] = *(u32 *)(ctx + 0x13C);
    t->shr_applied[1] = *(u32 *)(ctx + 0x144);
    u32 rc = dgo_orig_41166d6c(9, ctx);
    if (mirror)
        memcpy(ctx + 0x138, saved, sizeof(saved));
    return rc;
}

/* Queued packets go out in the sensor tasks (a PTP-task send deadlocks): before the HAL's next sensor
 * command, or after a packet to a chosen register, from the transmitter hook. */
static void drain_queue(Z8DgoSandbox *sb, u32 keep)
{
    u32 n = sb->queue_bytes < DGO_QUEUE_BYTES ? sb->queue_bytes : DGO_QUEUE_BYTES;
    for (u32 at = 0; at < n && sb->queue[at];) {
        u32 len = sb->queue[at];
        if (at + 1 + len > n)
            break;
        u8 pkt[64];
        memcpy(pkt, sb->queue + at + 1, len < sizeof(pkt) ? len : sizeof(pkt));
        dgo_orig_41177e0c(pkt, len < sizeof(pkt) ? len : sizeof(pkt));
        sb->queue_sent++;
        at += 1 + len;
    }
    if (!keep)
        sb->queue_bytes = 0;
}

/* 4. 0x41166d6c: Sensor HAL SPI8 command builder (cmd, ctx). */
u32 z8_dgo_spi_cmd(u32 cmd, void *ctx_ptr)
{
    Z8DgoState *st = state();
    u32 phase = armed(st);
    Z8DgoSandbox *live_sb = st->sb;
    if ((u64)ctx_ptr == G_SENSOR_CTX && live_sb && live_sb->queue_bytes && !live_sb->queue_when)
        drain_queue(live_sb, 0);
    if (phase != 1 && (u64)ctx_ptr == G_SENSOR_CTX && live_sb && (live_sb->ctrl.flags & CTRL_LIVE)) {
        /* Live: every sensor command outside probe shots goes through the SPI changes. */
        st->spi_cmd = cmd;
        u32 rc = cmd == 9 ? cmd9(st, ctx_ptr, 1) : dgo_orig_41166d6c(cmd, ctx_ptr);
        st->spi_cmd = 0xFFFFFFFFu;
        return rc;
    }
    if (phase == 1 && cmd == 0x21) {
        u32 rc = dgo_orig_41166d6c(cmd, ctx_ptr);
        Z8DgoTelemetry *t = &st->sb->telem;
        t->stage = 5;
        t->t_readout = now_us();
        lab(st, P_CMD21, (u64)ctx_ptr, cmd);
        stop_units(st);
        set_armed(st, 2);
        return rc;
    }
    if ((u64)ctx_ptr == G_SENSOR_CTX && st->restore_pending) {
        /* After the probe still, resend the stock mode tables before the HAL's next command. */
        st->restore_pending = st->sensor_applied = 0;
        dgo_orig_41166d6c(5, ctx_ptr);
        dgo_orig_41166d6c(0x26, ctx_ptr);
        st->sb->telem.t_restore = now_us();
    }
    if (phase != 1 || (u64)ctx_ptr != G_SENSOR_CTX)
        return dgo_orig_41166d6c(cmd, ctx_ptr);

    Z8DgoSandbox *sb = st->sb;
    Z8DgoTelemetry *t = &sb->telem;
    u8 *ctx = ctx_ptr;
    u32 rc;
    st->spi_cmd = cmd;
    if (cmd == 5 || cmd == 0x26) {
        u32 drv = LOAD32(ctx);
        u32 mode = drv < 23 ? LOAD32(G_DRIVER_MODE + 4 * drv) : 0xFFu;
        t->driver = drv;
        t->mode = mode;
        st->sensor_ok = (st->shot_flags & CTRL_SENSOR) && st->shadow_ok && mode == sb->ctrl.target_mode;
        if ((st->shot_flags & CTRL_SENSOR) && mode != sb->ctrl.target_mode)
            t->fail |= FAIL_MODE;
        if (st->sensor_ok) {
            /* The camera still sends cmd 5 without cmd 0x26 (the mode was set for live view), so
             * the probe follows cmd 5 with cmd 0x26, the stock order in z8-qemu, on the shadow. */
            u64 stock = LOAD64(G_VOL38);
            STORE64(G_VOL38, (u64)sb->vol38);
            rc = dgo_orig_41166d6c(cmd, ctx_ptr);
            if (cmd == 5) {
                st->spi_cmd = 0x26;
                dgo_orig_41166d6c(0x26, ctx_ptr);
                st->spi_cmd = cmd;
                t->t_inject = now_us();
            }
            STORE64(G_VOL38, stock);
            st->sensor_applied = 1;
        } else {
            rc = dgo_orig_41166d6c(cmd, ctx_ptr);
        }
    } else if (cmd == 9) {
        u32 drv = LOAD32(ctx);
        t->driver = drv;
        t->mode = drv < 23 ? LOAD32(G_DRIVER_MODE + 4 * drv) : 0xFFu;
        t->stage = 4;
        t->t_cmd9 = now_us();
        rc = cmd9(st, ctx, st->sensor_ok);
    } else {
        rc = dgo_orig_41166d6c(cmd, ctx_ptr);
    }
    st->spi_cmd = 0xFFFFFFFFu;
    lab(st, P_CMD, (u64)ctx_ptr, cmd);
    return rc;
}

/* 5. 0x41177e0c: SPI8 packet transmit (data, len); the native code copies the bytes under its
 * lock before returning, so a stack copy is safe. Packets are 81 <reg_hi> <reg_lo> <data...>. */
u32 z8_dgo_spi_tx(const u8 *data, u32 len)
{
    Z8DgoState *st = state();
    Z8DgoSandbox *sb = st->sb;
    u32 caller = (u32)(u64)__builtin_return_address(0);
    u32 live = armed(st) != 1 && sb && (sb->ctrl.flags & CTRL_LIVE);
    if ((!live && (armed(st) != 1 || st->spi_cmd == 0xFFFFFFFFu)) || !data || len < 4 || len > 64)
        return dgo_orig_41177e0c(data, len);
    Z8DgoTelemetry *t = &sb->telem;
    u8 buf[64];
    memcpy(buf, data, len);
    u32 cmd = st->spi_cmd == 0xFFFFFFFFu ? 0xFFu : st->spi_cmd;
    u16 reg = (u16)((buf[1] << 8) | buf[2]);
    if (buf[0] == 0x81 && (st->sensor_ok || live)) {
        if ((cmd == 9 || live) && reg == 0x0084 && len == 4) {
            t->cg_0084 = buf[3];
            buf[3] ^= sb->ctrl.cg_xor;
            t->cg_0084_applied = buf[3];
        }
        for (u32 i = 0; i < 6; i++) {
            const Z8DgoSpiOverride *o = &sb->ctrl.spi[i];
            if (o->len && o->len <= 4 && o->reg == reg && 3u + o->len <= len &&
                (o->cmd == 0xFF || o->cmd == cmd))
                memcpy(buf + 3, o->val, o->len);
        }
    }
    u32 n = t->spi_packets++;
    if (n < DGO_SPI_LOG || live) {                  /* a shot keeps its first packets, live a ring */
        Z8DgoSpiLog *e = &sb->spi_log[n % DGO_SPI_LOG];
        e->cmd = (u8)cmd;
        e->len = (u8)len;
        e->seq = (u16)n;
        e->caller = caller;
        memcpy(e->bytes, buf, len < sizeof(e->bytes) ? len : sizeof(e->bytes));
    }
    u32 rc = dgo_orig_41177e0c(buf, len);
    u32 when = sb->queue_when;
    if (sb->queue_bytes && when && buf[0] == 0x81 && reg == (u16)when)
        drain_queue(sb, when >> 16 & 1);
    return rc;
}

/* Packed 14-bit Bayer: four samples in seven little-endian bytes. */
static void unpack4(const u8 *b, u32 p[4])
{
    u64 v = 0;
    for (u32 i = 0; i < 7; i++)
        v |= (u64)b[i] << (8 * i);
    for (u32 i = 0; i < 4; i++)
        p[i] = (u32)(v >> (14 * i)) & 0x3FFFu;
}

static void accumulate(Z8DgoStats *s, u32 v)
{
    if (!s->samples || v < s->min)
        s->min = v;
    if (v > s->max)
        s->max = v;
    s->samples++;
    s->sum += v;
    s->saturated += v >= 16300u;
}

/* Analysed rows: y % 32 in {0, 1}, every pixel: R Gr / Gb B, blue on y % 12 == 5 kept separately. */
static u32 sampled(u32 y)
{
    return !((y >> 1) & 15);
}

static void row_stats(u64 row, u32 y, u32 width, Z8DgoStats out[5])
{
    for (u32 g = 0; g < width / 4; g++) {
        u32 p[4];
        unpack4((const u8 *)row + 7 * g, p);
        if (!(y & 1)) {
            accumulate(&out[0], p[0]);
            accumulate(&out[1], p[1]);
            accumulate(&out[0], p[2]);
            accumulate(&out[1], p[3]);
        } else {
            Z8DgoStats *b = &out[y % 12 == 5 ? 4 : 3];
            accumulate(&out[2], p[0]);
            accumulate(b, p[1]);
            accumulate(&out[2], p[2]);
            accumulate(b, p[3]);
        }
    }
}

static void scan_canary(Z8DgoState *st, Z8DgoTelemetry *t)
{
    u32 words = t->stride / 8;
    for (u32 y = 0; y < t->rows; y++) {
        u64 at = st->s1_frame + (u64)y * t->stride;
        u64 index = (at - t->s1_base) / 8;
        u32 dirty = 0;
        for (u32 k = 0; k < 8 && !dirty; k++) {
            u64 q = probe_word(words, k);
            civac(at + 8 * q, 8);
            dirty = ((const u64 *)at)[q] != canary(index + q);
        }
        if (dirty) {
            t->s1_rows_written++;
            if (t->s1_first_row == 0xFFFFFFFFu)
                t->s1_first_row = y;
            t->s1_last_row = y;
        }
    }
}

/* 6. 0x40ea99c8: still Bayer handoff to SFLT/MIPU, step [x0 + 0x18] -> data, [data + 0x3a0] -> E. */
u64 z8_dgo_pre_sflt(u64 step)
{
    Z8DgoState *st = state();
    u32 phase = armed(st);
    if (phase) {
        Z8DgoTelemetry *t = &st->sb->telem;
        lab(st, P_SFLT, step, phase);
        if (phase == 1) {
            stop_units(st);
            t->fail |= FAIL_NO_READOUT;
        }
        u64 data = LOAD64(step + 0x18);
        u64 e0 = data ? LOAD64(data + 0x3A0) : 0;
        if (e0 != st->e0) {
            t->fail |= FAIL_E0;
        } else if (t->stride && t->rows && ((st->shot_flags & CTRL_ANALYSE) || st->s0_copy)) {
            u64 s0 = block_base(e0) + t->frame_offset;
            u32 width = (u32)t->d980_geom[0] | (u32)t->d980_geom[1] << 8;
            u32 analyse = st->shot_flags & CTRL_ANALYSE;
            memset(t->s0, 0, sizeof(t->s0));
            memset(t->s1, 0, sizeof(t->s1));
            for (u32 y = 0; y < t->rows; y++) {
                if (!sampled(y))
                    continue;
                u64 row = s0 + (u64)y * t->stride;
                civac(row, t->stride);
                if (analyse)
                    row_stats(row, y, width, t->s0);
                if (st->s0_copy)
                    memcpy((void *)(st->s0_copy + (u64)y * t->stride), (const void *)row, t->stride);
                if (analyse && st->s1_frame) {
                    u64 row1 = st->s1_frame + (u64)y * t->stride;
                    civac(row1, t->stride);
                    row_stats(row1, y, width, t->s1);
                }
            }
            if (analyse && st->s1_frame && (st->shot_flags & CTRL_CANARY))
                scan_canary(st, t);
            t->t_analysed = now_us();
        }
        lab(st, P_DONE, step, 0);
        if (st->sensor_applied)
            st->restore_pending = 1;
        t->stage = 6;
        t->t_done = now_us();
        t->shot_seq++;
        set_armed(st, 0);
    }
    return dgo_orig_40ea99c8(step);
}

/* 7. 0x407fe228: Service Mode subcommand lookup. Records are 6 words: code | direction << 16,
 * context, receive, check, execute, cleanup (stock table 0x440ec590). Requests carry the
 * subcommand and parameters at +0x0c..+0x1c. */
static void svc_cleanup(void)
{
}

/* Read regions: 0 sandbox header, 1 Stream 1 block, 2 Stream 0 copy, 3 the stock Vol 38, 4 any
 * address (the fourth parameter holds bits 32..63), word-aligned, up to DGO_PEEK_MAX bytes per
 * request and read by the CPU word by word, so it reaches MMIO as well, 5 the snapshot log. */
static u32 region(Z8DgoState *st, u64 req, const u8 **base)
{
    Z8DgoSandbox *sb = sandbox(st);
    if (!sb)
        return 0;
    switch (LOAD32(req + 0x10)) {
    case 0: *base = (const u8 *)sb; return sb->header_bytes;
    case 1: *base = (const u8 *)sb->telem.s1_base; return sb->telem.s1_base ? sb->telem.block_bytes : 0;
    case 2: *base = (const u8 *)sb->telem.s0_copy_base; return sb->telem.s0_copy_base ? sb->telem.block_bytes : 0;
    case 3: *base = (const u8 *)LOAD64(G_VOL38); return VOL38_BYTES;
    case 4: *base = (const u8 *)((u64)LOAD32(req + 0x1C) << 32); return 0xFFFFFFFFu;
    case 5: *base = (const u8 *)sb->log; return sb->log_used;
    }
    return 0;
}

static void respond(u64 req, u32 result, u32 p1, u32 p2, u32 mode)
{
    u32 params[5] = { result, p1, p2, 0, 0 };
    FW_PTP_SEND_RESP(req, 0x2001, 5, params, mode);
}

static u32 shot_seq(const Z8DgoState *st)
{
    return st->sb ? st->sb->telem.shot_seq : 0;
}

/* 0xF941 (0x94FF, camera to host): region, offset, length, address bits 32..63 (region 4). */
static u32 svc_read_check(u64 ctx, u64 req)
{
    (void)ctx;
    Z8DgoState *st = state();
    const u8 *base = 0;
    u32 total = region(st, req, &base);
    u32 off = LOAD32(req + 0x14), len = LOAD32(req + 0x18);
    u32 peek_bad = LOAD32(req + 0x10) == 4 && (len > DGO_PEEK_MAX || ((off | len) & 3u));
    if (!total || !len || off >= total || len > total - off || peek_bad || armed(st) == 1) {
        respond(req, 0x201D, total, shot_seq(st), 2);
        return 0;
    }
    return 1;
}

static u32 svc_read_exec(u64 ctx, u64 req)
{
    (void)ctx;
    Z8DgoState *st = state();
    const u8 *base = 0;
    u32 total = region(st, req, &base);
    const u8 *at = base + LOAD32(req + 0x14);
    u32 len = LOAD32(req + 0x18);
    if (LOAD32(req + 0x10) == 4) {
        for (u32 i = 0; i < len / 4; i++)
            st->peek[i] = LOAD32((u64)at + 4 * i);
        at = (const u8 *)st->peek;
    }
    u32 ok = FW_PTP_SEND_BULK(req, at, len) & 1u;
    respond(req, ok ? 0x2001 : 0x2007, total, shot_seq(st), ok ? 0 : 1);
    return ok;
}

/* 0xF942 (0x94FE, host to camera): a payload of at most DGO_WRITE_MAX bytes, its length as the
 * first parameter. As the stock 0xF004, the payload is read from 0x407defe4() and only the
 * parameters describe it. By its magic:
 *   Z8DGOCT1  one Z8DgoCtrl; reports the microseconds spent building the shadow
 *   Z8DGOPK1  u64 address, u32 bytes, u32 0, data: written in words when aligned (MMIO), else bytes
 *   Z8DGOCL1  u64 function, u64 arguments[6]: called here; reports x0
 * A rejected payload reports its first word. */
static u32 svc_write_check(u64 ctx, u64 req)
{
    (void)ctx;
    Z8DgoState *st = state();
    u32 len = LOAD32(req + 0x10);
    if (len < 16 || len > DGO_WRITE_MAX || !sandbox(st) || armed(st) == 1) {
        respond(req, 0x201D, DGO_WRITE_MAX, 0, 2);
        return 0;
    }
    return 1;
}

static u32 poke(const u8 *payload, u32 len)
{
    u64 a = LOAD64(payload + 8);
    u32 bytes = LOAD32(payload + 16);
    const u8 *d = payload + 24;
    if (24u + bytes > len)
        return 0;
    if (!((a | bytes) & 3u)) {
        for (u32 i = 0; i < bytes; i += 4)
            STORE32(a + i, (u32)d[i] | (u32)d[i + 1] << 8 | (u32)d[i + 2] << 16 | (u32)d[i + 3] << 24);
    } else {
        for (u32 i = 0; i < bytes; i++)
            *(volatile u8 *)(a + i) = d[i];
    }
    return 1;
}

static u32 svc_write_exec(u64 ctx, u64 req)
{
    (void)ctx;
    Z8DgoState *st = state();
    Z8DgoSandbox *sb = st->sb;
    const u8 *payload = FW_PTP_RX_PAYLOAD();
    u32 len = LOAD32(req + 0x10);
    u64 magic = LOAD64(payload);
    if (magic == DGO_POKE_MAGIC && poke(payload, len)) {
        respond(req, 0x2001, LOAD32(payload + 16), 0, 0);
        return 1;
    }
    if (magic == DGO_CALL_MAGIC && len >= 64) {
        u64 a[6];
        for (u32 j = 0; j < 6; j++)
            a[j] = LOAD64(payload + 16 + 8 * j);
        u64 r = ((u64 (*)(u64, u64, u64, u64, u64, u64))LOAD64(payload + 8))(a[0], a[1], a[2], a[3], a[4], a[5]);
        respond(req, 0x2001, (u32)r, (u32)(r >> 32), 0);
        return 1;
    }
    Z8DgoCtrl c;
    memcpy(&c, payload, sizeof(c));
    if (len != sizeof(c) || c.magic != DGO_CTRL_MAGIC || c.version != DGO_ABI_VERSION) {
        respond(req, 0x201D, DGO_WRITE_MAX, (u32)magic, 0);
        return 0;
    }
    if (c.flags & CTRL_RELEASE)
        release(st);
    c.flags &= ~CTRL_RELEASE;
    sb->ctrl = c;
    u64 t0 = now_us();
    st->shadow_ok = (c.flags & CTRL_SENSOR) && build_shadow(sb, LOAD64(G_VOL38));
    respond(req, 0x2001, sb->ctrl.preset, (u32)(now_us() - t0), 0);
    return 1;
}

u64 z8_dgo_svc_lookup(u32 subcmd)
{
    Z8DgoState *st = state();
    u64 *rec;
    if ((u16)subcmd == DGO_SVC_READ) {
        rec = st->svc_read;
        rec[0] = DGO_SVC_READ | (1u << 16);
        rec[2] = 0;
        rec[3] = (u64)svc_read_check;
        rec[4] = (u64)svc_read_exec;
    } else if ((u16)subcmd == DGO_SVC_WRITE) {
        rec = st->svc_write;
        rec[0] = DGO_SVC_WRITE;
        rec[2] = FW_SVC_RECEIVE;
        rec[3] = (u64)svc_write_check;
        rec[4] = (u64)svc_write_exec;
    } else {
        return dgo_orig_407fe228(subcmd);
    }
    rec[1] = 0;
    rec[5] = (u64)svc_cleanup;
    return (u64)rec;
}

/* Layout the host tool checks before parsing a sandbox. */
__attribute__((used)) const u32 z8_dgo_layout[] = {
    sizeof(Z8DgoSandbox), sizeof(Z8DgoCtrl), sizeof(Z8DgoTelemetry), sizeof(Z8DgoSpiLog),
    sizeof(Z8DgoPlan), __builtin_offsetof(Z8DgoSandbox, plan), __builtin_offsetof(Z8DgoSandbox, queue_bytes),
    __builtin_offsetof(Z8DgoSandbox, ctrl), __builtin_offsetof(Z8DgoSandbox, gate),
    __builtin_offsetof(Z8DgoSandbox, telem),
    __builtin_offsetof(Z8DgoSandbox, spi_log), __builtin_offsetof(Z8DgoSandbox, vol38),
};
