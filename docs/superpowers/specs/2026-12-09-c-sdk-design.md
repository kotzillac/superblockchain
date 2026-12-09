# SPDX-License-Identifier: GPL-3.0-or-later

# C SDK для смарт-контрактов Dochacoin — Design Doc

## 1. Intent & Why

Позволить разработчикам писать смарт-контракты на C вместо ручного ассемблера RV32I. Сейчас контракты пишутся через `smartcontract.assemble()` — это низкоуровнево, подвержено ошибкам и неудобно для сложной логики.

C SDK даст:
- Привычный синтаксис C с типами и функциями
- Безопасные обёртки над syscalls DVM
- Стандартный тулчейн (GCC) для сборки в RV32I байткод
- Примеры и тесты, проверяемые в CI

**Целевая аудитория**: разработчики контрактов, знающие C, не желающие учить RV32I ассемблер.

---

## 2. Goals / Non-Goals / Anti-Goals

### Goals
- [ ] Заголовочные файлы: `dochacoin.h`, `syscalls.h`, `string.h`
- [ ] Линкер-скрипт `rv32i.ld` для 4 MiB адресного пространства
- [ ] Ассемблерный стартап `crt0.S` (`_start` → `main()`)
- [ ] Python-хелпер `build.py` для компиляции `.c` → `.bin`
- [ ] 3 примера контрактов: `counter`, `token` (ERC20-like), `multisig`
- [ ] CI-тесты: компиляция примеров + прогон через `smartcontract.execute_contract()`
- [ ] Автогенерация `syscall_numbers.h` из `smartcontract.py`

### Non-Goals
- Мalloc/free/heap — контракты работают со статической памятью
- Динамическое связывание / shared libraries
- Полноценная libc (stdio, malloc, pthreads)
- C++ поддержка
- Оптимизирующий компилятор (GCC -O2 достаточно)
- Формальная верификация контрактов

### Anti-Goals
- Не должно требовать нестандартных инструментов кроме GCC
- Не должно вводить runtime-overhead сверх syscallов
- Не должно допускать небезопасные паттерны (буферные переполнения в syscall-аргументах)

---

## 3. Constraints

| Constraint | Details |
|------------|---------|
| **RV32I ISA** | Только базовые 32-битные инструкции: ALU, load/store, branch, jal/jalr, lui/auipc, ecall. Нет M/A/F/D/C расширений. |
| **Память** | 4 MiB (1048576 слов × 4 байта), байт-адресуемая. Адреса 0x000000–0x3FFFFF. |
| **Регистры** | 32 регистра x0–x31. ABI: a0–a7 = x10–x17. x0=zero, x1=ra, x2=sp. |
| **Syscall ABI** | a0=номер, a1–a4=аргументы, a6=указатель на 64-байтовый буфер. Возврат: буфер + a0. |
| **Gas** | Каждая инструкция = 2 gas. Syscall хост-работы оплачиваются отдельно через `dvm.charge_gas()`. |
| **Сборка** | `riscv32-unknown-elf-gcc -march=rv32i -mabi=ilp32 -nostdlib` |
| **Транзакция** | kind=2 (call): `data` = calldata (сырые байты). kind=1 (deploy): `data` = байткод контракта. |
| **Адрес контракта** | `BLAKE3("dochacoin:contract:" + bytecode)[:20]` |

---

## 4. Approaches Considered

| Approach | Description | Trade-offs | Decision |
|----------|-------------|------------|----------|
| **Minimal SDK (chosen)** | Ручные заголовки + автогенерация только `syscall_numbers.h`. crt0.S, string.h, syscalls.h пишем вручную. | + Полный контроль, минимум зависимостей, понятный байткод<br>- Нужно написать string.h, crt0.S вручную | ✅ Выбран |
| **newlib-nano** | Подключаем newlib-nano как submodule, линкуем против неё. | + Готовая libc, malloc, printf<br>- ~200KB overhead, syscalls не совпадают с DVM, сложнее сборка | ❌ Отклонён |
| **Full codegen from Python** | `smartcontract.py` — единственный источник правды. Скрипт генерирует все .h и .ld. | + Невозможно рассинхронизировать ABI<br>- Python становится обязательной зависимостью для сборки, шаг генерации в toolchain | ❌ Отклонён |

---

## 5. SDK Structure

