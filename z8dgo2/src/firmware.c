#include "dgo2_abi.h"

static uint64_t load_le(const uint8_t *p, unsigned bytes)
{
    uint64_t word = 0;
    for (unsigned i = 0; i < bytes; ++i)
        word |= (uint64_t)p[i] << (8 * i);
    return word;
}

static uint64_t splice(uint64_t low, uint64_t high)
{
    if (high >= 1024 + 14847)
        return low;
    uint64_t l = low > 1024 ? low - 1024 : 0;
    uint64_t h = high > 1024 ? high - 1024 : 0;
    uint64_t pred = l << 2;
    uint64_t tolerance = (l + 1) >> 1;  /* ceil(pred / 8) */
    if (tolerance < 64)
        tolerance = 64;
    /* Unsigned subtraction checks both ends of [pred-tolerance, pred+tolerance]. */
    if (h + tolerance - pred > 2 * tolerance)
        return low;
    return 1024 + ((h + 2) >> 2);  /* the Q16 quarter gain, rounded half up */
}

static uint64_t fuse_group(uint64_t lo, uint64_t hi)
{
    uint64_t word = 0;
    for (unsigned j = 0; j < 4; ++j) {
        unsigned shift = 14 * j;
        word |= splice((lo >> shift) & 0x3fff, (hi >> shift) & 0x3fff) << shift;
    }
    return word;
}

/* Eight seven-byte groups occupy exactly seven aligned words. Carry the
 * untouched input word across each group boundary before overwriting it. */
static void fuse_aligned_block(uint64_t *out, const uint64_t *in)
{
    uint64_t lo, hi;
    __builtin_memcpy(&lo, out, sizeof(lo));
    __builtin_memcpy(&hi, in, sizeof(hi));
    uint64_t pending = fuse_group(lo, hi);
#pragma clang loop unroll(full)
    for (unsigned j = 1; j < 8; ++j) {
        unsigned carry = 8 * j;
        uint64_t next_lo = 0, next_hi = 0;
        if (j < 7) {
            __builtin_memcpy(&next_lo, out + j, sizeof(lo));
            __builtin_memcpy(&next_hi, in + j, sizeof(hi));
        }
        uint64_t group = fuse_group((lo >> (64 - carry)) | (next_lo << carry),
                                    (hi >> (64 - carry)) | (next_hi << carry));
        uint64_t whole = pending | (group << (64 - carry));
        __builtin_memcpy(out + j - 1, &whole, sizeof(whole));
        pending = group >> carry;
        lo = next_lo;
        hi = next_hi;
    }
}

static void maintain_row(uintptr_t address, uint64_t bytes)
{
    uintptr_t first = address & ~(uintptr_t)63;
    uintptr_t last = (address + bytes - 1) & ~(uintptr_t)63;
    for (uintptr_t line = first; ; line += 64) {
        __asm__ volatile("dc civac, %0" :: "r"(line) : "memory");
        if (line == last)
            break;
    }
}

__attribute__((section(".text.entry")))
int fuse_packed14_dgo(const struct dgo2_plane *lcg, const struct dgo2_plane *hcg,
                      uint64_t width, uint64_t height, uint64_t pitch)
{
    if (!lcg || !hcg || !lcg->pixels || !hcg->pixels ||
        !lcg->epoch || lcg->epoch != hcg->epoch || !lcg->shot || lcg->shot != hcg->shot)
        return 0;
    if (!width || width > DGO2_WIDTH || (width & 3) || !height || height > DGO2_HEIGHT)
        return 0;
    uint64_t row_bytes = width / 4 * 7;
    if (pitch < row_bytes || pitch > DGO2_PITCH ||
        (width == DGO2_WIDTH && height == DGO2_HEIGHT && pitch != DGO2_PITCH))
        return 0;
    uintptr_t left = (uintptr_t)lcg->pixels, right = (uintptr_t)hcg->pixels;
    uint64_t span = pitch * height;
    if (span > lcg->bytes || span > hcg->bytes ||
        left > UINTPTR_MAX - span || right > UINTPTR_MAX - span ||
        (left < right + span && right < left + span))
        return 0;

    for (uint64_t y = 0; y < height; ++y) {
        if (y % 12 == 5)
            continue;
        uint8_t *out = lcg->pixels + pitch * y;
        const uint8_t *in = hcg->pixels + pitch * y;
        maintain_row((uintptr_t)out, row_bytes);
        maintain_row((uintptr_t)in, row_bytes);
        __asm__ volatile("dsb sy" ::: "memory");
        uint64_t x = 0;
        if (!(((uintptr_t)out | (uintptr_t)in) & 7)) {
            for (; row_bytes - x >= 56; x += 56)
                fuse_aligned_block((uint64_t *)(out + x), (const uint64_t *)(in + x));
        }
        for (; x < row_bytes; x += 7) {
            uint64_t word = fuse_group(load_le(out + x, 7), load_le(in + x, 7));
            for (unsigned i = 0; i < 7; ++i)
                out[x + i] = (uint8_t)(word >> (8 * i));
        }
        maintain_row((uintptr_t)out, row_bytes);
        __asm__ volatile("dsb sy" ::: "memory");
    }
    return 1;
}

