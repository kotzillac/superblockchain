# SPDX-License-Identifier: GPL-3.0-or-later

"""libp2p networking for a Dochacoin node.

The node runs on **trio** (libp2p 0.8 is trio-only) while Textual runs on
asyncio, so the libp2p host lives in its own thread and this module exposes a
plain, thread-safe, synchronous API to the rest of the program.

Discovery is rendezvous-based: ``bootstrap.py`` runs a rendezvous server, and
every node registers under :data:`NS` and periodically discovers its peers.
New transactions and blocks travel over GossipSub; a node that is behind pulls
the missing blocks over the ``/dochacoin/sync/1.0.0`` stream protocol.

This module deliberately does **not** import ``chain`` (``chain`` imports it to
broadcast).  Whatever the node knows about its own chain comes from the
``sync_info`` callback supplied by ``node.py``.
"""

from __future__ import annotations

import contextlib
import json
import logging
import queue
import socket
import threading
import time

import trio
from libp2p import FileSystemKeyStore, kad_dht, new_host
from libp2p.discovery.rendezvous import RendezvousClient
from multiaddr import Multiaddr

log = logging.getLogger("dochacoin.p2p")

NS = "/dochacoin/1"
TOPIC_TX = "dochacoin/tx"
TOPIC_BLOCK = "dochacoin/block"
SYNC_PROTOCOL = "/dochacoin/sync/1.0.0"
# GossipSub protocol versions — try 1.2 first, fall back to 1.1 and 1.0 for compat
GOSSIP_PROTOCOLS = ["/meshsub/1.2.0", "/meshsub/1.1.0", "/meshsub/1.0.0"]
# Kademlia DHT protocol prefix
KAD_PROTOCOL_PREFIX = "/dochacoin/kad"

MAX_SYNC_BATCH = 128
DISCOVER_INTERVAL = 10.0      # was 30s — discover peers more aggressively
PEER_SWEEP_INTERVAL = 30.0    # was 60s — sweep peers more often
SYNC_GATE_TIMEOUT = 30.0
MAX_INBOUND_RPC = 16 * 1024 * 1024
SYNC_LINE_LIMIT = 8 * 1024 * 1024   # one NDJSON block line
SEEN_CACHE_MAX = 4096
SYNC_IO_TIMEOUT = 20.0       # one stream exchange must not hang sync forever
MAX_CATCH_UP_ROUNDS = 64     # batches per sweep; keeps a late node catching up
SYNC_RETRY_INTERVAL = 3.0    # was 5s — retry sync faster while behind
ZERO32 = b"\x00" * 32


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested without a network)
# ---------------------------------------------------------------------------

def encode_line(message: dict) -> bytes:
    return json.dumps(message, separators=(",", ":")).encode("utf-8") + b"\n"


def decode_line(raw: bytes) -> dict | None:
    try:
        value = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


def structural_validator(raw: bytes) -> bool:
    """Accept any JSON object; semantics belong to ``chain``.

    Returning False here would not just drop the message locally — libp2p
    stops forwarding it to other peers, so only obvious garbage is rejected.
    """
    return decode_line(raw) is not None


class NdJsonBuffer:
    """Accumulates stream chunks and yields complete newline-delimited JSON lines.

    A stream read can split or coalesce lines arbitrarily; the previous
    implementation dropped a trailing partial line, silently losing requests.
    """

    def __init__(self, limit: int = SYNC_LINE_LIMIT):
        self.limit = limit
        self.overflowed = False
        self._buffer = b""

    def feed(self, chunk: bytes) -> None:
        self._buffer += chunk
        if len(self._buffer) > self.limit:
            self._buffer = b""
            self.overflowed = True

    def pop_messages(self) -> list[dict]:
        messages = []
        while b"\n" in self._buffer:
            line, self._buffer = self._buffer.split(b"\n", 1)
            message = decode_line(line)
            if message is not None:
                messages.append(message)
        return messages

def clamp_blocks(count: int) -> int:
    return max(0, min(int(count), MAX_SYNC_BATCH))


def sync_plan(local_height: int, remote_height: int, batch: int) -> tuple[int, int] | None:
    """``(start, count)`` of blocks to fetch, or None when already caught up."""
    if remote_height <= local_height:
        return None
    start = max(0, local_height + 1)
    count = min(clamp_blocks(batch), remote_height - local_height)
    return start, count


