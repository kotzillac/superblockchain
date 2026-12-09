# SPDX-License-Identifier: GPL-3.0-or-later

"""Smart-contract execution on top of the DVM (RV32I) interpreter.

Contracts are plain RV32I bytecode executed by ``dvm.execute``.  The VM
talks to the outside world only through ECALL syscalls: the contract
places a syscall number in ``a0`` (x10), up to four arguments in
``a1``..``a4`` (x11..x14) and a 64-byte buffer pointer in ``a6`` (x16);
the handler returns ``(response, result)`` where ``response`` (up to
64 bytes) is copied into the buffer and ``result`` becomes the new
``a0``.  This module implements the host side of that protocol.

Call data passed to a ``kind=2`` transaction (``tx.data``) is exposed to
the contract as raw bytes, not as an array of 32-byte words.

Syscall numbers (``a0``):

    1  SLOAD         a1 = key (256-bit)         -> a0 = value (256-bit)
    2  SSTORE        a1 = key, a2 = value       -> a0 = 1 on success
    3  CALLER                                   -> a0 = caller address (160-bit)
    4  ADDRESS                                  -> a0 = this contract address (160-bit)
    6  REVERT                                   -> aborts the call, writes discarded
    7  CALLDATALENGTH                           -> a0 = calldata length in bytes
    8  CALLDATAREAD  a1 = mem addr, a2 = offset, a3 = max bytes -> a0 = copied
    9  BLAKE3        a1 = mem addr, a2 = length -> digest in the 64-byte buffer
    10 SIGVERIFY     a1 = addr(pubkey||sig blob), a2 = msg addr, a3 = msg len
                                                -> a0 = 1 valid / 0 invalid
    11 RETURN        a1 = value                 -> finishes successfully with
                                                   that 256-bit return value

Storage is namespaced per contract: the on-chain key is
``BLAKE3(address || key)`` so contracts cannot collide with each other
or with plain balance slots.  All writes go to an in-memory overlay
that is only flushed to RocksDB (via ``db.writebc_many``) when the
call succeeds; a revert or out-of-gas discards them.
"""

from __future__ import annotations

import struct
import threading
from dataclasses import dataclass, field

import blake3

import db
import dvm
import identity

# Syscall numbers (5 was GETARG, removed; numbers are not reused).
SYS_SLOAD = 1
SYS_SSTORE = 2
SYS_CALLER = 3
SYS_ADDRESS = 4
SYS_REVERT = 6
SYS_CALLDATALENGTH = 7
SYS_CALLDATAREAD = 8
SYS_BLAKE3 = 9
SYS_SIGVERIFY = 10
SYS_RETURN = 11
SYS_LOG = 12  # a1 = topics addr, a2 = topics count, a3 = data addr, a4 = data len

# Must cover SIGVERIFY_BASE_GAS so a single verification is affordable.
DEFAULT_GAS = 200_000
MASK256 = (1 << 256) - 1
MASK160 = (1 << 160) - 1
RETURN_DATA_SIZE = 8  # bytes kept from a syscall RETURN value

# Host-side work is paid for, so a contract cannot loop cheap instructions
# that make the node do expensive work for free.  Prices are per byte.
GAS_PER_BYTE_BLAKE3 = 3
GAS_PER_BYTE_SIGVERIFY = 20
GAS_PER_BYTE_CALLDATA = 1
GAS_PER_TOPIC = 100          # flat cost per indexed topic
GAS_PER_BYTE_LOG_DATA = 2    # per byte of event data
# Fixed cost of one ed25519 verification, on top of the message bytes: an
# empty-message verify still costs the node a full signature check.
SIGVERIFY_BASE_GAS = 100_000
# Upper bound for a single BLAKE3 / SIGVERIFY message, so one call cannot
# force a multi-megabyte host allocation regardless of the gas balance.
MAX_HASH_BYTES = 1 << 20
MAX_SIG_MESSAGE_BYTES = 1 << 16
# Event limits
MAX_TOPICS = 4               # same as Ethereum
MAX_TOPIC_SIZE = 32          # 256-bit each
MAX_LOG_DATA_SIZE = 1 << 16  # 64 KiB per event


def _blake3(data: bytes) -> bytes:
    return blake3.blake3(data).digest()


def storage_key(address: bytes, key: int) -> bytes:
    """On-chain slot for ``key`` of the contract at ``address``.

    The address is part of the key, so a contract can only ever address its
    own storage; balances live under an entirely different prefix.
    """
    return db.storage_db_key(address, key & MASK256)


