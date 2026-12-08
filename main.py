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
import asyncio
import contextlib
import logging
import os
import signal
import sys
import threading

import cli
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
    parser = argparse.ArgumentParser(description="Dochacoin node", prog="dochacoin")
    subparsers = parser.add_subparsers(dest="command", help="Commands")

    # Default node command (no subcommand)
    node_parser = subparsers.add_parser("node", help="Run a Dochacoin node", add_help=False)
    node_parser.add_argument("--port", type=int, default=8080,
                             help="libp2p listen port (0 = choose a free one)")
    node_parser.add_argument("--mine", action="store_true",
                             help="mine blocks from the mempool")
    node_parser.add_argument("--headless", action="store_true",
                             help="run without the Textual interface")
    node_parser.add_argument("--data-dir", default=None,
                             help="RocksDB / wallet directory (overrides DOCHACOIN_DB_PATH)")
    node_parser.add_argument("--bootstrap", action="append", default=[],
                             help="bootstrap/rendezvous multiaddr (repeatable)")
    node_parser.add_argument("--no-mdns", action="store_true",
                             help="disable mDNS LAN discovery")
    # RPC options
    node_parser.add_argument("--rpc", action="store_true",
                             help="enable JSON-RPC HTTP server")
    node_parser.add_argument("--rpc-port", type=int, default=8545,
                             help="JSON-RPC HTTP server port (default: 8545)")
    node_parser.add_argument("--rpc-host", type=str, default="127.0.0.1",
                             help="JSON-RPC HTTP server host (default: 127.0.0.1)")
    node_parser.add_argument("--rpc-cors", action="append", default=[],
                             help="CORS allowed origins for RPC (repeatable, default: *)")

    # Wallet commands
    cli.add_wallet_subparser(subparsers)

    # If no command given, default to "node" for backward compatibility
    if argv is not None and argv and not argv[0].startswith("-"):
        # Check if it's a known subcommand
        if argv[0] in ("node", "wallet"):
            pass  # explicit command
        else:
            # No subcommand, default to node
            argv = ["node", *argv]
    elif argv is None or not argv:
        # No args, default to node
        argv = ["node"]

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


def run_headless(controller: node.NodeController, mine: bool, rpc_server=None) -> None:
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


async def _run_rpc(controller: node.NodeController, args) -> None:
    """Run the RPC server in the asyncio event loop."""
    import rpc
    cors_origins = args.rpc_cors if args.rpc_cors else ["*"]
    server = await rpc.start_rpc_server(
        controller,
        host=args.rpc_host,
        port=args.rpc_port,
        cors_origins=cors_origins,
    )
    log.info("RPC server started on http://%s:%d", args.rpc_host, args.rpc_port)
    # Keep the server running
    stop = asyncio.Event()
    try:
        await stop.wait()
    except asyncio.CancelledError:
        pass
    finally:
        await server.stop()


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)

    # Handle wallet commands (no need for full node startup)
    if args.command == "wallet":
        data_dir = configure_data_dir(args.data_dir)
        return cli.run_wallet_command(args, data_dir)

    # Node command (default)
    store = configure_logging(tui_mode=not args.headless)
    data_dir = configure_data_dir(args.data_dir)

    controller = node.NodeController(data_dir, port=args.port,
                                     bootstrap_addrs=args.bootstrap,
                                     enable_mdns=not args.no_mdns)
    try:
        controller.start()
        if args.headless:
            log.info("node running headless (peer %s)", p2p.get_status().get("peer_id"))
            if args.rpc:
                # Run RPC server in asyncio loop
                async def run_both():
                    rpc_task = asyncio.create_task(_run_rpc(controller, args))
                    if args.mine:
                        controller.start_mining()
                    # Wait for shutdown signal
                    stop = asyncio.Event()

                    def _stop(*_args):
                        stop.set()

                    try:
                        signal.signal(signal.SIGINT, _stop)
                        signal.signal(signal.SIGTERM, _stop)
                    except ValueError:
                        pass
                    await stop.wait()
                    rpc_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await rpc_task
                    controller.stop_mining()

                asyncio.run(run_both())
            else:
                run_headless(controller, args.mine)
        else:
            import tui

            # Boot records (P2P listening, sync peer, wallet) are already in
            # the store; hand it to the app so its log page shows them.
            if args.rpc:
                import rpc
                # Start RPC server in background before TUI

                async def start_rpc_bg():
                    cors_origins = args.rpc_cors if args.rpc_cors else ["*"]
                    server = await rpc.start_rpc_server(
                        controller,
                        host=args.rpc_host,
                        port=args.rpc_port,
                        cors_origins=cors_origins,
                    )
                    log.info("RPC server started on http://%s:%d", args.rpc_host, args.rpc_port)
                    return server

                rpc_server = asyncio.run(start_rpc_bg())
                try:
                    tui.DochacoinApp(controller, log_store=store).run()
                finally:
                    asyncio.run(rpc_server.stop())
            else:
                tui.DochacoinApp(controller, log_store=store).run()
    except KeyboardInterrupt:
        pass
    finally:
        controller.stop()
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
