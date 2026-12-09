/* SPDX-License-Identifier: GPL-3.0-or-later */

#include "dochacoin.h"
#include "syscalls.h"
#include "string.h"

// Storage keys
static const u256 TOTAL_SUPPLY_KEY = {{0x0001, 0, 0, 0, 0, 0, 0, 0}};
static const u256 BALANCES_PREFIX  = {{0x0100, 0, 0, 0, 0, 0, 0, 0}};
static const u256 ALLOWANCES_PREFIX = {{0x0200, 0, 0, 0, 0, 0, 0, 0}};

// ERC20 methods
#define METHOD_TOTAL_SUPPLY   0
#define METHOD_BALANCE_OF     1
#define METHOD_TRANSFER       2
#define METHOD_APPROVE        3
#define METHOD_ALLOWANCE      4
#define METHOD_TRANSFER_FROM  5

// Initial supply: 1,000,000 tokens
#define INITIAL_SUPPLY 1000000

// 64-byte aligned buffer required by DVM for SLOAD/SSTORE
static uint8_t storage_buffer[64] __attribute__((aligned(64)));

// Helpers for 256-bit key construction
static void make_balance_key(const address_t *addr, u256 *out) {
    // key = BALANCES_PREFIX + address (20 bytes in low words)
    memcpy(out, &BALANCES_PREFIX, sizeof(u256));
    // Copy 20-byte address into words 1-5 (word 0 = 0x0100) using memcpy for alignment safety
    uint32_t tmp;
    memcpy(&tmp, &addr->bytes[0], 4);  out->w[1] = tmp;
    memcpy(&tmp, &addr->bytes[4], 4);  out->w[2] = tmp;
    memcpy(&tmp, &addr->bytes[8], 4);  out->w[3] = tmp;
    memcpy(&tmp, &addr->bytes[12], 4); out->w[4] = tmp;
    memcpy(&tmp, &addr->bytes[16], 4); out->w[5] = tmp;
    // words 6,7 remain 0
}

static void make_allowance_key(const address_t *owner, const address_t *spender, u256 *out) {
    memcpy(out, &ALLOWANCES_PREFIX, sizeof(u256));
    uint32_t tmp;
    memcpy(&tmp, &owner->bytes[0], 4);   out->w[1] = tmp;
    memcpy(&tmp, &owner->bytes[4], 4);   out->w[2] = tmp;
    memcpy(&tmp, &owner->bytes[8], 4);   out->w[3] = tmp;
    memcpy(&tmp, &owner->bytes[12], 4);  out->w[4] = tmp;
    memcpy(&tmp, &owner->bytes[16], 4);  out->w[5] = tmp;
    memcpy(&tmp, &spender->bytes[0], 4); out->w[6] = tmp;
    memcpy(&tmp, &spender->bytes[4], 4); out->w[7] = tmp;
}

// Read 256-bit value from storage into u256
static void storage_read(const u256 *key, u256 *out) {
    sload256(key, (vaddr_t)storage_buffer);
    memcpy(out, (void*)storage_buffer, sizeof(u256));
}

// Write 256-bit value to storage
static void storage_write(const u256 *key, const u256 *value) {
    memcpy((void*)storage_buffer, value, sizeof(u256));
    sstore256(key, value, (vaddr_t)storage_buffer);
}

// Check if caller == address (20 bytes at VM address)
static int is_caller(const address_t *addr) {
    address_t caller_addr;
    caller((vaddr_t)&caller_addr);
    return memcmp(caller_addr.bytes, addr->bytes, 20) == 0;
}

// Transfer tokens from -> to
static int do_transfer(const address_t *from, const address_t *to, uint32_t amount) {
    u256 from_key, to_key;
    u256 from_bal, to_bal;

    make_balance_key(from, &from_key);
    make_balance_key(to, &to_key);

    storage_read(&from_key, &from_bal);
    storage_read(&to_key, &to_bal);

    // Check balance (only low word for simplicity)
    if (from_bal.w[0] < amount) {
        return 0;
    }

    from_bal.w[0] -= amount;
    to_bal.w[0] += amount;

    storage_write(&from_key, &from_bal);
    storage_write(&to_key, &to_bal);
    return 1;
}

