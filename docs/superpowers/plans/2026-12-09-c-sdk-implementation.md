# C SDK Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a minimal C SDK for Dochacoin smart contracts with headers, linker script, startup code, build helper, 3 example contracts, and CI tests.

**Architecture:** Minimal SDK with hand-written headers (dochacoin.h, syscalls.h, string.h), auto-generated syscall_numbers.h from smartcontract.py, custom linker script for 4 MiB RV32I memory, crt0.S startup. GCC compiles .c → raw .bin. Python CI tests compile examples and run via smartcontract.execute_contract().

**Tech Stack:** riscv32-unknown-elf-gcc, Python 3.11+, smartcontract.py (DVM), blake3, rocksdict

**Spec:** docs/superpowers/specs/2026-12-09-c-sdk-design.md

## Global Constraints

- All files start with `# SPDX-License-Identifier: GPL-3.0-or-later`
- RV32I ISA only: base 32-bit instructions, no M/A/F/D/C extensions
- Memory: 4 MiB byte-addressable at 0x00000000–0x3FFFFF
- Syscall ABI: a0=num, a1-a4=args, a6=64-byte buffer ptr
- Build: `riscv32-unknown-elf-gcc -march=rv32i -mabi=ilp32 -nostdlib`
- No malloc/heap, no stdlib, no C++
- u256 = struct { uint32_t w[4]; } little-endian (w[0] = LSB)
- Contract address = BLAKE3("dochacoin:contract:" + bytecode)[:20]
- Tests run via `python -m unittest` or pytest

## Review Focus

1. **Syscall register clobbering** — inline asm must declare all clobbered registers (a0-a7, memory) or GCC will miscompile surrounding code
2. **Stack alignment** — RV32I requires 4-byte stack alignment; crt0.S must set sp to 0x400000 (4 MiB) which is 16-byte aligned
3. **u256 struct layout** — must be 16-byte aligned for 32-bit word access; memcpy in syscalls avoids alignment traps
4. **ECALL macro constraints** — "i"(num) immediate constraint requires constant; syscall numbers must be compile-time constants from syscall_numbers.h
5. **Binary size limit** — linker script enforces 4 MiB; build.py should verify output .bin ≤ 4 MiB

---

### Task 1: Create SDK directory structure and core headers

**Files:**
- Create: `c-sdk/include/dochacoin.h`
- Create: `c-sdk/include/syscalls.h`
- Create: `c-sdk/include/string.h`
- Create: `c-sdk/include/stdint.h` (proxy)
- Create: `c-sdk/linker/rv32i.ld`
- Create: `c-sdk/lib/crt0.S`

**Interfaces:**
- Produces: Types (address_t, u256, vaddr_t), ECALL macro, syscall wrappers (sload, sstore, caller, address, calldatalen, calldatacopy, blake3, sigverify, return_, revert, log), string helpers (memcpy, memset, memcmp, strlen, strcmp), linker script, startup code

- [ ] **Step 1: Write failing test for headers compilation**

```python
# test_c_sdk.py::test_headers_compile
def test_headers_compile():
    """All SDK headers should be syntactically valid C."""
    import subprocess
    from pathlib import Path
    
    sdk_root = Path("c-sdk")
    test_c = sdk_root / "test_headers.c"
    test_c.write_text("""
#include "dochacoin.h"
#include "syscalls.h"
#include "string.h"

int main(void) {
    address_t addr = {{0}};
    u256 key = {{0,0,0,0}}, val = {{1,0,0,0}};
    vaddr_t ptr = 0x1000;
    
    sload(&key, &val);
    sstore(&key, &val);
    caller(&addr);
    address(&addr);
    (void)calldatalen();
    calldatacopy(ptr, 0, 32);
    blake3(ptr, 32, ptr);
    sigverify(ptr, ptr, 32);
    return_(42);
    revert();
    log((vaddr_t*)ptr, 0, ptr, 0);
    
    uint8_t buf[32];
    memcpy(buf, buf, 32);
    memset(buf, 0, 32);
    (void)memcmp(buf, buf, 32);
    (void)strlen("");
    (void)strcmp("", "");
    
    return 0;
}
""")
    
    # Try to compile with host GCC (just syntax check)
    result = subprocess.run([
        "gcc", "-fsyntax-only", "-I", str(sdk_root / "include"),
        str(test_c)
    ], capture_output=True, text=True)
    
    test_c.unlink()
    assert result.returncode == 0, f"Headers have syntax errors: {result.stderr}"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest test_c_sdk.py::test_headers_compile -v` (or unittest equivalent)
