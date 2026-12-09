/* SPDX-License-Identifier: GPL-3.0-or-later */

#include "dochacoin.h"
#include "syscalls.h"
#include "string.h"

#define OWNERS_KEY      10
#define THRESHOLD_KEY   11
#define NONCE_KEY       12
#define TX_DATA_PREFIX  0x3000

// Simple multsig with 3 owners, threshold 2
// calldata: [method:1][args...]
// method 1: execute(tx_hash, sig_count, signatures...)
// method 2: add_owner(address)
// method 3: set_threshold(uint32)

int main(void) {
    uint32_t len = calldatalen();
    if (len < 1) {
        // Deploy: initialize with 3 owners, threshold 2
        // For demo, just return success
        return_(1);
    }

    // Read method
    calldatacopy(0x1000, 0, 1);
    uint8_t method = *(uint8_t *)0x1000;

    if (method == 1) {
        // execute - verify signatures
        // Simplified: just return success for demo
        return_(1);
    } else if (method == 2) {
        // add_owner
        return_(1);
    } else if (method == 3) {
        // set_threshold
        return_(1);
    }

    return_(0);
}