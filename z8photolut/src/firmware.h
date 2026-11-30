/* SPDX-License-Identifier: GPL-3.0-or-later */
#ifndef Z8_PHOTO_LUT_FIRMWARE_H
#define Z8_PHOTO_LUT_FIRMWARE_H
#include "lut.h"
#include "metadata.h"
/* Group region 0x40b50000..0x40b6e000 (z8photolut/patcher.py): code, option
 * page, menu text blocks, then the zero private state and develop pages. The
 * text loader copies the region to RAM at 0xa0f800000 + (VA - 0x40200000),
 * writable there. The *_ADDRESS literals are also hooks.S constants (unit.c). */
#define Z8_ALIAS_ADDRESS 0x9cf600000
#define Z8_DEVELOP_ADDRESS 0x40b6c000
#define Z8_ALIAS ((uint64_t)Z8_ALIAS_ADDRESS)
#define Z8_STATE_VA (UINT64_C(0x40b6b000)+Z8_ALIAS)
#define Z8_DEVELOP_VA ((uint64_t)Z8_DEVELOP_ADDRESS+Z8_ALIAS)
#define Z8_STATE_MAGIC UINT64_C(0x32545354554c385a)
#define Z8_PREPARE_MAGIC (Z8_STATE_MAGIC|UINT64_C(1))
#define Z8_OPTION_FIRST 0x35b5u
#define Z8_MENU_ITEM 0x2caau
#define Z8_MENU_STATE 0xf8u       /* otherwise unreachable photo-menu state holding the option page */
#define Z8_LABELS 12u             /* strings Z8_STRING_FIRST+0..11: title, help, Off, load row, 8 looks */
#define Z8_STRING_FIRST 3251u     /* z8patch/shared.py PRIVATE_IDS; +12 is the table end mark */
/* Native photo folder name is a six-byte blob at group6+0 of each of the
 * five 0x2e0-byte photo-bank blobs (current, A..D). Its two alignment bytes
 * are descriptor-unowned and persisted with the blob. The first (+6) is
 * still-photo-tools' JPEG/HEIF choice (z8heif F5 byte, 0 or 1); the second
 * (+7) says whether the bank record below is authoritative
 * (Z8_OWNED_RECORDED) or never written (0). Firmware up to abe1a72 kept its
 * library tag at +7 (1..255, 0 for the built-in library) and its selection
 * at +6 (Z8_LEGACY_CHOICE); such a camera is migrated once, and only then
 * does this group write +6, clearing it. */
#define Z8_OWNED_MARKER UINT64_C(0xa03d482bb)
#define Z8_LEGACY_CHOICE UINT64_C(0xa03d482ba)
#define Z8_BANK_STRIDE 0x2e0u
#define Z8_BANK_COPIES 5u
#define Z8_OWNED_RECORDED 0xffu
/* Native photo tone mode, 0 = SDR (calculation cache 0xa03b98570 +0xa8, which
 * z8heif f2_sdr_plain also reads); HLG records HEIF and shows HLG live view. */
#define Z8_PHOTO_TONE UINT64_C(0xa03b98618)
#define Z8_TONE_SDR 0u
#define Z8_BANKS 4u
#define Z8_BANK_INDEX UINT64_C(0xa03d48164)      /* native selected photo bank 0..3 */
#define Z8_SETTINGS_LOADED UINT64_C(0xa03bddcc8) /* byte: native section-15 restore succeeded */
/* Fixed settings blob 16 (group 0x31): its mirrored region also stores the
 * bank record right after the stock bytes in the same mirrored region commit. */
#define Z8_BLOB_SECTION 0x10u
#define Z8_BLOB_GROUP 0x31u
#define Z8_BLOB UINT64_C(0xa03dabdc0)
#define Z8_BLOB_BYTES 0xcdb0u
#define Z8_PREVIEW_SLOTS 8u
/* Language tables hold start offsets only; a string ends where the next
 * begins. Three packed UTF-16 blocks (English for every other language,
 * Simplified and Traditional Chinese) each hold strings Z8_STRING_FIRST+0..11
 * contiguously: title, help, Off, card-load row, eight looks (+12 = end).
 * Blocks and tables are rewritten through the RAM alias Z8_ALIAS. */
