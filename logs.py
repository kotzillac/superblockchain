# SPDX-License-Identifier: GPL-3.0-or-later

"""Log plumbing shared by the node and the interface.

The module deliberately does **not** import Textual: ``main.py`` wires the
standard logging tree here *before* the interface starts, so records produced
while the node boots are not lost, and the TUI mode never installs a console
handler bound to the real ``sys.stderr``.

Why the last part matters: Textual captures stray output by swapping
``sys.stderr`` (and ``sys.stdout``) for a ``_PrintCapture`` around its event
loop.  A ``logging.StreamHandler`` created earlier holds the *original* stream,
so its writes bypass the capture and land straight in the terminal — on top of
the alternate screen the interface is drawn in.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from typing import NamedTuple

LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
LOG_CAPACITY = 2000
APP_LOGGER = "dochacoin"
CONSOLE_FORMAT = "%(asctime)s %(levelname)s %(name)s %(message)s"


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


def store_handler(store: LogStore) -> TuiLogHandler | None:
    """Return the handler already feeding ``store``, if any."""
    for handler in logging.getLogger().handlers:
        if isinstance(handler, TuiLogHandler) and handler.store is store:
            return handler
    return None


def attach_store(store: LogStore) -> TuiLogHandler:
    """Wire ``store`` into the root logger exactly once."""
    existing = store_handler(store)
    if existing is not None:
        return existing
    handler = TuiLogHandler(store)
    logging.getLogger().addHandler(handler)
    return handler


def detach_store(store: LogStore) -> None:
    handler = store_handler(store)
    if handler is not None:
        logging.getLogger().removeHandler(handler)
        handler.close()


def configure_logging(tui_mode: bool) -> LogStore | None:
    """Configure the root logging tree for the given run mode.

    In TUI mode there is **no** console handler: writing to either standard
    stream would fight Textual for the terminal.  Records go to the returned
    :class:`LogStore` instead, which the interface renders on its log page.
    The ``dochacoin`` namespace is dropped to DEBUG so the page's level
    checkboxes actually have something to filter; third-party libraries stay
    at INFO to keep the store from filling with gossip chatter.

    In headless mode a plain console handler is installed as before.
    """
    root = logging.getLogger()
    for handler in list(root.handlers):
        root.removeHandler(handler)
        handler.close()
    root.setLevel(logging.INFO)
    logging.getLogger(APP_LOGGER).setLevel(logging.INFO)
    if not tui_mode:
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter(CONSOLE_FORMAT))
        root.addHandler(console)
        return None
    store = LogStore()
    attach_store(store)
    logging.getLogger(APP_LOGGER).setLevel(logging.DEBUG)
    return store
