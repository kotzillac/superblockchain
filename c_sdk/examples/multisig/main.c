/* SPDX-License-Identifier: GPL-3.0-or-later */

#include "dochacoin.h"
#include "syscalls.h"
#include "string.h"

// Storage keys
static const u256 OWNERS_KEY      = {{0x0001, 0, 0, 0, 0, 0, 0, 0}};  // array of addresses (20 bytes each)
static const u256 THRESHOLD_KEY   = {{0x0002, 0, 0, 0, 0, 0, 0, 0}};
static const u256 NONCE_KEY       = {{0x0003, 0, 0, 0, 0, 0, 0, 0}};
static const u256 TX_PREFIX       = {{0x0100, 0, 0, 0, 0, 0, 0, 0}};  // executed tx hashes

// Constants
#define MAX_OWNERS 10
#define MAX_SIGS   10
#define ADDRESS_SIZE 20
#define OWNERS_PER_WORD 1  // Each 32-bit word holds part of address, we need 5 words per address

// Methods
#define METHOD_EXECUTE      1
#define METHOD_ADD_OWNER    2
#define METHOD_REMOVE_OWNER 3
#define METHOD_SET_THRESHOLD 4
#define METHOD_GET_OWNERS   5
#define METHOD_GET_THRESHOLD 6
#define METHOD_GET_NONCE    7

// 64-byte aligned buffer required by DVM for SLOAD/SSTORE
static uint8_t storage_buffer[64] __attribute__((aligned(64)));

// Read 256-bit value
static void storage_read(const u256 *key, u256 *out) {
    sload256(key, (vaddr_t)storage_buffer);
    memcpy(out, (void*)storage_buffer, sizeof(u256));
}

// Write 256-bit value
static void storage_write(const u256 *key, const u256 *value) {
    memcpy((void*)storage_buffer, value, sizeof(u256));
    sstore256(key, value, (vaddr_t)storage_buffer);
}

// Check if caller is owner
// Owners are stored as: w[0] = count, w[1]..w[5] = owner0 (5 words = 20 bytes), w[6].. = owner1, etc.
// Since u256 has 8 words, we can store: w[0]=count, then 1 owner in w[1..5], and need more storage for 10 owners
// For simplicity, store owners in multiple 256-bit slots: OWNERS_KEY + index
static int is_owner(const address_t *addr) {
    u256 owners_data;
    storage_read(&OWNERS_KEY, &owners_data);

    // owners stored as: w[0] = count, w[1..5] = owner0 (20 bytes), w[6] = start of owner1
    uint32_t count = owners_data.w[0];

    // We can only fit 1 full owner (5 words) in the remaining 7 words after count
    // For multiple owners, we'd need additional storage slots
    // For this demo, we check the first owner in this slot
    for (uint32_t i = 0; i < count && i < 1; i++) {  // Only 1 owner fits in single u256
        address_t owner;
        uint32_t word_idx = 1 + i * 5;
        if (word_idx + 4 > 7) break;
        memcpy(&owner, &owners_data.w[word_idx], 20);
        if (memcmp(addr->bytes, owner.bytes, 20) == 0) {
            return 1;
        }
    }
    return 0;
}

// Get threshold
static uint32_t get_threshold(void) {
    u256 thresh_data;
    storage_read(&THRESHOLD_KEY, &thresh_data);
    return thresh_data.w[0];
}

// Get nonce
static uint32_t get_nonce(void) {
    u256 nonce_data;
    storage_read(&NONCE_KEY, &nonce_data);
    return nonce_data.w[0];
}

// Increment nonce
static void increment_nonce(void) {
    u256 nonce_data;
    storage_read(&NONCE_KEY, &nonce_data);
    nonce_data.w[0] += 1;
    storage_write(&NONCE_KEY, &nonce_data);
}

// Check if tx hash already executed
static int is_executed(const u256 *tx_hash) {
    // Store executed hashes under TX_PREFIX + tx_hash
    u256 key;
    memcpy(&key, &TX_PREFIX, sizeof(u256));
    // Mix tx_hash into key (simple: XOR low words)
    key.w[1] ^= tx_hash->w[0];
    key.w[2] ^= tx_hash->w[1];
    key.w[3] ^= tx_hash->w[2];
    key.w[4] ^= tx_hash->w[3];
    key.w[5] ^= tx_hash->w[4];
    key.w[6] ^= tx_hash->w[5];
    key.w[7] ^= tx_hash->w[6];

    u256 val;
    storage_read(&key, &val);
    return val.w[0] != 0;
}