#define Z8_TEXT_BLOCKS_VA UINT64_C(0x40b69000)
#define Z8_TEXT_BLOCK_BYTES 0x800u
#define Z8_LANGUAGES 36u
#define Z8_LANGUAGE_DIRECTORY UINT64_C(0x4327c5a0)
#define Z8_LANGUAGE_BLOBS UINT64_C(0x439daf58)
/* Option rows: 0 Off, 1 Load LUTs from card, 2.. looks 1..8. Unused look
 * rows are hidden, and only ever at the end, so a visible position is always
 * the row index whether or not the native list compacts hidden rows. */
#define Z8_LOAD_ROW 1u
#define Z8_ROWS (2u+Z8_LUT_MAX_LOOKS)
static inline uint32_t z8_row_of(uint32_t selection) { return selection?selection+1:0; }

typedef struct {
    uint32_t state,choice;
    uint64_t allocation,y,uv;
    uint32_t capacity,width,height,y_stride,uv_stride,uv_divisor;
    uint32_t serial,original_cookie;
    uint64_t original_y,source_y;
    uint32_t channel,epoch;
    uint64_t apply_sequence;
    uint32_t flags,reserved;
    uint8_t request[0x98];
} Z8PreviewSlot;

typedef struct {
    uint64_t completed,produced,copy_races,rejected,pool_busy,allocation_failed;
    uint64_t enqueued,skipped,submitted,retired,stale_callbacks,pixels;
    uint64_t started,finished;
    uint32_t producer_lock,serial,allocated_bytes,error;
    uint64_t worker;
    uint32_t worker_id,worker_started,worker_error,power_paused;
    uint64_t cache;
    uint32_t cache_choice,cache_builds;
    uint64_t cache_resource,cache_allocations,cache_releases,cancelled;
    uint32_t paused,cache_busy,mode_epoch,mode_entries;
    uint64_t applies;
    uint32_t display_epoch,last_reset_channel;
    uint64_t queue_resets,orphaned,orphan_reclaimed;
    Z8PreviewSlot slots[Z8_PREVIEW_SLOTS];
} Z8Preview;

#define Z8_JPEG_JOBS 8u

/* One JPEG copy/LUT request handed from its native encoder task to the
 * photo LUT JPEG worker. The requester retains job ownership throughout. */
typedef struct {
    uint32_t state,error;
    uint64_t sequence;
    uint64_t source_y,source_uv;
    Z8Surface surface;
    Z8Look look;
} Z8JpegJob;

typedef struct {
    uint64_t worker;                    /* retained task block and wake event */
    uint32_t worker_id,worker_state;
    uint32_t event_ready,alive;
    uint32_t submit_lock,queue_peak;
    uint64_t sequence,submitted,completed,start_failures,waits;
    Z8JpegJob jobs[Z8_JPEG_JOBS];
} Z8JpegWorker;

/* The card library published in RAM (restored automatically at boot or
 * loaded from the menu). The firmware itself carries no looks. */
typedef struct {
    uint64_t active;                    /* card bundle; 0 = none; published by the card worker */
    uint32_t readers,publishing;        /* counted guard of the global library */
    uint32_t request,result;            /* explicit Load request / worker result serials */
    uint32_t status,detail,loaded;      /* last explicit Load result */
    uint32_t retry_now;                 /* menu visit: retry a missing look at once */
    uint32_t unload;                    /* whole reset: back to no library */
    uint64_t worker;                    /* task block and wake event */
    uint32_t worker_id,worker_state,event_ready,show_result;
    uint32_t attempts,publications,refusals;
} Z8CardLibrary;