```
c-sdk/
├── include/
│   ├── dochacoin.h           # Основной заголовок: типы, макросы ECALL, константы
│   ├── syscalls.h            # Обёртки syscalls: sload, sstore, calldata_*, blake3, log, sigverify, return_, revert
│   ├── string.h              # memcpy, memset, memcmp, strlen, strcmp (без malloc)
│   ├── stdint.h              # Прокси к стандартному stdint.h тулчейна
│   └── syscall_numbers.h     # АВТОГЕНЕРИРУЕТСЯ из smartcontract.py (SYS_SLOAD=1, ...)
├── linker/
│   └── rv32i.ld              # Линкер-скрипт: MEMORY 4M, SECTIONS .text/.data/.bss
├── lib/
│   └── crt0.S                # Ассемблерный стартап: _start → main(), sp=0x400000
├── examples/
│   ├── counter/              # storage[0]++, return value
│   │   ├── main.c
│   │   └── build.py          # Вызывает GCC с правильными флагами
│   ├── token/                # ERC20-like: balanceOf, transfer, approve, allowance
│   │   ├── main.c
│   │   └── build.py
│   └── multisig/             # threshold sigverify + storage
│       ├── main.c
│       └── build.py
├── build.py                  # Общий хелпер: compile_contract(src, out_bin)
└── test_c_sdk.py             # CI-тесты: компиляция + прогон через smartcontract.execute_contract()
```

---

## 6. API Design

### 6.1 Types (`dochacoin.h`)

```c
#ifndef DOCHACOIN_H
#define DOCHACOIN_H

#include <stdint.h>
#include "syscall_numbers.h"

// 20-байтовый адрес (кошелек или контракт)
typedef struct { uint8_t bytes[20]; } address_t;

// 256-битное слово (storage key/value, hash)
typedef struct { uint32_t w[4]; } u256;

// Указатель на VM память (32-битный адрес в 4 MiB пространстве)
typedef uint32_t vaddr_t;

// Результат syscall (для функций, возвращающих статус)
typedef int32_t syscall_result_t;

// ECALL макрос: вставляет инструкцию ecall с заданным номером в a0
#define ECALL(num) __asm__ volatile ("li a0, %0; ecall" :: "i"(num) : "a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7", "memory")

// Константы лимитов
#define MAX_CALLDATA_SIZE   (1 << 20)   // 1 MiB
#define MAX_LOG_TOPICS      4
#define MAX_TOPIC_SIZE      32
#define MAX_LOG_DATA_SIZE   (1 << 16)   // 64 KiB
#define RETURN_DATA_SIZE    8           // байт, возвращаемых через RETURN

#endif
```

### 6.2 Syscall Wrappers (`syscalls.h`)

