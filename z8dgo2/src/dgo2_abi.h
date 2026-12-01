#ifndef Z8_DGO2_ABI_H
#define Z8_DGO2_ABI_H

#include <stddef.h>
#include <stdint.h>

#define DGO2_ABI_VERSION 2
#define DGO2_VOLUME_BYTES 0xf2000u
#define DGO2_WIDTH 8280u
#define DGO2_HEIGHT 5520u
#define DGO2_PITCH 14496u

enum dgo2_action { DGO2_STATUS, DGO2_CONFIGURE, DGO2_ARM, DGO2_RELEASE, DGO2_PEEK, DGO2_POKE };
enum dgo2_result { DGO2_OK, DGO2_BAD_ABI, DGO2_STALE, DGO2_BUSY, DGO2_RANGE, DGO2_BAD_ACTION, DGO2_HAL_ERROR };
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

struct dgo2_capture {
    struct dgo2_status status;
    uint32_t transmitting, closed, handoff_done, release_requested;
};

/* Events supplied by the experiment, never accepted as wire opcodes. */
enum dgo2_event { DGO2_TX_BEGIN, DGO2_TX_END, DGO2_READOUT_CLOSED, DGO2_HANDOFF_DONE, DGO2_ABORT_QUIESCENT };
enum dgo2_reason { DGO2_NONE, DGO2_SKIP_ISO, DGO2_SKIP_GATE, DGO2_SKIP_MODE, DGO2_ABORTED,
                   DGO2_NO_PAIR, DGO2_RESTORE_FAILED, DGO2_DONE };

/* The caller owns both complete buffers for the duration of the call. */
int fuse_packed14_dgo(const struct dgo2_plane *lcg, const struct dgo2_plane *hcg,
                      uint64_t width, uint64_t height, uint64_t pitch);
void dgo2_reset_capture(struct dgo2_capture *capture, uint64_t *retained_epoch);

/* Validate a serialized request against a snapshot. Never dereference a region. */
enum dgo2_result dgo2_validate_request(const uint8_t *request, size_t bytes,
                                        const struct dgo2_status *status, size_t sample_bytes,
                                        size_t sample_written);
enum dgo2_result dgo2_control(struct dgo2_capture *capture, const uint8_t *request, size_t bytes);
int dgo2_still(struct dgo2_capture *capture, uint32_t iso, uint32_t release, uint32_t pool, uint32_t metadata_e8);
int dgo2_observe(struct dgo2_capture *capture, uint64_t epoch, uint32_t shot, enum dgo2_event event);
int dgo2_restored(struct dgo2_capture *capture, uint64_t epoch, uint32_t shot, uint32_t result, uint32_t stopped);
uint32_t dgo2_record_start(struct dgo2_capture *capture, uint64_t epoch, uint32_t shot,
                           uint32_t requested, uint32_t exclusive, uint32_t started);
int dgo2_donor_views(const uint8_t *volume, size_t bytes, const uint8_t **cmd5, const uint8_t **cmd26);

#endif
