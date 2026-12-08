# SPDX-License-Identifier: GPL-3.0-or-later
"""Tests for db (RocksDB), smartcontract (DVM) and main (Merkle/blocks).

Run:  python -m unittest test_main -v
"""

import os
import tempfile
import unittest

os.environ["DOCHACOIN_DB_PATH"] = tempfile.mkdtemp(prefix="dochacoin-test-")

import chain
import db
import identity
import smartcontract as sc


def counter_code() -> bytes:
    """Contract: storage[0] += 1; return storage[0]."""
    return sc.assemble(
        sc.addi(sc.A0, sc.ZERO, sc.SYS_SLOAD),
        sc.addi(sc.A1, sc.ZERO, 0),
        sc.ecall(),
        sc.addi(sc.A0, sc.A0, 1),
        sc.addi(sc.S0, sc.A0, 0),
        sc.addi(sc.A0, sc.ZERO, sc.SYS_SSTORE),
        sc.addi(sc.A1, sc.ZERO, 0),
        sc.addi(sc.A2, sc.S0, 0),
        sc.ecall(),
        sc.addi(sc.A0, sc.S0, 0),
        sc.halt(),
    )


class TestDB(unittest.TestCase):
    def setUp(self):
        db.close()
        self.tmp = tempfile.mkdtemp(prefix="dochacoin-db-")
        db.DB_PATH = self.tmp

    def tearDown(self):
        db.close()

    def test_storage_roundtrip(self):
        db.writebc(b"key", 12345)
        self.assertEqual(db.readbc(b"key"), 12345)
        self.assertEqual(db.readbc(b"missing"), 0)

    def test_block_roundtrip(self):
        db.writeblock(3, b"blockdata")
        self.assertEqual(db.readblock(3), b"blockdata")
        self.assertIsNone(db.readblock(4))

    def test_code_roundtrip(self):
        db.write_code(b"\x01" * 20, b"code")
        self.assertEqual(db.read_code(b"\x01" * 20), b"code")

    def test_commit_block_atomic(self):
        db.commit_block(0, b"genesis", b"\xaa" * 32, {db._storage_key(b"k"): 7})
        self.assertEqual(db.get_height(), 0)
        self.assertEqual(db.get_tip_hash(), b"\xaa" * 32)
        self.assertEqual(db.readbc(b"k"), 7)
        self.assertEqual(db.readblock(0), b"genesis")

    def test_many(self):
        db.writebc_many({b"a": 1, b"b": 2})
        self.assertEqual(db.readbc_many([b"a", b"b", b"c"]), {b"a": 1, b"b": 2, b"c": 0})

    def test_storage_and_balance_are_separate(self):
        addr = b"\x01" * 20
        db.write_balance(addr, 500)
        self.assertEqual(db.read_balance(addr), 500)
        self.assertEqual(db.read_storage(addr, 0), 0)
        db._open().put(db.storage_db_key(addr, 0), (7).to_bytes(32, "big"))
        self.assertEqual(db.read_storage(addr, 0), 7)
        self.assertEqual(db.read_balance(addr), 500)

    def test_storage_key_layout(self):
        addr = b"\x02" * 20
        self.assertEqual(db.storage_db_key(addr, 1),
                         b"storage:" + addr + (1).to_bytes(32, "big"))
        self.assertEqual(db.balance_db_key(addr), b"balance:" + addr)