```c
#ifndef SYSCALLS_H
#define SYSCALLS_H

#include "dochacoin.h"

// --- Storage ---
// sload: key -> out_value. Возвращает 0 при успехе.
static inline syscall_result_t sload(const u256 *key, u256 *out) {
    register const u256 *a1 __asm__("a1") = key;
    register u256 *a2 __asm__("a2") = out;
    ECALL(SYS_SLOAD);
    return 0; // a0 содержит значение, out заполнен через буфер
}

// sstore: key, value -> 1 при успехе
static inline syscall_result_t sstore(const u256 *key, const u256 *value) {
    register const u256 *a1 __asm__("a1") = key;
    register const u256 *a2 __asm__("a2") = value;
    ECALL(SYS_SSTORE);
    return 0;
}

// --- Context ---
// caller: out_address <- адрес вызывающего
static inline void caller(address_t *out) {
    register address_t *a1 __asm__("a1") = out;
    ECALL(SYS_CALLER);
}

// address: out_address <- адрес этого контракта
static inline void address(address_t *out) {
    register address_t *a1 __asm__("a1") = out;
    ECALL(SYS_ADDRESS);
}

// --- Calldata ---
// calldatalen: возвращает длину calldata в байтах
static inline uint32_t calldatalen(void) {
    register uint32_t ret __asm__("a0");
    ECALL(SYS_CALLDATALENGTH);
    return ret;
}

// calldatacopy: копирует calldata[offset:offset+len] в VM память по dst
// Возвращает скопированные байты (может быть < len если offset+len > calldatalen)
static inline uint32_t calldatacopy(vaddr_t dst, uint32_t offset, uint32_t len) {
    register vaddr_t a1 __asm__("a1") = dst;
    register uint32_t a2 __asm__("a2") = offset;
    register uint32_t a3 __asm__("a3") = len;
    ECALL(SYS_CALLDATAREAD);
    return 0; // a0 = copied
}

// --- Crypto ---
// blake3: хеширует data[0:len] в VM памяти, кладёт 32-байтовый digest в out (в VM памяти)
static inline void blake3(vaddr_t data, uint32_t len, vaddr_t out) {
    register vaddr_t a1 __asm__("a1") = data;
    register uint32_t a2 __asm__("a2") = len;
    register vaddr_t a6 __asm__("a6") = out; // 64-байтовый буфер, используется первые 32
    ECALL(SYS_BLAKE3);
}

// sigverify: проверяет ed25519 подпись
// pubkey_sig: 96 байт в VM памяти (32 байта pubkey + 64 байта signature)
// msg: сообщение в VM памяти, msg_len байт
// Возвращает 1 если валидно, 0 если нет
static inline int sigverify(vaddr_t pubkey_sig, vaddr_t msg, uint32_t msg_len) {
    register vaddr_t a1 __asm__("a1") = pubkey_sig;
    register vaddr_t a2 __asm__("a2") = msg;
    register uint32_t a3 __asm__("a3") = msg_len;
    ECALL(SYS_SIGVERIFY);
    return 0; // a0 = 1/0
}

// --- Control flow ---
// return_: успешное завершение с 32-битным значением (расширяется до 8 байт BE)
static inline void return_(uint32_t value) {
    register uint32_t a1 __asm__("a1") = value;
    ECALL(SYS_RETURN);
    __builtin_unreachable();
}

// revert: немедленный откат изменений storage
static inline void revert(void) {
    ECALL(SYS_REVERT);
    __builtin_unreachable();
}

// --- Events ---
// log: эмитит событие с topics и data
// topics: массив указателей на 32-байтовые топики в VM памяти (макс 4)
// topics_count: количество топиков
// data: указатель на данные в VM памяти
// data_len: длина данных
static inline void log(vaddr_t *topics, uint32_t topics_count, vaddr_t data, uint32_t data_len) {
    register vaddr_t a1 __asm__("a1") = (vaddr_t)topics;
    register uint32_t a2 __asm__("a2") = topics_count;
    register vaddr_t a3 __asm__("a3") = data;
    register uint32_t a4 __asm__("a4") = data_len;
    ECALL(SYS_LOG);
}

#endif
```

### 6.3 String Helpers (`string.h`)

```c
#ifndef STRING_H
#define STRING_H

#include <stddef.h>
#include <stdint.h>

static inline void *memcpy(void *dst, const void *src, size_t n) {
    uint8_t *d = (uint8_t *)dst;
    const uint8_t *s = (const uint8_t *)src;
    while (n--) *d++ = *s++;
    return dst;
}

static inline void *memset(void *s, int c, size_t n) {
    uint8_t *p = (uint8_t *)s;
    while (n--) *p++ = (uint8_t)c;
    return s;
}

static inline int memcmp(const void *s1, const void *s2, size_t n) {
    const uint8_t *p1 = (const uint8_t *)s1;
    const uint8_t *p2 = (const uint8_t *)s2;
    while (n--) {
        int diff = *p1++ - *p2++;
        if (diff) return diff;
    }
    return 0;
}

static inline size_t strlen(const char *s) {
    size_t n = 0;
    while (*s++) n++;
    return n;
}

static inline int strcmp(const char *s1, const char *s2) {
    while (*s1 && *s1 == *s2) { s1++; s2++; }
    return (unsigned char)*s1 - (unsigned char)*s2;
}

#endif
```

### 6.4 Linker Script (`linker/rv32i.ld`)

```ld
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
```

### 6.5 Startup Code (`lib/crt0.S`)

```asm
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
```

### 6.6 Auto-generated `syscall_numbers.h`

Сгенерируется скриптом `c-sdk/generate_syscalls.py` из `smartcontract.py`:

```c
/* AUTO-GENERATED from smartcontract.py - DO NOT EDIT */

#ifndef SYSCALL_NUMBERS_H
#define SYSCALL_NUMBERS_H

#define SYS_SLOAD           1
#define SYS_SSTORE          2
#define SYS_CALLER          3
#define SYS_ADDRESS         4
#define SYS_REVERT          6
#define SYS_CALLDATALENGTH  7
#define SYS_CALLDATAREAD    8
#define SYS_BLAKE3          9
#define SYS_SIGVERIFY       10
#define SYS_RETURN          11
#define SYS_LOG             12

#endif
```

---

## 7. Example Contracts

### 7.1 Counter (`examples/counter/main.c`)

```c
#include "dochacoin.h"
#include "syscalls.h"

static u256 COUNTER_KEY = {{0, 0, 0, 0}};

int main(void) {
    u256 value;
    sload(&COUNTER_KEY, &value);
    
    // value.w[0]++ (little-endian 32-bit word 0)
    value.w[0] += 1;
    
    sstore(&COUNTER_KEY, &value);
    return_(value.w[0]);
    
    // unreachable
    return 0;
}
```

### 7.2 Token ERC20-like (`examples/token/main.c`)

```c
#include "dochacoin.h"
#include "syscalls.h"
#include "string.h"

#define BALANCES_PREFIX 0x1000  // base key for balances mapping
#define ALLOWANCES_PREFIX 0x2000 // base key for allowances mapping

// Вспомогательные функции для работы с u256 как ключами mapping
static void make_balance_key(address_t *addr, u256 *out) {
    memset(out, 0, sizeof(u256));
    out->w[0] = BALANCES_PREFIX;
    memcpy(&out->w[1], addr->bytes, 20);  // w[1]..w[1]+4 слова = 20 байт
}

static void make_allowance_key(address_t *owner, address_t *spender, u256 *out) {
    memset(out, 0, sizeof(u256));
    out->w[0] = ALLOWANCES_PREFIX;
    memcpy(&out->w[1], owner->bytes, 20);
    memcpy(&out->w[3], spender->bytes, 20); // simplified
}

// totalSupply
uint32_t totalSupply(void) {
    u256 key = {{0, 0, 0, 1}}; // special key
    u256 val;
    sload(&key, &val);
    return val.w[0];
}

// balanceOf
uint32_t balanceOf(address_t *addr) {
    u256 key, val;
    make_balance_key(addr, &key);
    sload(&key, &val);
    return val.w[0];
}

// transfer
int transfer(address_t *to, uint32_t amount) {
    address_t from;
    caller(&from);
    
    u256 from_key, to_key;
    make_balance_key(&from, &from_key);
    make_balance_key(to, &to_key);
    
    u256 from_bal, to_bal;
    sload(&from_key, &from_bal);
    sload(&to_key, &to_bal);
    
    if (from_bal.w[0] < amount) return_(0);
    
    from_bal.w[0] -= amount;
    to_bal.w[0] += amount;
    
    sstore(&from_key, &from_bal);
    sstore(&to_key, &to_bal);
    
    return_(1);
}

// approve, allowance, transferFrom — аналогично
int main(void) {
    // entry point для деплоя: инициализация totalSupply у caller
    address_t deployer;
    caller(&deployer);
    
    u256 supply_key = {{0, 0, 0, 1}};
    u256 supply = {{1000000, 0, 0, 0}}; // 1M tokens
    sstore(&supply_key, &supply);
    
    u256 bal_key;
    make_balance_key(&deployer, &bal_key);
    sstore(&bal_key, &supply);
    
    return_(1);
}
```

### 7.3 Multisig (`examples/multisig/main.c`)

