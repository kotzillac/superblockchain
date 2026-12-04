# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import unittest

from textual.widgets import Static

import tui


class FakeController:
    def __init__(self):
        self.mining = False
        self.calls = []

    def stats(self):
        return {"height": 3, "tip": "ab" * 32, "mempool": 1, "mining": self.mining,
                "mining_pending": False,
                "peer_id": "12D3Koo", "address": "cd" * 20, "balance": 100,
                "peers": ["/ip4/10.0.0.2/tcp/4001"],
                "blocks": [{"height": 3, "hash": "ef" * 32, "txs": 2, "miner": "aa"}],
                "mempool_txs": [{"hash": "aa" * 32, "sender": "bb", "receiver": "cc",
                                 "amount": 1, "kind": 0}]}

    def start_mining(self):
        self.mining = True
        self.calls.append("start")

    def stop_mining(self):
        self.mining = False
        self.calls.append("stop")

    def submit_transfer(self, receiver, amount):
        self.calls.append(("tx", receiver, amount))
        return "bb" * 32

    def deploy(self, code):
        self.calls.append(("deploy", code))
        return "cc" * 20

    def call(self, addr, args, gas=100_000):
        self.calls.append(("call", addr, tuple(args)))
        return "dd" * 32


def run(coro):
    return asyncio.run(coro)


class TestTui(unittest.TestCase):
    def test_header_shows_height(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                text = str(app.query_one("#status-line", Static).render())
            return text

        self.assertIn("3", run(go()))

    def test_m_key_toggles_mining(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.press("m")
                await pilot.pause()
            return app.controller.calls

        self.assertEqual(run(go()), ["start"])

    def test_format_stats(self):
        out = tui.format_stats(FakeController().stats())
        self.assertEqual(out["height"], "3")
        self.assertIn("выкл", out["mining"])
        self.assertEqual(out["mempool"], "1")

    def test_bad_stats_does_not_crash(self):
        class Broken:
            def stats(self):
                raise RuntimeError("sync stream broken")

            def stop_mining(self):
                pass

        async def go():
            app = tui.DochacoinApp(Broken())
            async with app.run_test() as pilot:
                await pilot.pause()
                app.refresh_stats()
            return app

        app = run(go())
        self.assertTrue(any("sync stream broken" in line for line in app.log_lines))


if __name__ == "__main__":
    unittest.main()
