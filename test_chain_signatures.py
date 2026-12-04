# SPDX-License-Identifier: GPL-3.0-or-later
import os
import tempfile
import unittest

os.environ["DOCHACOIN_DB_PATH"] = tempfile.mkdtemp(prefix="dochacoin-sig-")

import chain
import db
import identity


def wallet():
    return identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))


class TestSignedTransaction(unittest.TestCase):
    def test_signed_roundtrip(self):
        w = wallet()
        tx = chain.Transaction(w.address, b"\x02" * 20, 7, pubkey=w.public_key)
        tx2 = chain.Transaction.deserialize(tx.signed(w).serialize())
        self.assertTrue(tx2.verify())
        self.assertEqual(tx2.amount, 7)

    def test_unsigned_rejected(self):
        w = wallet()
        tx = chain.Transaction(w.address, b"\x02" * 20, 7, pubkey=w.public_key)
        with self.assertRaises(ValueError):
            chain.Transaction.deserialize(tx.serialize())

    def test_wrong_address_rejected(self):
        w, other = wallet(), wallet()
        tx = chain.Transaction(other.address, b"\x02" * 20, 7, pubkey=w.public_key)
        self.assertFalse(chain.Transaction.deserialize(tx.signed(w).serialize()).verify())

    def test_tampered_amount_rejected(self):
        w = wallet()
        raw = bytearray(chain.Transaction(w.address, b"\x02" * 20, 7,
                                          pubkey=w.public_key).signed(w).serialize())
        raw[60] ^= 0xFF  # inside amount
        self.assertFalse(chain.Transaction.deserialize(bytes(raw)).verify())

    def test_tampered_nonce_rejected(self):
        w = wallet()
        raw = bytearray(chain.Transaction(w.address, b"\x02" * 20, 7, nonce=5,
                                          pubkey=w.public_key).signed(w).serialize())
        raw[81] ^= 0xFF  # inside nonce
        self.assertFalse(chain.Transaction.deserialize(bytes(raw)).verify())

    def test_mempool_rejects_unsigned(self):
        chain.mempool.clear()
        db.close()
        db.DB_PATH = tempfile.mkdtemp()
        self.assertFalse(chain.add_transaction(
            chain.Transaction(b"\x01" * 20, b"\x02" * 20, 5)))
        self.assertEqual(chain.mempool, [])


class TestGenesis(unittest.TestCase):
    def setUp(self):
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-genesis-")
        chain.blockchain.clear()
        chain.mempool.clear()

    def tearDown(self):
        db.close()

    def test_genesis_is_deterministic(self):
        first = chain.create_genesis().hash()
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-genesis2-")
        chain.blockchain.clear()
        second = chain.create_genesis().hash()
        self.assertEqual(first, second)
        self.assertEqual(chain.GENESIS_HASH, first)

    def test_miner_is_credited(self):
        chain.loadblockchain()
        chain.create_genesis()
        w = wallet()
        block = chain.mine_once(miner=w.address)
        self.assertEqual(db.readbc(chain.balance_key(w.address)), chain.BLOCK_REWARD)
        self.assertEqual(block.miner, w.address)


