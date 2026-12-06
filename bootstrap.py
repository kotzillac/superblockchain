# SPDX-License-Identifier: GPL-3.0-or-later

"""Bootstrap + rendezvous + GossipSub node for a Dochacoin network.

One process plays three roles:
  1. Bootstrap peer (``--bootstrap <multiaddr>``) — first contact for new nodes
  2. Rendezvous server — nodes register under ``NAMESPACE`` to discover peers
  3. GossipSub peer — participates in tx/block propagation mesh

Run::

    python bootstrap.py --port 4001

It prints its own multiaddr; pass that to ``main.py --bootstrap``.
"""

from __future__ import annotations

import argparse
import contextlib
import logging
import os
import signal
import socket
import sys

import trio
from libp2p import FileSystemKeyStore, kad_dht, new_host
from libp2p.discovery.rendezvous import RendezvousService
from libp2p.pubsub import gossipsub, pubsub
from libp2p.tools.anyio_service import background_trio_service
from multiaddr import Multiaddr

import logs

log = logging.getLogger("dochacoin.bootstrap")

NAMESPACE = "/dochacoin/1"
DEFAULT_PORT = 4001

# GossipSub protocol versions — match p2p.py
GOSSIP_PROTOCOLS = ["/meshsub/1.2.0", "/meshsub/1.1.0", "/meshsub/1.0.0"]
# Kademlia DHT protocol prefix — match p2p.py
KAD_PROTOCOL_PREFIX = "/dochacoin/kad"
TOPIC_TX = "dochacoin/tx"
TOPIC_BLOCK = "dochacoin/block"


def lan_ip() -> str:
    """Best-effort local LAN address; never loopback when avoidable."""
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


def build_host(port: int, data_dir: str, enable_mdns: bool = True):
    """Create the libp2p host with a persistent identity under ``data_dir``."""
    keystore = FileSystemKeyStore(os.path.join(data_dir, "p2p"))
    return new_host(
        keystore=keystore,
        identity_name="bootstrap",
        auto_persist=True,
        listen_addrs=[Multiaddr(f"/ip4/0.0.0.0/tcp/{port}")],
        enable_mDNS=enable_mdns,
    )


def serve_rendezvous(host) -> RendezvousService:
    """Attach the rendezvous service to ``host`` and return it."""
    return RendezvousService(host)


def format_addr(host, port: int) -> str:
    """Node's public multiaddr, usable as ``--bootstrap`` on other nodes."""
    addrs = host.get_addrs()
    if addrs:
        text = str(addrs[0])
        # A wildcard listen address is not dialable; advertise the LAN IP.
        return text.replace("/ip4/0.0.0.0/", f"/ip4/{lan_ip()}/", 1)
    return f"/ip4/{lan_ip()}/tcp/{port}/p2p/{host.get_id()}"


async def _serve(port: int, data_dir: str, enable_mdns: bool) -> None:
    host = build_host(port, data_dir, enable_mdns)
    try:
        async with host.run([Multiaddr(f"/ip4/0.0.0.0/tcp/{port}")]):
            # Rendezvous service for peer discovery
            serve_rendezvous(host)

            # GossipSub router for tx/block propagation — aggressive peering
            router = gossipsub.GossipSub(protocols=GOSSIP_PROTOCOLS,  # type: ignore[arg-type]
                                         degree=8, degree_low=6, degree_high=16,
                                         heartbeat_interval=1)
            ps = pubsub.Pubsub(host=host, router=router)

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
                await ps.subscribe(TOPIC_TX)
                await ps.subscribe(TOPIC_BLOCK)
                log.info(
                    "[*] Bootstrap node %s listening on %s "
                    "(GossipSub + Kademlia DHT + rendezvous)",
                    host.get_id(), host.get_addrs())

                print(format_addr(host, port), flush=True)
                with trio.open_signal_receiver(signal.SIGINT) as signals:
                    await signals.__anext__()
                log.info("shutting down bootstrap server")
    finally:
        await host.close()


def run(port: int = DEFAULT_PORT, data_dir: str = ".",
        enable_mdns: bool = True) -> None:
    trio.run(_serve, port, data_dir, enable_mdns)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Dochacoin bootstrap + rendezvous + GossipSub node")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--data-dir", default=".")
    parser.add_argument("--no-mdns", action="store_true")
    args = parser.parse_args(argv)
    logs.configure_logging(tui_mode=False)
    with contextlib.suppress(KeyboardInterrupt):
        run(args.port, args.data_dir, not args.no_mdns)
    return 0


if __name__ == "__main__":
    sys.exit(main())
