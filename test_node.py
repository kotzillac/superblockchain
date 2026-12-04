# SPDX-License-Identifier: GPL-3.0-or-later
import os
import tempfile
import time
import unittest

os.environ["DOCHACOIN_DB_PATH"] = tempfile.mkdtemp(prefix="dochacoin-node-")

import chain
import db
import node


class TestController(unittest.TestCase):
    def setUp(self):
        db.close()
        db.DB_PATH = tempfile.mkdtemp(prefix="dochacoin-node-")
        chain.blockchain.clear()
        chain.mempool.clear()

    def tearDown(self):
        db.close()

    def test_wallet_and_stats_shape(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        keys = {"height", "tip", "mempool", "mining", "mining_pending", "peer_id",
                "address", "balance", "peers", "blocks", "mempool_txs"}
        self.assertEqual(set(c.stats()), keys)

    def test_transfer_requires_valid_input(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        c.start(offline=True)
        c.mine_now()                      # funds the wallet with the block reward
        with self.assertRaises(ValueError):
            c.submit_transfer("zz", 0)        # bad hex receiver
        with self.assertRaises(ValueError):
            c.submit_transfer("00" * 20, -1)  # negative amount
        with self.assertRaises(ValueError):
            c.submit_transfer("00" * 20, 0)   # zero amount
        tx_hash = c.submit_transfer("00" * 20, 5)
        self.assertEqual(len(tx_hash), 64)    # 32 bytes in hex
        self.assertEqual(c.stats()["mempool"], 1)

    def test_mining_gate_blocks_until_synced(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        c.start(offline=True)
        c._synced = False
        c._sync_gate_probe = lambda: {"synced": False}   # gate never opens
        c.start_mining()
        time.sleep(0.4)
        self.assertFalse(c.stats()["mining"])
        self.assertTrue(c.stats()["mining_pending"])
        c.stop_mining()
        self.assertFalse(c.stats()["mining_pending"])

    def test_mining_produces_blocks(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        c.start(offline=True)
        c.mine_now()
        self.assertEqual(c.stats()["height"], 1)
        self.assertIsNone(c.chain_error)

    def test_deploy_and_call(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        c.start(offline=True)
        c.mine_now()
        addr = c.deploy("00" * 4)
        self.assertEqual(len(addr), 40)       # 20-byte hex
        self.assertEqual(len(c.stats()["mempool_txs"]), 1)
        c.call(addr, [1, 2], gas=50_000)
        self.assertEqual(len(c.stats()["mempool_txs"]), 2)


if __name__ == "__main__":
    unittest.main()