enum { Z8_XMP_NOT_READY,Z8_XMP_NOT_JPEG,Z8_XMP_HEADER,Z8_XMP_BRANCH,Z8_XMP_LEASE,Z8_XMP_OFF,
       Z8_XMP_PACKET,Z8_XMP_NOT_APPLIED,Z8_XMP_GATES };

/* Desired look of one photo bank: Off, a full transform identity, or
 * unresolved (identity not known: never fabricated, never shown as Off). */
enum { Z8_DESIRED_OFF,Z8_DESIRED_LOOK,Z8_DESIRED_UNRESOLVED };
#define Z8_PENDING_LIBRARY 0x10u
typedef struct {
    uint8_t kind,reserved[3];
    uint8_t id[32];
} Z8BankSlot;
#define Z8_RECORD_MAGIC 0x4b42385au     /* "Z8BK" */
/* Which library the configuration uses: none, or the card's Z8LUTLIB.BIN
 * (restored at every start, also while every bank is Off). */
enum { Z8_LIBRARY_NONE,Z8_LIBRARY_CARD };
typedef struct {
    uint32_t magic;
    uint16_t version,bytes;
    uint32_t library,reserved;
    Z8BankSlot banks[Z8_BANKS];
    uint8_t sha256[32];                 /* over the bytes above */
} Z8BankRecord;

/* Where the record came from this boot (observability and tests). UNREAD:
 * the stored region could not be read, so nothing is known and nothing is
 * stored until an actual read succeeds. */
enum { Z8_SOURCE_NONE,Z8_SOURCE_STORED,Z8_SOURCE_FRESH,Z8_SOURCE_MIGRATED,Z8_SOURCE_LOST,
       Z8_SOURCE_DEFAULTS,Z8_SOURCE_RETAINED,Z8_SOURCE_UNREAD };
/* Private tail observation: LOST is a region without a readable native
 * commit; UNREAD is a deferred scratch read (no memory). SKIPPED deliberately
 * uses a validated retained warm record instead of rereading its tail. The
 * native live prefix is loaded independently before private bootstrap. */
enum { Z8_BLOB_PENDING,Z8_BLOB_VALID,Z8_BLOB_ABSENT,Z8_BLOB_CORRUPT,Z8_BLOB_LOST,Z8_BLOB_UNREAD,
       Z8_BLOB_SKIPPED };
/* Card library restore, as shown for a bank whose look is not published. */
enum { Z8_RESTORE_WAITING,Z8_RESTORE_READING,Z8_RESTORE_DONE };
/* What the camera does for the selected bank (last evaluated). */
enum { Z8_EFFECTIVE_OFF,Z8_EFFECTIVE_APPLIED,Z8_EFFECTIVE_RESTORING,Z8_EFFECTIVE_UNAVAILABLE,
       Z8_EFFECTIVE_UNRESOLVED };

typedef struct {
    Z8BankRecord record;                /* desired looks once ready */
    Z8BankSlot pending[Z8_BANKS];       /* changes made before a stored record could be read */
    uint32_t sequence,writer;           /* sequence odd while written; one writer at a time */
    uint32_t ready,authoritative;       /* ready: usable; authoritative: from an actual read, may be stored */
    uint32_t source,blob,pending_mask;  /* pending_mask: bit per bank, Z8_PENDING_LIBRARY */
    uint32_t pending_library;
    uint32_t settings_restored,defaults,retained;
    uint32_t library_generation,restore,reason,detail,retries;
    uint32_t commits,late_reads,blob_writes,blob_reads,refused_writes,alloc_retries;
    uint32_t effective;                 /* Z8_EFFECTIVE_* of the selected bank, last evaluated */
    uint32_t refused_forecasts,refused_allocations;   /* captures withheld: look not applied */
    uint32_t pending_sources;           /* nibble per destination: original unread bank + 1, or zero */
    uint32_t cancelled_request;         /* whole reset cancels explicit imports through this serial */
    uint32_t deferred_save;             /* native save event held until startup tail is decided */
    uint32_t text_key[2];               /* menu text last written: packed status, library generation */
} Z8Persist;

