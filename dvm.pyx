# SPDX-License-Identifier: GPL-3.0-or-later
# cython: language_level=3
# cython: boundscheck=False
from collections.abc import Callable
from libc.stdint cimport int32_t, uint32_t, uint64_t, uint8_t
from libc.stddef cimport size_t
from libc.stdlib cimport calloc, free
from libc.string cimport memset
from cpython.bytes cimport PyBytes_FromStringAndSize

# VM memory: 1048576 words * 4 bytes = 4 MiB of addressable byte space.
cdef int32_t MEM_WORDS = 1048576
cdef uint32_t MEM_BYTES = <uint32_t>MEM_WORDS * 4

# Pointer to the block currently owned by ``execute``; set only while a
# system call runs, so the host helpers below can reach the same memory.
cdef int32_t* _CURRENT_MEMORY = NULL

# Gas left at the last executed instruction.  A syscall handler may raise to
# end the run early (contract RETURN); the caller then reads the remaining
# gas from here instead of the normal ``(None, gas)`` return value.
cdef int32_t _CURRENT_GAS = 0


def gas_left() -> int:
    """Gas remaining at the last executed instruction (host-side only)."""
    return _CURRENT_GAS


def charge_gas(amount: int) -> bint:
    """Charge ``amount`` gas for host-side work inside a system call.

    Returns ``False`` when the call cannot afford it; the handler must then
    abort the call (a revert), which makes the failure deterministic and
    identical on every node.  The interpreter picks up the new balance
    after the system call returns.
    """
    global _CURRENT_GAS
    if amount < 0:
        return False
    if _CURRENT_GAS < amount:
        _CURRENT_GAS = 0
        return False
    _CURRENT_GAS -= amount
    return True

# ---------------------------------------------------------------------------
# Bit helpers
# ---------------------------------------------------------------------------
# Sign-extend the low `bits` bits of a value without relying on signed shifts.
cdef inline int32_t sext(uint32_t value, uint32_t bits) noexcept:
    cdef uint32_t sign
    if bits == 0 or bits >= 32:
        return <int32_t>value
    sign = <uint32_t>1 << (bits - 1)
    return <int32_t>((value ^ sign) - sign)


# Arithmetic right shift with explicit sign extension.
cdef inline int32_t sra(uint32_t value, uint32_t shamt) noexcept:
    shamt &= 31
    if shamt == 0:
        return <int32_t>value
    if value & 0x80000000:
        return <int32_t>((value >> shamt) | (<uint32_t>0xffffffff << (32 - shamt)))
    return <int32_t>(value >> shamt)


# ---------------------------------------------------------------------------
# Instruction fetch (little-endian, 4 bytes -> one 32-bit word)
# ---------------------------------------------------------------------------
cdef inline uint32_t fetch32(const uint8_t[:] bc, uint32_t pc) noexcept:
    return (<uint32_t>bc[pc]
            | (<uint32_t>bc[pc + 1] << 8)
            | (<uint32_t>bc[pc + 2] << 16)
            | (<uint32_t>bc[pc + 3] << 24))


# ---------------------------------------------------------------------------
# Byte-addressable memory access inside the word array
# ---------------------------------------------------------------------------
# A size-byte access at addr is legal only when it lies fully inside the VM
# address space; every other access must fault instead of silently succeeding.
cdef inline bint mem_range_ok(uint32_t addr, uint32_t size) noexcept:
    if size == 0 or size > MEM_BYTES:
        return False
    return addr <= MEM_BYTES - size


cdef inline int32_t mem_read(int32_t* mem, uint32_t addr, int32_t size, int32_t do_sign) noexcept:
    cdef int32_t i
    cdef uint32_t byte_addr, idx, sh, b, val = 0
    if size <= 0 or size > 4:
        return 0
    if addr > MEM_BYTES - <uint32_t>size:
        return 0
    for i in range(size):
        byte_addr = addr + <uint32_t>i
        idx = byte_addr >> 2
        sh = (byte_addr & 3) * 8
        b = (<uint32_t>mem[idx] >> sh) & 0xff
        val |= b << (8 * i)
    if do_sign and size < 4:
        return sext(val, 8 * size)
    return <int32_t>val


