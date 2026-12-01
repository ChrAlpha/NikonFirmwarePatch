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
    uint64_t l = low > 1024 ? low - 1024 : 0;
    uint64_t h = high > 1024 ? high - 1024 : 0;
    uint64_t pred = l << 2;
    uint64_t delta = h > pred ? h - pred : pred - h;
    uint64_t tolerance = (pred + 7) >> 3;
    if (tolerance < 64)
        tolerance = 64;
    if (h >= 14847 || delta > tolerance)
        return low;
    /* h below the knee bounds the result to 4736 DN. */
    return 1024 + ((h * 16384 + 32768) >> 16);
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
        for (uint64_t x = 0; x < row_bytes; x += 7) {
            uint64_t lo = load_le(out + x, 7), hi = load_le(in + x, 7), word = 0;
            for (unsigned j = 0; j < 4; ++j) {
                unsigned shift = 14 * j;
                word |= splice((lo >> shift) & 0x3fff, (hi >> shift) & 0x3fff) << shift;
            }
            for (unsigned i = 0; i < 7; ++i)
                out[x + i] = (uint8_t)(word >> (8 * i));
        }
        maintain_row((uintptr_t)out, row_bytes);
        __asm__ volatile("dsb sy" ::: "memory");
    }
    return 1;
}

static const uint8_t magic[8] = {'Z', '8', 'D', 'G', 'O', '2', 0, 0};