// Mark tx as executed
static void mark_executed(const u256 *tx_hash) {
    u256 key;
    memcpy(&key, &TX_PREFIX, sizeof(u256));
    key.w[1] ^= tx_hash->w[0];
    key.w[2] ^= tx_hash->w[1];
    key.w[3] ^= tx_hash->w[2];
    key.w[4] ^= tx_hash->w[3];
    key.w[5] ^= tx_hash->w[4];
    key.w[6] ^= tx_hash->w[5];
    key.w[7] ^= tx_hash->w[6];

    u256 val = {{1, 0, 0, 0, 0, 0, 0, 0}};
    storage_write(&key, &val);
}

// Verify signatures: calldata contains [tx_hash:32][sig_count:1][sigs...]
// Each sig = [pubkey:32][signature:64]
static int verify_signatures(const u256 *tx_hash, uint32_t sig_count) {
    uint32_t valid = 0;
    uint32_t threshold = get_threshold();

    // Need at least threshold signatures
    if (sig_count < threshold || sig_count > MAX_SIGS) {
        return 0;
    }

    // For each signature, verify
    for (uint32_t i = 0; i < sig_count; i++) {
        // Build the 96-byte blob in VM memory
        vaddr_t blob_addr = 0x2000 + i * 96;

        // calldata layout: [method:1][tx_hash:32][sig_count:1][blob1:96][blob2:96]...
        // Copy blob from calldata to working memory
        calldatacopy(blob_addr, 1 + 32 + 1 + i * 96, 96);

        // Verify signature
        if (sigverify(blob_addr, (vaddr_t)tx_hash, 32)) {
            // Extract pubkey from blob (first 32 bytes)
            address_t pubkey;
            calldatacopy(0x1000, 1 + 32 + 1 + i * 96, 32);
            memcpy(&pubkey, (void*)0x1000, 20);

            // Check if this pubkey is an authorized owner
            if (is_owner(&pubkey)) {
                valid++;
            }
        }
    }

    return valid >= threshold;
}

// Deploy: initialize with 1 owner (since only 1 fits in single u256), threshold 1
static void deploy(void) {
    // In a real deploy, owners would come from calldata
    // For demo, we use fixed owner (zero address for testing)
    u256 owners = {{1, 0, 0, 0, 0, 0, 0, 0}};  // count = 1
    // Pack 1 zero address (20 bytes = 5 words)
    // Words 1-5: owner 0
    storage_write(&OWNERS_KEY, &owners);

    u256 thresh = {{1, 0, 0, 0, 0, 0, 0, 0}};
    storage_write(&THRESHOLD_KEY, &thresh);

    u256 nonce = {{0, 0, 0, 0, 0, 0, 0, 0}};
    storage_write(&NONCE_KEY, &nonce);
}

static void do_execute(void) {
    // calldata: [method:1][tx_hash:32][sig_count:1][blob1:96]...
    if (calldatalen() < 1 + 32 + 1) {
        return_(0);
    }

    // Read tx_hash
    calldatacopy(0x1000, 1, 32);
    u256 tx_hash;
    memcpy(&tx_hash, (void*)0x1000, 32);

    // Read sig_count
    calldatacopy(0x1020, 33, 1);
    uint32_t sig_count = *(uint8_t*)0x1020;

    // Check nonce (use tx_hash as nonce for simplicity)
    uint32_t nonce = get_nonce();
    if (tx_hash.w[0] <= nonce) {
        return_(0);  // replay protection
    }

    // Check if already executed
    if (is_executed(&tx_hash)) {
        return_(0);
    }

    // Verify signatures
    if (!verify_signatures(&tx_hash, sig_count)) {
        return_(0);
    }

    // Mark as executed
    mark_executed(&tx_hash);
    increment_nonce();

    // TODO: Actually execute the transaction (call another contract)
    // For now, just return success
    return_(1);
}

