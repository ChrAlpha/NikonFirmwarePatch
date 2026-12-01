#ifndef Z8_DGO2_ABI_H
#define Z8_DGO2_ABI_H

#include <stddef.h>
#include <stdint.h>

#define DGO2_ABI_VERSION 2
#define DGO2_WIDTH 8280u
#define DGO2_HEIGHT 5520u
#define DGO2_PITCH 14496u

enum dgo2_phase { DGO2_PASSIVE, DGO2_CONFIGURED, DGO2_ARMED, DGO2_READING, DGO2_RESTORING, DGO2_COMPLETE };

struct dgo2_status {
    uint8_t magic[8];
    uint16_t version, header_bytes;
    uint32_t total_bytes;
    uint64_t epoch;
    uint16_t control_offset, control_bytes, telemetry_offset, telemetry_bytes;
    uint32_t profile, driver, mode, shot;
    uint32_t phase, reason, owned_units, restore_pending;
    uint32_t restores, tx_seen, fused_rows, pdaf_rows;
    uint64_t fusion_ticks;
    uint32_t last_hal_rc, pair_ready;
};

_Static_assert(sizeof(struct dgo2_status) == 96, "ABI 2 status size");
_Static_assert(offsetof(struct dgo2_status, epoch) == 0x10, "ABI 2 epoch");
_Static_assert(offsetof(struct dgo2_status, profile) == 0x20, "ABI 2 control");
_Static_assert(offsetof(struct dgo2_status, phase) == 0x30, "ABI 2 telemetry");
_Static_assert(offsetof(struct dgo2_status, fusion_ticks) == 0x50, "ABI 2 ticks");

struct dgo2_plane {
    uint8_t *pixels;
    uint64_t bytes, epoch, shot;
};

/* Direct QMP configuration while the VM is stopped. All addresses are guest DRAM. */
struct dgo2_plan {
    uint64_t epoch;
    const uint8_t *volume;
    uint32_t shot, profile;
    uint8_t *hcg;
    uint64_t hcg_bytes;
    uint32_t width, height, pitch, release;
};

enum dgo2_reason { DGO2_NONE, DGO2_SKIP_ISO, DGO2_SKIP_GATE, DGO2_SKIP_MODE, DGO2_ABORTED,
                   DGO2_NO_PAIR, DGO2_RESTORE_FAILED, DGO2_DONE };

struct dgo2_capture {
    struct dgo2_status status;
    struct dgo2_plan plan;
    uint32_t lock;
    struct {
        uintptr_t data, handle, task;
        struct dgo2_plane low;
        const struct packet_scope *scope;
        uint32_t width, height, pitch;
        uint32_t transmitting, closed, handoff, in_sflt, exposure_dirty, live_gate;
        uint64_t stock_ctx[0x1a8 / 8];
    } shot;
};

_Static_assert(offsetof(struct dgo2_capture, plan) == 96, "QMP plan offset");
_Static_assert(sizeof(struct dgo2_plan) == 56, "QMP plan size");
_Static_assert(offsetof(struct dgo2_capture, lock) == 152, "QMP snapshot lock");
_Static_assert(sizeof(struct dgo2_capture) <= 4096, "fixed root page");

int fuse_packed14_dgo(const struct dgo2_plane *lcg, const struct dgo2_plane *hcg,
                      uint64_t width, uint64_t height, uint64_t pitch);
#endif