typedef struct {
    uint64_t magic;
    uint32_t version, bytes, choice, strength, ready, error;
    uint64_t boots, jpeg_calls, jpeg_applied, jpeg_pixels, jpeg_rejected;
    uint64_t jpeg_started, jpeg_finished;
    uint32_t jpeg_choice, jpeg_error, width, height;
    uint64_t y, uv;
    Z8Preview preview;
    /* Diagnostic count; native image-job ownership controls JPEG lifetime. */
    uint32_t jpeg_busy,cache_cleanup_lock;
    uint64_t jpeg_previews_applied,jpeg_preview_pixels,jpeg_preview_rejected;
    uint32_t jpeg_preview_error,reserved;
    Z8JpegWorker jpeg;
    Z8CardLibrary card;
    uint64_t xmp_appended,xmp_refused;   /* provenance written / refused by the helper */
    uint32_t xmp_error,xmp_calls;
    /* Observability only (never consulted): why a JPEG packet was left
     * native, per Z8_XMP_* gate, and the last addresses the hook received. */
    uint32_t xmp_skipped[Z8_XMP_GATES];
    uint64_t xmp_last_header,xmp_last_packet;
    uint32_t xmp_last_kind,xmp_last_file,xmp_last_class,xmp_last_lease;  /* lease: jpeg_lease result, ~0 unread */
    uint64_t xmp_last_graph;
    uint32_t xmp_last_choice,xmp_last_applied;
    Z8Persist persist;
} Z8LutState;

#define Z8_STATE ((volatile Z8LutState *)(uintptr_t)Z8_STATE_VA)

/* Log looks through the native colour builds (z8photolut/patcher.py DEVELOP
 * pages). The colour-chain hooks (hooks.S) serve provider lane 0 to the still
 * develop and lane 1 to live view, each only to the build whose context the
 * lane names; every other build continues to the site's previous owner. This runtime fills a lane around the native builds
 * of its pipeline (BL wrappers at 0x41053c50/0x41053da0 for the still develop,
 * 0x41052c14/0x41052e04 for live view) when the selected look is an available
 * isp+residual look, and live view only in photo modes; every other build
 * keeps its native or movie Log tables. Each lane copies the look's tables
 * into its own slot first, so a library publication can never free what a
 * build reads, and the lanes are independent of each other. served_id names
 * the look of the lane's last M1/M2 build (zero: native): the JPEG path
 * applies a residual only to a still develop of its own look, and live view
 * only to frames after served live builds. */
