/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Entry branches (first one at the cave base) and displaced-prologue continuations.
 * Call-site hooks replace a `bl`; prologue hooks replace the first instruction with `b`. */
.section .text.entry,"ax",%progbits
.balign 4

.macro entry name, target
.global \name
.type \name,%function
\name:
    b \target
.size \name, .-\name
.endm

.macro resume name, first, next
.global \name
.type \name,%function
\name:
    \first
    b \next
.size \name, .-\name
.endm

entry z8_dgo_still_alloc_entry, z8_dgo_still_alloc     /* 0x410b47e8 bl 0x410478ec */
entry z8_dgo_frontend_cfg_entry, z8_dgo_frontend_cfg   /* 0x410b2fcc bl 0x40cae16c */
entry z8_dgo_frontend_start_entry, z8_dgo_frontend_start
entry z8_dgo_spi_cmd_entry, z8_dgo_spi_cmd
entry z8_dgo_spi_tx_entry, z8_dgo_spi_tx
entry z8_dgo_pre_sflt_entry, z8_dgo_pre_sflt
entry z8_dgo_svc_lookup_entry, z8_dgo_svc_lookup

resume dgo_orig_40cae4d4, "str x22, [sp, #-0x30]!", original_40cae4d8
resume dgo_orig_41166d6c, "sub sp, sp, #0x40", original_41166d70
resume dgo_orig_41177e0c, "sub sp, sp, #0x80", original_41177e10
resume dgo_orig_40ea99c8, "stp x23, x22, [sp, #-0x30]!", original_40ea99cc
resume dgo_orig_407fe228, "str x20, [sp, #-0x20]!", original_407fe22c