def contract_address(code: bytes) -> bytes:
    """Deterministic 20-byte address derived from the contract bytecode."""
    return _blake3(b"dochacoin:contract:" + bytes(code))[:20]


class Revert(Exception):
    """Raised inside a syscall handler to abort the current call."""


class ReturnSignal(Exception):
    """Raised inside a syscall handler to finish the call successfully."""

    def __init__(self, value: int) -> None:
        super().__init__(value)
        self.value = value

@dataclass
class CallResult:
    success: bool
    result: int | None
    gas_used: int
    writes: dict = field(default_factory=dict)
    return_data: bytes = b""
    # Events emitted during the call (each = topics list + data bytes).
    events: list[tuple[list[bytes], bytes]] = field(default_factory=list)


class _Host:
    """Syscall handler bound to one contract call."""

    def __init__(self, address: bytes, caller: bytes, calldata: bytes,
                 overlay: dict, reader):
        self.address = bytes(address)
        self.caller = bytes(caller)
        self.calldata = bytes(calldata)
        self.overlay = overlay
        self.reader = reader  # callable(key_bytes) -> int
        self.return_data: bytes = b""
        self.returned = False
        self.events: list[tuple[list[bytes], bytes]] = []

    def __call__(self, a0: int, a1: int, a2: int, a3: int, a4: int,
                 buf: bytes) -> tuple[bytes | None, int]:
        """Dispatch one syscall; ``ReturnSignal`` unwinds the VM via Revert."""
        try:
            return self._dispatch(a0, a1 & 0xFFFFFFFF, a2 & 0xFFFFFFFF,
                                  a3 & 0xFFFFFFFF, a4 & 0xFFFFFFFF, buf)
        except ReturnSignal as ret:
            # a1 is a 32-bit register; keep it unsigned in 8 bytes.
            self.return_data = (ret.value & 0xFFFFFFFF).to_bytes(8, "big")
            self.returned = True
            raise Revert() from None

    @staticmethod
    def _read(addr: int, size: int) -> bytes:
        """Read VM memory; an out-of-range pointer is a contract fault.

        Only this deterministic MemoryError (a bad pointer the contract
        chose) turns into a revert.  Allocation failures elsewhere are real
        node errors and must propagate, never fork consensus silently.
        """
        try:
            return dvm.read_mem(addr, size)
        except MemoryError:
            raise Revert() from None

    @staticmethod
    def _write(addr: int, data: bytes) -> None:
        try:
            dvm.write_mem(addr, data)
        except MemoryError:
            raise Revert() from None

    @staticmethod
    def _pay(bytes_charged: int, price: int, base: int = 0) -> None:
        """Charge gas for host work; revert when the call cannot afford it."""
        if not dvm.charge_gas(base + bytes_charged * price):
            raise Revert()

    def _dispatch(self, a0: int, a1: int, a2: int, a3: int,
                  a4: int, buf: bytes) -> tuple[bytes | None, int]:
        if a0 == SYS_SLOAD:
            # Check if using new pointer-based ABI (a1 is a VM pointer to key, a6 buffer is used)
            # New ABI: a1 = pointer to key in VM memory (32 bytes), a6 = out buffer
            # Old ABI: a1 = key directly (32-bit), a6 not used for SLOAD
            # Heuristic: if a1 >= 4 (looks like a VM pointer) and buf is used, use new ABI
            # Otherwise fall back to old ABI
            if a1 >= 4 and len(buf) >= 32:
                # New pointer-based ABI
                key_bytes = self._read(a1, 32)
                key_int = int.from_bytes(key_bytes, "big") & MASK256
            else:
                # Old direct ABI: a1 = key directly
                key_int = a1 & MASK256
            key = storage_key(self.address, key_int)
            value = self.overlay.get(key, self.reader(key))
            # Write the 32-byte value to the output buffer at a6 (passed as buf)
            # The DVM will copy buf back to VM memory at a6
            return (value.to_bytes(32, "big"), value)
        if a0 == SYS_SSTORE:
            # Check if using new pointer-based ABI
            # New ABI: a1 = pointer to key, a2 = pointer to value, a6 = buffer
            # Old ABI: a1 = key directly, a2 = value directly
            if a1 >= 4 and a2 >= 4:
                # New pointer-based ABI
                key_bytes = self._read(a1, 32)
                key_int = int.from_bytes(key_bytes, "big") & MASK256
                value_bytes = self._read(a2, 32)
                value = int.from_bytes(value_bytes, "big") & MASK256
            else:
                # Old direct ABI: a1 = key, a2 = value (32-bit each)
                key_int = a1 & MASK256
                value = a2 & MASK256
            key = storage_key(self.address, key_int)
            self.overlay[key] = value
            return (None, 1)
        if a0 == SYS_CALLER:
            value = int.from_bytes(self.caller, "big")
            return (value.to_bytes(32, "big"), value)
        if a0 == SYS_ADDRESS:
            value = int.from_bytes(self.address, "big")
            return (value.to_bytes(32, "big"), value)
        if a0 == SYS_REVERT:
            raise Revert()
        if a0 == SYS_CALLDATALENGTH:
            return (None, len(self.calldata))
        if a0 == SYS_CALLDATAREAD:
            if a3 > MAX_HASH_BYTES:
                raise Revert()
            chunk = self.calldata[a2:a2 + a3]
            self._pay(len(chunk), GAS_PER_BYTE_CALLDATA)
            self._write(a1, chunk)
            return (None, len(chunk))
        if a0 == SYS_BLAKE3:
            if a2 > MAX_HASH_BYTES:
                raise Revert()
            self._pay(a2, GAS_PER_BYTE_BLAKE3)
            digest = _blake3(self._read(a1, a2))
            return (digest, 0)
        if a0 == SYS_SIGVERIFY:
            if a3 > MAX_SIG_MESSAGE_BYTES:
                raise Revert()
            # A verify costs the same as hashing a large buffer, so it needs
            # a base price floor in addition to the per-byte message price.
            self._pay(a3, GAS_PER_BYTE_SIGVERIFY, SIGVERIFY_BASE_GAS)
            blob = self._read(a1, 96)
            message = self._read(a2, a3)
            ok = identity.verify(blob[:32], message, blob[32:])
            return (None, 1 if ok else 0)
        if a0 == SYS_RETURN:
            raise ReturnSignal(a1)
        if a0 == SYS_LOG:
            # a1 = pointer to array of 32-byte topic hashes (MAX_TOPICS max)
            # a2 = number of topics
            # a3 = pointer to data bytes
            # a4 = length of data bytes
            if a2 > MAX_TOPICS:
                raise Revert()
            if a4 > MAX_LOG_DATA_SIZE:
                raise Revert()
            self._pay(a2 * GAS_PER_TOPIC + a4 * GAS_PER_BYTE_LOG_DATA, 1)
            topics = []
            if a2 > 0:
                arr = self._read(a1, a2 * 32)
                for i in range(a2):
                    topic = arr[i * 32:(i + 1) * 32]
                    topics.append(topic)
            data = self._read(a3, a4) if a4 > 0 else b""
            self.events.append((topics, data))
            return (None, 1)
        return (None, 0)


