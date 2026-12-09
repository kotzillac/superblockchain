/* SPDX-License-Identifier: GPL-3.0-or-later */

#ifndef SYSCALLS_H
#define SYSCALLS_H

#include "dochacoin.h"

// ECALL with register arguments: use inline asm to set all registers at once
// DVM ABI: a0=syscall_num, a1-a4=args, a6=64-byte buffer pointer
#define DO_ECALL_0(num) \
    __asm__ volatile ("li a0, %0; ecall" :: "i"(num) : "a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7", "memory")

#define DO_ECALL_1(num, a1_val) \
    __asm__ volatile ("mv a1, %1; li a0, %0; ecall" :: "i"(num), "r"(a1_val) : "a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7", "memory")

#define DO_ECALL_2(num, a1_val, a2_val) \
    __asm__ volatile ("mv a1, %1; mv a2, %2; li a0, %0; ecall" :: "i"(num), "r"(a1_val), "r"(a2_val) : "a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7", "memory")

#define DO_ECALL_3(num, a1_val, a2_val, a3_val) \
    __asm__ volatile ("mv a1, %1; mv a2, %2; mv a3, %3; li a0, %0; ecall" :: "i"(num), "r"(a1_val), "r"(a2_val), "r"(a3_val) : "a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7", "memory")

#define DO_ECALL_4(num, a1_val, a2_val, a3_val, a4_val) \
    __asm__ volatile ("mv a1, %1; mv a2, %2; mv a3, %3; mv a4, %4; li a0, %0; ecall" :: "i"(num), "r"(a1_val), "r"(a2_val), "r"(a3_val), "r"(a4_val) : "a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7", "memory")

#define DO_ECALL_6(num, a1_val, a2_val, a3_val, a4_val, a6_val) \
    __asm__ volatile ("mv a1, %1; mv a2, %2; mv a3, %3; mv a4, %4; mv a6, %5; li a0, %0; ecall" :: "i"(num), "r"(a1_val), "r"(a2_val), "r"(a3_val), "r"(a4_val), "r"(a6_val) : "a0", "a1", "a2", "a3", "a4", "a5", "a6", "a7", "memory")

// --- Storage ---
// SLOAD/SSTORE in DVM: a1=key (32-bit integer, low word of 256-bit key), a2=value (32-bit integer)
// a6 = pointer to 64-byte buffer for full 256-bit value
// The DVM treats the key as a 256-bit integer with upper words = 0

// sload: key (32-bit) -> a0 = value (32-bit, low word of 256-bit value)
// The full 256-bit value is also written to the 64-byte buffer at a6
static inline uint32_t sload(uint32_t key, vaddr_t out_buffer) {
    register uint32_t ret __asm__("a0");
    DO_ECALL_6(SYS_SLOAD, key, 0, 0, 0, out_buffer);  // a1=key, a2=0, a3=0, a4=0, a6=out_buffer
    return ret;
}

// sstore: key (32-bit), value (32-bit) -> a0 = 1 on success
static inline uint32_t sstore(uint32_t key, uint32_t value) {
    register uint32_t ret __asm__("a0");
    DO_ECALL_6(SYS_SSTORE, key, value, 0, 0, 0);  // a1=key, a2=value, a3=0, a4=0, a6=0
    return ret;
}

// --- Context ---
// caller: out_address <- адрес вызывающего (20 bytes written to out at a6)
static inline void caller(vaddr_t out) {
    DO_ECALL_6(SYS_CALLER, 0, 0, 0, 0, out);  // a1=0, a2=0, a3=0, a4=0, a6=out
}

// address: out_address <- адрес этого контракта (20 bytes written to out at a6)
static inline void address(vaddr_t out) {
    DO_ECALL_6(SYS_ADDRESS, 0, 0, 0, 0, out);  // a1=0, a2=0, a3=0, a4=0, a6=out
}

// --- Calldata ---
// calldatalen: возвращает длину calldata в байтах
static inline uint32_t calldatalen(void) {
    register uint32_t ret __asm__("a0");
    DO_ECALL_0(SYS_CALLDATALENGTH);
    return ret;
}

// calldatacopy: копирует calldata[offset:offset+len] в VM память по dst
// Возвращает скопированные байты (может быть < len если offset+len > calldatalen)
static inline uint32_t calldatacopy(vaddr_t dst, uint32_t offset, uint32_t len) {
    register uint32_t ret __asm__("a0");
    DO_ECALL_3(SYS_CALLDATAREAD, dst, offset, len);
    return ret;
}

// --- Crypto ---
// blake3: хеширует data[0:len] в VM памяти, кладёт 32-байтовый digest в out (в VM памяти at a6)
static inline void blake3(vaddr_t data, uint32_t len, vaddr_t out) {
    DO_ECALL_6(SYS_BLAKE3, data, len, 0, 0, out);  // a1=data, a2=len, a3=0, a4=0, a6=out
}

// sigverify: проверяет ed25519 подпись
// pubkey_sig: 96 байт в VM памяти (32 байта pubkey + 64 байта signature)
// msg: сообщение в VM памяти, msg_len байт
// Возвращает 1 если валидно, 0 если нет
static inline int sigverify(vaddr_t pubkey_sig, vaddr_t msg, uint32_t msg_len) {
    register int ret __asm__("a0");
    DO_ECALL_3(SYS_SIGVERIFY, pubkey_sig, msg, msg_len);
    return ret;
}

// --- Control flow ---
// return_: успешное завершение с 32-битным значением (расширяется до 8 байт BE)
static inline void return_(uint32_t value) {
    DO_ECALL_1(SYS_RETURN, value);
    __builtin_unreachable();
}

// revert: немедленный откат изменений storage
static inline void revert(void) {
    DO_ECALL_0(SYS_REVERT);
    __builtin_unreachable();
}

// --- Events ---
// log: эмитит событие с topics и data
// topics: массив указателей на 32-байтовые топики в VM памяти (макс 4)
// topics_count: количество топиков
// data: указатель на данные в VM памяти
// data_len: длина данных
static inline void log(vaddr_t *topics, uint32_t topics_count, vaddr_t data, uint32_t data_len) {
    DO_ECALL_4(SYS_LOG, (vaddr_t)topics, topics_count, data, data_len);
}

#endif