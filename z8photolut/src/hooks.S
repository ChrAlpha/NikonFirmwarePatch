/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Included by unit.c. Native continuations are named original_<address>; the
 * linker resolves them to that absolute address. */
.section .text.entry,"ax",%progbits
.balign 4
.macro save_registers
    sub sp, sp, #256
    stp x0, x1, [sp, #0]
    stp x2, x3, [sp, #16]
    stp x4, x5, [sp, #32]
    stp x6, x7, [sp, #48]
    stp x8, x9, [sp, #64]
    stp x10, x11, [sp, #80]
    stp x12, x13, [sp, #96]
    stp x14, x15, [sp, #112]
    stp x16, x17, [sp, #128]
    stp x18, x19, [sp, #144]
    stp x20, x21, [sp, #160]
    stp x22, x23, [sp, #176]
    stp x24, x25, [sp, #192]
    stp x26, x27, [sp, #208]
    stp x28, x29, [sp, #224]
    str x30, [sp, #240]
    mrs x9, nzcv
    str x9, [sp, #248]
.endm
.macro restore_registers
    ldr x9, [sp, #248]
    msr nzcv, x9
    ldp x0, x1, [sp, #0]
    ldp x2, x3, [sp, #16]
    ldp x4, x5, [sp, #32]
    ldp x6, x7, [sp, #48]
    ldp x8, x9, [sp, #64]
    ldp x10, x11, [sp, #80]
    ldp x12, x13, [sp, #96]
    ldp x14, x15, [sp, #112]
    ldp x16, x17, [sp, #128]
    ldp x18, x19, [sp, #144]
    ldp x20, x21, [sp, #160]
    ldp x22, x23, [sp, #176]
    ldp x24, x25, [sp, #192]
    ldp x26, x27, [sp, #208]
    ldp x28, x29, [sp, #224]
    ldr x30, [sp, #240]
    add sp, sp, #256
.endm
.macro invoke target, registers=0
    save_registers
    .if \registers
    mov x0, sp
    .endif
    bl \target
    restore_registers
.endm
.global z8_photo_lut_jpeg_entry
.type z8_photo_lut_jpeg_entry,%function
z8_photo_lut_jpeg_entry:
    b z8_photo_lut_jpeg
.size z8_photo_lut_jpeg_entry, .-z8_photo_lut_jpeg_entry
.global z8_photo_lut_output_alloc_entry
.type z8_photo_lut_output_alloc_entry,%function
z8_photo_lut_output_alloc_entry:
    /* The native output constructor retains this capture's settings in x19. */
    mov x3, x19
    b z8_photo_lut_output_alloc
.size z8_photo_lut_output_alloc_entry, .-z8_photo_lut_output_alloc_entry
.macro jpeg_preview_entry name
.global z8_photo_lut_\name\()_entry
.type z8_photo_lut_\name\()_entry,%function
z8_photo_lut_\name\()_entry:
    mov x2, x21
    mov x3, x22
    b z8_photo_lut_\name
.size z8_photo_lut_\name\()_entry, .-z8_photo_lut_\name\()_entry
.endm
jpeg_preview_entry medium
jpeg_preview_entry small
/* Both native JPEG APP1 XMP composer calls (0x406c35c4, 0x406c40ec) keep
 * the per-file header context in x19; pass it as the sixth argument. */
.global z8_photo_lut_xmp_entry
.type z8_photo_lut_xmp_entry,%function
z8_photo_lut_xmp_entry:
    mov x5, x19
    b z8_photo_lut_xmp
.size z8_photo_lut_xmp_entry, .-z8_photo_lut_xmp_entry
/* Replaces `bl 0x4032e19c` at 0x4032b748 in the kind-2 glyph builder; the
 * label text (x8) and its byte length (w9) are live there. */
.global z8_photo_lut_text_font_entry
.type z8_photo_lut_text_font_entry,%function
z8_photo_lut_text_font_entry:
    mov x2, x8
    mov w3, w9
    b z8_photo_lut_text_font
.size z8_photo_lut_text_font_entry, .-z8_photo_lut_text_font_entry
.global z8_photo_lut_boot_entry
.type z8_photo_lut_boot_entry,%function
z8_photo_lut_boot_entry:
    invoke z8_photo_lut_boot
    mov x19, #0xcfa4
    b original_41184df4
.size z8_photo_lut_boot_entry, .-z8_photo_lut_boot_entry

.global z8_photo_lut_frame_entry
.type z8_photo_lut_frame_entry,%function
z8_photo_lut_frame_entry:
    invoke z8_photo_lut_frame, 1
    /* Replay the displaced PC-relative tbnz using explicit native targets. */
    tbz w0, #0, 1f
    b original_40e991ec
1:  b original_40e991b4
.size z8_photo_lut_frame_entry, .-z8_photo_lut_frame_entry

.global z8_photo_lut_queue_entry
.type z8_photo_lut_queue_entry,%function
z8_photo_lut_queue_entry:
    save_registers
    mov x0, sp
    bl z8_photo_lut_queue
    cbnz w0, 1f
    restore_registers
    b original_40cd7d58
1:  restore_registers
    mov w0, #0
    b original_40cd7f24
.size z8_photo_lut_queue_entry, .-z8_photo_lut_queue_entry

.global z8_photo_lut_mode_entry
.type z8_photo_lut_mode_entry,%function
z8_photo_lut_mode_entry:
    invoke z8_photo_lut_mode_enter
    .inst 0xd101c3ff /* native sub sp,sp,#0x70 */
    b original_410463e8
.size z8_photo_lut_mode_entry, .-z8_photo_lut_mode_entry

.global z8_photo_lut_mode_exit_entry
.type z8_photo_lut_mode_exit_entry,%function
z8_photo_lut_mode_exit_entry:
    invoke z8_photo_lut_mode_exit
    .inst 0x120002a0 /* native and w0,w21,#1 */
    b original_41046708
.size z8_photo_lut_mode_exit_entry, .-z8_photo_lut_mode_exit_entry

.global z8_photo_lut_reset_entry
.type z8_photo_lut_reset_entry,%function
z8_photo_lut_reset_entry:
    invoke z8_photo_lut_queue_reset, 1
    mov x0, x20
    b original_40cd92ac
.size z8_photo_lut_reset_entry, .-z8_photo_lut_reset_entry

.global z8_photo_lut_construct_entry
.type z8_photo_lut_construct_entry,%function
z8_photo_lut_construct_entry:
    invoke z8_photo_lut_queue_construct, 1
    mov x0, x21
    b original_40cd760c
.size z8_photo_lut_construct_entry, .-z8_photo_lut_construct_entry

.global z8_photo_lut_will_apply_entry
.type z8_photo_lut_will_apply_entry,%function
z8_photo_lut_will_apply_entry:
    invoke z8_photo_lut_will_apply, 1
    /* Entered through BL: original setter returns to the native callsite. */
    b original_402ab038
.size z8_photo_lut_will_apply_entry, .-z8_photo_lut_will_apply_entry

.global z8_photo_lut_applied_entry
.type z8_photo_lut_applied_entry,%function
z8_photo_lut_applied_entry:
    invoke z8_photo_lut_applied, 1
    cbnz w0, 1f
    b original_402d14b4
1:  b original_402d14d0
.size z8_photo_lut_applied_entry, .-z8_photo_lut_applied_entry

.global z8_photo_lut_pool_init_entry
.type z8_photo_lut_pool_init_entry,%function
z8_photo_lut_pool_init_entry:
    invoke z8_photo_lut_mode_enter
    .inst 0xa9bd5bf7
    b original_41045ba4
.size z8_photo_lut_pool_init_entry, .-z8_photo_lut_pool_init_entry

.global z8_photo_lut_pool_init_exit_entry
.type z8_photo_lut_pool_init_exit_entry,%function
z8_photo_lut_pool_init_exit_entry:
    invoke z8_photo_lut_mode_exit
    .inst 0x12000260
    b original_41045df8
.size z8_photo_lut_pool_init_exit_entry, .-z8_photo_lut_pool_init_exit_entry

.global z8_photo_lut_shutdown_entry
.type z8_photo_lut_shutdown_entry,%function
z8_photo_lut_shutdown_entry:
    invoke z8_photo_lut_shutdown, 1
    .inst 0xf81e0ff4
    b original_40d67264
.size z8_photo_lut_shutdown_entry, .-z8_photo_lut_shutdown_entry

.global z8_photo_lut_power_cancel_entry
.type z8_photo_lut_power_cancel_entry,%function
z8_photo_lut_power_cancel_entry:
    invoke z8_photo_lut_power_cancel
    ret
.size z8_photo_lut_power_cancel_entry, .-z8_photo_lut_power_cancel_entry

.global z8_photo_lut_bank_reset_result_entry
.type z8_photo_lut_bank_reset_result_entry,%function
z8_photo_lut_bank_reset_result_entry:
    invoke z8_photo_lut_bank_reset_result, 1
    .inst 0x5283ac95 /* native mov w21,#0x1d64 */
    b original_40d68208
.size z8_photo_lut_bank_reset_result_entry, .-z8_photo_lut_bank_reset_result_entry

/* Colour-build wrappers, entered through a native BL in place of a builder
 * thunk with the builder arguments in x0..x3 (still_m keeps its aux/debug
 * block in x2; the curve builders read x3: still caller x19, live caller x20);
 * every caller only reloads callee-saved registers and returns 1 afterwards.
 *   still_m 0x41053c50 -> 0x41112dcc   still_curve 0x41053da0 -> 0x41112dd8
 *   live_m  0x41052c14 -> 0x41112dc0   live_curve  0x41052e04 -> 0x41112dd0
 *
 * M1/M2 wrappers run original_\thunk once first with native S and ctx_m == 0
 * so R (+0x00..0x85, including computed context fields +0x5a..0x85) and
 * still_m's [x2+0x38]+0x61c MakerNote debug block receive genuine native SDR
 * bytes. When Off or ineligible, begin() returns 0 and the wrapper returns
 * after that single native pass. When served, begin() snapshots native R,
 * neutralizes S to native N-Log (0x8001) Style 0 and publishes ctx_m; a second
 * thunk call produces the served MIPU outputs and N-Log R (with still_m's
 * [x2+0x38] masked to 0 so the native M debug block is untouched), and end()
 * snapshots N-Log R and restores native S and native R byte-for-byte. */
.macro m_build_entry name, thunk, caller, pass_aux=0
.global z8_photo_lut_\name\()_entry
.type z8_photo_lut_\name\()_entry,%function
z8_photo_lut_\name\()_entry:
    stp x29, x30, [sp, #-64]!
    mov x29, sp
    stp x0, x1, [sp, #16]
    stp x2, x3, [sp, #32]
    stp x19, x20, [sp, #48]
    bl original_\thunk
    ldr x0, [sp, #16]
    .ifnb \caller
    ldr x1, [sp, #56]
    .endif
    bl z8_photo_lut_\name\()_begin
    mov w19, w0
    cbz w19, 1f
    .if \pass_aux
    ldr x0, [sp, #32]
    .endif
    bl z8_photo_lut_\name\()_pass2
    ldp x0, x1, [sp, #16]
    ldp x2, x3, [sp, #32]
    bl original_\thunk
    ldr x0, [sp, #16]
    mov w1, #1
    bl z8_photo_lut_\name\()_end
1:  ldp x19, x20, [sp, #48]
    ldp x29, x30, [sp], #64
    ret
.size z8_photo_lut_\name\()_entry, .-z8_photo_lut_\name\()_entry
.endm
.macro curve_build_entry name, begin_fn, thunk, pass_caller_sp=0, post
.global z8_photo_lut_\name\()_entry
.type z8_photo_lut_\name\()_entry,%function
z8_photo_lut_\name\()_entry:
    stp x29, x30, [sp, #-64]!
    mov x29, sp
    stp x0, x1, [sp, #16]
    stp x2, x3, [sp, #32]
    str x19, [sp, #48]
    .if \pass_caller_sp
    add x1, sp, #64
    .endif
    bl \begin_fn
    mov w19, w0
    ldp x0, x1, [sp, #16]
    ldp x2, x3, [sp, #32]
    bl original_\thunk
    ldr x0, [sp, #16]
    mov w1, w19
    bl z8_photo_lut_\name\()_end
    .ifnb \post
    ldr x0, [sp, #40]
    mov w1, w19
    bl \post
    .endif
    ldr x19, [sp, #48]
    ldp x29, x30, [sp], #64
    ret
.size z8_photo_lut_\name\()_entry, .-z8_photo_lut_\name\()_entry
.endm
m_build_entry still_m, 41112dcc, , 1
curve_build_entry still_curve, z8_photo_lut_still_curve_begin, 41112dd8, 0, z8_photo_lut_still_curve_makernote
m_build_entry live_m, 41112dc0, x20, 0
curve_build_entry live_curve, z8_photo_lut_live_curve_view_begin, 41112dd0, 1

/* Recording colour chain (M1, RGB curves, NLG, M2, Cpxs): the five native
 * sites enter these hooks. A build whose context (x19) a provider lane names
 * takes that lane's table (lane 0 the still develop, lane 1 live view; a zero
 * table pointer keeps the native table) and resumes after the site. Every
 * other build continues at the hook's fallback slot: the site's displaced
 * instruction and its native continuation, or, when another group owns the
 * site (log-colour's lg_*_hook), a branch to that owner, written there by
 * z8photolut/patcher.py. Scratch registers and, where the native code keeps
 * them live, the flags are preserved on every path. */

/* x\p = the table at \slot of the lane whose context at \ctx is x19, or branch to \none. */
.macro served p, s, ctx, slot, none
    ldr x\p, =Z8_PROVIDER
    ldr x\s, [x\p, #\ctx]
    cmp x\s, x19
    b.eq .Llane\@
    add x\p, x\p, #Z8_PROVIDER_BYTES
    ldr x\s, [x\p, #\ctx]
    cmp x\s, x19
    b.ne \none
.Llane\@:
    ldr x\p, [x\p, #\slot]
    cbz x\p, \none
.endm

.global z8_photo_lut_colour_rgb
.type z8_photo_lut_colour_rgb,%function
z8_photo_lut_colour_rgb:            // 4111a508: movk x8, #0, lsl #48 (x8 = RGB table; flags set again at 4111a514)
    stp x10, x11, [sp, #-16]!
    served 10, 11, Z8_PROVIDER_CTX_C, Z8_PROVIDER_RGB, 1f
    mov x8, x10
    ldp x10, x11, [sp], #16
    b original_4111a50c
1:  ldp x10, x11, [sp], #16
.global z8_photo_lut_colour_rgb_fallback
z8_photo_lut_colour_rgb_fallback:
    movk x8, #0, lsl #48
    b original_4111a50c
.size z8_photo_lut_colour_rgb, .-z8_photo_lut_colour_rgb

.global z8_photo_lut_colour_nlg
.type z8_photo_lut_colour_nlg,%function
z8_photo_lut_colour_nlg:            // 4111a6d4: madd x1, x9, x2, x10 (x1 = NLG table; x9, x10 and flags dead after)
    stp x11, x12, [sp, #-16]!
    served 11, 12, Z8_PROVIDER_CTX_C, Z8_PROVIDER_NLG, 1f
    mov x1, x11
    ldp x11, x12, [sp], #16
    b original_4111a6d8
1:  ldp x11, x12, [sp], #16
.global z8_photo_lut_colour_nlg_fallback
z8_photo_lut_colour_nlg_fallback:
    madd x1, x9, x2, x10
    b original_4111a6d8
.size z8_photo_lut_colour_nlg, .-z8_photo_lut_colour_nlg

.global z8_photo_lut_colour_m2
.type z8_photo_lut_colour_m2,%function
z8_photo_lut_colour_m2:             // 41116cb4: madd x11, x8, x11, x9 (x9 = M2 row base, x8 = row; flags live)
    stp x12, x13, [sp, #-16]!
    str x14, [sp, #-16]!
    mrs x14, nzcv
    cmp x8, #1                      // the N-Log M2 row
    b.ne 1f
    served 12, 13, Z8_PROVIDER_CTX_M, Z8_PROVIDER_M2, 1f
    sub x9, x12, #0x12
    msr nzcv, x14
    ldr x14, [sp], #16
    ldp x12, x13, [sp], #16
    madd x11, x8, x11, x9
    b original_41116cb8
1:  msr nzcv, x14
    ldr x14, [sp], #16
    ldp x12, x13, [sp], #16
.global z8_photo_lut_colour_m2_fallback
z8_photo_lut_colour_m2_fallback:
    madd x11, x8, x11, x9
    b original_41116cb8
.size z8_photo_lut_colour_m2, .-z8_photo_lut_colour_m2

.global z8_photo_lut_colour_m1
.type z8_photo_lut_colour_m1,%function
z8_photo_lut_colour_m1:             // 41116010: movk x14, #0, lsl #48 (x14 = M1 base, x13 = row, w11 = S+0xbc; flags live)
    stp x15, x16, [sp, #-16]!
    str x17, [sp, #-16]!
    mrs x17, nzcv
    cmp w11, #1                     // the N-Log M1 row
    b.ne 1f
    served 15, 16, Z8_PROVIDER_CTX_M, Z8_PROVIDER_M1, 1f
    sub x14, x15, #0x24
    msr nzcv, x17
    ldr x17, [sp], #16
    ldp x15, x16, [sp], #16
    b original_41116014
1:  msr nzcv, x17
    ldr x17, [sp], #16
    ldp x15, x16, [sp], #16
.global z8_photo_lut_colour_m1_fallback
z8_photo_lut_colour_m1_fallback:
    movk x14, #0, lsl #48
    b original_41116014
.size z8_photo_lut_colour_m1, .-z8_photo_lut_colour_m1

.global z8_photo_lut_colour_cpxs
.type z8_photo_lut_colour_cpxs,%function
z8_photo_lut_colour_cpxs:           // 4111a198: ldrb w21, [x19, #0x28], after bl 411179cc (record -> ctx+0xa8; flags live)
    stp x8, x9, [sp, #-16]!
    str x10, [sp, #-16]!
    mrs x10, nzcv
    served 8, 9, Z8_PROVIDER_CTX_C, Z8_PROVIDER_CPXS, 1f
    str x8, [x19, #0xb0]            // the selected record's Pa..Pf table pointer
    msr nzcv, x10
    ldr x10, [sp], #16
    ldp x8, x9, [sp], #16
    ldrb w21, [x19, #0x28]
    b original_4111a19c
1:  msr nzcv, x10
    ldr x10, [sp], #16
    ldp x8, x9, [sp], #16
.global z8_photo_lut_colour_cpxs_fallback
z8_photo_lut_colour_cpxs_fallback:
    ldrb w21, [x19, #0x28]
    b original_4111a19c
.size z8_photo_lut_colour_cpxs, .-z8_photo_lut_colour_cpxs
.ltorg

/* Photo shooting menu refresh (callback data 0x4bf1690). The previous owner's
 * refresh runs first and its result is returned; the photo LUT row follows.
 * The call at z8_photo_lut_menu_refresh_base reaches the native refresh, or
 * pixel shift's psm_photo_refresh with still-photo-tools (patcher.py). */
.global z8_photo_lut_menu_refresh
.type z8_photo_lut_menu_refresh,%function
z8_photo_lut_menu_refresh:
    stp x29, x30, [sp, #-32]!
    mov x29, sp
    stp x19, x20, [sp, #16]
    mov x19, x0
.global z8_photo_lut_menu_refresh_base
z8_photo_lut_menu_refresh_base:
    bl original_405d9808
    mov x20, x0
    mov x0, x19
    bl z8_photo_lut_row_refresh
    mov x0, x20
    ldp x19, x20, [sp, #16]
    ldp x29, x30, [sp], #32
    ret
.size z8_photo_lut_menu_refresh, .-z8_photo_lut_menu_refresh