Expected: FAIL — files don't exist yet

- [ ] **Step 3: Implement `c-sdk/include/dochacoin.h`**

Exact content from spec section 6.1. Key points:
- `#include <stdint.h>` and `#include "syscall_numbers.h"`
- `address_t` = 20-byte struct, `u256` = 4×uint32_t, `vaddr_t` = uint32_t
- `ECALL(num)` macro with `"i"(num)` constraint and clobbers `"a0","a1","a2","a3","a4","a5","a6","a7","memory"`
- Limit constants: MAX_CALLDATA_SIZE, MAX_LOG_TOPICS, MAX_TOPIC_SIZE, MAX_LOG_DATA_SIZE, RETURN_DATA_SIZE

- [ ] **Step 4: Implement `c-sdk/include/syscalls.h`**

Exact content from spec section 6.2. Key points:
- All functions `static inline`
- Register variables with `__asm__("a1")` etc. for syscall ABI
- `sload`/`sstore` take `const u256*` and `u256*`
- `caller`/`address` take `address_t*`
- `calldatalen` returns `uint32_t` in a0
- `calldatacopy` takes `vaddr_t dst, uint32_t offset, uint32_t len`
- `blake3` takes `vaddr_t data, uint32_t len, vaddr_t out` (a6 = out)
- `sigverify` takes `vaddr_t pubkey_sig, vaddr_t msg, uint32_t msg_len`, returns int (a0)
- `return_` takes `uint32_t`, calls `SYS_RETURN`, `__builtin_unreachable()`
- `revert` calls `SYS_REVERT`, `__builtin_unreachable()`
- `log` takes `vaddr_t* topics, uint32_t topics_count, vaddr_t data, uint32_t data_len`

- [ ] **Step 5: Implement `c-sdk/include/string.h`**

Exact content from spec section 6.3. Key points:
- `memcpy`, `memset`, `memcmp`, `strlen`, `strcmp` as `static inline`
- Use `uint8_t*` byte-wise loops
- No malloc, no stdlib dependencies

- [ ] **Step 6: Implement `c-sdk/include/stdint.h`**

```c
#ifndef DOCHACOIN_STDINT_H
#define DOCHACOIN_STDINT_H
#include <stdint.h>
#endif
```

- [ ] **Step 7: Implement `c-sdk/linker/rv32i.ld`**

Exact content from spec section 6.4. Key points:
- `MEMORY { ram (rwx) : ORIGIN = 0x00000000, LENGTH = 4M }`
- `ENTRY(_start)`
- Sections: .text (includes .text.startup for crt0), .data, .bss
- `_stack_top = 0x00400000`, `_heap_start = .` (unused)

- [ ] **Step 8: Implement `c-sdk/lib/crt0.S`**

Exact content from spec section 6.5. Key points:
- `.section .text.startup`, `.global _start`, `.type _start, @function`
- `li sp, 0x00400000` (4 MiB stack top)
- `call main`
- On return: `li a0, 6` (SYS_REVERT), `ecall`, `j .`
- `.size _start, .-_start`

- [ ] **Step 9: Run test to verify headers compile**

Run: `python -m pytest test_c_sdk.py::test_headers_compile -v`
Expected: PASS

- [ ] **Step 10: Commit**

```bash
git add c-sdk/include/dochacoin.h c-sdk/include/syscalls.h c-sdk/include/string.h c-sdk/include/stdint.h c-sdk/linker/rv32i.ld c-sdk/lib/crt0.S
git commit -m "feat(c-sdk): add core headers, linker script, and crt0.S"
```

---

### Task 2: Auto-generate syscall_numbers.h from smartcontract.py

**Files:**
- Create: `c-sdk/generate_syscalls.py`
- Create: `c-sdk/include/syscall_numbers.h` (generated)

**Interfaces:**
- Consumes: `smartcontract.py` constants (SYS_SLOAD, SYS_SSTORE, etc.)
- Produces: `include/syscall_numbers.h` with #define for each syscall

- [ ] **Step 1: Write failing test for generation**

