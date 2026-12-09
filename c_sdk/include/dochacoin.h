/* SPDX-License-Identifier: GPL-3.0-or-later */

#ifndef DOCHACOIN_H
#define DOCHACOIN_H

// Freestanding environment: define minimal stdint types ourselves
typedef unsigned char       uint8_t;
typedef unsigned short      uint16_t;
typedef unsigned int        uint32_t;
typedef unsigned long long  uint64_t;
typedef signed char         int8_t;
typedef signed short        int16_t;
typedef signed int          int32_t;
typedef signed long long    int64_t;
typedef uint32_t            size_t;
typedef int32_t             ssize_t;

#include "syscall_numbers.h"

// 20-байтовый адрес (кошелек или контракт)
typedef struct { uint8_t bytes[20]; } address_t;

// 256-битное слово (storage key/value, hash) = 8 x 32-bit words = 32 bytes
typedef struct { uint32_t w[8]; } u256;

// Указатель на VM память (32-битный адрес в 4 MiB пространстве)
typedef uint32_t vaddr_t;

// Результат syscall (для функций, возвращающих статус)
typedef int32_t syscall_result_t;

// Константы лимитов
#define MAX_CALLDATA_SIZE   (1 << 20)   // 1 MiB
#define MAX_LOG_TOPICS      4
#define MAX_TOPIC_SIZE      32
#define MAX_LOG_DATA_SIZE   (1 << 16)   // 64 KiB
#define RETURN_DATA_SIZE    8           // байт, возвращаемых через RETURN

// DVM Storage buffer requirements:
// SLOAD and SSTORE syscalls require a 64-byte buffer passed via register a6.
// The buffer MUST be 64-byte aligned in VM memory.
// Use: uint8_t buffer[64] __attribute__((aligned(64)));
#define STORAGE_BUFFER_SIZE 64
#define STORAGE_BUFFER_ALIGN 64

#endif