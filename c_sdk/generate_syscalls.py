# SPDX-License-Identifier: GPL-3.0-or-later
"""Generate syscall_numbers.h from smartcontract.py."""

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
