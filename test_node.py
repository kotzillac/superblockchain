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

    def test_start_with_network_closes_the_gate(self):
        # Review finding: with a live network the gate must start CLOSED,
        # otherwise --mine forks the chain before any sync.
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        started = []
        original = node.p2p.start_network_thread

        def fake_start(*args, **kwargs):
            class _Node:
                def wait_ready(self, timeout=20):
                    return "/ip4/127.0.0.1/tcp/1/p2p/self"
            started.append(True)
            return _Node()

        node.p2p.start_network_thread = fake_start
        try:
            c.start(offline=False)
        finally:
            node.p2p.start_network_thread = original
        self.assertTrue(started)
        self.assertFalse(c._synced, "gate opened before the network synced")

    def test_gate_opens_without_peers_after_timeout(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        c.start(offline=True)
        c._synced = False
        c._sync_gate_probe = lambda: {"synced": False, "peers": 0}
        c._gate_started = time.monotonic() - (node.SYNC_GATE_TIMEOUT + 1)
        self.assertTrue(c._gate_open(), "peerless node must not be gated forever")

    def test_start_mining_waits_for_gate_then_mines(self):
        c = node.NodeController(tempfile.mkdtemp(), port=0, bootstrap_addrs=[],
                                enable_mdns=False)
        c.start(offline=True)
        c._synced = False
        calls = {"n": 0}

        def probe():
            calls["n"] += 1
            return {"synced": calls["n"] > 2}

        c._sync_gate_probe = probe
        c.start_mining()
        deadline = time.time() + 5
        while time.time() < deadline and c.stats()["height"] < 1:
            time.sleep(0.1)
        c.stop_mining()
        self.assertGreaterEqual(c.stats()["height"], 1)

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