static const uint8_t magic[8] = {'Z', '8', 'D', 'G', 'O', '2', 0, 0};

static void reset_capture(struct dgo2_capture *capture, uint64_t *retained_epoch)
{
    struct dgo2_status *status = &capture->status;
    uint64_t epoch = *retained_epoch + 1;
    if (!epoch)
        epoch = 1;  /* Keep zero reserved for an uninitialized boot. */
    *retained_epoch = epoch;
    uint8_t *p = (uint8_t *)capture;
    for (size_t i = 0; i < sizeof(*capture); ++i)
        p[i] = 0;
    for (size_t i = 0; i < sizeof(magic); ++i)
        status->magic[i] = magic[i];
    status->version = DGO2_ABI_VERSION;
    status->header_bytes = status->control_offset = offsetof(struct dgo2_status, profile);
    status->total_bytes = sizeof(*status);
    status->telemetry_offset = offsetof(struct dgo2_status, phase);
    status->control_bytes = status->telemetry_offset - status->control_offset;
    status->telemetry_bytes = status->total_bytes - status->telemetry_offset;
    status->epoch = epoch;
}

#define ROOT ((struct dgo2_capture *)0xa101b0000ull)
#define EPOCH ((uint64_t *)0xa101b1000ull)
#define WORKER 0xa03bbb4e0ull
#define WAKE 0x200u
#define PRIMARY ((uint8_t *)0xa0496f278ull)
#define SECONDARY ((uint8_t *)0xa029bdce8ull)
#define LIVE_GATE_STATE 0xa0496f62cull
#define VOL38 (*(const uint8_t *volatile *)0xa0496f6a0ull)
#define STILL_CFG 0xa047caee0ull
#define U32(a) (*(const volatile uint32_t *)(a))
#define U16(a) (*(const volatile uint16_t *)(a))
#define PTR(a) (*(const volatile uintptr_t *)(a))

extern uint64_t original_40d2bc8c(uintptr_t event, uint32_t bits);
extern uintptr_t original_410478ec(uint32_t frame, const uint8_t *metadata);
extern uint64_t original_40cae16c(uintptr_t cfg);
extern void original_40c002a0(uintptr_t worker, uint32_t bits);
extern void original_40f54398(uint32_t bits);
extern uint32_t original_411679dc(const void *context);
extern uint32_t dgo2_native_command(uint32_t cmd, const void *context, struct packet_scope *scope);
extern uint32_t dgo2_original_41177e0c(const uint8_t *data, uint32_t bytes);
extern uint32_t dgo2_original_41155310(void);
extern uint64_t dgo2_original_40ea99c8(uintptr_t step);

static uint64_t lock(void)
{
    uint64_t flags;
    __asm__ volatile("mrs %0, daif\n msr daifset, #2" : "=r"(flags) :: "memory");
    while (__atomic_exchange_n(&ROOT->lock, 1, __ATOMIC_ACQUIRE))
        __asm__ volatile("yield");
    return flags;
}

static void unlock(uint64_t flags)
{
    __atomic_store_n(&ROOT->lock, 0, __ATOMIC_RELEASE);
    __asm__ volatile("msr daif, %0" :: "r"(flags) : "memory");
}

static uintptr_t current_task(void)
{
    uintptr_t cpu;
    __asm__ volatile("mrs %0, tpidr_el1" : "=r"(cpu));
    /* C3.11 4017fe1c..30 and 401805ac..b8: running TCB and interrupt nesting. */
    return cpu && !U32(cpu + 0x50) ? PTR(cpu) : 0;
}

static uint32_t phase(void)
{
    return __atomic_load_n(&ROOT->status.phase, __ATOMIC_ACQUIRE);
}

static void publish_phase(uint32_t next)
{
    __atomic_store_n(&ROOT->status.phase, next, __ATOMIC_RELEASE);
}

