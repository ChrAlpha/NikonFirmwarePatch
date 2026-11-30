/* SPDX-License-Identifier: GPL-3.0-or-later */
/* Single translation unit: hook branches (.text.entry, linked first) and the probe. */
#include "firmware.c"
__asm__(".include \"hooks.S\"");