class TestMerkle(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(chain.merkle_root([]), chain.ZERO_HASH)

    def test_proofs(self):
        leaves = [b"leaf-%d" % i for i in range(7)]
        root = chain.merkle_root(leaves)
        for i, leaf in enumerate(leaves):
            self.assertTrue(chain.verify_proof(leaf, chain.merkle_proof(leaves, i), i, root))

    def test_tamper_fails(self):
        leaves = [b"a", b"b"]
        root = chain.merkle_root(leaves)
        self.assertFalse(chain.verify_proof(b"evil", chain.merkle_proof(leaves, 0), 0, root))


class TestContracts(unittest.TestCase):
    def test_counter(self):
        store = {}
        code = counter_code()
        addr, caller = b"\x11" * 20, b"\x22" * 20
        r1 = sc.execute_contract(code, addr, caller, reader=lambda k: store.get(k, 0))
        self.assertTrue(r1.success)
        self.assertEqual(r1.result, 1)
        store.update(r1.writes)
        r2 = sc.execute_contract(code, addr, caller, reader=lambda k: store.get(k, 0))
        self.assertEqual(r2.result, 2)

    def test_revert_discards_writes(self):
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_SSTORE),
            sc.addi(sc.A1, sc.ZERO, 0),
            sc.addi(sc.A2, sc.ZERO, 9),
            sc.ecall(),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_REVERT),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20, reader=lambda k: 0)
        self.assertFalse(r.success)
        self.assertEqual(r.writes, {})

    def test_getarg_removed(self):
        # Syscall 5 (GETARG) no longer exists: it behaves as an unknown call.
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, 5),
            sc.addi(sc.A1, sc.ZERO, 0),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20, reader=lambda k: 0)
        self.assertTrue(r.success)
        self.assertEqual(r.result, 0)

    def test_calldatalength_and_read(self):
        # Store calldata length into storage[0]; copy call data to 0x100.
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_CALLDATALENGTH),
            sc.ecall(),
            sc.addi(sc.S1, sc.A0, 0),                       # s1 = length
            sc.addi(sc.A0, sc.ZERO, sc.SYS_CALLDATAREAD),
            sc.addi(sc.A1, sc.ZERO, 0x100),
            sc.addi(sc.A2, sc.ZERO, 0),                     # offset
            sc.addi(sc.A3, sc.ZERO, 0x10),                  # max bytes
            sc.ecall(),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_CALLDATALENGTH),
            sc.ecall(),
            sc.halt(),
        )
        payload = b"hello world!!"
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20,
                                calldata=payload, reader=lambda k: 0)
        self.assertTrue(r.success)
        self.assertEqual(r.result, len(payload))

    def test_return_gives_success_and_return_data(self):
        code = sc.assemble(
            sc.lui(sc.A1, 0x12345),          # a1 = 0x12345000
            sc.addi(sc.A0, sc.ZERO, sc.SYS_RETURN),
            sc.ecall(),
            sc.halt(),                       # must never be reached
        )
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20, reader=lambda k: 0)
        self.assertTrue(r.success)
        self.assertEqual(r.return_data, (0x12345000).to_bytes(8, "big"))

    def test_return_keeps_storage_writes(self):
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_SSTORE),
            sc.addi(sc.A1, sc.ZERO, 1),
            sc.addi(sc.A2, sc.ZERO, 42),
            sc.ecall(),
            sc.addi(sc.A1, sc.ZERO, 7),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_RETURN),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20, reader=lambda k: 0)
        self.assertTrue(r.success)
        self.assertEqual(len(r.writes), 1)
        self.assertEqual(r.return_data, (7).to_bytes(8, "big"))

    def test_blake3_syscall(self):
        import blake3
        # Copy calldata to 0x200, then BLAKE3(0x200, len) into the buffer at 0x80.
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_CALLDATAREAD),
            sc.addi(sc.A1, sc.ZERO, 0x200),
            sc.addi(sc.A2, sc.ZERO, 0),
            sc.addi(sc.A3, sc.ZERO, 0x40),
            sc.ecall(),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_BLAKE3),
            sc.addi(sc.A1, sc.ZERO, 0x200),
            sc.addi(sc.A2, sc.ZERO, 3),
            sc.addi(sc.A6, sc.ZERO, 0x80),
            sc.ecall(),
            # Return the second 32-bit word of the digest so the test can check it.
            sc.addi(sc.A1, sc.ZERO, 0x80),
            sc.lw(sc.A1, sc.A1, 0),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_RETURN),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20,
                                calldata=b"abcdef", reader=lambda k: 0)
        self.assertTrue(r.success)
        digest = blake3.blake3(b"abc").digest()
        expected = int.from_bytes(digest[:4], "little")
        self.assertEqual(int.from_bytes(r.return_data, "big"), expected)

    def test_sigverify(self):
        wallet = identity.Wallet.generate()
        message = b"attest"
        signature = wallet.sign(message)
        pubkey = wallet.public_key
        # Build memory blobs via two CALLDATAREAD calls: pubkey||sig at 0x100,
        # message at 0x200, then SIGVERIFY(0x100, 0x200, len).
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_CALLDATAREAD),
            sc.addi(sc.A1, sc.ZERO, 0x100),
            sc.addi(sc.A2, sc.ZERO, 0),
            sc.addi(sc.A3, sc.ZERO, 0x60),
            sc.ecall(),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_CALLDATAREAD),
            sc.addi(sc.A1, sc.ZERO, 0x200),
            sc.addi(sc.A2, sc.ZERO, 0x60),
            sc.addi(sc.A3, sc.ZERO, 0x10),
            sc.ecall(),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_SIGVERIFY),
            sc.addi(sc.A1, sc.ZERO, 0x100),
            sc.addi(sc.A2, sc.ZERO, 0x200),
            sc.addi(sc.A3, sc.ZERO, len(message)),
            sc.ecall(),
            sc.halt(),
        )
        blob = pubkey + signature + message
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20,
                                calldata=blob, reader=lambda k: 0)
        self.assertTrue(r.success)
        self.assertEqual(r.result, 1,
                         "valid ed25519 signature must verify")

    def test_sigverify_rejects_forgery(self):
        wallet = identity.Wallet.generate()
        blob = wallet.public_key + b"\x00" * 64 + b"msg"
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_CALLDATAREAD),
            sc.addi(sc.A1, sc.ZERO, 0x100),
            sc.addi(sc.A2, sc.ZERO, 0),
            sc.addi(sc.A3, sc.ZERO, 0x60),
            sc.ecall(),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_CALLDATAREAD),
            sc.addi(sc.A1, sc.ZERO, 0x200),
            sc.addi(sc.A2, sc.ZERO, 0x60),
            sc.addi(sc.A3, sc.ZERO, 0x10),
            sc.ecall(),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_SIGVERIFY),
            sc.addi(sc.A1, sc.ZERO, 0x100),
            sc.addi(sc.A2, sc.ZERO, 0x200),
            sc.addi(sc.A3, sc.ZERO, 3),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20,
                                calldata=blob, reader=lambda k: 0)
        self.assertTrue(r.success)
        self.assertEqual(r.result, 0)

    def test_bad_pointer_is_a_contract_fault_not_a_crash(self):
        # A nonzero, out-of-range pointer must fail the call deterministically.
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_BLAKE3),
            sc.addi(sc.A1, sc.ZERO, 0),      # address 0 is valid; use huge one
            sc.lui(sc.A1, 0x7FF00),          # ~2 GiB, outside 4 MiB VM memory
            sc.addi(sc.A2, sc.ZERO, 16),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, b"" * 20, b"\x22" * 20, reader=lambda k: 0)
        self.assertFalse(r.success)
        self.assertEqual(r.writes, {})

    def test_host_work_is_metered(self):
        # A contract that hashes a megabyte repeatedly must run out of gas,
        # not make the node do unbounded free work.
        loop = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_BLAKE3),
            sc.addi(sc.A1, sc.ZERO, 0x1000),
            sc.addi(sc.A2, sc.ZERO, 4096),
            sc.ecall(),
            sc.jal(sc.ZERO, -16),            # back to the first instruction
            sc.halt(),
        )
        r = sc.execute_contract(loop, b"" * 20, b"\x22" * 20,
                                gas=20_000, reader=lambda k: 0)
        self.assertFalse(r.success)

    def test_sigverify_has_base_cost(self):
        # Even an empty-message verify costs gas; too little gas -> revert,
        # not a free signature check.
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_SIGVERIFY),
            sc.addi(sc.A1, sc.ZERO, 0x10),
            sc.addi(sc.A2, sc.ZERO, 0x10),
            sc.addi(sc.A3, sc.ZERO, 0),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, b"" * 20, b"\x22" * 20, gas=50,
                                reader=lambda k: 0)
        self.assertFalse(r.success)
        with_budget = sc.execute_contract(code, b"" * 20, b"\x22" * 20,
                                          gas=sc.SIGVERIFY_BASE_GAS + 100,
                                          reader=lambda k: 0)
        self.assertTrue(with_budget.success)

    def test_node_side_memory_error_is_not_swallowed(self):
        # Only pointer faults become reverts; a real allocation failure must
        # surface instead of being mistaken for a contract fault.
        original = sc._blake3

        def boom(_data):
            raise MemoryError("host out of memory")

        sc._blake3 = boom
        try:
            code = sc.assemble(
                sc.addi(sc.A0, sc.ZERO, sc.SYS_BLAKE3),
                sc.addi(sc.A1, sc.ZERO, 0x100),
                sc.addi(sc.A2, sc.ZERO, 4),
                sc.ecall(),
                sc.halt(),
            )
            with self.assertRaises(MemoryError):
                sc.execute_contract(code, b"" * 20, b"\x22" * 20,
                                    reader=lambda k: 0)
        finally:
            sc._blake3 = original

    def test_memory_helpers_only_inside_syscall(self):
        import dvm
        with self.assertRaises(MemoryError):
            dvm.read_mem(0, 1)
        with self.assertRaises(MemoryError):
            dvm.write_mem(0, b"x")

    def test_contract_cannot_touch_balances(self):
        # The host only ever builds storage:<addr><key>; a contract's writes
        # must land under its own address and never under balance:<addr>.
        store = {}
        addr, caller = b"\x11" * 20, b"\x22" * 20
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_SSTORE),
            sc.addi(sc.A1, sc.ZERO, 0),
            sc.addi(sc.A2, sc.ZERO, 9),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, addr, caller, reader=lambda k: store.get(k, 0))
        self.assertTrue(r.success)
        self.assertEqual(list(r.writes), [db.storage_db_key(addr, 0)])
        self.assertFalse(any(k.startswith(b"balance:") for k in r.writes))

    def test_storage_key_is_direct(self):
        self.assertEqual(sc.storage_key(b"\x33" * 20, 5),
                         db.storage_db_key(b"\x33" * 20, 5))

    def test_out_of_gas(self):
        r = sc.execute_contract(
            counter_code(), b"\x11" * 20, b"\x22" * 20, gas=1, reader=lambda k: 0
        )
        self.assertFalse(r.success)


