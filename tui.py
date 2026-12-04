# SPDX-License-Identifier: GPL-3.0-or-later

"""Textual interface for a Dochacoin node.

The app is a thin shell around :class:`node.NodeController`: it renders
``stats()`` and forwards user actions.  Every controller call is wrapped so a
failing node (broken sync peer, unreadable storage) degrades to a log line
instead of taking the interface down.
"""

from __future__ import annotations

import contextlib
import logging
from typing import ClassVar

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.widgets import (
    Button,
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
    #status-line { background: $boost; color: $text; padding: 0 1; height: 3; }
    #overview-tables { height: 1fr; }
    .table { width: 1fr; height: 1fr; margin: 0 1; }
    #log { height: 12; border: round $primary; }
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
        ("q", "quit", "Выход"),
    ]

    def __init__(self, controller):
        super().__init__()
        self.controller = controller
        self.log_lines: list[str] = []

    # -- layout ------------------------------------------------------------

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("загрузка…", id="status-line")
        with TabbedContent(initial="tab-overview"):
            with TabPane("Обзор", id="tab-overview"):
                with Horizontal(id="overview-tables"):
                    yield DataTable(id="peers-table", classes="table")
                    yield DataTable(id="blocks-table", classes="table")
                    yield DataTable(id="mempool-table", classes="table")
                yield RichLog(id="log", highlight=True, markup=False)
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
                    yield Label("Аргументы")
                    yield Input(placeholder="1 2 3", id="call-args")
                with Horizontal(classes="field-row"):
                    yield Label("Газ")
                    yield Input(placeholder="100000", id="call-gas")
                with Horizontal(classes="field-row"):
                    yield Button("Вызвать", id="call", variant="primary")
        yield Footer()

    def on_mount(self) -> None:
        for table_id, columns in (
            ("peers-table", ("Пир",)),
            ("blocks-table", ("Выс.", "Хеш", "TX", "Майнер")),
            ("mempool-table", ("Хеш", "От", "Кому", "Сумма")),
        ):
            table = self.query_one(f"#{table_id}", DataTable)
            table.add_columns(*columns)
        self.refresh_stats()
        self.set_interval(0.5, self.refresh_stats)

    # -- rendering ---------------------------------------------------------

    def log_error(self, exc: BaseException) -> None:
        line = f"{type(exc).__name__}: {exc}"
        self.log_lines.append(line)
        with contextlib.suppress(Exception):  # the log panel may not exist yet
            self.query_one("#log", RichLog).write(line)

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
        raw_args = self.query_one("#call-args", Input).value.replace(",", " ").split()
        raw_gas = self.query_one("#call-gas", Input).value.strip() or "100000"
        try:
            args = [int(a) for a in raw_args]
            tx_hash = self.controller.call(address, args, int(raw_gas))
        except Exception as exc:
            self.log_error(exc)
            return
        self._log_line(f"вызов отправлен: {tx_hash}")

    def _log_line(self, line: str) -> None:
        self.log_lines.append(line)
        with contextlib.suppress(Exception):  # the log panel may not exist yet
            self.query_one("#log", RichLog).write(line)
        self.refresh_stats()
