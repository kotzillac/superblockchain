# Plan documents: AGENTS.md, libp2p P2P, bootstrap+rendezvous, Textual TUI

This file holds the contracts the P2P, node, and TUI tasks import: public names,
byte layouts, and schema rules. A plan reader needs this without re-reading the spec.

## 1. P2P public surface (frozen names other tasks import)

```python
# p2p.py
NS = "/dochacoin/1"
TOPIC_TX = "dochacoin/tx"
TOPIC_BLOCK = "dochacoin/block"
SYNC_PROTOCOL = "/dochacoin/sync/1.0.0"

def start_network(port: int, on_tx_received, on_block_received, *,
                  data_dir: str = ".", bootstrap_addrs: tuple[str, ...] = (),
                  enable_mdns: bool = True,
                  on_sync_request=None, sync_info=None) -> None      # blocking
def start_network_thread(port: int, on_tx_received, on_block_received, *,
                         data_dir: str = ".", bootstrap_addrs: tuple[str, ...] = (),
                         enable_mdns: bool = True,
                         on_sync_request=None, sync_info=None) -> "P2PNode"
def shutdown() -> None
def broadcast_transaction(tx_data: dict) -> None   # no-op + debug log if not running
def broadcast_block(block_data: dict) -> None       # no-op + debug log if not running
def get_peers_list() -> list[str]
def get_status() -> dict  # {"peer_id": str, "addrs": list[str], "peers": list[str]}
def get_sync_state() -> dict  # {"synced": bool, "height": int}
def sync_plan_for_peer(remote_status: dict, local_status: dict) -> tuple[int, int] | None
# None when genesis differs or nothing to fetch; else (start_height, count)

class P2PNode:
    def __init__(self, on_tx_received=None, on_block_received=None, *,
                 port: int = 0, data_dir: str = ".", bootstrap_addrs=(),
                 enable_mdns: bool = True, on_sync_request=None,
                 sync_info=None)
```

`free_port` не нужен: `port=0` отдаётся ОС, а фактический порт берётся из
`host.get_addrs()`.

`sync_info() -> {"height": int, "tip": bytes, "genesis": bytes}` answers our own
`status` request and feeds the sync gate. `p2p` never imports `chain` (that would be a
cycle: `chain` imports `p2p` for broadcasts); `node.py` passes `chain.sync_info`.
Default: `{"height": -1, "tip": b"\x00"*32, "genesis": b"\x00"*32}`.

A status reply whose `genesis` differs from ours means the peer is on another network:
do not sync, log a warning.

`P2PNode` additionally exposes:
- `wait_ready(timeout: float) -> str` — own `/ip4/…/tcp/…/p2p/<id>` multiaddr once
  listening; raises `TimeoutError` otherwise.
- `stop() -> None` — idempotent.
- `sync_reply(request: dict) -> dict | list[dict]` — wire answer(s) for one parsed sync
  request, pure enough to unit-test without a socket. `{"type": "status"}` returns a
  single dict; `{"type": "get_blocks", …}` returns a list ending in `{"type": "done"}`.
  When `on_sync_request` is `None` (the constructor default) it answers
  `{"type": "status", "height": -1, "tip": "00"*32, "genesis": "00"*32}`
  and `[{"type": "done"}]` — never raises.

Callbacks: `on_tx_received(tx: dict) -> bool`, `on_block_received(block: dict) -> bool`
— returning `True` means "new, republish". `on_sync_request(from_height: int,
max_blocks: int) -> list[dict]` returns `Block.to_dict()` payloads starting at
`from_height`; `None` means the node cannot serve sync (answers `done` at once).

## 2. Sync protocol wire format

NDJSON: one `\n`-terminated UTF-8 JSON object per message.

Request `{"type": "status"}` → response
`{"type": "status", "height": <int>, "tip": "<64 hex chars>", "genesis": "<64 hex chars>"}`.

Request `{"type": "get_blocks", "from": <int>, "max": <int>}` → up to
`min(max, 128)` lines of `{"type": "block", "height": <int>, "block": {...}}`,
then `{"type": "done"}`.

## 3. Transaction v2 bytes

```
offset  size      field
0       20        sender
20      20        receiver
40      32        amount (big-endian signed)
72      1         kind
73      8         gas
81      8         nonce
89      4         info_len
93      info_len  additional_info
..      4         data_len
..      data_len  data
..      32        pubkey
..      64        signature
```