def _hex(value) -> str:
    """Canonical hex form of a genesis/tip value from either side of the wire."""
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    return str(value or "")


def safe_height(status: dict) -> int:
    """Peer-supplied height as an int, or -1 when absent/malformed."""
    value = status.get("height")
    if isinstance(value, bool) or not isinstance(value, int):
        return -1
    return value


def gate_decision(peer_statuses: list[dict], local_status: dict) -> bool:
    """May the node start mining?

    A single peer echoing our own tip is not proof: an attacker could
    reflect it while the real network is ahead.  The gate opens only when
    at least one peer agrees on our tip AND no peer reports a greater
    height.  With no peer answers there is nothing to converge with, so
    the decision stays closed here; the peerless case is handled by a
    timeout in ``node.py``.
    """
    if not peer_statuses:
        return False
    if any(safe_height(status) > safe_height(local_status)
           for status in peer_statuses):
        return False
    return any(is_caught_up(status, local_status) for status in peer_statuses)


def is_caught_up(remote_status: dict, local_status: dict) -> bool:
    """True only when the peer reports the exact tip we already validated.

    A peer's self-reported height alone is not enough to declare the node
    synced: a lying or forked peer would otherwise open the mining gate.
    """
    if _hex(remote_status.get("genesis")) != _hex(local_status.get("genesis")):
        return False
    if safe_height(remote_status) != safe_height(local_status):
        return False
    return _hex(remote_status.get("tip")) == _hex(local_status.get("tip"))


def sync_plan_for_peer(remote_status: dict, local_status: dict) -> tuple[int, int] | None:
    """Like :func:`sync_plan`, but refuses a peer on a different network.

    The wire carries hex strings while a local snapshot carries bytes, so
    both sides are normalized before comparing.
    """
    if _hex(remote_status.get("genesis")) != _hex(local_status.get("genesis")):
        return None
    return sync_plan(safe_height(local_status), safe_height(remote_status),
                     MAX_SYNC_BATCH)


def lan_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        pass
    try:
        return socket.gethostbyname(socket.gethostname())
    except OSError:
        return "127.0.0.1"


# ---------------------------------------------------------------------------
# Node
# ---------------------------------------------------------------------------

