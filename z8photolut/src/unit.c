/* SPDX-License-Identifier: GPL-3.0-or-later */
/* The photo LUT unit: one translation unit for the in-house linker. The hooks
 * (hooks.S) are placed in .text.entry, which the linker puts at the cave start. */
#include "lut.c"
#include "metadata.c"
#include "firmware.c"
/* hooks.S is assembled, not preprocessed: give it firmware.h's constants. */
#define Z8_ASM_STRING(x) #x
#define Z8_ASM_VALUE(x) Z8_ASM_STRING(x)
__asm__(".equ Z8_PROVIDER, " Z8_ASM_VALUE(Z8_DEVELOP_ADDRESS) "+" Z8_ASM_VALUE(Z8_ALIAS_ADDRESS) "\n"
        ".equ Z8_PROVIDER_CTX_M, " Z8_ASM_VALUE(Z8_PROVIDER_CTX_M) "\n"
        ".equ Z8_PROVIDER_CTX_C, " Z8_ASM_VALUE(Z8_PROVIDER_CTX_C) "\n"
        ".equ Z8_PROVIDER_RGB, " Z8_ASM_VALUE(Z8_PROVIDER_RGB) "\n"
        ".equ Z8_PROVIDER_NLG, " Z8_ASM_VALUE(Z8_PROVIDER_NLG) "\n"
        ".equ Z8_PROVIDER_M2, " Z8_ASM_VALUE(Z8_PROVIDER_M2) "\n"
        ".equ Z8_PROVIDER_M1, " Z8_ASM_VALUE(Z8_PROVIDER_M1) "\n"
        ".equ Z8_PROVIDER_CPXS, " Z8_ASM_VALUE(Z8_PROVIDER_CPXS) "\n"
        ".equ Z8_PROVIDER_BYTES, " Z8_ASM_VALUE(Z8_PROVIDER_BYTES));
__asm__(".include \"hooks.S\"");