```c
#include "dochacoin.h"
#include "syscalls.h"
#include "string.h"

#define OWNERS_KEY      {{0, 0, 0, 10}}
#define THRESHOLD_KEY   {{0, 0, 0, 11}}
#define NONCE_KEY       {{0, 0, 0, 12}}
#define TX_DATA_PREFIX  0x3000

// verify_signatures: проверяет threshold подписей
int verify_signatures(vaddr_t sigs_ptr, uint32_t sigs_count, vaddr_t msg, uint32_t msg_len) {
    // sigs_ptr: массив из sigs_count структур {pubkey[32], sig[64]}
    // Возвращает 1 если достаточно валидных подписей >= threshold
    u256 threshold_val;
    sload(&THRESHOLD_KEY, &threshold_val);
    uint32_t threshold = threshold_val.w[0];
    
    uint32_t valid = 0;
    for (uint32_t i = 0; i < sigs_count && valid < threshold; i++) {
        vaddr_t pubkey_sig = sigs_ptr + i * 96;
        if (sigverify(pubkey_sig, msg, msg_len)) valid++;
    }
    return valid >= threshold;
}

int main(void) {
    // calldata: [method:1][args...]
    // method=1: execute(tx_hash, signatures...)
    // method=2: add_owner(address)
    // method=3: remove_owner(address)
    // method=4: set_threshold(uint32)
    
    uint32_t calldata_len = calldatalen();
    if (calldata_len < 1) revert();
    
    // Читаем method byte в память
    uint8_t method;
    calldatacopy(0x1000, 0, 1);
    memcpy(&method, (void*)0x1000, 1);
    
    // ... реализация методов ...
    
    return_(0);
}
```

---

## 8. Build System

### 8.1 `c-sdk/build.py`

```python
#!/usr/bin/env python3
"""Build C contract to RV32I binary."""

import subprocess
import sys
from pathlib import Path

SDK_ROOT = Path(__file__).parent
INCLUDE = SDK_ROOT / "include"
LINKER = SDK_ROOT / "linker" / "rv32i.ld"
CRT0 = SDK_ROOT / "lib" / "crt0.S"

GCC = "riscv32-unknown-elf-gcc"
CFLAGS = [
    "-march=rv32i", "-mabi=ilp32",
    "-nostdlib", "-nostartfiles",
    "-ffreestanding", "-fno-builtin",
    "-O2", "-g",
    "-Wall", "-Wextra",
    f"-I{INCLUDE}",
    f"-T{LINKER}",
]

def compile_contract(src_path: Path, out_path: Path) -> bool:
    """Compile .c to .bin (raw binary)."""
    cmd = [GCC, *CFLAGS, str(CRT0), str(src_path), "-o", str(out_path)]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"Compilation failed:\n{result.stderr}", file=sys.stderr)
        return False
    return True

if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <source.c> <output.bin>")
        sys.exit(1)
    ok = compile_contract(Path(sys.argv[1]), Path(sys.argv[2]))
    sys.exit(0 if ok else 1)
```

### 8.2 Генерация `syscall_numbers.h`

```python
# c-sdk/generate_syscalls.py
import sys
sys.path.insert(0, "..")
import smartcontract

SYSCALLS = {
    "SYS_SLOAD": smartcontract.SYS_SLOAD,
    "SYS_SSTORE": smartcontract.SYS_SSTORE,
    "SYS_CALLER": smartcontract.SYS_CALLER,
    "SYS_ADDRESS": smartcontract.SYS_ADDRESS,
    "SYS_REVERT": smartcontract.SYS_REVERT,
    "SYS_CALLDATALENGTH": smartcontract.SYS_CALLDATALENGTH,
    "SYS_CALLDATAREAD": smartcontract.SYS_CALLDATAREAD,
    "SYS_BLAKE3": smartcontract.SYS_BLAKE3,
    "SYS_SIGVERIFY": smartcontract.SYS_SIGVERIFY,
    "SYS_RETURN": smartcontract.SYS_RETURN,
    "SYS_LOG": smartcontract.SYS_LOG,
}

header = """/* AUTO-GENERATED from smartcontract.py - DO NOT EDIT */

#ifndef SYSCALL_NUMBERS_H
#define SYSCALL_NUMBERS_H

"""

for name, value in SYSCALLS.items():
    header += f"#define {name} {value}\n"

header += "\n#endif\n"

with open("include/syscall_numbers.h", "w") as f:
    f.write(header)

print("Generated include/syscall_numbers.h")
```

---

## 9. CI Integration

### 9.1 `test_c_sdk.py`