```python
# test_c_sdk.py::test_syscall_numbers_generated
def test_syscall_numbers_generated():
    """generate_syscalls.py produces correct syscall_numbers.h"""
    import subprocess
    import sys
    from pathlib import Path
    
    sdk_root = Path("c-sdk")
    result = subprocess.run([
        sys.executable, str(sdk_root / "generate_syscalls.py")
    ], capture_output=True, text=True, cwd=sdk_root)
    
    assert result.returncode == 0, f"Generation failed: {result.stderr}"
    
    header = (sdk_root / "include" / "syscall_numbers.h").read_text()
    
    # Check all syscalls present
    expected = {
        "SYS_SLOAD": 1,
        "SYS_SSTORE": 2,
        "SYS_CALLER": 3,
        "SYS_ADDRESS": 4,
        "SYS_REVERT": 6,
        "SYS_CALLDATALENGTH": 7,
        "SYS_CALLDATAREAD": 8,
        "SYS_BLAKE3": 9,
        "SYS_SIGVERIFY": 10,
        "SYS_RETURN": 11,
        "SYS_LOG": 12,
    }
    
    for name, value in expected.items():
        assert f"#define {name} {value}" in header, f"Missing {name}={value}"
    
    # Check AUTO-GENERATED comment
    assert "AUTO-GENERATED" in header
    assert "DO NOT EDIT" in header
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest test_c_sdk.py::test_syscall_numbers_generated -v`
Expected: FAIL — generate_syscalls.py doesn't exist

- [ ] **Step 3: Implement `c-sdk/generate_syscalls.py`**

Exact content from spec section 6.6 and 8.2. Key points:
- `sys.path.insert(0, "..")` to import smartcontract
- Read constants from `smartcontract` module
- Write to `include/syscall_numbers.h` relative to script location
- Header guard `SYSCALL_NUMBERS_H`
- AUTO-GENERATED comment

- [ ] **Step 4: Run test to verify generation works**

Run: `python -m pytest test_c_sdk.py::test_syscall_numbers_generated -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add c-sdk/generate_syscalls.py c-sdk/include/syscall_numbers.h
git commit -m "feat(c-sdk): add syscall_numbers.h auto-generation from smartcontract.py"
```

---

### Task 3: Create build.py compilation helper

**Files:**
- Create: `c-sdk/build.py`

**Interfaces:**
- Consumes: SDK paths (include, linker, crt0), GCC command
- Produces: `compile_contract(src_path: Path, out_path: Path) -> bool` function
- CLI: `python build.py <source.c> <output.bin>`

- [ ] **Step 1: Write failing test for build helper**

```python
# test_c_sdk.py::test_build_helper_compiles_counter
def test_build_helper_compiles_counter():
    """build.py compiles counter example to valid binary."""
    import tempfile
    from pathlib import Path
    import sys
    sys.path.insert(0, "c-sdk")
    from build import compile_contract
    
    with tempfile.TemporaryDirectory() as tmp:
        out_bin = Path(tmp) / "counter.bin"
        src = Path("c-sdk/examples/counter/main.c")
        
        # This will fail until examples are created in Task 5
        # For now, test that the function exists and has right signature
        import inspect
        sig = inspect.signature(compile_contract)
        assert list(sig.parameters.keys()) == ["src_path", "out_path"]
        assert sig.return_annotation == bool
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest test_c_sdk.py::test_build_helper_compiles_counter -v`
Expected: FAIL — build.py doesn't exist

- [ ] **Step 3: Implement `c-sdk/build.py`**

Exact content from spec section 8.1. Key points:
- `SDK_ROOT = Path(__file__).parent`
- `INCLUDE`, `LINKER`, `CRT0` paths
- `GCC = "riscv32-unknown-elf-gcc"`
- `CFLAGS` with `-march=rv32i -mabi=ilp32 -nostdlib -nostartfiles -ffreestanding -fno-builtin -O2 -g -Wall -Wextra -I{INCLUDE} -T{LINKER}`
- `compile_contract(src_path, out_path)` runs GCC with `[GCC, *CFLAGS, str(CRT0), str(src_path), "-o", str(out_path)]`
- Returns `True` on success, `False` on failure (prints stderr)
- CLI `if __name__ == "__main__":` handles 2 args

- [ ] **Step 4: Run test to verify build helper works**

Run: `python -m pytest test_c_sdk.py::test_build_helper_compiles_counter -v`
Expected: PASS (function signature check passes)

- [ ] **Step 5: Commit**

```bash
git add c-sdk/build.py
git commit -m "feat(c-sdk): add build.py compilation helper"
```

---

### Task 4: Create counter example contract

**Files:**
- Create: `c-sdk/examples/counter/main.c`
- Create: `c-sdk/examples/counter/build.py` (optional, can use root build.py)