cdef inline void mem_write(int32_t* mem, uint32_t addr, uint32_t value, int32_t size) noexcept:
    cdef int32_t i
    cdef uint32_t byte_addr, idx, sh, mask, word
    if size <= 0 or size > 4:
        return
    if addr > MEM_BYTES - <uint32_t>size:
        return
    for i in range(size):
        byte_addr = addr + <uint32_t>i
        idx = byte_addr >> 2
        sh = (byte_addr & 3) * 8
        mask = <uint32_t>0xff << sh
        word = <uint32_t>mem[idx]
        word = (word & ~mask) | (((value >> (8 * i)) & 0xff) << sh)
        mem[idx] = <int32_t>word


# ---------------------------------------------------------------------------
# Interpreter
# ---------------------------------------------------------------------------
def execute(code: bytes, gas: int, systemcall: Callable[[int, int, int, int, int, bytes], tuple[bytes | None, int]]) -> tuple[int | None, int]:
    global _CURRENT_MEMORY, _CURRENT_GAS
    cdef int32_t[32] registers
    memset(&registers[0], 0, sizeof(registers))

    cdef const uint8_t[:] bc
    cdef uint32_t code_len
    cdef int32_t* memory = NULL

    cdef uint32_t pc = 0
    cdef uint32_t instraw = 0
    cdef uint32_t next_pc = 0
    cdef uint32_t addr = 0
    cdef uint32_t uimm = 0
    cdef uint32_t access = 0
    cdef int32_t opcode, rd, rs1, rs2, funct3, funct7
    cdef int32_t imm, shamt, taken
    cdef int32_t result

    cdef uint8_t[64] buff
    cdef uint32_t i
    cdef uint32_t copy_len
    cdef bytes input_bytes
    cdef bytes response
    cdef object out_buf, resu
    cdef bint normal_exit = False

    bc = code
    code_len = <uint32_t>len(code)
    memory = <int32_t*>calloc(<size_t>MEM_WORDS, sizeof(int32_t))
    if memory == NULL:
        raise MemoryError()

    try:
        while True:
            if pc == code_len:
                normal_exit = True
                break
            if pc & 3:
                break                              # misaligned instruction address -> stop
            if <uint64_t>pc + 4 > <uint64_t>code_len:
                break                              # incomplete instruction -> stop

            instraw = fetch32(bc, pc)
            opcode = instraw & 0x7f
            next_pc = pc + 4                 # default: sequential

            funct3 = (instraw >> 12) & 0x7

            if gas < 2:
                break                                         # out of gas -> stop
            gas -= 2
            _CURRENT_GAS = gas

            if opcode == 0b0110011:            # OP : R-type
                rd     = (instraw >> 7) & 0x1f
                funct3 = (instraw >> 12) & 0x7
                rs1    = (instraw >> 15) & 0x1f
                rs2    = (instraw >> 20) & 0x1f
                funct7 = (instraw >> 25) & 0x7f

                result = 0
                if funct3 == 0b000 and funct7 == 0x00:
                    result = sext(<uint32_t>registers[rs1] + <uint32_t>registers[rs2], 32)  # ADD
                elif funct3 == 0b000 and funct7 == 0x20:
                    result = sext(<uint32_t>registers[rs1] - <uint32_t>registers[rs2], 32)  # SUB
                elif funct3 == 0b001 and funct7 == 0x00:
                    result = sext(<uint32_t>registers[rs1] << (<uint32_t>registers[rs2] & 0x1f), 32)  # SLL
                elif funct3 == 0b010 and funct7 == 0x00:
                    result = 1 if registers[rs1] < registers[rs2] else 0        # SLT
                elif funct3 == 0b011 and funct7 == 0x00:
                    result = 1 if (<uint32_t>registers[rs1]) < (<uint32_t>registers[rs2]) else 0  # SLTU
                elif funct3 == 0b100 and funct7 == 0x00:
                    result = sext(<uint32_t>registers[rs1] ^ <uint32_t>registers[rs2], 32)  # XOR
                elif funct3 == 0b101 and funct7 == 0x00:
                    result = sext(<uint32_t>registers[rs1] >> (<uint32_t>registers[rs2] & 0x1f), 32)  # SRL
                elif funct3 == 0b101 and funct7 == 0x20:
                    result = sra(<uint32_t>registers[rs1], <uint32_t>registers[rs2] & 0x1f)  # SRA
                elif funct3 == 0b110 and funct7 == 0x00:
                    result = sext(<uint32_t>registers[rs1] | <uint32_t>registers[rs2], 32)  # OR
                elif funct3 == 0b111 and funct7 == 0x00:
                    result = sext(<uint32_t>registers[rs1] & <uint32_t>registers[rs2], 32)  # AND
                else:
                    break                             # illegal funct3/funct7 -> stop

                if rd != 0:
                    registers[rd] = result

            elif opcode == 0b0010011:            # OP-IMM : I-type
                rd     = (instraw >> 7) & 0x1f
                funct3 = (instraw >> 12) & 0x7
                rs1    = (instraw >> 15) & 0x1f
                imm    = sext(instraw >> 20, 12)
                shamt  = (instraw >> 20) & 0x1f

                result = 0
                if funct3 == 0b000:
                    result = sext(<uint32_t>registers[rs1] + <uint32_t>imm, 32)  # ADDI
                elif funct3 == 0b010:
                    result = 1 if registers[rs1] < imm else 0                    # SLTI
                elif funct3 == 0b011:
                    result = 1 if (<uint32_t>registers[rs1]) < (<uint32_t>imm) else 0  # SLTIU
                elif funct3 == 0b100:
                    result = sext(<uint32_t>registers[rs1] ^ <uint32_t>imm, 32)  # XORI
                elif funct3 == 0b110:
                    result = sext(<uint32_t>registers[rs1] | <uint32_t>imm, 32)  # ORI
                elif funct3 == 0b111:
                    result = sext(<uint32_t>registers[rs1] & <uint32_t>imm, 32)  # ANDI
                elif funct3 == 0b001 and (instraw >> 25) == 0:
                    result = sext(<uint32_t>registers[rs1] << <uint32_t>shamt, 32)  # SLLI
                elif funct3 == 0b101 and (instraw >> 25) == 0:
                    result = sext(<uint32_t>registers[rs1] >> <uint32_t>shamt, 32)  # SRLI
                elif funct3 == 0b101 and (instraw >> 25) == 0x20:
                    result = sra(<uint32_t>registers[rs1], <uint32_t>shamt)      # SRAI
                else:
                    break                             # illegal funct3 / imm[11:5] -> stop

                if rd != 0:
                    registers[rd] = result

            elif opcode == 0b0000011:            # LOAD : I-type
                funct3 = (instraw >> 12) & 0x7
                rd     = (instraw >> 7) & 0x1f
                rs1    = (instraw >> 15) & 0x1f
                addr   = <uint32_t>registers[rs1] + <uint32_t>sext(instraw >> 20, 12)

                if funct3 == 0b000 or funct3 == 0b100:
                    access = 1
                elif funct3 == 0b001 or funct3 == 0b101:
                    access = 2
                elif funct3 == 0b010:
                    access = 4
                else:
                    break                             # illegal funct3 -> stop
                if not mem_range_ok(addr, access):
                    break                             # out-of-bounds load -> stop

                if funct3 == 0b000:
                    result = mem_read(memory, addr, 1, 1)                        # LB
                elif funct3 == 0b001:
                    result = mem_read(memory, addr, 2, 1)                        # LH
                elif funct3 == 0b010:
                    result = mem_read(memory, addr, 4, 0)                        # LW
                elif funct3 == 0b100:
                    result = mem_read(memory, addr, 1, 0)                        # LBU
                elif funct3 == 0b101:
                    result = mem_read(memory, addr, 2, 0)                        # LHU
                else:
                    break

                if rd != 0:
                    registers[rd] = result

            elif opcode == 0b0100011:            # STORE : S-type (no rd write)
                funct3 = (instraw >> 12) & 0x7
                rs1    = (instraw >> 15) & 0x1f
                rs2    = (instraw >> 20) & 0x1f
                imm    = ((instraw >> 25) << 5) | ((instraw >> 7) & 0x1f)
                imm    = sext(<uint32_t>imm, 12)
                addr   = <uint32_t>registers[rs1] + <uint32_t>imm

                if funct3 == 0b000:
                    access = 1
                elif funct3 == 0b001:
                    access = 2
                elif funct3 == 0b010:
                    access = 4
                else:
                    break                             # illegal funct3 -> stop
                if not mem_range_ok(addr, access):
                    break                             # out-of-bounds store -> stop

                if funct3 == 0b000:
                    mem_write(memory, addr, <uint32_t>registers[rs2], 1)         # SB
                elif funct3 == 0b001:
                    mem_write(memory, addr, <uint32_t>registers[rs2], 2)         # SH
                elif funct3 == 0b010:
                    mem_write(memory, addr, <uint32_t>registers[rs2], 4)         # SW
                else:
                    break

            elif opcode == 0b0110111:            # LUI : U-type
                rd   = (instraw >> 7) & 0x1f
                imm  = sext(instraw & 0xfffff000, 32)
                if rd != 0:
                    registers[rd] = imm

            elif opcode == 0b0010111:            # AUIPC : U-type
                rd   = (instraw >> 7) & 0x1f
                imm  = sext(instraw & 0xfffff000, 32)
                if rd != 0:
                    registers[rd] = sext(pc + <uint32_t>imm, 32)

            elif opcode == 0b1101111:            # JAL : J-type
                rd  = (instraw >> 7) & 0x1f
                uimm = ((instraw >> 31) & 0x1) << 20
                uimm |= ((instraw >> 12) & 0xff) << 12
                uimm |= ((instraw >> 20) & 0x1) << 11
                uimm |= ((instraw >> 21) & 0x3ff) << 1
                imm = sext(uimm, 21)
                if rd != 0:
                    registers[rd] = sext(pc + 4, 32)
                next_pc = pc + <uint32_t>imm
                if next_pc > code_len:
                    break                             # target out of range -> stop

            elif opcode == 0b1100111:            # JALR : I-type
                funct3 = (instraw >> 12) & 0x7
                if funct3 != 0b000:
                    break                          # illegal funct3
                rd   = (instraw >> 7) & 0x1f
                rs1  = (instraw >> 15) & 0x1f
                imm  = sext(instraw >> 20, 12)
                next_pc = (<uint32_t>registers[rs1] + <uint32_t>imm) & 0xfffffffe
                if next_pc > code_len:
                    break                          # target out of range -> stop
                if rd != 0:
                    registers[rd] = sext(pc + 4, 32)

            elif opcode == 0b1100011:            # BRANCH : B-type
                funct3 = (instraw >> 12) & 0x7
                rs1    = (instraw >> 15) & 0x1f
                rs2    = (instraw >> 20) & 0x1f
                uimm = ((instraw >> 31) & 0x1) << 12
                uimm |= ((instraw >> 7) & 0x1) << 11
                uimm |= ((instraw >> 25) & 0x3f) << 5
                uimm |= ((instraw >> 8) & 0xf) << 1
                imm = sext(uimm, 13)
                next_pc = pc + 4

                taken = 0
                if funct3 == 0b000:
                    taken = registers[rs1] == registers[rs2]                    # BEQ
                elif funct3 == 0b001:
                    taken = registers[rs1] != registers[rs2]                    # BNE
                elif funct3 == 0b100:
                    taken = registers[rs1] < registers[rs2]                     # BLT
                elif funct3 == 0b101:
                    taken = registers[rs1] >= registers[rs2]                    # BGE
                elif funct3 == 0b110:
                    taken = (<uint32_t>registers[rs1]) < (<uint32_t>registers[rs2])   # BLTU
                elif funct3 == 0b111:
                    taken = (<uint32_t>registers[rs1]) >= (<uint32_t>registers[rs2])  # BGEU
                else:
                    break

                if taken:
                    next_pc = pc + <uint32_t>imm
                    if next_pc > code_len:
                        break                       # target out of range -> stop

            elif opcode == 0b0001111:            # MISC-MEM : FENCE / FENCE.I
                if funct3 > 0b001:
                    break                          # reserved funct3 -> stop

            elif opcode == 0b1110011:            # SYSTEM : ECALL
                if instraw != 0x00000073:
                    break                          # EBREAK or illegal SYSTEM
                if not mem_range_ok(<uint32_t>registers[16], 64):
                    break                          # syscall buffer outside VM memory -> stop

                for i in range(64):
                    buff[i] = <uint8_t>mem_read(memory, <uint32_t>registers[16] + i, 1, 0)
                input_bytes = PyBytes_FromStringAndSize(<char*>buff, 64)
                # ABI: a0 = syscall number, a1..a4 = arguments, a6 = buffer pointer.
                call_args = (registers[10], registers[11], registers[12],
                             registers[13], registers[14], input_bytes)
                _CURRENT_MEMORY = memory
                try:
                    out_buf, resu = systemcall(*call_args)
                finally:
                    _CURRENT_MEMORY = NULL
                gas = _CURRENT_GAS
                if out_buf is not None:
                    response = out_buf if isinstance(out_buf, bytes) else bytes(out_buf)
                    copy_len = <uint32_t>len(response)
                    if copy_len > 64:
                        copy_len = 64
                    for i in range(copy_len):
                        mem_write(memory, <uint32_t>registers[16] + i, <uint32_t>response[i], 1)
                registers[10] = sext(<uint32_t>(resu & 0xffffffff), 32)

            else:
                break                             # illegal instruction -> stop

            pc = next_pc

        if normal_exit:
            return (<int32_t>registers[10], gas)
        return (None, gas)
    finally:
        free(memory)