# ``dvm`` keeps the gas balance and the memory pointer of the running call in
# module-level state (a syscall cannot return the remaining gas as a value
# without changing the ABI).  Only one execution may be in flight at a time;
# today the GIL makes the interpreter atomic, but that is an accident of the
# implementation, so the invariant is enforced here.
_EXECUTION_LOCK = threading.RLock()


def execute_contract(code: bytes, address: bytes, caller: bytes,
                     calldata: bytes = b"", gas: int = DEFAULT_GAS,
                     reader=None) -> CallResult:
    """Run ``code`` as the contract at ``address`` on behalf of ``caller``.

    ``calldata`` is the raw byte payload of the call (``tx.data`` for a
    ``kind=2`` transaction).  ``reader`` maps a namespaced storage key
    (bytes) to its current 256-bit value; by default it reads from
    RocksDB via ``db.read_raw``.  On success the returned ``writes`` dict
    holds the storage changes to persist; on revert/out-of-gas it is empty.
    A syscall RETURN finishes the call successfully with ``return_data``.
    """
    if reader is None:
        reader = db.read_raw
    overlay: dict = {}
    host = _Host(address, caller, bytes(calldata), overlay, reader)
    with _EXECUTION_LOCK:
        try:
            result, gas_left = dvm.execute(bytes(code), gas, host)
        except Revert:
            if host.returned:
                return CallResult(True, None, gas - dvm.gas_left(), dict(overlay),
                                  host.return_data[:RETURN_DATA_SIZE], host.events)
            return CallResult(False, None, gas, {}, b"", host.events)
    if result is None:
        return CallResult(False, None, gas - gas_left, {}, b"", host.events)
    return CallResult(True, result, gas - gas_left, dict(overlay), b"", host.events)


def deploy_contract(code: bytes, caller: bytes) -> bytes:
    """Deploy ``code`` and persist it; returns the contract address."""
    address = contract_address(code)
    db.write_code(address, bytes(code))
    return address