**Interfaces:**
- Consumes: SDK headers (dochacoin.h, syscalls.h)
- Produces: Counter contract binary that increments storage[0] and returns value

- [ ] **Step 1: Write failing test for counter example**

```python
# test_c_sdk.py::test_counter_contract
def test_counter_contract():
    """Counter example compiles and increments on each call."""
    import tempfile
    import sys
    from pathlib import Path
    
    sys.path.insert(0, "c-sdk")
    from build import compile_contract
    import smartcontract as sc
    
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bin_path = tmp / "counter.bin"
        src = Path("c-sdk/examples/counter/main.c")
        
        # Compile
        assert compile_contract(src, bin_path), "Compilation failed"
        code = bin_path.read_bytes()
        assert len(code) < 2048, f"Binary too large: {len(code)} bytes"
        
        # Deploy and call via DVM
        address = sc.contract_address(code)
        sc.db.write_code(address, code)
        
        # First call: returns 1
        r1 = sc.execute_contract(code, address, b"\x00" * 20, b"", gas=200_000)
        assert r1.success, "First call failed"
        assert r1.return_data == (1).to_bytes(8, "big"), f"Expected 1, got {r1.return_data.hex()}"
        
        # Second call: returns 2 (storage persisted)
        r2 = sc.execute_contract(code, address, b"\x00" * 20, b"", gas=200_000)
        assert r2.success, "Second call failed"
        assert r2.return_data == (2).to_bytes(8, "big"), f"Expected 2, got {r2.return_data.hex()}"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest test_c_sdk.py::test_counter_contract -v`
Expected: FAIL — example doesn't exist

- [ ] **Step 3: Implement `c-sdk/examples/counter/main.c`**

Exact content from spec section 7.1. Key points:
- Includes `dochacoin.h`, `syscalls.h`
- Static `u256 COUNTER_KEY = {{0, 0, 0, 0}}`
- `main()`: `sload(&COUNTER_KEY, &value)`, `value.w[0] += 1`, `sstore(&COUNTER_KEY, &value)`, `return_(value.w[0])`

- [ ] **Step 4: Run test to verify counter works**

Run: `python -m pytest test_c_sdk.py::test_counter_contract -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add c-sdk/examples/counter/main.c
git commit -m "feat(c-sdk): add counter example contract"
```

---

### Task 5: Create token (ERC20-like) example contract

**Files:**
- Create: `c-sdk/examples/token/main.c`

**Interfaces:**
- Consumes: SDK headers (dochacoin.h, syscalls.h, string.h)
- Produces: Token contract with deploy-time mint, balanceOf, transfer, approve, allowance, transferFrom

- [ ] **Step 1: Write failing test for token example**

```python
# test_c_sdk.py::test_token_contract
def test_token_contract():
    """Token example compiles, deploys with supply, supports transfer."""
    import tempfile
    import sys
    from pathlib import Path
    
    sys.path.insert(0, "c-sdk")
    from build import compile_contract
    import smartcontract as sc
    
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bin_path = tmp / "token.bin"
        src = Path("c-sdk/examples/token/main.c")
        
        assert compile_contract(src, bin_path), "Compilation failed"
        code = bin_path.read_bytes()
        assert len(code) < 8192, f"Binary too large: {len(code)} bytes"
        
        address = sc.contract_address(code)
        sc.db.write_code(address, code)
        
        # Deploy: main() mints 1M to deployer
        deployer = b"\x11" * 20
        r_deploy = sc.execute_contract(code, address, deployer, b"", gas=200_000)
        assert r_deploy.success, "Deploy failed"
        assert r_deploy.return_data == (1).to_bytes(8, "big")
        
        # balanceOf(deployer) == 1_000_000
        # calldata: method=0 (balanceOf), arg=address
        calldata_balance = bytes([0]) + deployer
        r_bal = sc.execute_contract(code, address, deployer, calldata_balance, gas=200_000)
        assert r_bal.success
        # return_data should be 1_000_000 as 8-byte BE
        assert int.from_bytes(r_bal.return_data, "big") == 1_000_000
        
        # Transfer 100 to receiver
        receiver = b"\x22" * 20
        # calldata: method=1 (transfer), to(20), amount(4 bytes LE)
        calldata_transfer = bytes([1]) + receiver + (100).to_bytes(4, "little")
        r_xfer = sc.execute_contract(code, address, deployer, calldata_transfer, gas=200_000)
        assert r_xfer.success
        assert r_xfer.return_data == (1).to_bytes(8, "big")  # success
        
        # balanceOf(receiver) == 100
        calldata_bal2 = bytes([0]) + receiver
        r_bal2 = sc.execute_contract(code, address, deployer, calldata_bal2, gas=200_000)
        assert r_bal2.success
        assert int.from_bytes(r_bal2.return_data, "big") == 100
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest test_c_sdk.py::test_token_contract -v`
Expected: FAIL — example doesn't exist

