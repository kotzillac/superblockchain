# SPDX-License-Identifier: GPL-3.0-or-later

"""Dochacoin chain core: transactions, blocks, Merkle, PoW, chain state.

This module owns the chain.  It never parses CLI arguments and never runs a
network loop; ``main.py`` and ``node.py`` drive it.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field, replace

import blake3

import db
import identity
import p2p
import smartcontract
from dHeavyHash import dHeavyHash

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("dochacoin.chain")


def BLAKE3(data: bytes) -> bytes:
    return blake3.blake3(data).digest()


ZERO_HASH = b"\x00" * 32
GENESIS_SENDER = b"\x00" * 20
BLOCK_INTERVAL = 1  # seconds between blocks (target)
MAX_TXS_PER_BLOCK = 1000
SCHEMA = 3
BLOCK_REWARD = 50
GENESIS_TIMESTAMP = 1735689600  # 2025-01-01T00:00:00Z, fixed so every node agrees
GENESIS_MINER = b"\x00" * 20
MAX_TX_SIZE = 132 * 1024
MAX_RETURN_DATA = 8            # one 256-bit RETURN value fits in 8 bytes
MAX_BLOCK_SIZE = 4 * 1024 * 1024
MAX_TX_GAS = 10_000_000        # per transaction; dvm treats gas as the only bound
MAX_BLOCK_GAS = 50_000_000     # per block, sum over transactions
MEMPOOL_MAX_TXS = 2000         # hard cap so a flood cannot grow memory without bound
MAX_FUTURE_SKEW = 120          # seconds a block timestamp may lead local time
TX_SIGNING_PREFIX = b"dochacoin:tx:v2:"
INITIAL_TARGET = 1 << 248  # ~8 leading zero bits; retargeted every 10 blocks
RETARGET_INTERVAL = 10
MIN_TARGET = 1 << 200
MAX_TARGET = 1 << 252


class IncompatibleChain(Exception):
    """The data directory was written by an older, incompatible schema."""


# ---------------------------------------------------------------------------
# Transactions
# ---------------------------------------------------------------------------

@dataclass
class Transaction:
    sender: bytes
    receiver: bytes
    amount: int
    additional_info: bytes = b""
    # kind: 0 = transfer, 1 = contract deploy, 2 = contract call
    kind: int = 0
    gas: int = 0
    data: bytes = b""  # bytecode (deploy) or calldata words (call)
    nonce: int = 0
    pubkey: bytes = b""
    signature: bytes = b""
    # Execution result, written into the block after the call runs.  Not
    # covered by the signature (the sender signs before execution) and not
    # part of hash(); every node re-executes and compares instead.
    status: int = 0          # 0 = success, 1 = revert / out of gas
    gas_left: int = 0
    return_data: bytes = b""

    def unsigned_serialize(self) -> bytes:
        """Bytes covered by the signature (everything before pubkey/signature)."""
        return (
            bytes(self.sender).ljust(20, b"\x00")[:20]
            + bytes(self.receiver).ljust(20, b"\x00")[:20]
            + int(self.amount).to_bytes(32, "big", signed=self.amount < 0)
            + bytes([self.kind & 0xFF])
            + int(self.gas).to_bytes(8, "big")
            + int(self.nonce).to_bytes(8, "big")
            + len(self.additional_info).to_bytes(4, "big")
            + bytes(self.additional_info)
            + len(self.data).to_bytes(4, "big")
            + bytes(self.data)
        )

    def serialize(self) -> bytes:
        return (
            self.unsigned_serialize()
            + bytes(self.pubkey)
            + bytes(self.signature)
            + bytes([self.status & 0xFF])
            + int(self.gas_left).to_bytes(8, "big")
            + len(self.return_data).to_bytes(4, "big")
            + bytes(self.return_data)
        )

    def with_result(self, status: int, gas_left: int,
                    return_data: bytes) -> Transaction:
        """Copy carrying an execution result (see ``status``)."""
        return replace(self, status=int(status), gas_left=int(gas_left),
                       return_data=bytes(return_data))

    def result_matches(self, status: int, gas_left: int,
                       return_data: bytes) -> bool:
        return (self.status, self.gas_left, self.return_data) == (
            int(status), int(gas_left), bytes(return_data))

    def signed(self, wallet) -> Transaction:
        """Return a copy of this transaction signed by ``wallet``."""
        tx = Transaction(
            sender=self.sender, receiver=self.receiver, amount=self.amount,
            additional_info=self.additional_info, kind=self.kind,
            gas=self.gas, data=self.data, nonce=self.nonce,
            pubkey=bytes(wallet.public_key),
        )
        tx.signature = wallet.sign(TX_SIGNING_PREFIX + tx.unsigned_serialize())
        return tx
    def verify(self) -> bool:
        """True when pubkey matches sender and the signature is valid."""
        if len(self.sender) != 20 or len(self.receiver) != 20:
            return False
        if len(self.pubkey) != 32 or len(self.signature) != 64:
            return False
        if identity.address_from_pubkey(self.pubkey) != bytes(self.sender):
            return False
        return identity.verify(self.pubkey, TX_SIGNING_PREFIX + self.unsigned_serialize(),
                               self.signature)

    @classmethod
    def deserialize(cls, raw: bytes) -> Transaction:
        if len(raw) < 20 + 20 + 32 + 1 + 8 + 8 + 4 + 4 + 96:
            raise ValueError("unsigned transaction")
        off = 0
        sender, receiver = raw[off:off + 20], raw[off + 20:off + 40]
        off += 40
        amount = int.from_bytes(raw[off:off + 32], "big", signed=True)
        off += 32
        kind = raw[off]
        off += 1
        gas = int.from_bytes(raw[off:off + 8], "big")
        off += 8
        nonce = int.from_bytes(raw[off:off + 8], "big")
        off += 8
        info_len = int.from_bytes(raw[off:off + 4], "big")
        off += 4
        info = raw[off:off + info_len]
        off += info_len
        data_len = int.from_bytes(raw[off:off + 4], "big")
        off += 4
        data = raw[off:off + data_len]
        off += data_len
        if len(info) != info_len or len(data) != data_len:
            raise ValueError("transaction truncated")
        pubkey = raw[off:off + 32]
        signature = raw[off + 32:off + 96]
        off += 96
        if len(pubkey) != 32 or len(signature) != 64:
            raise ValueError("unsigned transaction")
        if off + 13 > len(raw):
            raise ValueError("transaction truncated")
        status = raw[off]
        off += 1
        gas_left = int.from_bytes(raw[off:off + 8], "big")
        off += 8
        result_len = int.from_bytes(raw[off:off + 4], "big")
        off += 4
        result = raw[off:off + result_len]
        if len(result) != result_len:
            raise ValueError("transaction truncated")
        return cls(sender, receiver, amount, info, kind, gas, data, nonce,
                   pubkey, signature, status, gas_left, result)

    def hash(self) -> bytes:
        """Identity of the transaction; result fields are not part of it."""
        return BLAKE3(self.unsigned_serialize() + bytes(self.pubkey)
                      + bytes(self.signature))

    def to_dict(self) -> dict:
        return {
            "sender": self.sender.hex(),
            "receiver": self.receiver.hex(),
            "amount": self.amount,
            "additional_info": self.additional_info.hex(),
            "kind": self.kind,
            "gas": self.gas,
            "nonce": self.nonce,
            "data": self.data.hex(),
            "pubkey": self.pubkey.hex(),
            "signature": self.signature.hex(),
            "status": self.status,
            "gas_left": self.gas_left,
            "return_data": self.return_data.hex(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> Transaction:
        return cls(
            sender=bytes.fromhex(d.get("sender", "")),
            receiver=bytes.fromhex(d.get("receiver", "")),
            amount=int(d.get("amount", 0)),
            additional_info=bytes.fromhex(d.get("additional_info", "")),
            kind=int(d.get("kind", 0)),
            gas=int(d.get("gas", 0)),
            data=bytes.fromhex(d.get("data", "")),
            nonce=int(d.get("nonce", 0)),
            pubkey=bytes.fromhex(d.get("pubkey", "")),
            signature=bytes.fromhex(d.get("signature", "")),
            status=int(d.get("status", 0)),
            gas_left=int(d.get("gas_left", 0)),
            return_data=bytes.fromhex(d.get("return_data", "")),
        )


# ---------------------------------------------------------------------------
# Merkle Tree (BLAKE3, sorted pairs, odd nodes promoted)
# ---------------------------------------------------------------------------

def _leaf_hash(data: bytes) -> bytes:
    return BLAKE3(b"\x00" + data)


def _node_hash(left: bytes, right: bytes) -> bytes:
    if left > right:
        left, right = right, left
    return BLAKE3(b"\x01" + left + right)


def merkle_root(leaves: list[bytes]) -> bytes:
    """Merkle root of raw leaf payloads; empty tree -> ZERO_HASH."""
    if not leaves:
        return ZERO_HASH
    level = [_leaf_hash(x) for x in leaves]
    while len(level) > 1:
        nxt = []
        for i in range(0, len(level), 2):
            if i + 1 < len(level):
                nxt.append(_node_hash(level[i], level[i + 1]))
            else:
                nxt.append(level[i])
        level = nxt
    return level[0]


def merkle_proof(leaves: list[bytes], index: int) -> list[bytes]:
    """Inclusion proof for ``leaves[index]`` (sibling hashes, bottom-up)."""
    if not 0 <= index < len(leaves):
        raise IndexError("leaf index out of range")
    level = [_leaf_hash(x) for x in leaves]
    proof: list[bytes] = []
    idx = index
    while len(level) > 1:
        sibling = idx ^ 1
        if sibling < len(level):
            proof.append(level[sibling])
        nxt = []
        for i in range(0, len(level), 2):
            if i + 1 < len(level):
                nxt.append(_node_hash(level[i], level[i + 1]))
            else:
                nxt.append(level[i])
        level = nxt
        idx //= 2
    return proof


def verify_proof(leaf: bytes, proof: list[bytes], index: int, root: bytes) -> bool:
    current = _leaf_hash(leaf)
    idx = index
    for sibling in proof:
        current = _node_hash(current, sibling)
        idx //= 2
    return current == root


# ---------------------------------------------------------------------------
# Blocks
# ---------------------------------------------------------------------------

@dataclass
class Block:
    transactions: list[Transaction] = field(default_factory=list)
    previous_hash: bytes = ZERO_HASH
    nonce: int = 0
    target: int = INITIAL_TARGET
    timestamp: int = 0
    merkle_root: bytes = ZERO_HASH
    height: int = 0
    miner: bytes = GENESIS_MINER

    def header_bytes(self) -> bytes:
        return (
            bytes(self.previous_hash).ljust(32, b"\x00")[:32]
            + bytes(self.merkle_root).ljust(32, b"\x00")[:32]
            + int(self.timestamp).to_bytes(8, "big")
            + int(self.nonce).to_bytes(8, "big")
            + int(self.target).to_bytes(32, "big")
            + int(self.height).to_bytes(8, "big")
            + bytes(self.miner).ljust(20, b"\x00")[:20]
        )

    def hash(self) -> bytes:
        return dHeavyHash(self.header_bytes())

    def serialize(self) -> bytes:
        out = [self.header_bytes(), len(self.transactions).to_bytes(4, "big")]
        for tx in self.transactions:
            raw = tx.serialize()
            out.append(len(raw).to_bytes(4, "big"))
            out.append(raw)
        return b"".join(out)

    @classmethod
    def deserialize(cls, raw: bytes) -> Block:
        if len(raw) < 32 + 32 + 8 + 8 + 32 + 8 + 20 + 4:
            raise ValueError("block too short")
        off = 0
        previous_hash = raw[off:off + 32]
        off += 32
        root = raw[off:off + 32]
        off += 32
        timestamp = int.from_bytes(raw[off:off + 8], "big")
        off += 8
        nonce = int.from_bytes(raw[off:off + 8], "big")
        off += 8
        target = int.from_bytes(raw[off:off + 32], "big")
        off += 32
        height = int.from_bytes(raw[off:off + 8], "big")
        off += 8
        miner = raw[off:off + 20]
        off += 20
        count = int.from_bytes(raw[off:off + 4], "big")
        off += 4
        txs = []
        for _ in range(count):
            if off + 4 > len(raw):
                raise ValueError("block truncated")
            tx_len = int.from_bytes(raw[off:off + 4], "big")
            off += 4
            txs.append(Transaction.deserialize(raw[off:off + tx_len]))
            off += tx_len
        return cls(txs, previous_hash, nonce, target, timestamp, root, height, miner)

    def to_dict(self) -> dict:
        return {
            "transactions": [tx.to_dict() for tx in self.transactions],
            "previous_hash": self.previous_hash.hex(),
            "nonce": self.nonce,
            "target": self.target,
            "timestamp": self.timestamp,
            "merkle_root": self.merkle_root.hex(),
            "height": self.height,
            "miner": self.miner.hex(),
            "hash": self.hash().hex(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> Block:
        return cls(
            transactions=[Transaction.from_dict(t) for t in d.get("transactions", [])],
            previous_hash=bytes.fromhex(d.get("previous_hash", "")) or ZERO_HASH,
            nonce=int(d.get("nonce", 0)),
            target=int(d.get("target", INITIAL_TARGET)),
            timestamp=int(d.get("timestamp", 0)),
            merkle_root=bytes.fromhex(d.get("merkle_root", "")) or ZERO_HASH,
            height=int(d.get("height", 0)),
            miner=bytes.fromhex(d.get("miner", "")) or GENESIS_MINER,
        )


def compute_target(height: int, prev_block: Block | None) -> int:
    """Difficulty retarget every RETARGET_INTERVAL blocks."""
    if height == 0 or prev_block is None:
        return INITIAL_TARGET
    if height % RETARGET_INTERVAL != 0:
        return prev_block.target
    first = load_block(height - RETARGET_INTERVAL)
    if first is None:
        return prev_block.target
    actual = max(1, prev_block.timestamp - first.timestamp)
    expected = RETARGET_INTERVAL * BLOCK_INTERVAL
    target = prev_block.target * actual // expected
    return max(MIN_TARGET, min(MAX_TARGET, target))


def mine_block(block: Block) -> Block:
    """Search a nonce whose dHeavyHash is below the target."""
    block.merkle_root = merkle_root([tx.serialize() for tx in block.transactions])
    nonce = 0
    while True:
        block.nonce = nonce
        if int.from_bytes(block.hash(), "big") < block.target:
            return block
        nonce += 1


def balance_key(address: bytes) -> bytes:
    """Database key under which an address balance lives."""
    return db.balance_db_key(address)


def balance_of(address: bytes) -> int:
    return db.read_balance(address)


UINT64_MAX = (1 << 64) - 1
UINT256_MAX = (1 << 256) - 1


def tx_ranges_ok(tx: Transaction) -> bool:
    """Every integer field fits its wire width, so ``serialize`` cannot raise."""
    return (
        0 <= tx.gas <= UINT64_MAX
        and 0 <= tx.nonce <= UINT64_MAX
        and -(1 << 255) <= tx.amount <= UINT256_MAX
        and 0 <= tx.kind <= 0xFF
        and 0 <= tx.status <= 0xFF
        and 0 <= tx.gas_left <= UINT64_MAX
        and len(tx.return_data) <= MAX_RETURN_DATA
    )


def block_ranges_ok(block: Block) -> bool:
    return (
        0 <= block.timestamp <= UINT64_MAX
        and 0 <= block.nonce <= UINT64_MAX
        and 0 <= block.height <= UINT64_MAX
        and 0 <= block.target <= UINT256_MAX
    )


def result_fields_ok(tx: Transaction) -> bool:
    """Consistency of the result fields with the transaction kind.

    Shared by the block and the mempool gates so they cannot drift.  A
    transaction admitted from the mempool has not run yet, so its fields are
    still zero; a transaction inside a block carries the result it must have
    produced.  Both forms are accepted here — the exact equality between a
    block's fields and re-execution is ``_results_match``'s job.
    """
    if len(tx.return_data) > MAX_RETURN_DATA:
        return False
    if tx.kind == 2:
        return tx.status in (0, 1) and 0 <= tx.gas_left <= tx.gas
    return (tx.status == 0 and not tx.return_data
            and tx.gas_left in (0, tx.gas))


def validate_tx(tx: Transaction, balance: int, expected_nonce: int) -> bool:
    """Consensus rules for one transaction inside a block."""
    if not tx_ranges_ok(tx):
        return False
    if len(tx.serialize()) > MAX_TX_SIZE:
        return False
    if tx.kind not in (0, 1, 2):
        return False
    if tx.gas < 0 or tx.gas > MAX_TX_GAS:
        return False
    if tx.kind == 2 and tx.gas <= 0:
        return False          # a contract call must declare its gas
    if not result_fields_ok(tx):
        return False
    if tx.nonce != expected_nonce:
        return False
    if not tx.verify():
        return False
    if tx.kind == 0:
        if tx.amount <= 0:
            return False
        if bytes(tx.sender) == bytes(tx.receiver):
            return False
        if balance < tx.amount:
            return False
    return True


def _execute_block(block: Block) -> tuple[dict, dict, dict, list] | None:
    """Apply a block to an overlay.

    Returns ``(storage, code, nonces, results)`` or ``None`` when any
    transaction is invalid.  ``results[i]`` is ``(status, gas_left,
    return_data)`` computed for ``block.transactions[i]``: the miner writes
    it into the transactions, and ``add_block`` checks the ones it received
    against it.  Nothing is persisted here.
    """
    storage: dict = {}
    code: dict = {}
    nonces: dict[bytes, int] = {}
    results: list[tuple[int, int, bytes]] = []

    def reader(key: bytes) -> int:
        return storage.get(key, db.read_raw(key))

    def nonce_of(address: bytes) -> int:
        return nonces.get(address, db.read_nonce(address))

    def sender_balance(address: bytes) -> int:
        return reader(balance_key(address))

    if any(block.miner):
        miner_key = balance_key(block.miner)
        storage[miner_key] = reader(miner_key) + BLOCK_REWARD

    total_gas = 0
    for tx in block.transactions:
        total_gas += tx.gas
        if total_gas > MAX_BLOCK_GAS:
            return None
        if not validate_tx(tx, sender_balance(tx.sender), nonce_of(tx.sender)):
            return None
        nonces[bytes(tx.sender)] = nonce_of(tx.sender) + 1
        if tx.kind == 1:  # deploy
            address = smartcontract.contract_address(tx.data)
            code[address] = bytes(tx.data)
            results.append((0, tx.gas, b""))
        elif tx.kind == 2:  # contract call
            bytecode = code.get(tx.receiver, db.read_code(tx.receiver))
            if bytecode is None:
                results.append((1, 0, b""))
                continue
            budget = min(tx.gas, MAX_TX_GAS)
            result = smartcontract.execute_contract(
                bytecode, tx.receiver, tx.sender, bytes(tx.data),
                budget, reader,
            )
            if result.success:
                storage.update(result.writes)
            results.append((
                0 if result.success else 1,
                budget - result.gas_used,
                result.return_data,
            ))
        else:  # plain transfer
            sender_key = balance_key(tx.sender)
            receiver_key = balance_key(tx.receiver)
            sender_bal = storage.get(sender_key, db.read_raw(sender_key))
            receiver_bal = storage.get(receiver_key, db.read_raw(receiver_key))
            storage[sender_key] = sender_bal - tx.amount
            storage[receiver_key] = receiver_bal + tx.amount
            results.append((0, tx.gas, b""))
    return storage, code, nonces, results


def _validate_header(block: Block, prev_block: Block | None) -> bool:
    if not block_ranges_ok(block):
        return False
    if len(block.miner) != 20:
        return False
    if not all(tx_ranges_ok(tx) for tx in block.transactions):
        return False
    if block.merkle_root != merkle_root([tx.serialize() for tx in block.transactions]):
        return False
    if int.from_bytes(block.hash(), "big") >= block.target:
        return False
    if len(block.serialize()) > MAX_BLOCK_SIZE:
        return False
    if len(block.transactions) > MAX_TXS_PER_BLOCK:
        return False
    if block.height > 0 and block.timestamp > time.time() + MAX_FUTURE_SKEW:
        return False
    if prev_block is None:
        # Only a genesis block may stand without a parent.
        if block.height != 0 or block.previous_hash != ZERO_HASH:
            return False
        if block.target != INITIAL_TARGET:
            return False
    else:
        if block.previous_hash != prev_block.hash():
            return False
        if block.height != prev_block.height + 1:
            return False
        if block.target != compute_target(block.height, prev_block):
            return False
        if block.timestamp <= prev_block.timestamp:
            return False
    return True


def validate_block(block: Block, prev_block: Block | None) -> bool:
    """Header + transaction rules. Executes the block once (discarded).

    Checks the same result fields that ``add_block`` does, so "valid" and
    "accepted" never diverge.
    """
    if not _validate_header(block, prev_block):
        return False
    applied = _execute_block(block)
    if applied is None:
        return False
    return _results_match(block, applied[3])


# ---------------------------------------------------------------------------
# Chain state
# ---------------------------------------------------------------------------

blockchain: list[Block] = []
mempool: list[Transaction] = []
_lock = threading.RLock()


def load_block(height: int) -> Block | None:
    raw = db.readblock(height)
    return Block.deserialize(raw) if raw is not None else None


def loadblockchain() -> None:
    """Load the chain from RocksDB into memory, rejecting legacy data dirs."""
    schema = db.get_schema()
    if schema is None:
        if db.get_height() >= 0:
            raise IncompatibleChain(
                "data directory uses the pre-signature schema; "
                "remove it and resync from the network"
            )
        db.set_schema(SCHEMA)
    elif schema < SCHEMA:
        raise IncompatibleChain(
            f"data directory schema {schema} is older than {SCHEMA}; "
            "remove it and resync from the network"
        )
    blockchain.clear()
    height = 0
    while True:
        block = load_block(height)
        if block is None:
            break
        blockchain.append(block)
        height += 1
    log.info("Loaded %d blocks (tip height %d)", len(blockchain), db.get_height())


def add_block(block: Block, applied: tuple | None = None) -> bool:
    """Validate and append a block; persists it atomically with its writes.

    ``applied`` is the result of ``_execute_block`` when the caller already
    ran it (the miner does, before the proof of work); otherwise it is
    computed here.  The block is executed exactly once either way.
    """
    with _lock:
        prev = blockchain[-1] if blockchain else None
        if prev is not None and block.height <= prev.height:
            return False
        if not _validate_header(block, prev):
            return False
        if applied is None:
            applied = _execute_block(block)
        if applied is None:
            return False
        if not _results_match(block, applied[3]):
            return False          # a peer's result fields do not re-execute
        return _commit_block(block, applied)


def _results_match(block: Block, computed: list) -> bool:
    """True when every transaction carries the result we computed for it."""
    if len(computed) != len(block.transactions):
        return False
    return all(tx.result_matches(*res)
               for tx, res in zip(block.transactions, computed, strict=True))


def _commit_block(block: Block, applied: tuple) -> bool:
    """Persist an already executed block and add it to the in-memory chain."""
    storage, code, nonces, _results = applied
    db.commit_block(block.height, block.serialize(), block.hash(), storage, code,
                    nonces=nonces)
    blockchain.append(block)
    # Drop included transactions from the mempool
    included = {tx.hash() for tx in block.transactions}
    mempool[:] = [tx for tx in mempool if tx.hash() not in included]
    log.info("Block %d accepted (%d txs)", block.height, len(block.transactions))
    return True


def create_genesis() -> Block:
    """Create (and persist) the genesis block if the chain is empty."""
    if db.get_height() >= 0:
        existing = load_block(db.get_height())
        if existing is None:
            raise RuntimeError("chain height is set but the tip block is missing")
        return existing
    block = Block(
        transactions=[],
        previous_hash=ZERO_HASH,
        target=INITIAL_TARGET,
        timestamp=GENESIS_TIMESTAMP,
        height=0,
        miner=GENESIS_MINER,
    )
    mine_block(block)
    db.commit_block(0, block.serialize(), block.hash())
    db.set_schema(SCHEMA)
    blockchain.append(block)
    log.info("Genesis block created")
    return block


def next_nonce(address: bytes) -> int:
    """Nonce the next transaction from ``address`` must carry."""
    with _lock:
        queued = sum(1 for t in mempool if bytes(t.sender) == bytes(address))
        return db.read_nonce(address) + queued


def pending_spend(address: bytes) -> int:
    """Sum of transfers from ``address`` already waiting in the mempool."""
    return sum(t.amount for t in mempool
               if bytes(t.sender) == bytes(address) and t.kind == 0)


def available_balance(address: bytes) -> int:
    return balance_of(address) - pending_spend(address)


def add_transaction(tx: Transaction) -> bool:
    with _lock:
        if not tx_ranges_ok(tx):
            return False
        if tx.kind not in (0, 1, 2):
            return False
        if tx.gas < 0 or tx.gas > MAX_TX_GAS:
            return False
        if tx.kind == 2 and tx.gas <= 0:
            return False
        if not result_fields_ok(tx):
            return False
        if len(tx.serialize()) > MAX_TX_SIZE:
            return False
        if tx.kind == 0:
            if tx.amount <= 0:
                return False
            if bytes(tx.sender) == bytes(tx.receiver):
                return False
            if available_balance(tx.sender) < tx.amount:
                return False
        if not tx.verify():
            return False
        if tx.nonce != next_nonce(tx.sender):
            return False
        if any(t.hash() == tx.hash() for t in mempool):
            return False
        if len(mempool) >= MEMPOOL_MAX_TXS:
            return False
        mempool.append(tx)
        return True


def _select_mempool_txs(limit: int = MAX_TXS_PER_BLOCK) -> tuple[list, list]:
    """Pick affordable transactions for the next block.

    Returns ``(selected, rejected)``.  Only permanently invalid transactions
    are rejected (bad signature, self-transfer, non-positive amount, nonce
    already used).  Transactions that merely do not fit this block — gas or
    size caps, a nonce gap — stay in the mempool and get retried next round.
    """
    selected: list[Transaction] = []
    rejected: list[Transaction] = []
    balances: dict[bytes, int] = {}
    nonces: dict[bytes, int] = {}
    gas = 0
    size = 32 + 32 + 8 + 8 + 32 + 8 + 20 + 4   # empty block header + tx count

    def bal(address: bytes) -> int:
        key = balance_key(address)
        return balances.get(key, db.read_raw(key))

    for tx in mempool:
        if len(selected) >= limit:
            break
        expected = nonces.get(bytes(tx.sender), db.read_nonce(tx.sender))
        if tx.nonce < expected:
            rejected.append(tx)        # nonce already spent: permanently invalid
            continue
        if not tx.verify() or tx.kind not in (0, 1, 2):
            rejected.append(tx)
            continue
        if not result_fields_ok(tx):
            rejected.append(tx)        # result fields do not fit the kind
            continue
        if tx.kind == 0:
            if tx.amount <= 0 or bytes(tx.sender) == bytes(tx.receiver):
                rejected.append(tx)
                continue
            if bal(tx.sender) < tx.amount:
                rejected.append(tx)    # cannot be paid yet, drop it
                continue
        if tx.nonce != expected:
            continue                   # nonce gap: wait for the gap filler
        tx_size = len(tx.serialize())
        if tx_size > MAX_TX_SIZE:
            rejected.append(tx)        # can never fit any block
            continue
        if gas + tx.gas > MAX_BLOCK_GAS:
            continue                   # does not fit TOGETHER, but later ones may
        if size + 4 + tx_size > MAX_BLOCK_SIZE:
            continue                   # block is full; the rest waits

        gas += tx.gas
        size += 4 + tx_size
        nonces[bytes(tx.sender)] = expected + 1
        if tx.kind == 0:
            sender_key = balance_key(tx.sender)
            receiver_key = balance_key(tx.receiver)
            balances[sender_key] = bal(tx.sender) - tx.amount
            balances[receiver_key] = bal(tx.receiver) + tx.amount
        selected.append(tx)
    return selected, rejected


def mine_once(miner: bytes = GENESIS_MINER) -> Block | None:
    """Mine one block from the mempool (used by --mine and tests).

    The expensive proof-of-work runs OUTSIDE ``_lock``: holding it would
    freeze every reader (the TUI refreshes state every 500 ms) for as long
    as the nonce search lasts.  Only the snapshot build and the commit take
    the lock, and the commit re-checks that the tip did not move meanwhile.
    """
    with _lock:
        prev = blockchain[-1] if blockchain else None
        height = (prev.height + 1) if prev else 0
        txs, rejected = _select_mempool_txs()
        for tx in rejected:
            if tx in mempool:
                mempool.remove(tx)
        block = Block(
            transactions=txs,
            previous_hash=prev.hash() if prev else ZERO_HASH,
            target=compute_target(height, prev),
            timestamp=max(int(time.time()), (prev.timestamp + 1) if prev else 0),
            height=height,
            miner=bytes(miner).ljust(20, b"\x00")[:20],
        )
        applied = _execute_block(block)
        if applied is None:
            log.debug("candidate block could not be applied; nothing to mine")
            return None
        # Results are part of the Merkle root, so they must be filled in
        # before the proof of work runs.
        block.transactions = [
            tx.with_result(*res)
            for tx, res in zip(block.transactions, applied[3], strict=True)
        ]

    mine_block(block)                      # slow; no lock held

    with _lock:
        prev_now = blockchain[-1] if blockchain else None
        if prev_now is not prev:
            log.debug("tip moved during mining; discarding the candidate block")
            return None
        if not add_block(block, applied):
            return None
        p2p.broadcast_block(block.to_dict())
        return block


# ---------------------------------------------------------------------------
# p2p callbacks (p2p.py speaks JSON dicts)
# ---------------------------------------------------------------------------

def on_tx_received(tx_data: dict) -> bool:
    try:
        tx = Transaction.from_dict(tx_data)
    except (ValueError, TypeError):
        return False
    return add_transaction(tx)


def on_block_received(block_data: dict) -> bool:
    try:
        block = Block.from_dict(block_data)
    except (ValueError, TypeError):
        return False
    return add_block(block)


def on_sync_request(from_height: int, max_blocks: int) -> list[dict]:
    """Blocks starting at ``from_height`` for a syncing peer."""
    with _lock:
        start = max(0, int(from_height))
        return [b.to_dict() for b in blockchain[start:start + int(max_blocks)]]


def sync_info() -> dict:
    """Our chain tip and genesis identity, for the p2p status handshake."""
    with _lock:
        tip = blockchain[-1] if blockchain else None
        return {
            "height": tip.height if tip else -1,
            "tip": tip.hash() if tip else ZERO_HASH,
            "genesis": GENESIS_HASH,
        }


def _compute_genesis_hash() -> bytes:
    block = Block(transactions=[], previous_hash=ZERO_HASH, target=INITIAL_TARGET,
                  timestamp=GENESIS_TIMESTAMP, height=0, miner=GENESIS_MINER)
    return mine_block(block).hash()


GENESIS_HASH = _compute_genesis_hash()
