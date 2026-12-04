# SPDX-License-Identifier: GPL-3.0-or-later
import tempfile
import time
import unittest

import p2p


class TestPureHelpers(unittest.TestCase):
    def test_encode_decode_line(self):
        msg = {"type": "status", "height": 3}
        self.assertEqual(p2p.decode_line(p2p.encode_line(msg)), msg)

    def test_decode_line_rejects_garbage(self):
        self.assertIsNone(p2p.decode_line(b"not json"))
        self.assertIsNone(p2p.decode_line(b'"a string"'))

    def test_validator_rejects_non_object(self):
        self.assertFalse(p2p.structural_validator(b"[]"))
        self.assertFalse(p2p.structural_validator(b'"text"'))
        self.assertFalse(p2p.structural_validator(b""))
        self.assertTrue(p2p.structural_validator(b'{"transactions": []}'))
        self.assertTrue(p2p.structural_validator(b'{"sender": "00"}'))

    def test_clamp_blocks(self):
        self.assertEqual(p2p.clamp_blocks(1000), 128)
        self.assertEqual(p2p.clamp_blocks(-5), 0)
        self.assertEqual(p2p.clamp_blocks(10), 10)

    def test_sync_plan(self):
        self.assertEqual(p2p.sync_plan(5, 9, 64), (6, 4))
        self.assertIsNone(p2p.sync_plan(9, 9, 64))

    def test_sync_plan_uses_genesis_and_heights(self):
        mine = {"height": 9, "tip": "aa" * 32, "genesis": "00" * 32}
        ours = {"height": 5, "tip": "bb" * 32, "genesis": "00" * 32}
        self.assertEqual(p2p.sync_plan_for_peer(mine, ours), (6, 4))
        self.assertIsNone(p2p.sync_plan_for_peer(ours, ours))
        alien = {"height": 9, "tip": "aa" * 32, "genesis": "ff" * 32}
        self.assertIsNone(p2p.sync_plan_for_peer(alien, ours))

    def test_sync_stream_answers_done_for_unknown_heights(self):
        node = p2p.P2PNode(on_sync_request=lambda start, count: [])
        self.assertEqual(node.sync_reply({"type": "get_blocks", "from": 5, "max": 10}),
                         [{"type": "done"}])
        self.assertEqual(p2p.P2PNode().sync_reply({"type": "status"}),
                         {"type": "status", "height": -1, "tip": "00" * 32,
                          "genesis": "00" * 32})


class TestTwoNodes(unittest.TestCase):
    def test_tx_propagates_between_nodes(self):
        received = []
        a = p2p.start_network_thread(0, lambda tx: True, lambda blk: False,
                                     data_dir=tempfile.mkdtemp(), enable_mdns=False)
        a_addr = a.wait_ready(timeout=20)
        b = p2p.start_network_thread(0, lambda tx: received.append(tx) or True,
                                     lambda blk: False,
                                     data_dir=tempfile.mkdtemp(),
                                     bootstrap_addrs=(a_addr,), enable_mdns=False)
        try:
            b.wait_ready(timeout=20)
            a.broadcast_transaction({"sender": "00", "amount": 1})
            deadline = time.time() + 40
            while time.time() < deadline and not received:
                time.sleep(0.5)
            self.assertTrue(received, "peer B never received the transaction")
        finally:
            p2p.shutdown()
            b.stop()
            a.stop()


if __name__ == "__main__":
    unittest.main()
