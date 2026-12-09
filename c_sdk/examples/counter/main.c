/* SPDX-License-Identifier: GPL-3.0-or-later */

#include "dochacoin.h"
#include "syscalls.h"
#include "string.h"

// Use key 0 for counter storage
static const u256 COUNTER_KEY = {{0, 0, 0, 0, 0, 0, 0, 0}};
static u256 counter_value;

// 64-byte aligned buffer required by DVM for SLOAD/SSTORE
static uint8_t storage_buffer[64] __attribute__((aligned(64)));

int main(void) {
    // Load 256-bit value from storage
    sload256(&COUNTER_KEY, (vaddr_t)storage_buffer);
    memcpy(&counter_value, (void*)storage_buffer, sizeof(u256));

    // Increment the low word (as 256-bit little-endian)
    counter_value.w[0] += 1;

    // Handle carry for 256-bit addition
    for (int i = 1; i < 8; i++) {
        if (counter_value.w[i-1] == 0) {
            counter_value.w[i] += 1;
        } else {
            break;
        }
    }

    // Store 256-bit value back
    memcpy((void*)storage_buffer, &counter_value, sizeof(u256));
    sstore256(&COUNTER_KEY, &counter_value, (vaddr_t)storage_buffer);

    // Return low 32 bits
    return_(counter_value.w[0]);

    // unreachable
    return 0;
}