# ---------------------------------------------------------------------------
# Host access to VM memory during a system call
# ---------------------------------------------------------------------------
# The host receives the VM memory pointer inside ``execute``; these helpers
# live outside the interpreter so they can be called from a syscall handler
# during the callback.  They operate on the same ``int32_t*`` block and use
# the same bounds rules as the interpreter.
def read_mem(addr: int, size: int) -> bytes:
    """Read ``size`` bytes at ``addr`` from the VM memory block.

    ``addr`` is an absolute byte address; ``read_mem`` is only valid while
    a system call runs (the memory block is alive only then).  Raises
    ``MemoryError`` when the range lies outside the VM address space.
    """
    cdef int32_t* mem = _CURRENT_MEMORY
    cdef uint32_t a = <uint32_t>addr
    cdef uint32_t n = <uint32_t>size
    cdef uint32_t i
    if mem == NULL:
        raise MemoryError("VM memory is not available outside a system call")
    if n == 0:
        return b""
    if not mem_range_ok(a, n):
        raise MemoryError("read outside VM memory")
    out = bytearray(n)
    for i in range(n):
        out[i] = <int>mem_read(mem, a + i, 1, 0) & 0xff
    return bytes(out)


def write_mem(addr: int, data: bytes) -> None:
    """Write ``data`` at ``addr`` into the VM memory block.

    Raises ``MemoryError`` when the range lies outside the VM address space.
    """
    cdef int32_t* mem = _CURRENT_MEMORY
    cdef const uint8_t[:] src = data
    cdef uint32_t a = <uint32_t>addr
    cdef uint32_t n = <uint32_t>len(src)
    cdef uint32_t i
    if mem == NULL:
        raise MemoryError("VM memory is not available outside a system call")
    if n == 0:
        return
    if not mem_range_ok(a, n):
        raise MemoryError("write outside VM memory")
    for i in range(n):
        mem_write(mem, a + i, <uint32_t>src[i], 1)
