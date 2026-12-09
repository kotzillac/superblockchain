/* SPDX-License-Identifier: GPL-3.0-or-later */

#include "dochacoin.h"
#include "syscalls.h"

// Use key 0 for counter storage
#define COUNTER_KEY 0

int main(void) {
    // Allocate buffer for sload return value (64 bytes at some VM address)
    uint32_t value = sload(COUNTER_KEY, 0x1000);

    // value is the low 32-bit word of the 256-bit storage value
    value += 1;

    sstore(COUNTER_KEY, value);
    return_(value);

    // unreachable
    return 0;
}