static void copy_bytes(void *destination, const void *source, size_t bytes)
{
    uint8_t *dst = destination;
    const uint8_t *src = source;
    for (size_t i = 0; i < bytes; ++i)
        dst[i] = src[i];
}

uint64_t dgo2_boot(uintptr_t event, uint32_t bits)
{
    reset_capture(ROOT, EPOCH);
    __asm__ volatile("dmb ish" ::: "memory");
    return original_40d2bc8c(event, bits);
}

uintptr_t dgo2_alloc(uint32_t frame, const uint8_t *metadata, uintptr_t data)
{
    uint32_t before = phase();
    uint32_t shot = ROOT->status.shot;
    uint64_t epoch = ROOT->status.epoch;
    uintptr_t handle = original_410478ec(frame, metadata);
    uint32_t iso = U32(0xa03d47b68ull);
    if (before != DGO2_ARMED && (iso == 80 || before != DGO2_PASSIVE))
        return handle;
    uint64_t flags = lock();
    struct dgo2_status *s = &ROOT->status;
    const struct dgo2_plan *p = &ROOT->plan;
    if (before == DGO2_ARMED && s->phase == DGO2_ARMED && s->shot == shot && s->epoch == epoch) {
        uint32_t release = U32(0xa03d7c7a4ull), pool = U32(0xa03f31a68ull);
        if (iso != 80)
            s->reason = DGO2_SKIP_ISO;
        else if (!handle || !metadata || metadata[0xe8] || (release >= 3 && release <= 6) ||
                 pool == 2 || pool == 3 || p->epoch != s->epoch || p->shot != s->shot ||
                 !p->shot || p->profile != s->profile || (p->profile != 1 && p->profile != 2) ||
                 !p->volume || p->volume != VOL38 || p->release || s->restore_pending)
            s->reason = DGO2_SKIP_GATE;
        else {
            uint8_t *state = (uint8_t *)&ROOT->shot;
            for (size_t i = 0; i < sizeof(ROOT->shot); ++i)
                state[i] = 0;
            ROOT->shot.data = data;
            ROOT->shot.handle = handle;
            s->reason = DGO2_NONE;
        }
        publish_phase(s->reason ? DGO2_CONFIGURED : DGO2_READING);
    } else if (s->phase == DGO2_PASSIVE && iso != 80) {
        s->reason = DGO2_SKIP_ISO;
    }
    unlock(flags);
    return handle;
}

static int in_span(uintptr_t addr, uint64_t bytes, uintptr_t start, uintptr_t end)
{
    return addr >= start && addr < end && bytes && bytes <= end - addr;
}

/* The two Z8 image-bank spans in nikon-z8-lab.c have an unmapped 512-byte gap. */
static int image_ram(uintptr_t addr, uint64_t bytes)
{
    return in_span(addr, bytes, 0x840000000ull, 0x8adf8da00ull) ||
           in_span(addr, bytes, 0x8adf8dc00ull, 0x8fff47400ull);
}

uint64_t dgo2_frontend(uintptr_t cfg)
{
    if (cfg != STILL_CFG || phase() != DGO2_READING || ROOT->status.profile != 2)
        return original_40cae16c(cfg);
    uint32_t shot = ROOT->status.shot;
    uint64_t epoch = ROOT->status.epoch;
    uint64_t result = original_40cae16c(cfg);
    uint64_t flags = lock();
    if (phase() == DGO2_READING && ROOT->status.shot == shot && ROOT->status.epoch == epoch &&
        !ROOT->shot.in_sflt && !ROOT->shot.handoff) {
        uint32_t mask = U32(cfg) | U32(cfg+4) | U32(cfg+8) | U32(cfg+12) | U32(cfg+16);
        if (mask & 0x4000) {
            uintptr_t d = cfg + 0x640, block = PTR(ROOT->shot.handle + 8);
            uintptr_t format = PTR(d+8), geom = PTR(d+16), frame = PTR(d+0x30);
            ROOT->shot.low.pixels = 0;
            if (block && format && geom && U32(format) == 5 && !U16(geom+2) && !U16(geom+6)) {
                uintptr_t base = PTR(block);
                uint64_t size = U32(block+8);
                if (image_ram(base, size) && frame >= base && frame - base < size) {
                    ROOT->shot.low = (struct dgo2_plane){(uint8_t *)frame, size - (frame - base),
                                                         ROOT->status.epoch, ROOT->status.shot};
                    ROOT->shot.width = U16(geom);
                    ROOT->shot.height = U16(geom+4);
                    ROOT->shot.pitch = U16(d+0x22);
                }
            }
        }
    }
    unlock(flags);
    return result;
}