Signed message: `b"dochacoin:tx:v2:" + unsigned_serialize()` where
`unsigned_serialize()` is exactly the bytes from offset 0 through the end of `data`.

The legacy layout (without `nonce` and without the 96-byte tail) must raise
`ValueError("unsigned transaction")` in `deserialize`.

`to_dict()` gains `"nonce": <int>`, `"pubkey": <hex>`, `"signature": <hex>`;
`from_dict` passes them through (`nonce` default `0`, empty strings when absent).

**Replay protection:** each sender address has a counter under `b"nonce:" + address`.
A transaction is admitted only when `tx.nonce == current counter`; applying a block
increments the sender's counter in the same atomic `WriteBatch`.

## 3a. Block header v2

`previous_hash, merkle_root, timestamp, nonce, target, height` keep their current
order; `miner` is appended after `height`.

```
offset  size  field
0       32    previous_hash
32      32    merkle_root
64      8     timestamp
72      8     nonce
80      32    target
112     8     height
120     20    miner
140     4     tx_count
..            txs
```

`miner` is the address credited with `BLOCK_REWARD = 50` when the block is applied.
`Block.to_dict()` gains `"miner": <hex>`; `from_dict` defaults to 20 zero bytes.

## 3b. Genesis and network identity

`GENESIS_TIMESTAMP = 1735689600` (2025-01-01T00:00:00Z), `GENESIS_MINER = b"\x00" * 20`,
`previous_hash = ZERO_HASH`, `target = INITIAL_TARGET`, no transactions.
`create_genesis()` mines this exact block, so every node produces the same
`GENESIS_HASH`. The sync `status` response carries `"genesis": <hex GENESIS_HASH>`;
a peer with a different genesis is not synced with and the mismatch is logged.

## 3c. Consensus size limits

`MAX_TX_SIZE = 128 * 1024` (full `serialize()` length incl. pubkey and signature),
`MAX_BLOCK_SIZE = 4 * 1024 * 1024` (serialized block),
`MAX_TXS_PER_BLOCK = 1000`. These are consensus: `validate_block` rejects violations.

## 4. RocksDB schema

`meta:schema` → `int.to_bytes(8, "big")`, current value `2`.
`nonce:<20-byte address>` → `int.to_bytes(8, "big")` (absent = 0).
`db.get_schema() -> int | None` (`None` on a fresh database),
`db.set_schema(v: int) -> None`.
`chain.loadblockchain()` rules:
- schema absent AND `meta:height` absent → fresh DB: write `schema = 2`, continue;
- schema absent AND `meta:height` present → legacy DB: raise `IncompatibleChain`;
- schema `< 2` → `IncompatibleChain`; schema `>= 2` → normal load.

## 5. Wallet file

`<data_dir>/wallet.pem` — PEM `PRIVATE KEY` (PKCS8, no password), mode `0o600` on
POSIX. `identity.Wallet.load(path)` creates and saves a fresh wallet when the file is
absent, so every node has a stable address from first start.

## 6. NodeController surface (node.py)

```python
class NodeController:
    def __init__(self, data_dir: str, port: int, bootstrap_addrs: list[str],
                 enable_mdns: bool = True)
    def start(self, offline: bool = False) -> None   # offline=True: chain only, no network
    def stop(self) -> None
    def mine_now(self) -> None
    def start_mining(self) -> None
    def stop_mining(self) -> None
    @property
    def mining(self) -> bool
    @property
    def wallet(self) -> identity.Wallet
    def balance(self, address_hex: str) -> int      # chain.balance_of
    def submit_transfer(self, receiver_hex: str, amount: int) -> str  # returns tx hash hex
    def deploy(self, bytecode_hex: str) -> str                        # returns contract address hex
    def call(self, address_hex: str, args: list[int], gas: int = 100_000) -> str
    def stats(self) -> dict
```

`stats()` returns:
`{"height": int, "tip": str, "mempool": int, "mining": bool, "mining_pending": bool,
"peer_id": str, "address": str, "balance": int, "peers": list[str],
"blocks": list[dict], "mempool_txs": list[dict]}`.

`mining_pending` is `True` while mining is requested but the sync gate has not opened.
