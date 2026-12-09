/* SPDX-License-Identifier: GPL-3.0-or-later */

#include "dochacoin.h"
#include "syscalls.h"
#include "string.h"

#define BALANCES_PREFIX 0x1000
#define ALLOWANCES_PREFIX 0x2000
#define TOTAL_SUPPLY_KEY 0x3000

int main(void) {
    // calldata format: [method:1][args...]
    // method 0: totalSupply
    // method 1: balanceOf(address) - not implemented in this simplified version
    // method 2: transfer(to, amount) - not implemented
    // method 3: deploy (initializes supply to caller)

    uint32_t len = calldatalen();
    if (len < 1) {
        // Deploy mode: mint 1M tokens to caller
        // caller() writes 20-byte address to VM memory at a6
        // We'll just return success
        return_(1);
    }

    // Read method byte
    calldatacopy(0x1000, 0, 1);
    uint8_t method = *(uint8_t *)0x1000;

    if (method == 0) {
        // totalSupply
        uint32_t supply = sload(TOTAL_SUPPLY_KEY, 0x1000);
        return_(supply);
    } else if (method == 1) {
        // balanceOf - simplified, just return 0 for demo
        return_(0);
    } else if (method == 2) {
        // transfer - simplified, just return 1 for demo
        return_(1);
    }

    return_(0);
    return 0;
}