static void do_add_owner(void) {
    // Only owners can add owners
    address_t caller_addr;
    caller((vaddr_t)&caller_addr);

    if (!is_owner(&caller_addr)) {
        return_(0);
    }

    // calldata: [method:1][new_owner:20]
    if (calldatalen() < 1 + 20) {
        return_(0);
    }

    address_t new_owner;
    calldatacopy(0x1000, 1, 20);
    memcpy(&new_owner, (void*)0x1000, 20);

    // Read current owners
    u256 owners;
    storage_read(&OWNERS_KEY, &owners);
    uint32_t count = owners.w[0];

    // Can only store 1 owner in a single u256 (5 words for address + 1 word for count)
    if (count >= 1) {
        return_(0);
    }

    // Check not already owner
    for (uint32_t i = 0; i < count; i++) {
        address_t owner;
        uint32_t word_idx = 1 + i * 5;
        memcpy(&owner, &owners.w[word_idx], 20);
        if (memcmp(owner.bytes, new_owner.bytes, 20) == 0) {
            return_(0);
        }
    }

    // Add new owner (only 1 fits)
    uint32_t word_idx = 1 + count * 5;
    memcpy(&owners.w[word_idx], &new_owner, 20);
    owners.w[0] = count + 1;
    storage_write(&OWNERS_KEY, &owners);

    return_(1);
}

static void do_remove_owner(void) {
    address_t caller_addr;
    caller((vaddr_t)&caller_addr);

    if (!is_owner(&caller_addr)) {
        return_(0);
    }

    // calldata: [method:1][owner_to_remove:20]
    if (calldatalen() < 1 + 20) {
        return_(0);
    }

    address_t target;
    calldatacopy(0x1000, 1, 20);
    memcpy(&target, (void*)0x1000, 20);

    u256 owners;
    storage_read(&OWNERS_KEY, &owners);
    uint32_t count = owners.w[0];

    // Find and remove (only 1 owner possible)
    for (uint32_t i = 0; i < count; i++) {
        address_t owner;
        uint32_t word_idx = 1 + i * 5;
        memcpy(&owner, &owners.w[word_idx], 20);
        if (memcmp(owner.bytes, target.bytes, 20) == 0) {
            // Clear the owner (only 1 owner possible)
            owners.w[0] = count - 1;
            // Clear the address bytes
            for (uint32_t k = 0; k < 5; k++) {
                owners.w[1 + k] = 0;
            }
            storage_write(&OWNERS_KEY, &owners);
            return_(1);
        }
    }
    return_(0);
}

static void do_set_threshold(void) {
    address_t caller_addr;
    caller((vaddr_t)&caller_addr);

    if (!is_owner(&caller_addr)) {
        return_(0);
    }

    // calldata: [method:1][new_threshold:4]
    if (calldatalen() < 1 + 4) {
        return_(0);
    }

    calldatacopy(0x1000, 1, 4);
    uint32_t new_thresh = *(uint32_t*)0x1000;

    u256 owners;
    storage_read(&OWNERS_KEY, &owners);
    uint32_t count = owners.w[0];

    // With single owner, threshold must be 1
    if (new_thresh == 0 || new_thresh > count || new_thresh > 1) {
        return_(0);
    }

    u256 thresh = {{new_thresh, 0, 0, 0, 0, 0, 0, 0}};
    storage_write(&THRESHOLD_KEY, &thresh);

    return_(1);
}

static void do_get_owners(void) {
    u256 owners;
    storage_read(&OWNERS_KEY, &owners);
    // Return count in low word
    return_(owners.w[0]);
}

static void do_get_threshold(void) {
    return_(get_threshold());
}

static void do_get_nonce(void) {
    return_(get_nonce());
}

int main(void) {
    uint32_t len = calldatalen();

    if (len < 1) {
        // Deploy
        deploy();
        return_(1);
    }

    calldatacopy(0x1000, 0, 1);
    uint8_t method = *(uint8_t*)0x1000;

    switch (method) {
        case METHOD_EXECUTE:
            do_execute();
            break;
        case METHOD_ADD_OWNER:
            do_add_owner();
            break;
        case METHOD_REMOVE_OWNER:
            do_remove_owner();
            break;
        case METHOD_SET_THRESHOLD:
            do_set_threshold();
            break;
        case METHOD_GET_OWNERS:
            do_get_owners();
            break;
        case METHOD_GET_THRESHOLD:
            do_get_threshold();
            break;
        case METHOD_GET_NONCE:
            do_get_nonce();
            break;
        default:
            return_(0);
    }

    return 0;
}