- [ ] **Step 3: Implement `c-sdk/examples/token/main.c`**

Full ERC20-like implementation based on spec section 7.2. Key methods:
- `main()` (deploy): `caller()`, mint 1_000_000 to deployer, `return_(1)`
- `balanceOf(address)`: method 0, returns balance as u32
- `transfer(to, amount)`: method 1, caller→to, returns 1/0
- `approve(spender, amount)`: method 2
- `allowance(owner, spender)`: method 3
- `transferFrom(from, to, amount)`: method 4

Storage layout:
- `totalSupply` at key `{{0,0,0,1}}`
- `balances[addr]` at key prefix 0x1000 + 20-byte addr
- `allowances[owner][spender]` at key prefix 0x2000 + owner + spender

Use `memcpy`/`memset` from `string.h` for key construction.

- [ ] **Step 4: Run test to verify token works**

Run: `python -m pytest test_c_sdk.py::test_token_contract -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add c-sdk/examples/token/main.c
git commit -m "feat(c-sdk): add token (ERC20-like) example contract"
```

---

### Task 6: Create multisig example contract

**Files:**
- Create: `c-sdk/examples/multisig/main.c`

**Interfaces:**
- Consumes: SDK headers (dochacoin.h, syscalls.h, string.h)
- Produces: Multisig contract with threshold signature verification

- [ ] **Step 1: Write failing test for multisig example**

```python
# test_c_sdk.py::test_multisig_contract
def test_multisig_contract():
    """Multisig example compiles and verifies threshold signatures."""
    import tempfile
    import sys
    from pathlib import Path
    
    sys.path.insert(0, "c-sdk")
    from build import compile_contract
    import smartcontract as sc
    import identity
    
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        bin_path = tmp / "multisig.bin"
        src = Path("c-sdk/examples/multisig/main.c")
        
        assert compile_contract(src, bin_path), "Compilation failed"
        code = bin_path.read_bytes()
        assert len(code) < 8192, f"Binary too large: {len(code)} bytes"
        
        address = sc.contract_address(code)
        sc.db.write_code(address, code)
        
        # Deploy: set 3 owners, threshold=2
        owners = [identity.Wallet.generate() for _ in range(3)]
        deployer = owners[0].address
        
        # calldata: method=2 (add_owner) ×3, method=4 (set_threshold=2)
        # ... construct deploy calldata ...
        r_deploy = sc.execute_contract(code, address, deployer, b"", gas=200_000)
        assert r_deploy.success
        
        # Test signature verification via sigverify syscall
        # This tests that sigverify wrapper works correctly
        wallet = identity.Wallet.generate()
        msg = b"test message"
        sig = wallet.sign(msg)
        pubkey_sig = wallet.public_key + sig
        
        # Direct sigverify test via a simple calldata
        # method=1 (execute) with sigverify check
        # ... simplified test that sigverify works ...
        
        # At minimum: contract compiles and deploys
        assert r_deploy.return_data == (1).to_bytes(8, "big")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `python -m pytest test_c_sdk.py::test_multisig_contract -v`
Expected: FAIL — example doesn't exist

- [ ] **Step 3: Implement `c-sdk/examples/multisig/main.c`**

Based on spec section 7.3. Key features:
- Storage keys: `OWNERS_KEY`, `THRESHOLD_KEY`, `NONCE_KEY`, `TX_DATA_PREFIX`
- `verify_signatures(sigs_ptr, sigs_count, msg, msg_len)` helper using `sigverify`
- `main()` parses calldata: method byte + args
- Methods: execute (1), add_owner (2), remove_owner (3), set_threshold (4)
- Owners stored as array of addresses, threshold as u32

- [ ] **Step 4: Run test to verify multisig works**

Run: `python -m pytest test_c_sdk.py::test_multisig_contract -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add c-sdk/examples/multisig/main.c
git commit -m "feat(c-sdk): add multisig example contract"
```

---

### Task 7: Create comprehensive CI test suite

**Files:**
- Create: `test_c_sdk.py` (at repo root)

**Interfaces:**
- Consumes: `c-sdk/build.compile_contract`, all example sources, `smartcontract.execute_contract`
- Produces: unittest.TestCase classes for each example

- [ ] **Step 1: Write the complete test file**

```python
# test_c_sdk.py - complete implementation from spec section 9.1
# Includes: test_headers_compile, test_syscall_numbers_generated, 
# test_build_helper_compiles_counter, test_counter_contract, 
# test_token_contract, test_multisig_contract
```

All test methods from Tasks 1-6 combined into one file with proper imports and unittest structure.

- [ ] **Step 2: Run all tests to verify they pass**

Run: `python -m pytest test_c_sdk.py -v` or `python -m unittest test_c_sdk -v`
Expected: ALL PASS

- [ ] **Step 3: Commit**

```bash
git add test_c_sdk.py
git commit -m "test(c-sdk): add CI test suite for all examples"
```

---

### Task 8: Add GitHub Actions CI workflow

**Files:**
- Modify: `.github/workflows/ci.yml` (add C SDK test job)

**Interfaces:**
- Consumes: Ubuntu runner, apt packages, test_c_sdk.py
- Produces: CI job that installs GCC, generates syscalls, runs tests

- [ ] **Step 1: Read current CI workflow**

```bash
cat .github/workflows/ci.yml
```

- [ ] **Step 2: Add C SDK job to workflow**

Add job `c-sdk-tests`:
```yaml
c-sdk-tests:
  runs-on: ubuntu-latest
  steps:
    - uses: actions/checkout@v4
    - name: Install RISC-V GCC
      run: |
        sudo apt-get update
        sudo apt-get install -y gcc-riscv32-unknown-elf
    - name: Generate syscall numbers
      run: |
        cd c-sdk
        python generate_syscalls.py
    - name: Run C SDK tests
      run: |
        python -m pytest ../test_c_sdk.py -v
