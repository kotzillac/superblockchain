# SPDX-License-Identifier: GPL-3.0-or-later
import asyncio
import logging
import unittest

from textual.widgets import Button, Checkbox, RichLog, Static, TabbedContent, TabPane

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

    def call(self, addr, calldata=b"", gas=100_000):
        self.calls.append(("call", addr, bytes(calldata)))
        return "dd" * 32


def run(coro):
    return asyncio.run(coro)


def log_text(app) -> str:
    view = app.query_one("#logs-view", RichLog)
    return "\n".join(strip.text for strip in view.lines)


async def show_logs(app, pilot) -> None:
    """The log page is laid out only when its tab is shown."""
    app.query_one(TabbedContent).active = "tab-logs"
    await pilot.pause()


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
        errors = [e for e in app.log_store.entries() if e.level == "ERROR"]
        self.assertTrue(any("sync stream broken" in e.message for e in errors))


class TestLogsPage(unittest.TestCase):
    def test_logs_live_on_their_own_tab(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                view = app.query_one("#logs-view", RichLog)
                tab_ids = {ancestor.id for ancestor in view.ancestors}
                overview_logs = list(app.query_one("#tab-overview", TabPane).query(RichLog))
            return tab_ids, overview_logs

        tab_ids, overview_logs = run(go())
        self.assertIn("tab-logs", tab_ids)
        self.assertEqual(overview_logs, [])

    def test_one_checkbox_per_level(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                return {
                    checkbox.id: checkbox.value
                    for checkbox in app.query("#log-filters Checkbox")
                }

        values = run(go())
        self.assertEqual(set(values), {f"level-{level.lower()}" for level in tui.LOG_LEVELS})
        self.assertFalse(values["level-debug"])

    def test_node_log_records_reach_the_page(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                await show_logs(app, pilot)
                node_log = logging.getLogger("dochacoin.node")
                old_level = node_log.level
                node_log.setLevel(logging.INFO)
                try:
                    node_log.info("peer handshake complete")
                finally:
                    node_log.setLevel(old_level)
                app.refresh_logs()
                await pilot.pause()
                return log_text(app)

        self.assertIn("peer handshake complete", run(go()))

    def test_level_checkboxes_filter_the_view(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                await show_logs(app, pilot)
                app.log_store.add("DEBUG", "debug detail")
                app.log_store.add("ERROR", "sync failed")
                app.refresh_logs()
                await pilot.pause()
                hidden = log_text(app)

                app.query_one("#level-debug", Checkbox).value = True
                await pilot.pause()
                shown = log_text(app)
            return hidden, shown

        hidden, shown = run(go())
        self.assertIn("sync failed", hidden)
        self.assertNotIn("debug detail", hidden)
        self.assertIn("debug detail", shown)

    def test_error_is_captured_with_its_level(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                app.log_error(RuntimeError("disk on fire"))
                app.refresh_logs()
                await pilot.pause()
            return app.log_store.entries()

        self.assertTrue(any(e.level == "ERROR" and "disk on fire" in e.message
                            for e in run(go())))

    def test_l_key_opens_the_logs_tab(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.press("l")
                await pilot.pause()
                return app.query_one(TabbedContent).active

        self.assertEqual(run(go()), "tab-logs")

    def test_log_view_does_not_overflow_the_screen(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                await show_logs(app, pilot)
                view = app.query_one("#logs-view", RichLog)
                return view.region, app.screen.region

        view_region, screen_region = run(go())
        self.assertGreater(view_region.height, 5)
        self.assertLessEqual(view_region.right, screen_region.right)
        self.assertLessEqual(view_region.bottom, screen_region.bottom)


class TestLayoutAtSmallSizes(unittest.TestCase):
    def test_status_line_is_not_clipped_on_a_narrow_terminal(self):
        # The peer id plus address do not fit 80 columns; a fixed height cut
        # the balance line off the bottom of the widget.
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                line = app.query_one("#status-line", Static)
                text = str(line.render())
                line_height = text.count("\n") + 1
                return line.region.height, line_height

        widget_height, content_lines = run(go())
        self.assertGreaterEqual(widget_height, content_lines)

    def test_contract_form_scrolls_instead_of_covering_the_footer(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test(size=(80, 24)) as pilot:
                await pilot.pause()
                app.query_one(TabbedContent).active = "tab-contracts"
                await pilot.pause()
                form = app.query_one("#contracts-form")
                call = app.query_one("#call", Button)
                return form.scrollable_content_region.bottom, call.region.bottom

        viewport_bottom, _call_bottom = run(go())
        self.assertLessEqual(viewport_bottom, 23)   # the footer owns row 23

    def test_new_lines_appear_after_the_buffer_wraps(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                await show_logs(app, pilot)
                app.log_store = tui.LogStore(capacity=3)
                for index in range(3):
                    app.log_store.add("INFO", f"old {index}")
                app.refresh_logs()
                await pilot.pause()
                app.log_store.add("INFO", "fresh after wrap")
                app.refresh_logs()
                await pilot.pause()
                return log_text(app)

        self.assertIn("fresh after wrap", run(go()))

    def test_a_long_gap_redraws_the_buffered_tail(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
                await show_logs(app, pilot)
                app.log_store = tui.LogStore(capacity=5)
                for index in range(5):
                    app.log_store.add("INFO", f"old {index}")
                app.refresh_logs()
                await pilot.pause()
                for index in range(10):
                    app.log_store.add("INFO", f"new {index}")
                app.refresh_logs()
                await pilot.pause()
                return log_text(app)

        text = run(go())
        self.assertIn("new 9", text)
        self.assertNotIn("new 0", text)   # evicted from the buffer before the paint
        self.assertNotIn("old 0", text)   # the view was redrawn, not appended to

    def test_handler_is_removed_when_the_app_closes(self):
        async def go():
            app = tui.DochacoinApp(FakeController())
            async with app.run_test() as pilot:
                await pilot.pause()
            root = logging.getLogger()
            guard = logging.NullHandler()
            root.addHandler(guard)
            try:
                logging.getLogger("dochacoin.after").error("after close")
            finally:
                root.removeHandler(guard)
            return app.log_store.entries()

        self.assertFalse(any("after close" in e.message for e in run(go())))


class TestLogStore(unittest.TestCase):
    def test_store_keeps_the_newest_entries(self):
        store = tui.LogStore(capacity=3)
        for index in range(5):
            store.add("INFO", f"line {index}")
        self.assertEqual([entry.message for entry in store.entries()],
                         ["line 2", "line 3", "line 4"])


if __name__ == "__main__":
    unittest.main()