class TestChain(unittest.TestCase):
    def setUp(self):
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-chain-")
        chain.blockchain.clear()
        chain.mempool.clear()
        self.w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))

    def tearDown(self):
        db.close()

    def signed_tx(self, receiver, amount=0, **kw):
        kw.setdefault("nonce", chain.next_nonce(self.w.address))
        return chain.Transaction(self.w.address, receiver, amount,
                                 pubkey=self.w.public_key, **kw).signed(self.w)

    def fund(self):
        """Mine one block so the test wallet holds BLOCK_REWARD."""
        self.assertIsNotNone(chain.mine_once(miner=self.w.address))

    def fund_enough_for_gas(self):
        """Balance covering a gas=100_000 call: the fee is gas * gas_price."""
        self.fund()
        db.write_balance(self.w.address, 10 ** 9)

    def test_genesis_and_mine(self):
        chain.loadblockchain()
        genesis = chain.create_genesis()
        self.assertEqual(genesis.height, 0)
        self.assertTrue(chain.validate_block(genesis, None))
        self.fund()
        self.assertTrue(chain.add_transaction(self.signed_tx(b"\x02" * 20, 5)))
        block = chain.mine_once(miner=self.w.address)
        self.assertIsNotNone(block)
        self.assertEqual(block.height, 2)
        self.assertEqual(db.get_height(), 2)
        self.assertEqual(len(chain.mempool), 0)

    def test_schema_is_four(self):
        self.assertEqual(chain.SCHEMA, 4)
        self.assertEqual(chain.MAX_TX_SIZE, 132 * 1024)

    def test_result_fields_roundtrip(self):
        tx = self.signed_tx(b"\x05" * 20, 0, kind=2, gas=1000, data=b"\x01")
        tx = tx.with_result(1, 400, b"\x00\x00\x00\x00\x00\x00\x00\x07")
        back = chain.Transaction.deserialize(tx.serialize())
        self.assertEqual((back.status, back.gas_left, back.return_data),
                         (1, 400, b"\x00\x00\x00\x00\x00\x00\x00\x07"))

    def test_result_is_not_signed_and_hash_is_stable(self):
        tx = self.signed_tx(b"\x05" * 20, 0, kind=2, gas=1000, data=b"\x01")
        before = tx.hash()
        tx = tx.with_result(1, 400, b"\x07")
        self.assertTrue(tx.verify())
        self.assertEqual(tx.hash(), before)

    def test_truncated_result_is_rejected(self):
        tx = self.signed_tx(b"\x05" * 20, 0, kind=2, gas=1000, data=b"\x01")
        raw = tx.serialize()
        with self.assertRaises(ValueError):
            chain.Transaction.deserialize(raw[:-3])

    def test_execute_block_returns_call_results(self):
        chain.loadblockchain()
        chain.create_genesis()
        self.fund_enough_for_gas()
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_SSTORE),
            sc.addi(sc.A1, sc.ZERO, 0),
            sc.addi(sc.A2, sc.ZERO, 42),
            sc.ecall(),
            sc.addi(sc.A1, sc.ZERO, 7),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_RETURN),
            sc.ecall(),
            sc.halt(),
        )
        address = sc.contract_address(code)
        base = chain.next_nonce(self.w.address)
        deploy = self.signed_tx(b"\x00" * 20, 0, kind=1, data=code, nonce=base)
        call = self.signed_tx(address, 0, kind=2, gas=100_000, nonce=base + 1)
        transfer = self.signed_tx(b"\x09" * 20, 1, nonce=base + 2)
        block = chain.Block(transactions=[deploy, call, transfer],
                            height=chain.blockchain[-1].height + 1)
        result = chain._execute_block(block)
        self.assertIsNotNone(result)
        results = result[3]
        self.assertEqual(len(results), 3)
        self.assertEqual(results[0], (0, deploy.gas, b"", []))
        self.assertEqual(results[1][0], 0)                 # success
        self.assertEqual(results[1][2], (7).to_bytes(8, "big"))
        self.assertLessEqual(results[1][1], call.gas)
        self.assertEqual(results[2], (0, transfer.gas, b"", []))

    def test_mined_block_carries_call_result(self):
        chain.loadblockchain()
        chain.create_genesis()
        self.fund_enough_for_gas()
        code = sc.assemble(
            sc.addi(sc.A1, sc.ZERO, 7),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_RETURN),
            sc.ecall(),
            sc.halt(),
        )
        address = sc.contract_address(code)
        self.assertTrue(chain.add_transaction(
            self.signed_tx(b"\x00" * 20, 0, kind=1, data=code)))
        block = chain.mine_once(miner=self.w.address)
        self.assertIsNotNone(block)
        self.assertTrue(chain.add_transaction(
            self.signed_tx(address, 0, kind=2, gas=100_000)))
        block = chain.mine_once(miner=self.w.address)
        call_tx = next(t for t in block.transactions if t.kind == 2)
        self.assertEqual(call_tx.status, 0)
        self.assertEqual(call_tx.return_data, (7).to_bytes(8, "big"))
        self.assertLess(call_tx.gas_left, call_tx.gas)

    def test_block_with_tampered_result_is_rejected(self):
        chain.loadblockchain()
        chain.create_genesis()
        self.fund_enough_for_gas()
        code = sc.assemble(
            sc.addi(sc.A1, sc.ZERO, 7),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_RETURN),
            sc.ecall(),
            sc.halt(),
        )
        address = sc.contract_address(code)
        chain.add_transaction(self.signed_tx(b"\x00" * 20, 0, kind=1, data=code))
        chain.mine_once(miner=self.w.address)
        call = self.signed_tx(address, 0, kind=2, gas=100_000)
        prev = chain.blockchain[-1]
        candidate = chain.Block(
            transactions=[call],
            previous_hash=prev.hash(),
            target=chain.compute_target(prev.height + 1, prev),
            timestamp=prev.timestamp + 1,
            height=prev.height + 1,
            miner=self.w.address,
        )
        applied = chain._execute_block(candidate)
        self.assertIsNotNone(applied)
        # Re-execution says the call returned 7; the block claims 99.
        self.assertEqual(applied[3][0][2], (7).to_bytes(8, "big"))
        forged = call.with_result(0, applied[3][0][1], (99).to_bytes(8, "big"))
        bad = chain.Block(
            transactions=[forged],
            previous_hash=prev.hash(),
            target=candidate.target,
            timestamp=prev.timestamp + 1,
            height=prev.height + 1,
            miner=self.w.address,
        )
        chain.mine_block(bad)
        self.assertFalse(chain.add_block(bad))

    def test_validate_block_rejects_tampered_result(self):
        # validate_block is the "is this valid" gate; it must agree with
        # add_block and reject a forged result even when called alone.
        chain.loadblockchain()
        chain.create_genesis()
        self.fund_enough_for_gas()
        code = sc.assemble(
            sc.addi(sc.A1, sc.ZERO, 7),
            sc.addi(sc.A0, sc.ZERO, sc.SYS_RETURN),
            sc.ecall(),
            sc.halt(),
        )
        address = sc.contract_address(code)
        chain.add_transaction(self.signed_tx(b"\x00" * 20, 0, kind=1, data=code))
        chain.mine_once(miner=self.w.address)
        call = self.signed_tx(address, 0, kind=2, gas=100_000)
        prev = chain.blockchain[-1]
        candidate = chain.Block(
            transactions=[call],
            previous_hash=prev.hash(),
            target=chain.compute_target(prev.height + 1, prev),
            timestamp=prev.timestamp + 1,
            height=prev.height + 1,
            miner=self.w.address,
        )
        applied = chain._execute_block(candidate)
        forged = call.with_result(0, applied[3][0][1], (99).to_bytes(8, "big"))
        bad = chain.Block(
            transactions=[forged],
            previous_hash=prev.hash(),
            target=candidate.target,
            timestamp=prev.timestamp + 1,
            height=prev.height + 1,
            miner=self.w.address,
        )
        chain.mine_block(bad)
        self.assertFalse(chain.validate_block(bad, prev))

    def test_tx_block_roundtrip(self):
        tx = self.signed_tx(b"\x02" * 20, 100, additional_info=b"info", kind=2, gas=5000)
        tx2 = chain.Transaction.deserialize(tx.serialize())
        self.assertEqual(tx2.amount, 100)
        self.assertEqual(tx2.data, tx.data)
        self.assertTrue(tx2.verify())
        block = chain.Block(transactions=[tx], height=1, timestamp=1,
                            miner=self.w.address)
        block2 = chain.Block.deserialize(block.serialize())
        self.assertEqual(len(block2.transactions), 1)
        self.assertEqual(block2.transactions[0].hash(), tx.hash())
        self.assertEqual(block2.miner, self.w.address)

    def test_call_contract_persists_store_under_contract_slot(self):
        # call_contract is the public non-block path; its writes must land
        # in the real slot, not in a double-prefixed shadow key.
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-call-")
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_SSTORE),
            sc.addi(sc.A1, sc.ZERO, 3),
            sc.addi(sc.A2, sc.ZERO, 11),
            sc.ecall(),
            sc.halt(),
        )
        address = sc.deploy_contract(code, b"\x22" * 20)
        result = sc.call_contract(address, b"\x22" * 20)
        self.assertTrue(result.success)
        self.assertEqual(db.read_storage(address, 3), 11)

    def test_contract_deploy_and_call_in_block(self):
        chain.loadblockchain()
        chain.create_genesis()
        self.fund_enough_for_gas()
        code = counter_code()
        deploy = self.signed_tx(b"\x00" * 20, 0, kind=1, data=code)
        self.assertTrue(chain.add_transaction(deploy))
        self.assertIsNotNone(chain.mine_once(miner=self.w.address))
        address = sc.contract_address(code)
        self.assertEqual(db.read_code(address), code)
        call = self.signed_tx(address, 0, kind=2, gas=100_000)
        self.assertTrue(chain.add_transaction(call))
        self.assertIsNotNone(chain.mine_once(miner=self.w.address))
        key = sc.storage_key(address, 0)
        self.assertEqual(db.read_raw(key), 1)