```python
# SPDX-License-Identifier: GPL-3.0-or-later
"""CI tests for C SDK: compile examples and run via DVM."""

import os
import tempfile
import subprocess
import unittest
import sys

sys.path.insert(0, "..")
import smartcontract as sc
from c_sdk.build import compile_contract

EXAMPLES_DIR = Path(__file__).parent / "c-sdk" / "examples"

class TestCContract(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="c-sdk-test-")
    
    def _compile_and_run(self, example_name: str, calldata: bytes = b"", gas: int = 200_000):
        src = EXAMPLES_DIR / example_name / "main.c"
        bin_path = Path(self.tmp) / f"{example_name}.bin"
        
        # Compile
        self.assertTrue(compile_contract(src, bin_path))
        code = bin_path.read_bytes()
        
        # Deploy
        address = sc.contract_address(code)
        sc.db.write_code(address, code)
        
        # Call
        result = sc.execute_contract(code, address, b"\x00" * 20, calldata, gas)
        return result
    
    def test_counter(self):
        # First call: returns 1
        r1 = self._compile_and_run("counter")
        self.assertTrue(r1.success)
        self.assertEqual(r1.return_data, (1).to_bytes(8, "big"))
        
        # Second call: returns 2 (storage persisted)
        r2 = self._compile_and_run("counter")
        self.assertTrue(r2.success)
        self.assertEqual(r2.return_data, (2).to_bytes(8, "big"))
    
    def test_token_deploy_and_transfer(self):
        # Deploy
        r = self._compile_and_run("token")
        self.assertTrue(r.success)
        # ... further tests for transfer, balanceOf ...
    
    def test_multisig(self):
        r = self._compile_and_run("multisig")
        self.assertTrue(r.success)
        # ... test signature verification ...

if __name__ == "__main__":
    unittest.main()
```

### 9.2 `.github/workflows/ci.yml` (addition)

```yaml
- name: Install RISC-V GCC
  run: |
    sudo apt-get update
    sudo apt-get install -y gcc-riscv32-unknown-elf

- name: Test C SDK
  run: |
    cd c-sdk
    python generate_syscalls.py
    python -m pytest ../test_c_sdk.py -v
```

---

## 10. Open Questions (Resolved)

| Question | Resolution |
|----------|------------|
| Уровень абстракции | Средний: линкер-скрипт, простая libc (memcpy/strcpy без malloc), удобные syscall-обёртки |
| Тулчейн | GCC (riscv32-unknown-elf-gcc) |
| Примеры | counter, token (ERC20-like), multisig |
| Структура SDK | Отдельный каталог `c-sdk/` в репозитории |
| Тестирование | Python-тесты компилируют .c → .bin → прогоняют через `execute_contract()` |
| 256-битные значения | Структура `u256 { uint32_t w[4]; }` (little-endian word 0 = least significant) |

---

## 11. Implementation Plan (Phases)

### Phase 1: Core SDK (Week 1)
- [ ] `include/dochacoin.h`, `syscalls.h`, `string.h`
- [ ] `linker/rv32i.ld`, `lib/crt0.S`
- [ ] `generate_syscalls.py` → `include/syscall_numbers.h`
- [ ] `build.py` compilation helper

### Phase 2: Examples (Week 1-2)
- [ ] `counter` — minimal storage + return
- [ ] `token` — ERC20-like with balanceOf, transfer, approve
- [ ] `multisig` — threshold sigverify

### Phase 3: CI & Polish (Week 2)
- [ ] `test_c_sdk.py` with all examples
- [ ] GitHub Actions: install GCC, run tests
- [ ] Documentation: `c-sdk/README.md` with usage guide

---

## 12. Risks & Mitigations

| Risk | Mitigation |
|------|------------|
| GCC не установлен в CI | Добавить шаг `apt-get install gcc-riscv32-unknown-elf` в workflow |
| Байткод > 4 MiB | Линкер-скрипт укажет overflow; добавить проверку размера в `build.py` |
| Syscall ABI drift | `generate_syscalls.py` запускается в CI перед тестами; фейлится если расхождения |
| Стек переполнение | 4 MiB достаточно для контрактов без рекурсии; добавить `__attribute__((noreturn))` к `revert/return_` |
| Выравнивание u256 в памяти | Все доступы через `memcpy` в syscall wrappers; компилятор выравнивает структуру к 4 байтам |

---

## 13. Success Criteria

1. Все 3 примера компилируются без ошибок/предупреждений (`-Wall -Wextra`)
2. `test_c_sdk.py` проходит: counter инкрементируется, token деплоится и трансферит, multisig верифицирует подписи
3. CI зелёный на Linux (GitHub Actions)
4. Размер `.bin` counter < 2 KiB, token < 8 KiB, multisig < 8 KiB
5. Документация в `c-sdk/README.md` позволяет новому пользователю собрать и задеплоить контракт за < 10 минут