typedef struct {
    uint64_t ctx_m,ctx_c;               /* M1/M2 and curve build contexts being served; 0 = none */
    uint64_t rgb,nlg,m2,m1,cpxs;        /* table pointers; 0 keeps the native table */
} Z8ColourProvider;
/* Field offsets the colour-chain hooks read (hooks.S constants, unit.c). */
#define Z8_PROVIDER_CTX_M 0x00
#define Z8_PROVIDER_CTX_C 0x08
#define Z8_PROVIDER_RGB 0x10
#define Z8_PROVIDER_NLG 0x18
#define Z8_PROVIDER_M2 0x20
#define Z8_PROVIDER_M1 0x28
#define Z8_PROVIDER_CPXS 0x30
#define Z8_PROVIDER_BYTES 0x38
enum { Z8_LANE_STILL,Z8_LANE_LIVE,Z8_LANES };
typedef struct {
    uint32_t served_sequence;           /* odd while served_choice, streak and served_id change */
    uint32_t served_choice;             /* 1-based look position of the last M1/M2 build; 0: native */
    uint32_t streak;                    /* consecutive M1/M2 builds served with served_id */
    uint32_t mode;                      /* live view: native live-view mode at the last M1/M2 build */
    uint8_t served_id[32];
    uint64_t settings,context,record;   /* S and context of the served M1/M2 build, R of the served curve build */
    uint32_t saved_tone,saved_curve_tone;   /* S+0xbc and R+0x31 around the served builds */
    uint64_t m_builds,curve_builds,served_m,served_curve,refused,ineligible;  /* ineligible: other live mode or tone */
} Z8DevelopLane;
typedef struct {
    /* Saved native Picture Control / ADL / colour-space fields of S (M1/M2
     * build) and 0x86-byte R snapshots (M1/M2 two-pass wrapper and curve
     * build). 0x411135f4 packs both direct S fields (+0x00..0x01 raw ISO, +0x02 ADL,
     * +0x03..0x04 PC sliders, +0x05..0x2d Flexible Color, +0x2e..0x2f camera words,
     * +0x30..0x36 colour space/tone/ADL/exposure shift/curves, +0x3e..0x57 PC
     * controls & ISO index) and
     * builder-computed ctx_m fields (+0x5a..0x71 Auto/Flexible PC weights,
     * +0x72 tone/curve selector from 0x41115c54/0x41122ca0, +0x73..0x74 live
     * e5/d7 or still e7 selector from 0x4112151c, +0x75..0x77 ISO/6 quotients
     * from 0x41121644, +0x7a..0x7c sharpening enable/curve selector from
     * 0x4112ba58, +0x7e..0x85 local-contrast/ADL weights from 0x4112bedc).
     * Pass 1 captures genuine native_r (and native still M debug bytes); Pass 2
     * captures genuine nlog_r, then restores S and native_r verbatim. */
    uint64_t saved_m_aux,saved_m_dbg;   /* still_m x2 and its +0x38 debug pointer masked in Pass 2 */
    uint64_t live_view,curve_msg;       /* live-view object and 0x40e93724 message on live curve */
    uint64_t curve_params;              /* live curve parameters block when +0x28/+0x2c are overridden */
    uint32_t s_raw_pc[26];              /* S+0x0c..S+0x73: raw PC, sliders, Flexible Color (0x410550d4 -> 0x41114228/0x41114260) */
    uint32_t s_wb_estimate;             /* still S+0x04..0x07: the AWB analysis's R/B pair (msg+0x5708 wb[2..3]) */
    uint32_t s_subject_offsets;         /* still S+0x15c..0x15f: subject analysis offsets (settings+0x19f8 -> raw+0xc4) */
    uint64_t curve_offsets;             /* still curve parameters+0x10 while the served build reads zero offsets */
    uint32_t s_adl_span[12];            /* S+0x88..S+0xb7: ADL span, colour-space aux, ADL mode */
    uint32_t s_color_space_d0,s_style,s_style_aux;
    uint32_t saved_phase;
    uint16_t s_tone_pedestal[2];        /* S+0xf6, S+0xfc: SDR/N-Log pedestal words (0x411291d8..f4) */
    uint16_t s_auto_amt,s_contrast,s_creative_amt;
    uint8_t s_custom_curve,s_custom_rgb_curve;
    uint8_t s_flags[15];                /* S+0x10a..S+0x118 */
    uint8_t s_sharp[3];                 /* S+0x12c..S+0x12e: sharpening, mid-range, clarity */
    uint8_t s_sat,s_bright,s_mono_sat;
    uint8_t s_pc_tone[2];               /* S+0x131..S+0x132: highlight/shadow PC axes */
    uint8_t s_iso_idx,s_adl_flag,s_adl_idx;
    uint8_t native_r[0x86];             /* genuine 0x86-byte native SDR R from M Pass 1 */
    uint8_t nlog_r[0x86];               /* genuine 0x86-byte N-Log R from M Pass 2 */
    uint8_t r_saved[0x86];              /* 0x86-byte entry R snapshot around curve build */
    /* Live-view curve cache invalidation: 0x4111a4cc and 0x4111dd6c skip
     * rebuilding R2yLut1/NLG/Cpxs when [parameters+0x28] == 0, and 0x4111c730
     * runs only 1 of 4 time-sliced sub-builders when [parameters+0x2c] is 1..4.
     * Force +0x28=1 and +0x2c=0 whenever the live look identity changes. */
    uint8_t curve_id[32];
    uint8_t curve_active,rebuild_overridden,saved_rebuild,has_native_r,has_nlog_r;
} Z8DevelopSaved;
typedef struct {
    Z8ColourProvider provider[Z8_LANES];
    uint8_t reserved0[0x10];
    Z8DevelopLane lanes[Z8_LANES];
    uint8_t reserved1[0x80];
    Z8IspTables tables[Z8_LANES];       /* each lane's copy of its served look's tables */
    Z8DevelopSaved saved[Z8_LANES];
    int16_t zero_curve_offsets[34];     /* what a served still curve reads at parameters+0x10 */
} Z8Develop;
#define Z8_DEVELOP ((volatile Z8Develop *)(uintptr_t)Z8_DEVELOP_VA)
#define Z8_SETTINGS_TONE 0xbcu          /* S+0xbc: 1 selects the native N-Log M1 row, M2 row and, packed, the tone */
#define Z8_SETTINGS_BYTES 0x160u        /* S span touched during a served M1/M2 build (through S+0x15f) */
#define Z8_RECORD_TONE 0x31u            /* R+0x31: the tone of the curve build (Log RGB curve, NLG, Cpxs arms) */
#define Z8_RECORD_BYTES 0x86u           /* full native R span packed by 0x411135f4 and copied by 0x41113e5c */
#define Z8_BUILD_RECORD 0xb8u           /* M1/M2 build context +0xb8: the record R it packs S into */
#define Z8_CURVE_REBUILD 0x28u          /* curve parameters +0x28: force-rebuild byte copied to [ctx+0x29] */
#define Z8_CURVE_PHASE 0x2cu            /* curve parameters +0x2c: sub-builder slice 1..4 (0 = run all 4) */
/* Native live-view modes whose live build takes photo settings (0x40e9361c: mask 0xa40 -> 0x4105e5d8);
 * 7, 8 and 10 take movie settings (0x4105dfcc). */
