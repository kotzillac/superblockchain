# SPDX-License-Identifier: GPL-3.0-or-later
"""Build C contract to RV32I binary."""

import contextlib
import os
import subprocess
import sys
from pathlib import Path

# nosemgrep: subprocess calls are build tools using controlled inputs
# ruff: noqa: S603

SDK_ROOT = Path(__file__).parent
INCLUDE = SDK_ROOT / "include"
LINKER = SDK_ROOT / "linker" / "rv32i.ld"
CRT0 = SDK_ROOT / "lib" / "crt0.S"

# Use absolute path to GCC
GCC = str((SDK_ROOT.parent / "tools" / "bin" / "riscv-none-elf-gcc.exe").resolve())
OBJCOPY = str((SDK_ROOT.parent / "tools" / "bin" / "riscv-none-elf-objcopy.exe").resolve())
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
    # Set temp directory to avoid permission issues
    env = os.environ.copy()
    temp_dir = SDK_ROOT.parent / "tmp_build"
    temp_dir.mkdir(exist_ok=True)
    env["TMP"] = str(temp_dir)
    env["TEMP"] = str(temp_dir)

    # First compile to ELF
    elf_path = out_path.with_suffix('.elf')
    cmd = [GCC, *CFLAGS, str(CRT0), str(src_path), "-o", str(elf_path)]
    # nosemgrep: subprocess call is a build tool using controlled inputs
    result = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if result.returncode != 0:
        print(f"Compilation failed:\n{result.stderr}", file=sys.stderr)
        return False

    # Then extract raw binary from .text section
    cmd = [OBJCOPY, "-O", "binary", "--only-section=.text", str(elf_path), str(out_path)]
    # nosemgrep: subprocess call is a build tool using controlled inputs
    result = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if result.returncode != 0:
        print(f"Objcopy failed:\n{result.stderr}", file=sys.stderr)
        return False

    # Clean up ELF
    with contextlib.suppress(BaseException):
        elf_path.unlink()

    return True

if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <source.c> <output.bin>")
        sys.exit(1)
    ok = compile_contract(Path(sys.argv[1]), Path(sys.argv[2]))
    sys.exit(0 if ok else 1)
