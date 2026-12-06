# SPDX-License-Identifier: GPL-3.0-or-later
import os
import tempfile
import time
import unittest

os.environ.setdefault("DOCHACOIN_DB_PATH", tempfile.mkdtemp(prefix="dochacoin-p2p-"))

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

    def test_sync_plan_normalizes_bytes_and_hex_genesis(self):
        remote = {"height": 9, "tip": "aa" * 32, "genesis": "00" * 32}
        local = {"height": 5, "tip": b"\xbb" * 32, "genesis": b"\x00" * 32}
        self.assertEqual(p2p.sync_plan_for_peer(remote, local), (6, 4))

    def test_sync_reply_genesis_matches_local_status(self):
        node = p2p.P2PNode(sync_info=lambda: {"height": 3, "tip": b"T" * 32,
                                              "genesis": b"G" * 32})
        reply = node.sync_reply({"type": "status"})
        local = node._local_status()
        self.assertEqual(reply["genesis"], local["genesis"].hex())
        self.assertEqual(reply["tip"], local["tip"].hex())

    def test_sync_state_reports_peer_count(self):
        node = p2p.P2PNode(sync_info=lambda: {"height": 3,
                                              "tip": b"TIP" * 8,
                                              "genesis": b"GEN" * 8})
        state = node.sync_state()
        self.assertIn("peers", state)
        self.assertEqual(state["peers"], 0)
        self.assertFalse(state["synced"])

    def test_caught_up_requires_matching_tip(self):
        local = {"height": 5, "tip": "aa" * 32, "genesis": "00" * 32}
        same = {"height": 5, "tip": "aa" * 32, "genesis": "00" * 32}
        forked = {"height": 5, "tip": "bb" * 32, "genesis": "00" * 32}
        self.assertTrue(p2p.is_caught_up(same, local))
        self.assertFalse(p2p.is_caught_up(forked, local))

    def test_gate_opens_only_when_no_peer_is_ahead(self):
        local = {"height": 5, "tip": "aa" * 32, "genesis": "00" * 32}
        echo = {"height": 5, "tip": "aa" * 32, "genesis": "00" * 32}
        ahead = {"height": 9, "tip": "bb" * 32, "genesis": "00" * 32}
        self.assertFalse(p2p.gate_decision([echo, ahead], local))
        self.assertTrue(p2p.gate_decision([echo], local))
        self.assertFalse(p2p.gate_decision([], local))

    def test_malformed_status_cannot_abort_the_sweep(self):
        self.assertEqual(p2p.safe_height({"height": "nan"}), -1)
        self.assertEqual(p2p.safe_height({"height": None}), -1)
        self.assertEqual(p2p.safe_height({}), -1)
        self.assertEqual(p2p.safe_height({"height": 7}), 7)

    def test_seen_cache_is_bounded_by_digest(self):
        node = p2p.P2PNode()
        for i in range(5000):
            node._already_seen(b'{"x":"%d"}' % i)
        self.assertLessEqual(len(node._seen), p2p.SEEN_CACHE_MAX)

    def test_wire_overflow_is_rejected_not_raised(self):
        import chain

        block = {"transactions": [{
            "sender": "00" * 20, "receiver": "00" * 20, "amount": 1,
            "kind": 0, "gas": 0, "nonce": 2 ** 80, "data": "",
            "additional_info": "", "pubkey": "00" * 32, "signature": "00" * 64,
        }], "previous_hash": "00" * 32, "nonce": 0, "target": 1,
            "timestamp": 1, "merkle_root": "00" * 32, "height": 1,
            "miner": "00" * 20}
        self.assertFalse(chain.on_block_received(block))

    def test_sync_stream_answers_done_for_unknown_heights(self):
        node = p2p.P2PNode(on_sync_request=lambda start, count: [])
        self.assertEqual(node.sync_reply({"type": "get_blocks", "from": 5, "max": 10}),
                         [{"type": "done"}])
        self.assertEqual(p2p.P2PNode().sync_reply({"type": "status"}),
                         {"type": "status", "height": -1, "tip": "00" * 32,
                          "genesis": "00" * 32})


class TestNdBuffering(unittest.TestCase):
    def test_request_split_across_reads_is_reassembled(self):
        buffer = p2p.NdJsonBuffer()
        first = p2p.encode_line({"type": "get_blocks", "from": 5, "max": 10})
        for chunk in (first[:7], first[7:20], first[20:]):
            buffer.feed(chunk)
        messages = buffer.pop_messages()
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["type"], "get_blocks")

    def test_oversized_line_is_dropped(self):
        buffer = p2p.NdJsonBuffer(limit=32)
        buffer.feed(b'{"type":"x","pad":"' + b"a" * 200)
        self.assertEqual(buffer.pop_messages(), [])
        self.assertTrue(buffer.overflowed)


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

    def test_no_double_forwarding(self):
        received = []
        forward_count = []
        a = p2p.start_network_thread(
            0, lambda tx: True, lambda blk: False,
            data_dir=tempfile.mkdtemp(), enable_mdns=False)
        a_addr = a.wait_ready(timeout=20)
        def on_tx(tx):
            received.append(tx)
            forward_count.append(1)
            return True

        b = p2p.start_network_thread(
            0, on_tx, lambda blk: False,
            data_dir=tempfile.mkdtemp(),
            bootstrap_addrs=(a_addr,), enable_mdns=False)
        try:
            b.wait_ready(timeout=20)
            a.broadcast_transaction({"sender": "00", "amount": 1})
            deadline = time.time() + 40
            while time.time() < deadline and len(received) < 1:
                time.sleep(0.5)
            self.assertEqual(len(received), 1, "должен быть ровно 1 доставленный tx")
            self.assertEqual(
                len(forward_count), 1,
                "callback должен вызваться ровно 1 раз, без республика")
        finally:
            p2p.shutdown()
            b.stop()
            a.stop()


class TestSyncStreamParsing(unittest.TestCase):
    def test_fragmented_request_is_reassembled(self):
        _ = p2p.P2PNode(
            sync_info=lambda: {"height": 10, "tip": b"T" * 32, "genesis": b"G" * 32},
            on_sync_request=lambda start, count: [
                {"height": start + i, "data": b"x"} for i in range(count)
            ],
        )
        buffer = p2p.NdJsonBuffer()
        request = p2p.encode_line({"type": "get_blocks", "from": 5, "max": 3})
        split_point = len(request) // 2
        buffer.feed(request[:split_point])
        buffer.feed(request[split_point:])
        messages = buffer.pop_messages()
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["type"], "get_blocks")
        self.assertEqual(messages[0]["from"], 5)
        self.assertEqual(messages[0]["max"], 3)

    def test_sync_handler_uses_buffer(self):
        node = p2p.P2PNode(
            sync_info=lambda: {"height": 10, "tip": b"T" * 32, "genesis": b"G" * 32},
            on_sync_request=lambda start, count: [
                {"height": start + i, "data": b"x"} for i in range(count)
            ],
        )
        handler = node._make_sync_handler(None)
        import inspect
        src = inspect.getsource(handler)
        self.assertIn("NdJsonBuffer", src, "sync handler должен использовать NdJsonBuffer")


if __name__ == "__main__":
    unittest.main()