#define Z8_PHOTO_LIVE_MODES ((1u<<6)|(1u<<9)|(1u<<11))
/* Live frames receive a Log look's residual once this many consecutive live
 * builds were served with its tables: frames already in the pipeline were
 * developed with the previous ones. */
#define Z8_LIVE_SETTLED 2u
uint32_t z8_photo_lut_still_m_begin(uint64_t parameters);
void z8_photo_lut_still_m_pass2(uint64_t aux);
void z8_photo_lut_still_m_end(uint64_t parameters,uint32_t served);
uint32_t z8_photo_lut_still_curve_begin(uint64_t parameters);
void z8_photo_lut_still_curve_end(uint64_t parameters,uint32_t served);
void z8_photo_lut_still_curve_makernote(uint64_t out_ptr,uint32_t served);
uint32_t z8_photo_lut_live_m_begin(uint64_t parameters,uint64_t caller);
void z8_photo_lut_live_m_pass2(void);
void z8_photo_lut_live_m_end(uint64_t parameters,uint32_t served);
uint32_t z8_photo_lut_live_curve_begin(uint64_t parameters);
uint32_t z8_photo_lut_live_curve_view_begin(uint64_t parameters,uint64_t caller_sp);
void z8_photo_lut_live_curve_end(uint64_t parameters,uint32_t served);
_Static_assert(offsetof(Z8ColourProvider,ctx_m)==Z8_PROVIDER_CTX_M && offsetof(Z8ColourProvider,ctx_c)==Z8_PROVIDER_CTX_C &&
               offsetof(Z8ColourProvider,rgb)==Z8_PROVIDER_RGB && offsetof(Z8ColourProvider,nlg)==Z8_PROVIDER_NLG &&
               offsetof(Z8ColourProvider,m2)==Z8_PROVIDER_M2 && offsetof(Z8ColourProvider,m1)==Z8_PROVIDER_M1 &&
               offsetof(Z8ColourProvider,cpxs)==Z8_PROVIDER_CPXS && sizeof(Z8ColourProvider)==Z8_PROVIDER_BYTES &&
               offsetof(Z8Develop,provider)==0, "colour-chain hook ABI");
