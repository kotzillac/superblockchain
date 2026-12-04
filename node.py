# SPDX-License-Identifier: GPL-3.0-or-later

"""A single facade over the chain, the wallet and the network.

``main.py`` builds one :class:`NodeController` and hands it to either the
Textual UI or the headless loop.  Every blocking operation (mining, libp2p)
runs in its own thread, so the caller's event loop stays responsive.
"""

from __future__ import annotations

import logging
import os
import threading
import time

import chain
import identity
import p2p

log = logging.getLogger("dochacoin.node")

SYNC_GATE_TIMEOUT = 30.0
DEFAULT_GAS = 100_000


class NodeController:
    def __init__(self, data_dir: str, port: int, bootstrap_addrs: list[str],
                 enable_mdns: bool = True):
        self.data_dir = data_dir
        self.port = port
        self.bootstrap_addrs = list(bootstrap_addrs or [])
        self.enable_mdns = enable_mdns

        self.chain_error: Exception | None = None
        self._peer_id = ""
        self._peer_addrs: list[str] = []
        self._synced = True          # offline until start(); closed by start(offline=False)
        self._gate_started = time.monotonic()
        self._sync_gate_probe = None
        self._started = False
        self._mining_thread: threading.Thread | None = None
        self._mining = threading.Event()
        self._mining_pending = threading.Event()

        os.makedirs(data_dir, exist_ok=True)
        self._wallet = identity.Wallet.load(os.path.join(data_dir, "wallet.pem"))
        self._p2p: p2p.P2PNode | None = None

    # -- lifecycle ---------------------------------------------------------

    @property
    def wallet(self) -> identity.Wallet:
        return self._wallet

    @property
    def mining(self) -> bool:
        return self._mining.is_set()

    def start(self, offline: bool = False) -> None:
        if self._started:
            return
        chain.loadblockchain()
        if not chain.blockchain:
            chain.create_genesis()
        if not offline:
            # The gate MUST start closed: mining before the initial sync
            # forks the chain permanently (there is no reorg support).
            self._synced = False
            self._gate_started = time.monotonic()
            self._p2p = p2p.start_network_thread(
                self.port, chain.on_tx_received, chain.on_block_received,
                data_dir=self.data_dir,
                bootstrap_addrs=tuple(self.bootstrap_addrs),
                enable_mdns=self.enable_mdns,
                on_sync_request=chain.on_sync_request,
                sync_info=chain.sync_info,
            )
            try:
                self._p2p.wait_ready(timeout=20)
            except Exception as exc:
                self.chain_error = exc
                log.warning("p2p did not become ready: %s", exc)
        self._started = True

    def stop(self) -> None:
        self.stop_mining()
        p2p.shutdown()
        self._started = False

    # -- chain access ------------------------------------------------------

    def balance(self, address_hex: str) -> int:
        try:
            address = bytes.fromhex(address_hex)
        except ValueError:
            return 0
        return chain.balance_of(address)

    def _submit(self, tx: chain.Transaction) -> str:
        signed = tx.signed(self._wallet)
        if not chain.add_transaction(signed):
            raise ValueError("transaction rejected")
        p2p.broadcast_transaction(signed.to_dict())
        return signed.hash().hex()

    def submit_transfer(self, receiver_hex: str, amount: int) -> str:
        if amount <= 0:
            raise ValueError("amount must be positive")
        try:
            receiver = bytes.fromhex(receiver_hex)
        except ValueError as exc:
            raise ValueError("receiver must be hex") from exc
        if len(receiver) != 20:
            raise ValueError("receiver must be 20 bytes")
        return self._submit(chain.Transaction(
            self._wallet.address, receiver, amount,
            nonce=chain.next_nonce(self._wallet.address),
            pubkey=self._wallet.public_key,
        ))

    def deploy(self, bytecode_hex: str) -> str:
        try:
            bytecode = bytes.fromhex(bytecode_hex)
        except ValueError as exc:
            raise ValueError("bytecode must be hex") from exc
        self._submit(chain.Transaction(
            self._wallet.address, b"\x00" * 20, 0, kind=1, data=bytecode,
            nonce=chain.next_nonce(self._wallet.address),
            pubkey=self._wallet.public_key,
        ))
        import smartcontract
        return smartcontract.contract_address(bytecode).hex()

    def call(self, address_hex: str, args: list[int], gas: int = DEFAULT_GAS) -> str:
        try:
            address = bytes.fromhex(address_hex)
        except ValueError as exc:
            raise ValueError("address must be hex") from exc
        payload = b"".join(int(a).to_bytes(32, "big") for a in args)
        return self._submit(chain.Transaction(
            self._wallet.address, address, 0, kind=2, gas=gas, data=payload,
            nonce=chain.next_nonce(self._wallet.address),
            pubkey=self._wallet.public_key,
        ))

    # -- mining ------------------------------------------------------------

    def mine_now(self) -> None:
        # chain.mine_once already broadcasts an accepted block.
        chain.mine_once(miner=self._wallet.address)

    def start_mining(self) -> None:
        if self._mining_thread is not None and self._mining_thread.is_alive():
            return
        self._mining.set()
        self._mining_pending.clear()
        self._mining_thread = threading.Thread(target=self._mining_loop, daemon=True,
                                               name="dochacoin-miner")
        self._mining_thread.start()

    def stop_mining(self) -> None:
        self._mining.clear()
        self._mining_pending.clear()
        thread = self._mining_thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
        self._mining_thread = None

    def _mining_loop(self) -> None:
        while self._mining.is_set():
            if not self._synced and not self._gate_open():
                self._mining_pending.set()
                time.sleep(0.2)
                continue
            self._mining_pending.clear()
            try:
                self.mine_now()
            except Exception as exc:
                self.chain_error = exc
                log.exception("Mining failed")
            time.sleep(chain.BLOCK_INTERVAL)

    def _gate_open(self) -> bool:
        probe = self._sync_gate_probe or p2p.get_sync_state
        try:
            state = probe()
        except Exception:
            state = {"synced": False, "peers": 0}
        if state.get("synced"):
            self._synced = True
            return True
        # A node that has no peers at all must not stay gated forever: an
        # isolated single-node network is a legitimate deployment.
        # Only a POSITIVELY observed zero peers may open the gate on timeout;
        # missing data must not (it would defeat the gate).
        if state.get("peers") == 0 and (
                time.monotonic() - self._gate_started >= SYNC_GATE_TIMEOUT):
            log.info("sync gate opened after %.0fs without peers", SYNC_GATE_TIMEOUT)
            self._synced = True
            return True
        return False

    # -- status ------------------------------------------------------------

    def stats(self) -> dict:
        with chain._lock:
            tip = chain.blockchain[-1] if chain.blockchain else None
            height = tip.height if tip else -1
            tip_hash = tip.hash().hex() if tip else "00" * 32
            block_preview = [
                {"height": b.height, "hash": b.hash().hex()[:16],
                 "txs": len(b.transactions), "miner": b.miner.hex()[:16]}
                for b in chain.blockchain[-10:]
            ][::-1]
            tx_preview = [
                {"hash": t.hash().hex()[:16], "sender": t.sender.hex()[:16],
                 "receiver": t.receiver.hex()[:16], "amount": t.amount,
                 "kind": t.kind}
                for t in chain.mempool[-20:]
            ][::-1]
            mempool_size = len(chain.mempool)

        try:
            status = p2p.get_status()
        except Exception:
            status = {"peer_id": "", "peers": []}
        peers = status.get("peers") or []
        peer_id = status.get("peer_id") or ""

        return {
            "height": height,
            "tip": tip_hash,
            "mempool": mempool_size,
            "mining": self.mining and not self._mining_pending.is_set(),
            "mining_pending": self._mining_pending.is_set(),
            "peer_id": peer_id,
            "address": self._wallet.address.hex(),
            "balance": self.balance(self._wallet.address.hex()),
            "peers": list(peers),
            "blocks": block_preview,
            "mempool_txs": tx_preview,
        }
