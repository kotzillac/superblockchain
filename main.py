# SPDX-License-Identifier: GPL-3.0-or-later

"""Dochacoin node entry point.

Run:
    python main.py [--port 8080] [--mine] [--data-dir PATH]

Without ``--mine`` the node only syncs/validates blocks received over
p2p.  With ``--mine`` it also mines blocks from the mempool.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

import db
import p2p
from chain import (Block, Transaction, add_block, add_transaction,
                   create_genesis, loadblockchain, mine_once, on_block_received,
                   on_tx_received, validate_block)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dochacoin")

async def _miner_loop() -> None:
    while True:
        await asyncio.sleep(BLOCK_INTERVAL)
        try:
            mine_once()
        except Exception:
            log.exception("Mining failed")


async def _run(port: int, mine: bool) -> None:
    tasks = [asyncio.create_task(p2p.start_network(port, on_tx_received, on_block_received))]
    if mine:
        tasks.append(asyncio.create_task(_miner_loop()))
    try:
        await asyncio.gather(*tasks)
    except asyncio.CancelledError:
        pass
    finally:
        await p2p.shutdown()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dochacoin node")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--mine", action="store_true", help="mine blocks from the mempool")
    parser.add_argument("--data-dir", default=None, help="RocksDB path (overrides DOCHACOIN_DB_PATH)")
    args = parser.parse_args(argv)

    if args.data_dir:
        import os
        os.environ["DOCHACOIN_DB_PATH"] = args.data_dir
        db.DB_PATH = args.data_dir

    loadblockchain()
    if not blockchain:
        create_genesis()

    try:
        asyncio.run(_run(args.port, args.mine))
    except KeyboardInterrupt:
        pass
    finally:
        db.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
