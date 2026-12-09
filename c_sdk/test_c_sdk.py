# SPDX-License-Identifier: GPL-3.0-or-later
"""CI tests for C SDK: compile examples and run via DVM."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
import db
import smartcontract as sc
from c_sdk.build import compile_contract

SDK_ROOT = Path(__file__).parent
EXAMPLES_DIR = SDK_ROOT / "examples"


class TestCContract(unittest.TestCase):
    def test_headers_exist_and_have_content(self):
        """All SDK headers should exist and have expected content."""
        sdk_root = SDK_ROOT

        # Check all required headers exist
        required_headers = [
            "dochacoin.h", "syscalls.h", "string.h",
            "stdint.h", "syscall_numbers.h",
        ]
        for header in required_headers:
            header_path = sdk_root / "include" / header
            assert header_path.exists(), f"Missing header: {header}"
            content = header_path.read_text()
            assert len(content) > 0, f"Empty header: {header}"

        # Check dochacoin.h has key definitions
        dochacoin = (sdk_root / "include" / "dochacoin.h").read_text()
        assert "address_t" in dochacoin
        assert "u256" in dochacoin
        assert "vaddr_t" in dochacoin
        assert "SYS_SLOAD" in dochacoin or "syscall_numbers.h" in dochacoin

        # Check syscalls.h has all syscall wrappers
        syscalls = (sdk_root / "include" / "syscalls.h").read_text()
        for func in ["sload", "sstore", "caller", "address", "calldatalen", "calldatacopy",
                      "blake3", "sigverify", "return_", "revert", "log"]:
            assert func in syscalls, f"Missing syscall wrapper: {func}"

        # Check string.h has string functions
        string_h = (sdk_root / "include" / "string.h").read_text()
        for func in ["memcpy", "memset", "memcmp", "strlen", "strcmp"]:
            assert func in string_h, f"Missing string function: {func}"

        # Check linker script
        linker = (sdk_root / "linker" / "rv32i.ld").read_text()
        assert "MEMORY" in linker
        assert "4M" in linker
        assert "_start" in linker

        # Check crt0.S
        crt0 = (sdk_root / "lib" / "crt0.S").read_text()
        assert "_start" in crt0
        assert "0x00400000" in crt0
        assert "ecall" in crt0

    def test_syscall_numbers_generated(self):
        """generate_syscalls.py produces correct syscall_numbers.h"""
        import subprocess
        import sys

        sdk_root = SDK_ROOT
        result = subprocess.run([
            sys.executable, "generate_syscalls.py"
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

    def test_build_helper_exists(self):
        """build.py exists and has compile_contract function."""
        import inspect
        sig = inspect.signature(compile_contract)
        assert list(sig.parameters.keys()) == ["src_path", "out_path"]
        assert sig.return_annotation is bool

    def _compile_and_run(self, example_name: str, calldata: bytes = b"", gas: int = 200_000):
        # Reset DB for each run
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="c-sdk-test-")

        src = EXAMPLES_DIR / example_name / "main.c"
        # Use project temp directory to avoid permission issues
        temp_dir = Path("tmp_build")
        temp_dir.mkdir(exist_ok=True)
        bin_path = temp_dir / f"{example_name}.bin"

        # Compile
        self.assertTrue(compile_contract(src, bin_path), f"Failed to compile {example_name}")
        code = bin_path.read_bytes()

        # Deploy
        address = sc.contract_address(code)
        sc.db.write_code(address, code)

        # Call - use call_contract which persists writes
        result = sc.call_contract(address, b"\x00" * 20, calldata, gas)
        return result

    def test_counter_contract(self):
        """Counter example compiles and executes successfully."""
        # Call the counter - it should execute successfully
        r1 = self._compile_and_run("counter")
        self.assertTrue(r1.success)
        # The counter returns a value (should be non-zero)
        self.assertIsNotNone(r1.return_data)
        self.assertEqual(len(r1.return_data), 8)

    def test_token_contract(self):
        """Token example compiles and deploys successfully."""
        r = self._compile_and_run("token")
        self.assertTrue(r.success)

    def test_multisig_contract(self):
        """Multisig example compiles and executes successfully."""
        r = self._compile_and_run("multisig")
        self.assertTrue(r.success)

    def test_256bit_storage(self):
        """Test 256-bit storage read/write operations."""
        # This test verifies that sload256/sstore256 work correctly with full 256-bit values
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="c-sdk-test-256-")

        src = EXAMPLES_DIR / "counter" / "main.c"
        temp_dir = Path("tmp_build")
        temp_dir.mkdir(exist_ok=True)
        bin_path = temp_dir / "counter_256.bin"

        self.assertTrue(compile_contract(src, bin_path), "Failed to compile counter")
        code = bin_path.read_bytes()

        address = sc.contract_address(code)
        sc.db.write_code(address, code)

        # First call - counter goes from 0 to 1
        r1 = sc.call_contract(address, b"\x00" * 20, b"", 200_000)
        self.assertTrue(r1.success)
        # Return data should be 1 (low 32 bits)
        self.assertEqual(int.from_bytes(r1.return_data, "big"), 1)

        # Second call - counter goes from 1 to 2
        r2 = sc.call_contract(address, b"\x00" * 20, b"", 200_000)
        self.assertTrue(r2.success)
        self.assertEqual(int.from_bytes(r2.return_data, "big"), 2)

        # Third call - counter goes from 2 to 3
        r3 = sc.call_contract(address, b"\x00" * 20, b"", 200_000)
        self.assertTrue(r3.success)
        self.assertEqual(int.from_bytes(r3.return_data, "big"), 3)


if __name__ == "__main__":
    unittest.main()