void dgo2_reset_capture(struct dgo2_capture *capture, uint64_t *retained_epoch)
{
    struct dgo2_status *status = &capture->status;
    uint64_t epoch = *retained_epoch + 1;
    if (!epoch)
        epoch = 1;  /* Zero names the discovery request. */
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

enum dgo2_result dgo2_validate_request(const uint8_t *p, size_t bytes,
                                        const struct dgo2_status *s, size_t sample_bytes,
                                        size_t sample_written)
{
    if (!p || !s || bytes < 24 || bytes > 40 + 4096 ||
        load_le(p + 8, 2) != DGO2_ABI_VERSION || load_le(p + 12, 4) != bytes)
        return DGO2_BAD_ABI;
    for (unsigned i = 0; i < sizeof(magic); ++i)
        if (p[i] != magic[i])
            return DGO2_BAD_ABI;
    uint64_t op = load_le(p + 10, 2), epoch = load_le(p + 16, 8);
    if (op > DGO2_POKE)
        return DGO2_BAD_ACTION;
    if (!(op == DGO2_STATUS && epoch == 0) && (!epoch || epoch != s->epoch))
        return DGO2_STALE;

    switch (op) {
    case DGO2_STATUS:
    case DGO2_RELEASE:
        return bytes == 24 ? DGO2_OK : DGO2_BAD_ABI;
    case DGO2_CONFIGURE:
    case DGO2_ARM:
        if (bytes != 28)
            return DGO2_BAD_ABI;
        if (op == DGO2_CONFIGURE) {
            uint64_t profile = load_le(p + 24, 4);
            if (profile != 1 && profile != 2)
                return DGO2_RANGE;
            return (s->phase == DGO2_PASSIVE || s->phase == DGO2_CONFIGURED ||
                    s->phase == DGO2_COMPLETE) && !s->restore_pending ? DGO2_OK : DGO2_BUSY;
        }
        uint64_t shot = load_le(p + 24, 4);
        if (!shot)
            return DGO2_RANGE;
        if (shot == s->shot)
            return DGO2_OK;  /* An acknowledgement of an already consumed shot. */
        if (shot != (uint64_t)s->shot + 1)
            return DGO2_RANGE;
        return s->phase == DGO2_CONFIGURED && !s->restore_pending &&
               (s->profile == 1 || (s->profile == 2 && s->pair_ready)) ? DGO2_OK : DGO2_BUSY;
    default:
        break;
    }

    if (bytes < 40)
        return DGO2_BAD_ABI;
    uint64_t region = load_le(p + 24, 4), n = load_le(p + 28, 4), offset = load_le(p + 32, 8);
    if (!n || n > 4096)
        return DGO2_RANGE;
    if (bytes != 40 + (op == DGO2_POKE ? n : 0))
        return DGO2_BAD_ABI;

    if (region == 3) {
        if (n != 4 || (offset & 3) || offset >= 0x1e000)
            return DGO2_RANGE;
        if (op == DGO2_PEEK && (offset == 0x18 || offset == 0x30))
            return DGO2_OK;
        /* The offline unit has no D9A0 lease or registered DMA banks. */
        return DGO2_RANGE;
    }
    if (region != 1 && region != 2)
        return DGO2_RANGE;
    uint64_t extent = region == 1 ? sample_bytes : DGO2_VOLUME_BYTES;
    if (offset > extent || n > extent - offset || (region == 2 && op == DGO2_POKE))
        return DGO2_RANGE;
    if ((region == 1 && s->profile != 2) || (region == 2 && !s->profile))
        return DGO2_BUSY;
    if (op == DGO2_POKE)
        return s->phase == DGO2_CONFIGURED && !s->restore_pending &&
               offset == sample_written ? DGO2_OK : DGO2_BUSY;
    if (region == 1 && (offset > sample_written || n > sample_written - offset))
        return DGO2_RANGE;
    return DGO2_OK;
}

enum dgo2_result dgo2_control(struct dgo2_capture *c, const uint8_t *p, size_t bytes)
{
    struct dgo2_status *s = &c->status;
    enum dgo2_result rc = dgo2_validate_request(p, bytes, s, 0, 0);
    if (rc != DGO2_OK)
        return rc;
    uint64_t op = load_le(p + 10, 2);
    if (op == DGO2_CONFIGURE) {
        s->profile = (uint32_t)load_le(p + 24, 4);
        s->phase = DGO2_CONFIGURED;
        s->pair_ready = 0;
        c->release_requested = 0;
    } else if (op == DGO2_ARM) {
        uint32_t shot = (uint32_t)load_le(p + 24, 4);
        if (shot != s->shot) {
            s->shot = shot;
            s->phase = DGO2_ARMED;
            s->reason = DGO2_NONE;
            s->fused_rows = s->pdaf_rows = s->tx_seen = s->last_hal_rc = 0;
            s->fusion_ticks = 0;
            c->transmitting = c->closed = c->handoff_done = 0;
        }
    } else if (op == DGO2_RELEASE) {
        if (s->phase == DGO2_READING || s->phase == DGO2_RESTORING) {
            c->release_requested = 1;
        } else {
            s->profile = s->pair_ready = 0;
            s->phase = DGO2_PASSIVE;
        }
    } else {
        return DGO2_BAD_ACTION;
    }
    return DGO2_OK;
}

int dgo2_still(struct dgo2_capture *c, uint32_t iso, uint32_t release, uint32_t pool, uint32_t e8)
{
    struct dgo2_status *s = &c->status;
    if (s->phase == DGO2_READING || s->phase == DGO2_RESTORING)
        return 0;
    if (iso != 80)
        s->reason = DGO2_SKIP_ISO;
    else if (s->phase != DGO2_ARMED)
        return 0;
    else if ((release >= 3 && release <= 6) || pool == 2 || pool == 3 || e8)
        s->reason = DGO2_SKIP_GATE;
    else {
        s->phase = DGO2_READING;
        return 1;
    }
    if (s->phase == DGO2_ARMED)
        s->phase = DGO2_CONFIGURED;
    return 0;
}

static int current_shot(const struct dgo2_status *s, uint64_t epoch, uint32_t shot)
{
    return s->epoch == epoch && s->shot == shot && shot != 0;
}

static void finish_capture(struct dgo2_capture *c)
{
    c->status.reason = c->release_requested ? DGO2_ABORTED : DGO2_DONE;
    c->status.phase = c->release_requested ? DGO2_PASSIVE : DGO2_COMPLETE;
    c->status.pair_ready = 0;
    if (c->release_requested)
        c->status.profile = 0;
}

/* Serialized completion events. Return 1 when a restore may be serviced, independently of new TX. */
int dgo2_observe(struct dgo2_capture *c, uint64_t epoch, uint32_t shot, enum dgo2_event event)
{
    struct dgo2_status *s = &c->status;
    if (s->phase != DGO2_READING || !current_shot(s, epoch, shot))
        return 0;
    switch (event) {
    case DGO2_TX_BEGIN:
        if (c->release_requested || c->closed)
            return 0;
        c->transmitting = s->restore_pending = 1;
        break;
    case DGO2_TX_END:
        c->transmitting = 0;
        break;
    case DGO2_READOUT_CLOSED:
        c->closed = 1;
        break;
    case DGO2_HANDOFF_DONE:
        c->handoff_done = 1;
        break;
    case DGO2_ABORT_QUIESCENT:
        c->closed = c->handoff_done = c->release_requested = 1;
        break;
    default:
        return 0;
    }
    if (!c->closed || !c->handoff_done || c->transmitting)
        return 0;
    if (s->restore_pending || s->owned_units) {
        s->phase = DGO2_RESTORING;
        return 1;
    }
    finish_capture(c);
    return 0;
}

int dgo2_restored(struct dgo2_capture *c, uint64_t epoch, uint32_t shot, uint32_t result, uint32_t stopped)
{
    struct dgo2_status *s = &c->status;
    if (s->phase != DGO2_RESTORING || !current_shot(s, epoch, shot))
        return 0;
    s->owned_units &= ~stopped;
    s->last_hal_rc = result;
    if (result || s->owned_units) {
        s->reason = DGO2_RESTORE_FAILED;
        return 0;
    }
    s->restores += s->restore_pending;
    s->restore_pending = 0;
    finish_capture(c);
    return 1;
}

uint32_t dgo2_record_start(struct dgo2_capture *c, uint64_t epoch, uint32_t shot,
                           uint32_t requested, uint32_t exclusive, uint32_t started)
{
    if (current_shot(&c->status, epoch, shot) && c->status.phase == DGO2_READING &&
        !c->closed && !c->release_requested)
        c->status.owned_units |= requested & exclusive & started & 0x8000;
    return c->status.owned_units;
}

static int valid_list(const uint8_t *data, const uint8_t *lengths, size_t packets, size_t extent)
{
    size_t offset = 0;
    for (size_t i = 0; i < packets; ++i) {
        size_t n = load_le(lengths + i * 2, 2);
        if (n < 4 || n > extent - offset || data[offset] != 0x81)
            return 0;
        offset += n;
    }
    return offset == extent && load_le(lengths + packets * 2, 2) == 0;
}

int dgo2_donor_views(const uint8_t *volume, size_t bytes, const uint8_t **cmd5, const uint8_t **cmd26)
{
    if (!volume || bytes != DGO2_VOLUME_BYTES || !cmd5 || !cmd26)
        return 0;
    const uint8_t *five = volume + 0xe5810 + 11 * 432;
    const uint8_t *mode = volume + 0xed140 + 11 * 512;
    if (!valid_list(five, volume + 0xe79d0, 14, 88) || !valid_list(mode, volume + 0xeef40, 90, 489))
        return 0;
    *cmd5 = five;
    *cmd26 = mode;
    return 1;
}
