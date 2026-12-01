/* BL wrappers return to the stock call site. B veneers retain the native caller's LR. */
.text
.p2align 2
.macro entry address,handler
.global dgo2_hook_\address
dgo2_hook_\address:
    b \handler
.endm
entry 41184e08, dgo2_boot
entry 410b2fcc, dgo2_frontend
entry 41155310, dgo2_close
entry 40ea99c8, dgo2_sflt

.global dgo2_hook_410b47e8
dgo2_hook_410b47e8:
    mov x2, x19  /* stock capture data; the allocator returns its E handle */
    b dgo2_alloc

.global dgo2_hook_40f54308
dgo2_hook_40f54308:
    adr x1, dgo2_worker
    orr w2, w2, #0x200
    b original_40c0020c

.global dgo2_hook_41166d6c
dgo2_hook_41166d6c:
    mov x2, x30  /* distinguish native continuous still exposure and its deferred gate close */
    b dgo2_command

.global dgo2_hook_41177e0c
dgo2_hook_41177e0c:
    mov x2, x27
    mov x3, x30
    b dgo2_tx

/* The C3.11 command builder and its packet walker preserve x27. A nested
 * stock call receives a null scope, even on the same RTOS task. */
.global dgo2_native_command
dgo2_native_command:
    stp x27, x30, [sp, #-16]!
    mov x27, x2
    bl dgo2_original_41166d6c
    ldp x27, x30, [sp], #16
    ret

.macro prologue site,word,continuation
.global dgo2_original_\site
dgo2_original_\site:
    .inst \word
    b original_\continuation
.endm
prologue 41166d6c, 0xd10103ff, 41166d70
prologue 41177e0c, 0xd10203ff, 41177e10
prologue 41155310, 0xd10103ff, 41155314
prologue 40ea99c8, 0xa9bd5bf7, 40ea99cc
