# SPDX-License-Identifier: GPL-3.0-or-later

"""Dochacoin node entry point.

    python main.py                      # Textual dashboard
    python main.py --headless --mine    # server / CI, no UI
    python main.py --bootstrap /ip4/<lan>/tcp/4001/p2p/<id>

The chain core lives in ``chain.py``; this module only parses arguments and
wires a :class:`node.NodeController` to either the TUI or the headless loop.
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading

import db
import logs
import node
import p2p

log = logging.getLogger("dochacoin")


def configure_logging(tui_mode: bool) -> logs.LogStore | None:
    """Configure logging before anything else starts.

    In TUI mode this must run *before* the interface: Textual captures stray
    output by swapping ``sys.stderr``, and a console handler created earlier
    would keep writing to the real terminal, over the interface.
    """
    return logs.configure_logging(tui_mode=tui_mode)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Dochacoin node")
    parser.add_argument("--port", type=int, default=8080,
                        help="libp2p listen port (0 = choose a free one)")
    parser.add_argument("--mine", action="store_true",
                        help="mine blocks from the mempool")
    parser.add_argument("--headless", action="store_true",
                        help="run without the Textual interface")
    parser.add_argument("--data-dir", default=None,
                        help="RocksDB / wallet directory (overrides DOCHACOIN_DB_PATH)")
    parser.add_argument("--bootstrap", action="append", default=[],
                        help="bootstrap/rendezvous multiaddr (repeatable)")
    parser.add_argument("--no-mdns", action="store_true",
                        help="disable mDNS LAN discovery")
    return parser.parse_args(argv)


def configure_data_dir(path: str | None) -> str:
    """Resolve the data directory and apply it to storage and the environment.

    ``db.DB_PATH`` is fixed at import time, so setting the environment variable
    alone is not enough — every node in one process would share the default.
    """
    chosen = path or os.environ.get("DOCHACOIN_DB_PATH", ".")
    chosen = os.path.abspath(chosen) if os.sep in chosen or chosen.startswith(".") else chosen
    os.environ["DOCHACOIN_DB_PATH"] = chosen
    db.DB_PATH = chosen
    if chosen not in (".", ""):
        os.makedirs(chosen, exist_ok=True)
    return chosen


def run_headless(controller: node.NodeController, mine: bool) -> None:
    if mine:
        controller.start_mining()
    stop = threading.Event()

    def _stop(*_args):
        stop.set()

    try:
        signal.signal(signal.SIGINT, _stop)
        signal.signal(signal.SIGTERM, _stop)
    except ValueError:
        pass          # not the main thread (e.g. tests)
    stop.wait()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    store = configure_logging(tui_mode=not args.headless)
    data_dir = configure_data_dir(args.data_dir)

    controller = node.NodeController(data_dir, port=args.port,
                                     bootstrap_addrs=args.bootstrap,
                                     enable_mdns=not args.no_mdns)
    try:
        controller.start()
        if args.headless:
            log.info("node running headless (peer %s)", p2p.get_status().get("peer_id"))
            run_headless(controller, args.mine)
        else:
            import tui
            # Boot records (P2P listening, sync peer, wallet) are already in
            # the store; hand it to the app so its log page shows them.
            tui.DochacoinApp(controller, log_store=store).run()
    except KeyboardInterrupt:
        pass
    finally:
        controller.stop()
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
