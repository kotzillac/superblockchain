# SPDX-License-Identifier: GPL-3.0-or-later
"""RED tests: console logging must not paint over the Textual interface.

Root cause: ``logging.basicConfig`` binds a ``StreamHandler`` to the real
``sys.stderr``.  Textual captures stray output by *swapping* ``sys.stderr``
for a ``_PrintCapture`` around its event loop, so a handler created before the
app starts keeps the original stream and writes straight into the alternate
screen, on top of the rendered interface.
"""
import asyncio
import logging
import sys
import unittest

import main
import tui


class FakeController:
    def stats(self):
        return {"height": 3, "tip": "ab" * 32, "mempool": 1, "mining": False,
                "mining_pending": False, "peer_id": "12D3Koo", "address": "cd" * 20,
                "balance": 100, "peers": [], "blocks": [], "mempool_txs": []}


def handler_streams():
    return [getattr(handler, "stream", None)
            for handler in logging.getLogger().handlers
            if isinstance(handler, logging.StreamHandler)]


class TestConsoleHandlerDoesNotLeak(unittest.TestCase):
    def setUp(self):
        self._handlers = logging.getLogger().handlers[:]
        self._level = logging.getLogger().level

    def tearDown(self):
        root = logging.getLogger()
        root.handlers[:] = self._handlers
        root.setLevel(self._level)

    def test_tui_mode_detaches_console_stream_before_the_app_starts(self):
        logging.getLogger().handlers.clear()
        main.configure_logging(tui_mode=True)
        # Nothing may hold a reference to the real stderr: Textual swaps
        # sys.stderr, and only objects fetched after the swap get captured.
        for stream in handler_streams():
            self.assertIsNot(stream, sys.__stderr__)
            self.assertIsNot(stream, sys.__stdout__)

    def test_tui_mode_still_feeds_the_log_page(self):
        logging.getLogger().handlers.clear()
        main.configure_logging(tui_mode=True)

        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                logging.getLogger("dochacoin.p2p").info("[*] P2P node listening")
                app.refresh_logs()
                await pilot.pause()
                return [entry.message for entry in app.log_store.entries()]

        self.assertTrue(any("P2P node listening" in line for line in asyncio.run(go())))

    def test_headless_mode_keeps_the_console_handler(self):
        logging.getLogger().handlers.clear()
        main.configure_logging(tui_mode=False)
        self.assertTrue(any(stream is sys.stderr or stream is sys.__stderr__
                            for stream in handler_streams()))


if __name__ == "__main__":
    unittest.main()
