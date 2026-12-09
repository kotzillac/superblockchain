# SPDX-License-Identifier: GPL-3.0-or-later

/* RV32I linker script for Dochacoin DVM
 * 4 MiB byte-addressable memory at 0x00000000
 * Stack grows down from 0x00400000 (4 MiB)
 */

MEMORY
{
    ram (rwx) : ORIGIN = 0x00000000, LENGTH = 4M
}

ENTRY(_start)

SECTIONS
{
    .text : {
        *(.text.startup)     /* crt0.S: _start */
        *(.text .text.*)
        *(.rodata .rodata.*)
    } > ram

    .data : {
        *(.data .data.*)
    } > ram AT > ram

    .bss : {
        *(.bss .bss.*)
        *(COMMON)
    } > ram

    _stack_top = ORIGIN(ram) + LENGTH(ram);  /* 0x00400000 */
    _heap_start = .;                          /* unused, no malloc */
}