/* Only called with the lock held. The last native completion arranges the worker wake. */
static void finish(void)
{
    struct dgo2_status *s = &ROOT->status;
    if (ROOT->plan.release) {
        s->reason = DGO2_ABORTED;
        s->profile = 0;
    } else {
        s->reason = s->profile == 2 && !s->fused_rows ? DGO2_NO_PAIR : DGO2_DONE;
    }
    s->pair_ready = 0;
    publish_phase(ROOT->plan.release ? DGO2_PASSIVE : DGO2_COMPLETE);
}

static void complete_and_unlock(uint64_t flags)
{
    int wake = 0;
    if (ROOT->status.phase == DGO2_READING && ROOT->shot.closed && ROOT->shot.handoff &&
        !ROOT->shot.transmitting && !ROOT->shot.in_sflt) {
        if (ROOT->status.restore_pending) {
            publish_phase(DGO2_RESTORING);
            wake = 1;
        } else {
            finish();
        }
    }
    unlock(flags);
    if (wake)
        original_40c002a0(WORKER, WAKE);
}

struct packet_scope {
    uint32_t cmd, replay, packets, sent, cg;
    const uint8_t *stock, *donor;
    const uint16_t *lengths;
};

uint32_t dgo2_tx(const uint8_t *packet, uint32_t n, struct packet_scope *scope, uintptr_t caller)
{
    if (!scope || caller != 0x41167bac || scope != __atomic_load_n(&ROOT->shot.scope, __ATOMIC_ACQUIRE))
        return dgo2_original_41177e0c(packet, n);
    uint8_t cg[4];
    if (scope->cmd != 9) {
        if (scope->sent < scope->packets && packet == scope->stock && n == scope->lengths[scope->sent]) {
            if (!scope->replay)
                packet = scope->donor;
            scope->stock += n;
            scope->donor += n;
            scope->sent++;
        }
    } else if ((uintptr_t)packet == 0xa0497000bull && n == 4 &&
               packet[0] == 0x81 && packet[1] == 0 && packet[2] == 0x84) {
        if (!scope->replay) {
            copy_bytes(cg, packet, 4);
            cg[3] ^= 2;
            packet = cg;
        }
        uint32_t result = dgo2_original_41177e0c(packet, n);
        if (!result) {
            scope->cg = 1;
            __atomic_fetch_or(&ROOT->status.tx_seen, scope->replay ? 0x80u : 8u, __ATOMIC_RELEASE);
        }
        return result;
    }
    return dgo2_original_41177e0c(packet, n);
}

/* Only the owner/worker calls this with a qualified cmd. The stock HAL and the
 * SPI driver run outside the state lock, including during a replay. */
static uint32_t send_command(uint32_t cmd, const void *context, int replay)
{
    struct packet_scope scope = {.cmd = cmd, .replay = replay};
    if (cmd != 9) {
        uint32_t stride = cmd == 5 ? 432 : 512;
        const uint8_t *lists = ROOT->plan.volume + (cmd == 5 ? 0xe5810 : 0xed140);
        scope.stock = lists + ROOT->status.mode * stride;
        scope.donor = lists + 11 * stride;
        scope.lengths = (const uint16_t *)(ROOT->plan.volume + (cmd == 5 ? 0xe79d0 : 0xeef40));
        scope.packets = cmd == 5 ? 14 : 90;
    }
    __atomic_store_n(&ROOT->shot.scope, &scope, __ATOMIC_RELEASE);
    uint32_t result = dgo2_native_command(cmd, context, &scope);
    __atomic_store_n(&ROOT->shot.scope, 0, __ATOMIC_RELEASE);
    uint32_t bit = cmd == 5 ? 1 : cmd == 0x26 ? 2 : 4;
    if (!result && (scope.sent != scope.packets || (cmd == 9 && !scope.cg)))
        result = 2;  /* C3.11 transmitter failure; incomplete sequence is never acknowledged. */
    if (!result)
        __atomic_fetch_or(&ROOT->status.tx_seen, bit << (replay ? 4 : 0), __ATOMIC_RELEASE);
    return result;
}

enum { LIVE_IDLE, LIVE_OPEN, LIVE_CLOSE_SENT };