_Static_assert(sizeof(Z8ColourProvider)==0x38 && offsetof(Z8Develop,lanes)==0x80 && sizeof(Z8DevelopLane)==0x80 &&
               offsetof(Z8DevelopLane,served_id)==0x10 && offsetof(Z8DevelopLane,m_builds)==0x50 &&
               offsetof(Z8Develop,tables)==0x200 && sizeof(Z8Develop)<=0x2000, "develop pages ABI");
void z8_photo_lut_boot(void);
uint64_t z8_photo_lut_output_alloc(uint32_t frame,uint32_t pool,uint32_t bytes,uint64_t configuration);
uint32_t z8_photo_lut_output_budget(uint64_t settings,uint64_t format,uint32_t special);
unsigned z8_photo_lut_jpeg(uint32_t channel,uint64_t parameters);
unsigned z8_photo_lut_medium(uint32_t,uint64_t,uint64_t,uint64_t);
unsigned z8_photo_lut_small(uint32_t,uint64_t,uint64_t,uint64_t);
unsigned z8_photo_lut_thumbnail(uint32_t,uint64_t);
unsigned z8_photo_lut_file_graph(uint32_t,uint64_t,uint64_t,uint64_t,uint64_t);
uint32_t z8_photo_lut_xmp(uint32_t kind,uint32_t file,uint64_t settings,uint32_t size,uint64_t packet,uint64_t header);
void z8_photo_lut_frame(const uint64_t *saved);
unsigned z8_photo_lut_queue(uint64_t *saved);
void z8_photo_lut_mode_enter(void);
void z8_photo_lut_mode_exit(void);
void z8_photo_lut_queue_reset(const uint64_t *);
void z8_photo_lut_queue_construct(const uint64_t *);
void z8_photo_lut_will_apply(const uint64_t *);
void z8_photo_lut_applied(const uint64_t *);
void z8_photo_lut_shutdown(const uint64_t *);
void z8_photo_lut_power_cancel(void);
void z8_photo_lut_bank_reset_result(const uint64_t *);
int z8_photo_lut_menu_entry(void *page);
int z8_photo_lut_menu_ok(void *request);
uint32_t z8_photo_lut_text_font(uint32_t language,uint32_t id,const volatile uint16_t *text,uint32_t bytes);
void z8_photo_lut_row_refresh(void *page);
int z8_photo_lut_bank_copy(uint32_t,uint32_t,const uint32_t *,uint32_t);
uint32_t z8_photo_lut_settings_wait(void *,uint32_t,uint32_t *);
uint32_t z8_photo_lut_settings_restored(uint64_t,uint64_t,uint64_t,uint64_t,uint64_t);
void z8_photo_lut_defaults(void);
void z8_photo_lut_restore_defaults(void);
uint32_t z8_photo_lut_blob_write(uint32_t section,uint64_t buffer,uint32_t bytes);
_Static_assert(offsetof(Z8LutState,preview)==120,"telemetry prefix ABI");
_Static_assert(sizeof(Z8PreviewSlot)==256,"preview slot ABI");
_Static_assert(sizeof(Z8JpegJob)==112,"JPEG job ABI");
_Static_assert(offsetof(Z8JpegWorker,jobs)==72,"JPEG worker ABI");
_Static_assert(sizeof(Z8CardLibrary)==88,"card library ABI");
_Static_assert(sizeof(Z8BankRecord)==0xc0,"bank record ABI");
_Static_assert(sizeof(Z8LutState)<=4096,"private runtime region");
#endif
