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
        db.commit_block(0, b"genesis", b"\xaa" * 32, {b"k": 7})
        self.assertEqual(db.get_height(), 0)
        self.assertEqual(db.get_tip_hash(), b"\xaa" * 32)
        self.assertEqual(db.readbc(b"k"), 7)
        self.assertEqual(db.readblock(0), b"genesis")

    def test_many(self):
        db.writebc_many({b"a": 1, b"b": 2})
        self.assertEqual(db.readbc_many([b"a", b"b", b"c"]), {b"a": 1, b"b": 2, b"c": 0})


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

    def test_getarg(self):
        code = sc.assemble(
            sc.addi(sc.A0, sc.ZERO, sc.SYS_GETARG),
            sc.addi(sc.A1, sc.ZERO, 0),
            sc.ecall(),
            sc.halt(),
        )
        r = sc.execute_contract(code, b"\x11" * 20, b"\x22" * 20, args=[777], reader=lambda k: 0)
        self.assertEqual(r.result, 777)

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

    def test_contract_deploy_and_call_in_block(self):
        chain.loadblockchain()
        chain.create_genesis()
        self.fund()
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
        self.assertEqual(db.readbc(key), 1)


if __name__ == "__main__":
    unittest.main()