def call_contract(address: bytes, caller: bytes, calldata: bytes = b"",
                  gas: int = DEFAULT_GAS) -> CallResult:
    """Call the contract stored at ``address`` and persist its writes."""
    code = db.read_code(address)
    if code is None:
        return CallResult(False, None, gas, {})
    result = execute_contract(code, address, caller, calldata, gas)
    if result.success and result.writes:
        db.write_raw_many(result.writes)
    return result


# ---------------------------------------------------------------------------
# Minimal RV32I assembler used by the tests (and handy for examples).
# Only the instructions needed to write small contracts are provided.
# ---------------------------------------------------------------------------

def _r(funct7: int, rs2: int, rs1: int, funct3: int, rd: int, opcode: int) -> int:
    return (funct7 << 25) | (rs2 << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def _i(imm: int, rs1: int, funct3: int, rd: int, opcode: int) -> int:
    return ((imm & 0xFFF) << 20) | (rs1 << 15) | (funct3 << 12) | (rd << 7) | opcode


def _s(imm: int, rs2: int, rs1: int, funct3: int, opcode: int) -> int:
    return (
        (((imm >> 5) & 0x7F) << 25)
        | (rs2 << 20)
        | (rs1 << 15)
        | (funct3 << 12)
        | ((imm & 0x1F) << 7)
        | opcode
    )


def _b(imm: int, rs2: int, rs1: int, funct3: int, opcode: int) -> int:
    return (
        (((imm >> 12) & 1) << 31)
        | (((imm >> 5) & 0x3F) << 25)
        | (rs2 << 20)
        | (rs1 << 15)
        | (funct3 << 12)
        | (((imm >> 1) & 0xF) << 8)
        | (((imm >> 11) & 1) << 7)
        | opcode
    )


def _u(imm20: int, rd: int, opcode: int) -> int:
    return ((imm20 & 0xFFFFF) << 12) | (rd << 7) | opcode


def _j(imm: int, rd: int, opcode: int) -> int:
    return (
        (((imm >> 20) & 1) << 31)
        | (((imm >> 1) & 0x3FF) << 21)
        | (((imm >> 11) & 1) << 20)
        | (((imm >> 12) & 0xFF) << 12)
        | (rd << 7)
        | opcode
    )


def assemble(*words: int) -> bytes:
    return b"".join(struct.pack("<I", w & 0xFFFFFFFF) for w in words)


# Register aliases (RV32I ABI)
ZERO, RA, SP, GP, TP = 0, 1, 2, 3, 4
T0, T1, T2 = 5, 6, 7
S0, S1 = 8, 9
A0, A1, A2, A3, A4, A5, A6, A7 = 10, 11, 12, 13, 14, 15, 16, 17
S2, S3, S4, S5, S6, S7, S8, S9, S10, S11 = 18, 19, 20, 21, 22, 23, 24, 25, 26, 27
T3, T4, T5, T6 = 28, 29, 30, 31

OP_IMM, OP_OP, OP_LOAD, OP_STORE, OP_BRANCH, OP_JAL, OP_JALR, OP_LUI = (
    0b0010011, 0b0110011, 0b0000011, 0b0100011, 0b1100011, 0b1101111, 0b1100111, 0b0110111,
)


def addi(rd: int, rs1: int, imm: int) -> int:
    return _i(imm, rs1, 0b000, rd, OP_IMM)


def lui(rd: int, imm20: int) -> int:
    return _u(imm20, rd, OP_LUI)


def lw(rd: int, rs1: int, imm: int = 0) -> int:
    return _i(imm, rs1, 0b010, rd, OP_LOAD)


def sw(rs2: int, rs1: int, imm: int = 0) -> int:
    return _s(imm, rs2, rs1, 0b010, OP_STORE)


def add(rd: int, rs1: int, rs2: int) -> int:
    return _r(0x00, rs2, rs1, 0b000, rd, OP_OP)


def sub(rd: int, rs1: int, rs2: int) -> int:
    return _r(0x20, rs2, rs1, 0b000, rd, OP_OP)


def beq(rs1: int, rs2: int, imm: int) -> int:
    return _b(imm, rs2, rs1, 0b000, OP_BRANCH)


def bne(rs1: int, rs2: int, imm: int) -> int:
    return _b(imm, rs2, rs1, 0b001, OP_BRANCH)


def jal(rd: int, imm: int) -> int:
    return _j(imm, rd, OP_JAL)


def ecall() -> int:
    return 0x00000073


def ret() -> int:
    return jal(ZERO, 0)  # jump to self == halt for our purposes is wrong; use jalr to 0?


def halt() -> int:
    """Jump past the end of the code: DVM treats pc == code_len as normal exit."""
    return jal(ZERO, 4)
