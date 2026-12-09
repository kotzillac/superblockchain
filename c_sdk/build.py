# SPDX-License-Identifier: GPL-3.0-or-later
"""Build C contract to RV32I binary."""

import contextlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

# nosemgrep: subprocess calls are build tools using controlled inputs
# ruff: noqa: S603

SDK_ROOT = Path(__file__).parent
INCLUDE = SDK_ROOT / "include"
LINKER = SDK_ROOT / "linker" / "rv32i.ld"
CRT0 = SDK_ROOT / "lib" / "crt0.S"
MEM_C = SDK_ROOT / "lib" / "mem.c"

# Find GCC in PATH or tools directory
def _find_tool(name: str) -> str:
    """Find tool in PATH or tools/bin directory."""
    # First check PATH
    for path_dir in os.environ.get("PATH", "").split(os.pathsep):
        candidate = Path(path_dir) / name
        if candidate.exists():
            return str(candidate)
    # Fallback to tools/bin
    tools_candidate = SDK_ROOT.parent / "tools" / "bin" / name
    if tools_candidate.exists():
        return str(tools_candidate)
    # Fallback to just the name (let PATH handle it)
    return name

GCC = _find_tool("riscv-none-elf-gcc.exe")
OBJCOPY = _find_tool("riscv-none-elf-objcopy.exe")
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
    # Use project-local temporary directory to avoid permission issues with system temp
    project_temp = SDK_ROOT.parent / "tmp_build"
    project_temp.mkdir(exist_ok=True)

    # Create a unique subdirectory for this build
    import uuid
    build_id = uuid.uuid4().hex[:8]
    temp_dir = project_temp / f"c-sdk-build-{build_id}"
    temp_dir.mkdir(parents=True, exist_ok=True)

    try:
        env = os.environ.copy()
        env["TMP"] = str(temp_dir)
        env["TEMP"] = str(temp_dir)

        # First compile to ELF
        elf_path = temp_dir / f"{src_path.stem}.elf"
        cmd = [GCC, *CFLAGS, str(CRT0), str(MEM_C), str(src_path), "-o", str(elf_path)]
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

        return True
    finally:
        # Clean up build directory
        with contextlib.suppress(Exception):
            shutil.rmtree(temp_dir)

if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"Usage: {sys.argv[0]} <source.c> <output.bin>")
        sys.exit(1)
    ok = compile_contract(Path(sys.argv[1]), Path(sys.argv[2]))
    sys.exit(0 if ok else 1)