class TestBlockValidation(unittest.TestCase):
    def setUp(self):
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-val-")
        chain.blockchain.clear()
        chain.mempool.clear()
        chain.loadblockchain()
        chain.create_genesis()
        self.w = wallet()

    def tearDown(self):
        db.close()

    def _block(self, txs, miner=None):
        prev = chain.blockchain[-1]
        block = chain.Block(
            transactions=txs,
            previous_hash=prev.hash(),
            target=chain.compute_target(prev.height + 1, prev),
            timestamp=prev.timestamp + 1,
            height=prev.height + 1,
            miner=(miner or self.w).address,
        )
        chain.mine_block(block)
        return block

    def test_forged_sender_block_rejected(self):
        victim = wallet()
        forged = chain.Transaction(victim.address, b"\x02" * 20, 1,
                                   pubkey=self.w.public_key)
        block = self._block([forged.signed(self.w)])
        self.assertFalse(chain.validate_block(block, chain.blockchain[-1]))

    def test_negative_amount_block_rejected(self):
        tx = chain.Transaction(self.w.address, b"\x02" * 20, -100,
                               pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.validate_block(self._block([tx]), chain.blockchain[-1]))

    def test_oversized_tx_block_rejected(self):
        tx = chain.Transaction(self.w.address, b"\x02" * 20, 0, kind=1,
                               data=b"\x00" * (chain.MAX_TX_SIZE + 1),
                               pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.validate_block(self._block([tx]), chain.blockchain[-1]))

    def test_replayed_tx_rejected(self):
        # deploy (kind=1) needs no balance; this isolates the nonce check
        tx = chain.Transaction(self.w.address, b"\x02" * 20, 0, kind=1,
                               data=b"\x00" * 4, pubkey=self.w.public_key).signed(self.w)
        self.assertTrue(chain.add_block(self._block([tx])))
        replay = chain.Transaction(self.w.address, b"\x02" * 20, 0, kind=1,
                                   data=b"\x00" * 4,
                                   pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.add_block(self._block([replay])))

    def test_insufficient_funds_block_rejected(self):
        tx = chain.Transaction(self.w.address, b"\x02" * 20, 10 ** 6,
                               pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.validate_block(self._block([tx]), chain.blockchain[-1]))

    def test_self_transfer_block_rejected(self):
        # sender == receiver must not inflate the balance
        tx = chain.Transaction(self.w.address, self.w.address, 1,
                               pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.validate_block(self._block([tx]), chain.blockchain[-1]))

    def test_self_transfer_cannot_create_money(self):
        self.assertTrue(chain.add_block(self._block([])))          # reward -> self.w
        before = db.readbc(chain.balance_key(self.w.address))
        tx = chain.Transaction(self.w.address, self.w.address, 1,
                               pubkey=self.w.public_key).signed(self.w)
        if chain.add_block(self._block([tx])):                      # must be rejected
            after = db.readbc(chain.balance_key(self.w.address))
            self.assertLessEqual(after, before)


class TestMempoolPoisoning(unittest.TestCase):
    def setUp(self):
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-mempool-")
        chain.blockchain.clear()
        chain.mempool.clear()
        chain.loadblockchain()
        chain.create_genesis()
        self.w = wallet()
        chain.mine_once(miner=self.w.address)   # balance = BLOCK_REWARD
        self.receiver = b"\x03" * 20

    def tearDown(self):
        db.close()

    def test_pending_spend_is_counted_at_admission(self):
        # Each transfer alone is affordable, the sum is not.
        for _ in range(chain.BLOCK_REWARD):
            chain.add_transaction(chain.Transaction(
                self.w.address, self.receiver, 1,
                nonce=chain.next_nonce(self.w.address),
                pubkey=self.w.public_key).signed(self.w))
        too_much = chain.Transaction(self.w.address, self.receiver, 1,
                                     nonce=chain.next_nonce(self.w.address),
                                     pubkey=self.w.public_key).signed(self.w)
        self.assertFalse(chain.add_transaction(too_much))

    def test_mining_skips_unaffordable_txs_instead_of_stalling(self):
        # Queue transfers the committed balance cannot cover (3x the reward+reward).
        for _ in range(3 * chain.BLOCK_REWARD):
            chain.add_transaction(chain.Transaction(
                self.w.address, self.receiver, 1,
                nonce=chain.next_nonce(self.w.address),
                pubkey=self.w.public_key).signed(self.w))
        block = chain.mine_once(miner=self.w.address)
        self.assertIsNotNone(block, "mining must never stall on a bad mempool")
        self.assertEqual(db.get_height(), block.height)

    def test_gas_overflow_keeps_transaction_for_next_block(self):
        # A transaction that does not fit this block must not be deleted.
        tx = chain.Transaction(self.w.address, self.receiver, 1,
                               nonce=chain.next_nonce(self.w.address),
                               pubkey=self.w.public_key).signed(self.w)
        self.assertTrue(chain.add_transaction(tx))
        saved = chain.MAX_TX_SIZE
        try:
            chain.MAX_TX_SIZE = 0            # nothing fits this block
            chain.mine_once(miner=self.w.address)
        finally:
            chain.MAX_TX_SIZE = saved
        self.assertIn(tx, chain.mempool, "a valid tx was deleted from the mempool")


class TestIncompatibleSchema(unittest.TestCase):
    def setUp(self):
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-schema-")
        chain.blockchain.clear()
        chain.mempool.clear()

    def tearDown(self):
        db.close()

    def test_old_db_without_schema_raises(self):
        db.commit_block(0, b"x", b"\x00" * 32)  # old DB: height present, no schema
        with self.assertRaises(chain.IncompatibleChain):
            chain.loadblockchain()

    def test_current_schema_ok(self):
        db.set_schema(chain.SCHEMA)
        chain.loadblockchain()


if __name__ == "__main__":
    unittest.main()
