# SPDX-License-Identifier: GPL-3.0-or-later

"""Textual interface for a Dochacoin node.

The app is a thin shell around :class:`node.NodeController`: it renders
``stats()`` and forwards user actions.  Every controller call is wrapped so a
failing node (broken sync peer, unreadable storage) degrades to a log line
instead of taking the interface down.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import ClassVar, NamedTuple

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import (
    Button,
    Checkbox,
    DataTable,
    Footer,
    Header,
    Input,
    Label,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)

log = logging.getLogger("dochacoin.tui")

SHORT_HASH = 16
LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_CAPACITY = 2000


class LogEntry(NamedTuple):
    created: float
    level: str
    message: str


class LogStore:
    """Bounded log buffer shared by the node threads and the interface.

    Log records arrive from the trio thread (P2P) and the miner thread, so the
    buffer keeps its own lock.  The UI only ever polls
    :meth:`entries` — it never touches a widget from a foreign thread.
    """

    def __init__(self, capacity: int = LOG_CAPACITY):
        self._entries: deque[LogEntry] = deque(maxlen=capacity)
        self._total = 0
        self._lock = threading.Lock()

    def add(self, level: str, message: str) -> None:
        with self._lock:
            self._entries.append(LogEntry(time.time(), level, message))
            self._total += 1

    def entries(self) -> list[LogEntry]:
        with self._lock:
            return list(self._entries)

    def snapshot(self) -> tuple[int, list[LogEntry]]:
        """Return the number of records ever added and the buffered tail.

        The count keeps growing after the deque saturates, so a consumer can
        tell how many records it has not seen yet — ``len(entries)`` alone
        stops changing once the buffer is full.
        """
        with self._lock:
            return self._total, list(self._entries)


class TuiLogHandler(logging.Handler):
    """Copies records from the standard logging tree into a :class:`LogStore`."""

    def __init__(self, store: LogStore):
        super().__init__(level=logging.DEBUG)
        self.store = store
        self.setFormatter(logging.Formatter("%(name)s: %(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.store.add(record.levelname, self.format(record))
        except Exception:  # logging must never take the node down
            self.handleError(record)


def format_log_entry(entry: LogEntry) -> str:
    stamp = time.strftime("%H:%M:%S", time.localtime(entry.created))
    return f"{stamp} {entry.level:<8} {entry.message}"



def format_stats(stats: dict) -> dict[str, str]:
    """Render controller stats as the strings shown in the header."""
    mining = "вкл" if stats.get("mining") else "выкл"
    if stats.get("mining_pending"):
        mining = "ожидание синхронизации"
    tip = str(stats.get("tip", ""))
    return {
        "height": str(stats.get("height", -1)),
        "tip": tip[:SHORT_HASH] + ("…" if len(tip) > SHORT_HASH else ""),
        "mempool": str(stats.get("mempool", 0)),
        "mining": mining,
        "peers": str(len(stats.get("peers") or [])),
        "balance": str(stats.get("balance", 0)),
        "address": str(stats.get("address", "")),
        "peer_id": str(stats.get("peer_id", "")) or "—",
    }


class DochacoinApp(App):
    CSS = """
    Screen { background: $surface; }
    /* The default height of TabbedContent/TabPane is auto, which lets the
       page grow past the footer and overlap the interface. */
    TabbedContent { height: 1fr; }
    TabPane { height: 1fr; }
    #status-line { background: $boost; color: $text; padding: 0 1; height: 3; }
    #overview-tables { height: 1fr; }
    .table { width: 1fr; height: 1fr; margin: 0 1; }
    #log-filters { height: 3; padding: 0 1; }
    #log-filters Checkbox { width: auto; margin: 0 1 0 0; }
    #logs-view { height: 1fr; border: round $primary; }
    .field-row { height: 3; }
    .field-row Label { width: 18; padding: 0 1; }
    .field-row Input { width: 1fr; }
    .field-row Button { width: 16; }
    #wallet-address, #wallet-balance { padding: 0 1; }
    """

    BINDINGS: ClassVar[list[Binding | tuple[str, str] | tuple[str, str, str]]] = [
        ("m", "toggle_mining", "Майнинг"),
        ("t", "show_wallet", "Кошелёк"),
        ("d", "show_contracts", "Контракты"),
        ("l", "show_logs", "Логи"),
        ("q", "quit", "Выход"),
    ]

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.log_store = LogStore()
        self._log_handler: TuiLogHandler | None = None
        self._log_rendered = 0     # records painted into the log page so far

    # -- layout ------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("загрузка…", id="status-line")
        with TabbedContent(initial="tab-overview"):
            with TabPane("Обзор", id="tab-overview"), Horizontal(id="overview-tables"):
                yield DataTable(id="peers-table", classes="table")
                yield DataTable(id="blocks-table", classes="table")
                yield DataTable(id="mempool-table", classes="table")
            with TabPane("Кошелёк", id="tab-wallet"):
                yield Static("", id="wallet-address")
                yield Static("", id="wallet-balance")
                with Horizontal(classes="field-row"):
                    yield Label("Получатель")
                    yield Input(placeholder="40 hex-символов", id="tx-receiver")
                with Horizontal(classes="field-row"):
                    yield Label("Сумма")
                    yield Input(placeholder="целое число", id="tx-amount")
                with Horizontal(classes="field-row"):
                    yield Button("Отправить", id="send-tx", variant="primary")
            with TabPane("Контракты", id="tab-contracts"):
                yield TextArea("", id="contract-code", language="markdown")
                with Horizontal(classes="field-row"):
                    yield Button("Задеплоить", id="deploy", variant="primary")
                with Horizontal(classes="field-row"):
                    yield Label("Адрес контракта")
                    yield Input(placeholder="40 hex-символов", id="call-address")
                with Horizontal(classes="field-row"):
                    yield Label("Calldata (hex)")
                    yield Input(placeholder="deadbeef", id="call-data")
                with Horizontal(classes="field-row"):
                    yield Label("Газ")
                    yield Input(placeholder="100000", id="call-gas")
                with Horizontal(classes="field-row"):
                    yield Button("Вызвать", id="call", variant="primary")
            with TabPane("Логи", id="tab-logs"):
                with Horizontal(id="log-filters"):
                    for level in LOG_LEVELS:
                        yield Checkbox(level, id=f"level-{level.lower()}",
                                       value=level != "DEBUG")
                yield RichLog(id="logs-view", highlight=False, markup=False,
                              wrap=True, max_lines=LOG_CAPACITY)
        yield Footer()

    def on_mount(self) -> None:
        self._log_handler = TuiLogHandler(self.log_store)
        logging.getLogger().addHandler(self._log_handler)
        for table_id, columns in (
            ("peers-table", ("Пир",)),
            ("blocks-table", ("Выс.", "Хеш", "TX", "Майнер")),
            ("mempool-table", ("Хеш", "От", "Кому", "Сумма")),
        ):
            table = self.query_one(f"#{table_id}", DataTable)
            table.add_columns(*columns)
        self.refresh_stats()
        self.refresh_logs()
        self.set_interval(0.5, self.refresh_stats)
        self.set_interval(0.25, self.refresh_logs)

    def on_unmount(self) -> None:
        if self._log_handler is not None:
            logging.getLogger().removeHandler(self._log_handler)
            self._log_handler = None

    # -- rendering ---------------------------------------------------------

    def log_error(self, exc: BaseException) -> None:
        self.log_store.add("ERROR", f"{type(exc).__name__}: {exc}")

    # -- log page ----------------------------------------------------------

    def selected_levels(self) -> set[str]:
        levels = set()
        for level in LOG_LEVELS:
            if self.query_one(f"#level-{level.lower()}", Checkbox).value:
                levels.add(level)
        return levels

    def refresh_logs(self) -> None:
        """Copy new records into the log page; safe to call between events."""
        if not self.is_running:  # the page does not exist outside a mounted app
            return
        total, entries = self.log_store.snapshot()
        pending = total - self._log_rendered
        if pending <= 0:
            return
        if pending > len(entries):  # evicted before we painted them: redraw
            self._render_logs(entries, total)
            return
        view = self.query_one("#logs-view", RichLog)
        levels = self.selected_levels()
        for entry in entries[-pending:]:
            if entry.level in levels:
                view.write(format_log_entry(entry))
        self._log_rendered = total

    def _render_logs(self, entries: list[LogEntry], total: int) -> None:
        view = self.query_one("#logs-view", RichLog)
        levels = self.selected_levels()
        view.clear()
        for entry in entries:
            if entry.level in levels:
                view.write(format_log_entry(entry))
        self._log_rendered = total

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        if event.checkbox.id and event.checkbox.id.startswith("level-") \
                and self.is_running:
            total, entries = self.log_store.snapshot()
            self._render_logs(entries, total)

    def refresh_stats(self) -> None:
        try:
            stats = self.controller.stats()
        except Exception as exc:
            self.log_error(exc)
            return
        view = format_stats(stats)
        self.query_one("#status-line", Static).update(
            f"высота {view['height']}  ·  вершина {view['tip']}  ·  "
            f"mempool {view['mempool']}  ·  пиров {view['peers']}  ·  "
            f"майнинг {view['mining']}\n"
            f"peer {view['peer_id']}  ·  адрес {view['address']}  ·  "
            f"баланс {view['balance']}"
        )
        self.query_one("#wallet-address", Static).update(f"Адрес: {view['address']}")
        self.query_one("#wallet-balance", Static).update(f"Баланс: {view['balance']}")
        try:
            self._fill_table("#peers-table", [(p,) for p in stats.get("peers") or []])
            self._fill_table("#blocks-table", [
                (b.get("height"), b.get("hash"), b.get("txs"), b.get("miner"))
                for b in stats.get("blocks") or []
            ])
            self._fill_table("#mempool-table", [
                (t.get("hash"), t.get("sender"), t.get("receiver"), t.get("amount"))
                for t in stats.get("mempool_txs") or []
            ])
        except Exception as exc:
            self.log_error(exc)

    def _fill_table(self, selector: str, rows) -> None:
        table = self.query_one(selector, DataTable)
        table.clear()
        for row in rows:
            table.add_row(*[str(cell) for cell in row])

    # -- actions -----------------------------------------------------------

    def action_toggle_mining(self) -> None:
        try:
            if getattr(self.controller, "mining", False):
                self.controller.stop_mining()
            else:
                self.controller.start_mining()
        except Exception as exc:
            self.log_error(exc)
        self.refresh_stats()

    def action_show_wallet(self) -> None:
        self.query_one(TabbedContent).active = "tab-wallet"

    def action_show_contracts(self) -> None:
        self.query_one(TabbedContent).active = "tab-contracts"

    def action_show_logs(self) -> None:
        self.query_one(TabbedContent).active = "tab-logs"

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id is None:
            return
        handler = {
            "send-tx": self._send_transfer,
            "deploy": self._deploy,
            "call": self._call,
        }.get(button_id)
        if handler is not None:
            handler()

    def _send_transfer(self) -> None:
        receiver = self.query_one("#tx-receiver", Input).value.strip()
        raw_amount = self.query_one("#tx-amount", Input).value.strip()
        try:
            amount = int(raw_amount)
            tx_hash = self.controller.submit_transfer(receiver, amount)
        except Exception as exc:
            self.log_error(exc)
            return
        self._log_line(f"транзакция отправлена: {tx_hash}")
        self.query_one("#tx-amount", Input).value = ""

    def _deploy(self) -> None:
        code = self.query_one("#contract-code", TextArea).text.strip()
        try:
            address = self.controller.deploy(code)
        except Exception as exc:
            self.log_error(exc)
            return
        self._log_line(f"контракт задеплоен: {address}")

    def _call(self) -> None:
        address = self.query_one("#call-address", Input).value.strip()
        raw_calldata = self.query_one("#call-data", Input).value.strip()
        raw_gas = self.query_one("#call-gas", Input).value.strip() or "100000"
        try:
            calldata = bytes.fromhex("".join(raw_calldata.split()))
            tx_hash = self.controller.call(address, calldata, int(raw_gas))
        except Exception as exc:
            self.log_error(exc)
            return
        self._log_line(f"вызов отправлен: {tx_hash}")

    def _log_line(self, line: str) -> None:
        self.log_store.add("INFO", line)
        self.refresh_logs()
        self.refresh_stats()