uint32_t dgo2_command(uint32_t cmd, const uint8_t *context, uintptr_t caller)
{
    if (phase() != DGO2_READING)
        return dgo2_native_command(cmd, context, 0);
    uint32_t shot = ROOT->status.shot;
    uint64_t epoch = ROOT->status.epoch;
    if (cmd == 0x1f && context == SECONDARY && caller == 0x41161794) {
        /* The native callback writes 015F=0. Its dispatcher discards the TX result;
         * retain it here and let the receiving worker finish the stock callback. */
        uint32_t rc = dgo2_native_command(cmd, context, 0);
        if (!rc) {
            uint64_t flags = lock();
            if (phase() == DGO2_READING && ROOT->status.shot == shot && ROOT->status.epoch == epoch &&
                ROOT->shot.live_gate == LIVE_OPEN) {
                ROOT->shot.live_gate = LIVE_CLOSE_SENT;
            }
            unlock(flags);
        }
        return rc;
    }
    if (context != PRIMARY || (cmd != 5 && cmd != 0x26 && cmd != 9))
        return dgo2_native_command(cmd, context, 0);
    uintptr_t task = current_task();
    uint32_t driver = U32(context), mode = original_411679dc(context);
    uint64_t flags = lock();
    struct dgo2_status *s = &ROOT->status;
    if (s->phase != DGO2_READING || s->shot != shot || s->epoch != epoch ||
        ROOT->shot.transmitting || ROOT->shot.closed ||
        ROOT->plan.release || !task || (ROOT->shot.task && ROOT->shot.task != task) ||
        (s->tx_seen & 4) || (cmd != 5 && !(s->tx_seen & 1))) {
        unlock(flags);
        return dgo2_native_command(cmd, context, 0);
    }
    if (VOL38 != ROOT->plan.volume || !((driver == 0 && mode == 0) || (driver == 4 && mode == 2)) ||
        (ROOT->shot.task && driver != s->driver)) {
        if (!s->restore_pending) {
            s->reason = DGO2_SKIP_MODE;
            publish_phase(DGO2_CONFIGURED);
        }
        unlock(flags);
        return dgo2_native_command(cmd, context, 0);
    }
    ROOT->shot.task = task;
    s->driver = driver;
    s->mode = mode;
    ROOT->shot.transmitting = 1;
    s->restore_pending = 1;  /* Before even the first potentially partial native transfer. */
    copy_bytes(ROOT->shot.stock_ctx, context, sizeof(ROOT->shot.stock_ctx));
    int missing_mode = cmd == 9 && !(s->tx_seen & 2);
    unlock(flags);

    uint32_t result = missing_mode ? send_command(0x26, ROOT->shot.stock_ctx, 0) : 0;
    if (!result && cmd == 9) {
        uint64_t paired[0x1a8 / 8];
        copy_bytes(paired, ROOT->shot.stock_ctx, sizeof(paired));
        paired[0x140 / 8] = paired[0x138 / 8];
        flags = lock();
        ROOT->shot.exposure_dirty = 1;
        if ((caller == 0x41163c1c || caller == 0x41163d00) && U32(LIVE_GATE_STATE) == 1)
            ROOT->shot.live_gate = LIVE_OPEN;
        unlock(flags);
        result = send_command(cmd, paired, 0);
    } else if (!result) {
        result = send_command(cmd, context, 0);
    }

    flags = lock();
    s->last_hal_rc = result;
    ROOT->shot.transmitting = 0;
    if (result) {
        ROOT->plan.release = 1;
        if (!ROOT->shot.exposure_dirty && !ROOT->shot.in_sflt) {
            ROOT->shot.closed = 1;
            ROOT->shot.handoff = 1;
        }
    }
    complete_and_unlock(flags);
    return result;
}

uint32_t dgo2_close(void)
{
    if (phase() != DGO2_READING)
        return dgo2_original_41155310();
    uint64_t flags = lock();
    uint32_t shot = phase() == DGO2_READING && (ROOT->shot.exposure_dirty || ROOT->plan.release) &&
                    ROOT->shot.task && ROOT->shot.task == current_task() ?
                    ROOT->status.shot : 0;
    uint64_t epoch = ROOT->status.epoch;
    unlock(flags);
    uint32_t result = dgo2_original_41155310();  /* Native secondary cmd 0x21, wait and cleanup. */
    if (shot && !result) {
        flags = lock();
        if (phase() == DGO2_READING && ROOT->status.shot == shot && ROOT->status.epoch == epoch) {
            ROOT->shot.closed = 1;
            if (ROOT->plan.release && !ROOT->shot.exposure_dirty && !ROOT->shot.in_sflt)
                ROOT->shot.handoff = 1;
        }
        complete_and_unlock(flags);
    }
    return result;
}

