# SPDX-License-Identifier: GPL-3.0-or-later

/* crt0.S - Minimal RV32I startup for Dochacoin DVM
 * Sets up stack pointer, calls main(), reverts on return.
 */

.section .text.startup
.global _start
.type _start, @function

_start:
    /* Stack pointer at top of 4 MiB memory */
    li sp, 0x00400000

    /* Call main() */
    call main

    /* If main returns, revert (should not happen for contracts) */
    li a0, 6          /* SYS_REVERT = 6 */
    ecall

    /* Unreachable, but keep assembler happy */
    j .
.size _start, .-_start