class P2PNode:
    """A libp2p host running in its own thread with a synchronous facade."""

    def __init__(self, on_tx_received=None, on_block_received=None, *,
                 port: int = 0, data_dir: str = ".", bootstrap_addrs=(),
                 enable_mdns: bool = True, on_sync_request=None, sync_info=None):
        self.on_tx_received = on_tx_received
        self.on_block_received = on_block_received
        self.on_sync_request = on_sync_request
        self.sync_info = sync_info
        self.port = port
        self.data_dir = data_dir
        self.bootstrap_addrs = tuple(bootstrap_addrs)
        self.enable_mdns = enable_mdns

        self._thread: threading.Thread | None = None
        self._ready = threading.Event()
        self._stop = threading.Event()
        self._synced = threading.Event()
        self._outbound: queue.Queue = queue.Queue()
        self._lock = threading.Lock()
        self._peers: set[str] = set()
        self._peer_id = ""
        self._addrs: list[str] = []
        self._error: BaseException | None = None
        self._seen: dict[bytes, float] = {}

    # -- lifecycle ---------------------------------------------------------

    def start(self) -> P2PNode:
        self._thread = threading.Thread(target=self._thread_main, daemon=True,
                                        name="dochacoin-p2p")
        self._thread.start()
        return self

    def wait_ready(self, timeout: float = 20.0) -> str:
        """Block until the host listens; return its dialable multiaddr."""
        if not self._ready.wait(timeout):
            raise TimeoutError("p2p node did not become ready")
        if self._error is not None:
            raise self._error
        with self._lock:
            addrs = [str(a) for a in self._addrs]
        if not addrs:
            raise RuntimeError("p2p node started without a listening address")
        return addrs[0]

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=10)
        self._ready.set()

    def _thread_main(self) -> None:
        try:
            trio.run(self._main)
        except BaseException as exc:  # surfaced through wait_ready / get_status
            self._error = exc
            log.exception("p2p thread failed")
        finally:
            self._ready.set()

    # -- synchronous facade ------------------------------------------------

    def status(self) -> dict:
        with self._lock:
            return {"peer_id": self._peer_id,
                    "addrs": [str(a) for a in self._addrs],
                    "peers": sorted(self._peers)}

    def peers(self) -> list[str]:
        with self._lock:
            return sorted(self._peers)

    def sync_state(self) -> dict:
        height = -1
        if self.sync_info is not None:
            try:
                height = int(self.sync_info().get("height", -1))
            except Exception:
                height = -1
        with self._lock:
            peers = len(self._peers)
        return {"synced": self._synced.is_set(), "height": height, "peers": peers}

    def broadcast_transaction(self, tx_data: dict) -> None:
        self._outbound.put((TOPIC_TX, tx_data))

    def broadcast_block(self, block_data: dict) -> None:
        self._outbound.put((TOPIC_BLOCK, block_data))

    def sync_reply(self, request: dict) -> dict | list[dict]:
        """Answer one sync-protocol request; safe to call without a socket."""
        if request.get("type") == "status":
            info = self._local_status()
            return {"type": "status", "height": info["height"],
                    "tip": _hex(info["tip"]), "genesis": _hex(info["genesis"])}
        if request.get("type") == "get_blocks":
            if self.on_sync_request is None:
                return [{"type": "done"}]
            count = clamp_blocks(request.get("max", 0))
            start = max(0, int(request.get("from", 0)))
            blocks = self.on_sync_request(start, count) or []
            answer = [{"type": "block", "height": start + i, "block": block}
                      for i, block in enumerate(blocks)]
            answer.append({"type": "done"})
            return answer
        return [{"type": "done"}]

    def _local_status(self) -> dict:
        if self.sync_info is None:
            return {"height": -1, "tip": ZERO32, "genesis": ZERO32}
        try:
            info = self.sync_info()
        except Exception:
            return {"height": -1, "tip": ZERO32, "genesis": ZERO32}
        return {"height": int(info.get("height", -1)),
                "tip": info.get("tip", ZERO32),
                "genesis": info.get("genesis", ZERO32)}

    # -- trio main ---------------------------------------------------------

    def _announce(self, addrs):
        """Replace the wildcard listen address with the LAN address."""
        ip = lan_ip()
        return [Multiaddr(str(a).replace("/ip4/0.0.0.0/", f"/ip4/{ip}/", 1))
                for a in addrs]

    async def _main(self) -> None:
        host = new_host(
            keystore=FileSystemKeyStore(f"{self.data_dir}/p2p"),
            identity_name="dochacoin",
            auto_persist=True,
            listen_addrs=[Multiaddr(f"/ip4/0.0.0.0/tcp/{self.port}")],
            addrs_factory=self._announce,
            enable_mDNS=self.enable_mdns,
        )
        try:
            async with host.run([Multiaddr(f"/ip4/0.0.0.0/tcp/{self.port}")]):
                with self._lock:
                    self._peer_id = str(host.get_id())
                    self._addrs = self._announce(host.get_addrs())
                # libp2p annotates the protocol argument as TProtocol, but the
                # runtime accepts (and this API documents) a plain protocol id.
                host.set_stream_handler(
                    SYNC_PROTOCOL,  # type: ignore[arg-type]
                    self._make_sync_handler(host),
                )
                await self._serve(host)
        finally:
            await host.close()

    async def _serve(self, host) -> None:
        from libp2p.pubsub import gossipsub, pubsub
        from libp2p.tools.anyio_service import background_trio_service

        router = gossipsub.GossipSub(protocols=GOSSIP_PROTOCOLS,  # type: ignore[arg-type]
                                     degree=8, degree_low=6, degree_high=16,
                                     heartbeat_interval=1)
        ps = pubsub.Pubsub(host=host, router=router,
                           max_inbound_rpc_size=MAX_INBOUND_RPC)
        ps.set_topic_validator(TOPIC_TX, lambda _peer, msg: structural_validator(msg.data),
                               is_async_validator=False)
        ps.set_topic_validator(TOPIC_BLOCK, lambda _peer, msg: structural_validator(msg.data),
                               is_async_validator=False)

        # Kademlia DHT for peer discovery and content routing
        dht = kad_dht.KadDHT(
            host=host,
            mode=kad_dht.DHTMode.SERVER,  # we are a full DHT node
            protocol_prefix=KAD_PROTOCOL_PREFIX,  # type: ignore[arg-type]
            enable_providers=True,
            enable_values=True,
            enable_random_walk=True,
        )

        async with background_trio_service(ps), background_trio_service(dht):
            tx_sub = await ps.subscribe(TOPIC_TX)
            block_sub = await ps.subscribe(TOPIC_BLOCK)
            self._ready.set()
            log.info("[*] P2P node %s listening on %s (GossipSub + Kademlia DHT)",
                     self._peer_id, self._addrs)

            async with trio.open_nursery() as nursery:
                nursery.start_soon(self._read_topic, ps, tx_sub, self.on_tx_received)
                nursery.start_soon(self._read_topic, ps, block_sub, self.on_block_received)
                nursery.start_soon(self._drain_outbound, ps)
                nursery.start_soon(self._discovery_loop, host)
                nursery.start_soon(self._sync_loop, host)
                await self._wait_stop()

    async def _wait_stop(self) -> None:
        # Polling a threading.Event is deliberate: stop() runs on another thread.
        while not self._stop.is_set():  # noqa: ASYNC110
            await trio.sleep(0.2)

    def _already_seen(self, payload: bytes) -> bool:
        """Dedup by a fixed-size digest so a republish loop is impossible.

        Keying on the raw payload would let a peer pin arbitrary amounts of
        memory: the cache would grow for the whole retention window.  A
        digest plus a hard cap keeps it bounded regardless of traffic.
        """
        import hashlib

        digest = hashlib.sha256(payload).digest()
        now = time.monotonic()
        with self._lock:
            if digest in self._seen:
                return True
            if len(self._seen) >= SEEN_CACHE_MAX:
                oldest = min(self._seen, key=lambda key: self._seen[key])
                del self._seen[oldest]
            self._seen[digest] = now
        return False

    async def _read_topic(self, ps, subscription, callback) -> None:
        async for msg in subscription:
            log.debug("topic message %r from %r", msg.data[:60], msg.from_id[:8])
            data = decode_line(msg.data)
            if data is None or callback is None:
                continue
            if self._already_seen(bytes(msg.data)):
                continue
            try:
                callback(data)
            except Exception:
                log.exception("topic callback failed")
                continue

    async def _drain_outbound(self, ps) -> None:
        while not self._stop.is_set():
            try:
                topic, payload = self._outbound.get_nowait()
            except queue.Empty:
                await trio.sleep(0.05)
                continue
            try:
                await ps.publish(topic, json.dumps(payload).encode())
            except Exception:
                log.exception("failed to publish to %s", topic)

    async def _connect_bootstrap_peers(self, host) -> None:
        """Dial the configured bootstrap peers.

        This must happen *after* the pubsub service starts: a peer connected
        before GossipSub exists never joins the mesh and receives nothing.

        Bootstrap peers may be rendezvous-only (no GossipSub). We connect
        anyway for discovery; stream errors for unsupported protocols are
        logged at debug level and don't abort.
        """
        for addr in self.bootstrap_addrs:
            try:
                info = _peer_info(addr)
                if info is None or info.peer_id == host.get_id():
                    continue
                await host.connect(info)
                log.info("[*] connected to bootstrap peer %s", info.peer_id)
            except Exception:
                # Peer may not support GossipSub (e.g. rendezvous-only bootstrap).
                # That's fine — discovery will find mesh peers.
                log.debug(
                    "bootstrap connect to %s failed (may be rendezvous-only)",
                    addr, exc_info=True)

    async def _discovery_loop(self, host) -> None:
        await self._connect_bootstrap_peers(host)
        rendezvous_peer = _rendezvous_peer_id(self.bootstrap_addrs)
        client = None
        if rendezvous_peer is not None:
            client = RendezvousClient(host, rendezvous_peer)
            # A bootstrap peer is not required to be a rendezvous server:
            # connecting to it already puts us in the gossip mesh, so a
            # failed registration is only ever a degraded, not fatal, mode.
            for _attempt in range(3):
                try:
                    await client.register(NS)
                    log.info("[*] registered with rendezvous %s", rendezvous_peer)
                    break
                except Exception:
                    log.debug("rendezvous registration failed", exc_info=True)
                    await trio.sleep(2)
            else:
                log.info("[*] bootstrap peer %s has no rendezvous service; "
                         "using direct connections only", rendezvous_peer)
        while not self._stop.is_set():
            try:
                if client is not None:
                    peers, _ = await client.discover(NS)
                    for info in peers:
                        if info.peer_id == host.get_id():
                            continue
                        try:
                            await host.connect(info)
                        except Exception:
                            log.debug("connect to %s failed", info.peer_id, exc_info=True)
            except Exception:
                log.debug("discovery iteration failed", exc_info=True)
            self._refresh_peers(host)
            await trio.sleep(DISCOVER_INTERVAL)

    def _refresh_peers(self, host) -> None:
        try:
            peers = {str(p) for p in host.get_connected_peers()}
        except Exception:
            return
        with self._lock:
            self._peers = peers

    # -- sync --------------------------------------------------------------

    def _make_sync_handler(self, host):
        async def handler(stream) -> None:
            buffer = NdJsonBuffer()
            try:
                while True:
                    chunk = await stream.read(65536)
                    if not chunk:
                        break
                    buffer.feed(chunk)
                    for request in buffer.pop_messages():
                        reply = self.sync_reply(request)
                        items = reply if isinstance(reply, list) else [reply]
                        for item in items:
                            await stream.write(encode_line(item))
            except Exception:
                log.debug("sync handler stream error", exc_info=True)
            finally:
                with contextlib.suppress(Exception):
                    await stream.close()

        return handler

    async def _sync_loop(self, host) -> None:
        while not self._stop.is_set():
            try:
                await self._catch_up(host)
            except Exception:
                log.warning("sync iteration failed", exc_info=True)
            interval = (PEER_SWEEP_INTERVAL if self._synced.is_set()
                        else SYNC_RETRY_INTERVAL)
            await trio.sleep(interval)

    async def _catch_up(self, host) -> None:
        """Keep pulling batches until no peer is ahead (or a peer stalls)."""
        for _round in range(MAX_CATCH_UP_ROUNDS):
            progressed = await self._sync_once(host)
            if not progressed:
                return

    async def _sync_once(self, host) -> bool:
        """One pass over connected peers. Returns True when blocks were pulled."""
        local = self._local_status()
        progressed = False
        statuses: list[dict] = []
        peers = list(host.get_connected_peers())
        for peer in peers:
            try:
                remote = await self._ask_status(host, peer)
            except Exception as exc:
                log.warning("status request to %s failed: %s", peer, exc)
                continue
            if not isinstance(remote, dict):
                log.warning("peer %s sent a malformed status reply", peer)
                continue
            if _hex(remote.get("genesis")) != _hex(local.get("genesis")):
                log.warning("peer %s is on a different network (genesis mismatch)", peer)
                continue
            statuses.append(remote)
            try:
                plan = sync_plan_for_peer(remote, local)
                if plan is not None:
                    await self._fetch_blocks(host, peer, *plan)
                    progressed = True
                    local = self._local_status()
            except Exception as exc:
                # One misbehaving peer must not abort the whole sweep.
                log.warning("sync with %s failed: %s", peer, exc)
        if gate_decision(statuses, local):
            self._synced.set()
        if not peers and not self.bootstrap_addrs:
            # No peer configured at all: an isolated single-node network.
            self._synced.set()
        return progressed

    async def _ask_status(self, host, peer) -> dict:
        with trio.fail_after(SYNC_IO_TIMEOUT):
            stream = await host.new_stream(peer, [SYNC_PROTOCOL])
        try:
            with trio.fail_after(SYNC_IO_TIMEOUT):
                await stream.write(encode_line({"type": "status"}))
                raw = await stream.read(65536)
        finally:
            with contextlib.suppress(Exception):
                await stream.close()
        for line in raw.split(b"\n"):
            msg = decode_line(line)
            if msg and msg.get("type") == "status":
                return msg
        raise ValueError("no status reply")

    async def _fetch_blocks(self, host, peer, start: int, count: int) -> None:
        stream = await host.new_stream(peer, [SYNC_PROTOCOL])
        try:
            await stream.write(encode_line({"type": "get_blocks", "from": start,
                                            "max": count}))
            buffer = b""
            while True:
                chunk = await stream.read(1 << 20)
                if not chunk:
                    break
                buffer += chunk
                while b"\n" in buffer:
                    line, buffer = buffer.split(b"\n", 1)
                    msg = decode_line(line)
                    if msg is None:
                        continue
                    if msg.get("type") == "block" and self.on_block_received is not None:
                        self.on_block_received(msg.get("block", {}))
                    elif msg.get("type") == "done":
                        return
        finally:
            with contextlib.suppress(Exception):
                await stream.close()