class TestReorg(unittest.TestCase):
    """Fork choice by cumulative work and the rollback it needs."""

    def setUp(self):
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-reorg-")
        chain.blockchain.clear()
        chain.mempool.clear()
        chain._orphans.clear()
        chain.loadblockchain()
        chain.create_genesis()
        self.w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))

    def tearDown(self):
        db.close()

    def _block(self, parent, nonce, code=None):
        """A mined block on ``parent``; deploys ``code`` when given."""
        txs = []
        if code is not None:
            tx = chain.Transaction(
                self.w.address, b"\x00" * 20, 0, kind=1, data=code,
                nonce=nonce, pubkey=self.w.public_key).signed(self.w)
            txs.append(tx)
        target = chain.compute_target(parent.height + 1, parent)
        block = chain.Block(
            transactions=txs,
            previous_hash=parent.hash(),
            target=target,
            timestamp=parent.timestamp + 1 + nonce,
            height=parent.height + 1,
            miner=self.w.address,
            cumulative_weight=parent.cumulative_weight + chain.block_weight(target),
        )
        chain.mine_block(block)
        return block

    def test_block_weight_is_inverse_target(self):
        top = chain.INITIAL_TARGET
        self.assertEqual(chain.block_weight(top // 2), 512)
        self.assertEqual(chain.block_weight(1 << 4), 1 << 252)

    def test_deeper_fork_replaces_tip(self):
        genesis = chain.blockchain[0]
        a1 = self._block(genesis, 0)
        a2 = self._block(a1, 0)
        self.assertTrue(chain.add_block(a1))
        self.assertTrue(chain.add_block(a2))
        code = sc.assemble(sc.addi(sc.A1, sc.ZERO, 1), sc.halt())
        # Equal-height branches always weigh the same (the target follows
        # the height), so the fork has to be longer to win.
        b1 = self._block(genesis, 0, code=code)
        b2 = self._block(b1, 1, code=code + b"\x00")
        b3 = self._block(b2, 2, code=code + b"\x01")
        # Side blocks arrive in order (as the sync protocol sends them) and
        # are kept aside; the last one tips the fork choice.
        self.assertFalse(chain.add_block(b1))
        self.assertFalse(chain.add_block(b2))
        self.assertTrue(chain.add_block(b3))
        self.assertEqual(chain.blockchain[-1].hash(), b3.hash())
        self.assertEqual(len(chain.blockchain), 4)
        self.assertEqual(db.get_height(), 3)
        self.assertEqual(db.get_tip_hash(), b3.hash())
        # State was rebuilt from the new branch: its deploys are stored.
        self.assertEqual(db.read_code(sc.contract_address(code + b"\x01")),
                         code + b"\x01")

    def test_shorter_fork_leaves_tip_alone(self):
        genesis = chain.blockchain[0]
        a1 = self._block(genesis, 0)
        a2 = self._block(a1, 0)
        self.assertTrue(chain.add_block(a1))
        self.assertTrue(chain.add_block(a2))
        code = sc.assemble(sc.addi(sc.A1, sc.ZERO, 2), sc.halt())
        b1 = self._block(a1, 0, code=code)
        self.assertFalse(chain.add_block(b1))
        self.assertEqual(chain.blockchain[-1].hash(), a2.hash())

    def test_equal_weight_fork_does_not_replace_tip(self):
        genesis = chain.blockchain[0]
        a1 = self._block(genesis, 0)
        self.assertTrue(chain.add_block(a1))
        code = sc.assemble(sc.addi(sc.A1, sc.ZERO, 3), sc.halt())
        b1 = self._block(genesis, 0, code=code)
        self.assertNotEqual(a1.hash(), b1.hash())
        self.assertFalse(chain.add_block(b1))
        self.assertEqual(chain.blockchain[-1].hash(), a1.hash())

    def test_no_reorg_deeper_than_limit(self):
        limit = 2
        old_limit = chain.MAX_REORG_DEPTH
        chain.MAX_REORG_DEPTH = limit
        try:
            genesis = chain.blockchain[0]
            parent = genesis
            for index in range(limit + 1):
                block = self._block(parent, index)
                self.assertTrue(chain.add_block(block))
                parent = block
            # A longer fork from genesis would roll back more blocks than
            # the limit allows, so the main tip stays.
            fork = self._block(genesis, 10, code=b"")
            for index in range(limit + 1):
                fork = self._block(fork, 10 + index, code=bytes([index + 2]))
            old_tip = chain.blockchain[-1].hash()
            self.assertFalse(chain.add_block(fork))
            self.assertEqual(chain.blockchain[-1].hash(), old_tip)
        finally:
            chain.MAX_REORG_DEPTH = old_limit


if __name__ == "__main__":
    unittest.main()