// ERC20 methods implementation
static void deploy_contract(void) {
    address_t caller_addr;
    caller((vaddr_t)&caller_addr);

    u256 bal_key;
    u256 bal = {{0}};
    make_balance_key(&caller_addr, &bal_key);

    // Set initial supply to caller
    bal.w[0] = INITIAL_SUPPLY;
    storage_write(&bal_key, &bal);

    // Set total supply
    u256 supply = {{INITIAL_SUPPLY, 0, 0, 0, 0, 0, 0, 0}};
    storage_write(&TOTAL_SUPPLY_KEY, &supply);
}

static void do_total_supply(void) {
    u256 supply;
    storage_read(&TOTAL_SUPPLY_KEY, &supply);
    return_(supply.w[0]);
}

static void do_balance_of(void) {
    // calldata: [method:1][address:20]
    address_t addr;
    calldatacopy(0x1000, 1, 20);
    memcpy(&addr, (void*)0x1000, 20);

    u256 bal_key, bal;
    make_balance_key(&addr, &bal_key);
    storage_read(&bal_key, &bal);
    return_(bal.w[0]);
}

static void do_transfer_cmd(void) {
    // calldata: [method:1][to:20][amount:4]
    address_t to;
    calldatacopy(0x1000, 1, 20);
    memcpy(&to, (void*)0x1000, 20);
    calldatacopy(0x1020, 21, 4);
    uint32_t amount = *(uint32_t*)0x1020;

    address_t from;
    caller((vaddr_t)&from);

    int ok = do_transfer(&from, &to, amount);
    return_(ok);
}

static void do_approve(void) {
    // calldata: [method:1][spender:20][amount:4]
    address_t spender;
    calldatacopy(0x1000, 1, 20);
    memcpy(&spender, (void*)0x1000, 20);
    calldatacopy(0x1020, 21, 4);
    uint32_t amount = *(uint32_t*)0x1020;

    address_t owner;
    caller((vaddr_t)&owner);

    u256 allowance_key, allowance_val;
    make_allowance_key(&owner, &spender, &allowance_key);
    allowance_val.w[0] = amount;
    storage_write(&allowance_key, &allowance_val);

    return_(1);
}

static void do_allowance(void) {
    // calldata: [method:1][owner:20][spender:20]
    address_t owner, spender;
    calldatacopy(0x1000, 1, 20);
    memcpy(&owner, (void*)0x1000, 20);
    calldatacopy(0x1020, 21, 20);
    memcpy(&spender, (void*)0x1020, 20);

    u256 allowance_key, allowance_val;
    make_allowance_key(&owner, &spender, &allowance_key);
    storage_read(&allowance_key, &allowance_val);
    return_(allowance_val.w[0]);
}

static void do_transfer_from(void) {
    // calldata: [method:1][from:20][to:20][amount:4]
    address_t from, to;
    calldatacopy(0x1000, 1, 20);
    memcpy(&from, (void*)0x1000, 20);
    calldatacopy(0x1020, 21, 20);
    memcpy(&to, (void*)0x1020, 20);
    calldatacopy(0x1040, 41, 4);
    uint32_t amount = *(uint32_t*)0x1040;

    address_t spender;
    caller((vaddr_t)&spender);

    // Check allowance
    u256 allowance_key, allowance_val;
    make_allowance_key(&from, &spender, &allowance_key);
    storage_read(&allowance_key, &allowance_val);

    if (allowance_val.w[0] < amount) {
        return_(0);
    }

    // Decrease allowance
    allowance_val.w[0] -= amount;
    storage_write(&allowance_key, &allowance_val);

    // Transfer
    int ok = do_transfer(&from, &to, amount);
    return_(ok);
}

int main(void) {
    uint32_t len = calldatalen();

    if (len < 1) {
        // Deploy: initialize contract
        deploy_contract();
        return_(1);
    }

    // Read method byte
    calldatacopy(0x1000, 0, 1);
    uint8_t method = *(uint8_t*)0x1000;

    switch (method) {
        case METHOD_TOTAL_SUPPLY:
            do_total_supply();
            break;
        case METHOD_BALANCE_OF:
            do_balance_of();
            break;
        case METHOD_TRANSFER:
            do_transfer_cmd();
            break;
        case METHOD_APPROVE:
            do_approve();
            break;
        case METHOD_ALLOWANCE:
            do_allowance();
            break;
        case METHOD_TRANSFER_FROM:
            do_transfer_from();
            break;
        default:
            return_(0);
    }

    return 0;
}