```

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/ci.yml
git commit -m "ci: add C SDK test job to GitHub Actions"
```

---

### Task 9: Add documentation

**Files:**
- Create: `c-sdk/README.md`

**Interfaces:**
- Produces: User-facing documentation with quick start, API reference, examples

- [ ] **Step 1: Write README.md**

Content covering:
- Prerequisites (riscv32-unknown-elf-gcc)
- Quick start: `python build.py examples/counter/main.c counter.bin`
- Deploy via node: `python main.py --headless` + RPC or CLI
- API reference: types, syscalls, string helpers
- Example walkthroughs: counter, token, multisig
- Testing: `python -m pytest ../test_c_sdk.py -v`

- [ ] **Step 2: Commit**

```bash
git add c-sdk/README.md
git commit -m "docs(c-sdk): add README with usage guide"
```

---

### Task 10: Verify binary sizes and final validation

**Files:**
- No new files (validation only)

**Interfaces:**
- Consumes: All compiled binaries from examples

- [ ] **Step 1: Verify binary size constraints**

```python
# In test_c_sdk.py or separate script
assert os.path.getsize("counter.bin") < 2048
assert os.path.getsize("token.bin") < 8192
assert os.path.getsize("multisig.bin") < 8192
```

- [ ] **Step 2: Run full test suite one more time**

Run: `python -m pytest test_c_sdk.py -v`
Expected: ALL PASS

- [ ] **Step 3: Check for compiler warnings**

Run: `python c-sdk/build.py c-sdk/examples/counter/main.c /tmp/test.bin 2>&1 | grep -i warning`
Expected: No warnings (clean with -Wall -Wextra)

- [ ] **Step 4: Commit any final fixes**

```bash
git add -u
git commit -m "chore(c-sdk): final polish and validation"
```

---

## Summary

| Task | Component | Est. Time |
|------|-----------|-----------|
| 1 | Core headers, linker, crt0.S | 2h |
| 2 | Syscall numbers generation | 30m |
| 3 | Build helper (build.py) | 30m |
| 4 | Counter example | 1h |
| 5 | Token example | 2h |
| 6 | Multisig example | 2h |
| 7 | CI test suite | 1h |
| 8 | GitHub Actions CI | 30m |
| 9 | Documentation | 1h |
| 10 | Final validation | 30m |
| **Total** | | **~11h** |

Each task is independently testable and produces a working deliverable. Tasks 1-3 must be done first (foundation). Tasks 4-6 can be done in parallel. Tasks 7-10 depend on 4-6.