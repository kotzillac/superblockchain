# SPDX-License-Identifier: GPL-3.0-or-later

# C SDK for Dochacoin Smart Contracts

This SDK allows writing smart contracts for the Dochacoin blockchain in C, compiled to RV32I bytecode.

## Prerequisites

- **RISC-V GCC toolchain** (`riscv-none-elf-gcc`) - available from [xPack](https://github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack/releases)
- **Python 3.11+** - for build scripts and testing
- **Dochacoin node** - for deploying contracts

## Quick Start

```bash
# 1. Install RISC-V GCC (xPack recommended)
# Download from: https://github.com/xpack-dev-tools/riscv-none-elf-gcc-xpack/releases
# Extract to ./tools/ directory

# 2. Generate syscall numbers from the node's smartcontract.py
cd c_sdk
python generate_syscalls.py

# 3. Compile a contract
python build.py examples/counter/main.c counter.bin

# 4. Deploy via node (using RPC or CLI)
# The .bin file contains raw RV32I bytecode ready for deployment
```

## SDK Structure

```
c_sdk/
├── include/
│   ├── dochacoin.h          # Main types and constants
│   ├── syscalls.h           # Syscall wrappers (sload, sstore, etc.)
│   ├── string.h             # Basic string/memory functions
│   ├── stdint.h             # Freestanding stdint types
│   └── syscall_numbers.h    # Auto-generated from smartcontract.py
├── linker/
│   └── rv32i.ld             # Linker script for 4 MiB VM memory
├── lib/
│   └── crt0.S               # Startup code (_start → main())
├── examples/
│   ├── counter/             # Simple counter contract
│   ├── token/               # ERC20-like token
│   └── multisig/            # Threshold multisig
├── build.py                 # Compilation helper
├── generate_syscalls.py     # Auto-generate syscall_numbers.h
└── README.md                # This file
```

## API Reference

### Types (`dochacoin.h`)

```c
// 20-byte address (wallet or contract)
typedef struct { uint8_t bytes[20]; } address_t;

// 256-bit word (8 x 32-bit words = 32 bytes)
typedef struct { uint32_t w[8]; } u256;

// VM memory pointer (32-bit address in 4 MiB space)
typedef uint32_t vaddr_t;
```

### Syscall Wrappers (`syscalls.h`)

```c
// Storage
uint32_t sload(uint32_t key, vaddr_t out_buffer);
uint32_t sstore(uint32_t key, uint32_t value);

// Context
void caller(vaddr_t out);      // Write 20-byte caller address to out
void address(vaddr_t out);     // Write 20-byte contract address to out

// Calldata
uint32_t calldatalen(void);
uint32_t calldatacopy(vaddr_t dst, uint32_t offset, uint32_t len);

// Crypto
void blake3(vaddr_t data, uint32_t len, vaddr_t out);
int sigverify(vaddr_t pubkey_sig, vaddr_t msg, uint32_t msg_len);

// Control flow
void return_(uint32_t value);  // Success with 32-bit return value
void revert(void);             // Abort, discard storage changes

// Events
void log(vaddr_t *topics, uint32_t topics_count, vaddr_t data, uint32_t data_len);
```

### Memory Layout

- **VM Memory**: 4 MiB at `0x00000000`–`0x003FFFFF`
- **Stack**: Grows down from `0x00400000` (top of memory)
- **No heap**: Contracts use static allocation only

### Example: Counter Contract

```c
#include "dochacoin.h"
#include "syscalls.h"

#define COUNTER_KEY 0

int main(void) {
    uint32_t value = sload(COUNTER_KEY, 0x1000);
    value += 1;
    sstore(COUNTER_KEY, value);
    return_(value);
    return 0;
}
```

## Building Contracts

```bash
# Using the build helper
python build.py examples/counter/main.c counter.bin

# Or manually:
riscv-none-elf-gcc -march=rv32i -mabi=ilp32 \
  -nostdlib -nostartfiles -ffreestanding -fno-builtin \
  -O2 -g -Wall -Wextra \
  -I c_sdk/include \
  -T c_sdk/linker/rv32i.ld \
  c_sdk/lib/crt0.S examples/counter/main.c -o counter.elf

riscv-none-elf-objcopy -O binary --only-section=.text counter.elf counter.bin
```

## Testing

```bash
# Run all SDK tests
python -m pytest test_c_sdk.py -v

# Tests compile examples and execute them via the DVM
```

## Deployment

Contracts are deployed via kind=1 transaction (contract deploy):

1. Compile contract to `.bin` (raw RV32I bytecode)
2. Submit deploy transaction with `data = bytecode`
3. Contract address = `BLAKE3("dochacoin:contract:" + bytecode)[:20]`
4. Call via kind=2 transaction with calldata

## Limits

| Limit | Value |
|-------|-------|
| Max calldata | 1 MiB |
| Max log topics | 4 |
| Max topic size | 32 bytes |
| Max log data | 64 KiB |
| Return data | 8 bytes |
| VM memory | 4 MiB |

## Notes

- **No malloc/heap**: Use static memory allocation
- **No stdlib**: Only functions in `string.h` and syscall wrappers
- **Register ABI**: Syscalls use `a0`=num, `a1`–`a4`=args, `a6`=64-byte buffer
- **Gas**: Each instruction = 2 gas; host syscalls charge additional gas
- **Storage**: 256-bit keys/values; keys are namespaced per contract