def _is_own_message(msg, peer_id: str) -> bool:
    """True when this is our own publication coming back to us."""
    try:
        return str(msg.from_id) == peer_id or bytes(msg.from_id) == b""
    except Exception:
        return False


def _peer_info(addr: str):
    from libp2p.peer.id import ID
    from libp2p.peer.peerinfo import PeerInfo

    try:
        multi = Multiaddr(addr)
        peer_id = multi.value_for_protocol("p2p")
    except Exception:
        return None
    if not peer_id:
        return None
    try:
        info = PeerInfo(ID.from_base58(peer_id), [multi])
    except Exception:
        return None
    return info


def _rendezvous_peer_id(bootstrap_addrs):
    from libp2p.peer.id import ID

    for addr in bootstrap_addrs:
        try:
            multi = Multiaddr(addr)
            value = multi.value_for_protocol("p2p")
        except Exception:  # noqa: S112 - a bad bootstrap address is skipped
            continue
        if value:
            try:
                return ID.from_base58(value)
            except Exception:  # noqa: S112 - same: unusable peer id, keep looking
                continue
    return None


# ---------------------------------------------------------------------------
# Module-level facade (one node process-wide, as before)
# ---------------------------------------------------------------------------

_node: P2PNode | None = None
_nodes: list[P2PNode] = []
_node_lock = threading.Lock()