static uint64_t ticks(void)
{
    uint64_t t;
    __asm__ volatile("isb\n mrs %0, cntvct_el0" : "=r"(t) :: "memory");
    return t;
}

uint64_t dgo2_sflt(uintptr_t step)
{
    if (phase() != DGO2_READING)
        return dgo2_original_40ea99c8(step);
    uint64_t flags = lock();
    uintptr_t data = PTR(step + 0x18), handle = PTR(data + 0x3a0);
    /* Stock clears this exact slot after returning E to its pool (40ea4884..90). */
    int retired = ROOT->plan.release && !handle;
    if (phase() != DGO2_READING || ROOT->shot.handoff || ROOT->shot.in_sflt ||
        data != ROOT->shot.data || (!retired && handle != ROOT->shot.handle)) {
        unlock(flags);
        return dgo2_original_40ea99c8(step);
    }
    ROOT->shot.in_sflt = 1;
    const struct dgo2_plan *p = &ROOT->plan;
    struct dgo2_status *s = &ROOT->status;
    uintptr_t high = (uintptr_t)p->hcg;
    int fuse = s->profile == 2 && s->pair_ready && !p->release &&
               (__atomic_load_n(&s->tx_seen, __ATOMIC_ACQUIRE) & 15) == 15 &&
               (in_span(high, p->hcg_bytes, 0xa00000000ull, 0xa40000000ull) || image_ram(high, p->hcg_bytes)) &&
               p->width == ROOT->shot.width && p->height == ROOT->shot.height && p->pitch == ROOT->shot.pitch;
    if (fuse) {
        const uint8_t *state = (const uint8_t *)PTR(data + 0x680);
        fuse = !(state[0x28] && state[0x29]);  /* The stock consumer skips a finished step. */
    }
    unlock(flags);
    if (fuse) {
        struct dgo2_plane source = {p->hcg, p->hcg_bytes, p->epoch, p->shot};
        uint64_t start = ticks();
        if (fuse_packed14_dgo(&ROOT->shot.low, &source, p->width, p->height, p->pitch)) {
            uint64_t elapsed = ticks() - start;
            flags = lock();
            s->fusion_ticks = elapsed;
            s->pdaf_rows = (p->height + 6) / 12;
            s->fused_rows = p->height - s->pdaf_rows;
            unlock(flags);
        }
    }
    uint64_t result = dgo2_original_40ea99c8(step);
    flags = lock();
    if (s->profile == 2 && !s->fused_rows)
        s->reason = DGO2_NO_PAIR;
    ROOT->shot.in_sflt = 0;
    ROOT->shot.handoff = 1;
    if (!s->restore_pending)
        ROOT->shot.closed = 1;  /* Stock handed off E before any experiment touched the sensor. */
    complete_and_unlock(flags);
    return result;
}

void dgo2_worker(uint32_t bits)
{
    if (phase() == DGO2_RESTORING) {
        /* The native subscription has one receiving task. Only this callback drains the obligation. */
        uint32_t result = VOL38 == ROOT->plan.volume && ROOT->plan.epoch == ROOT->status.epoch &&
                          ROOT->plan.shot == ROOT->status.shot ? 0 : 2;
        if (!result)
            result = send_command(5, ROOT->shot.stock_ctx, 1);
        if (!result)
            result = send_command(0x26, ROOT->shot.stock_ctx, 1);
        if (!result && ROOT->shot.exposure_dirty)
            result = send_command(9, ROOT->shot.stock_ctx, 1);
        uint64_t flags = lock();
        ROOT->status.last_hal_rc = result;
        if (result) {
            ROOT->status.reason = DGO2_RESTORE_FAILED;
        } else {
            ROOT->status.restore_pending = 0;
            ROOT->status.restores++;
            finish();
        }
        unlock(flags);
    }
    if (bits & ~WAKE) {
        original_40f54398(bits & ~WAKE);
        /* Both callers of 41161720 are in this single worker. On return, stock
         * has published state 2 and retired the one-shot callback at 411617ac. */
        if (phase() == DGO2_READING) {
            uint64_t flags = lock();
            if (ROOT->shot.live_gate == LIVE_CLOSE_SENT) {
                ROOT->shot.live_gate = LIVE_IDLE;
                ROOT->shot.closed = 1;
            }
            complete_and_unlock(flags);
        }
    }
}