def start_network_thread(port: int, on_tx_received, on_block_received, *,
                         data_dir: str = ".", bootstrap_addrs=(), enable_mdns: bool = True,
                         on_sync_request=None, sync_info=None) -> P2PNode:
    """Start a node and make it the one the module-level helpers talk to.

    Other nodes started in the same process keep running (tests run two),
    but ``broadcast_*``/``get_status`` follow the most recently started one.
    """
    global _node
    with _node_lock:
        node = P2PNode(on_tx_received, on_block_received, port=port, data_dir=data_dir,
                       bootstrap_addrs=bootstrap_addrs, enable_mdns=enable_mdns,
                       on_sync_request=on_sync_request, sync_info=sync_info)
        _nodes.append(node)
        _node = node
        return node.start()


def start_network(port: int, on_tx_received, on_block_received, *,
                  data_dir: str = ".", bootstrap_addrs=(), enable_mdns: bool = True,
                  on_sync_request=None, sync_info=None):
    """Blocking variant: start the node and wait until it is shut down."""
    node = start_network_thread(port, on_tx_received, on_block_received,
                                data_dir=data_dir, bootstrap_addrs=bootstrap_addrs,
                                enable_mdns=enable_mdns,
                                on_sync_request=on_sync_request, sync_info=sync_info)
    node.wait_ready()
    while not node._stop.wait(0.5):
        pass
    node.stop()


def shutdown() -> None:
    global _node
    with _node_lock:
        for node in _nodes:
            node.stop()
        _nodes.clear()
        _node = None


def broadcast_transaction(tx_data: dict) -> None:
    if _node is not None and not _node._stop.is_set():
        _node.broadcast_transaction(tx_data)
    else:
        log.debug("not connected; transaction not broadcast")


def broadcast_block(block_data: dict) -> None:
    if _node is not None and not _node._stop.is_set():
        _node.broadcast_block(block_data)
    else:
        log.debug("not connected; block not broadcast")


def get_peers_list() -> list[str]:
    return _node.peers() if _node is not None else []


def get_status() -> dict:
    if _node is None:
        return {"peer_id": "", "addrs": [], "peers": []}
    return _node.status()


def get_sync_state() -> dict:
    if _node is None:
        return {"synced": True, "height": -1}
    return _node.sync_state()
