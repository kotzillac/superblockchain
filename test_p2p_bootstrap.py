# SPDX-License-Identifier: GPL-3.0-or-later
import tempfile
import unittest

import trio
from multiaddr import Multiaddr

import bootstrap
from libp2p.discovery.rendezvous import RendezvousClient
from libp2p.peer.peerinfo import PeerInfo


class TestBootstrap(unittest.TestCase):
    def test_lan_ip_is_not_loopback(self):
        ip = bootstrap.lan_ip()
        self.assertFalse(ip.startswith("127."))

    def test_host_gets_stable_addr_format(self):
        async def go():
            host = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
            try:
                async with host.run([Multiaddr("/ip4/127.0.0.1/tcp/0")]):
                    addr = bootstrap.format_addr(host, 0)
                    self.assertTrue(addr.startswith("/ip4/"))
                    self.assertIn("/p2p/", addr)
                    self.assertEqual(addr, bootstrap.format_addr(host, 0))
            finally:
                await host.close()

        trio.run(go)

    def test_client_registers_and_discovers(self):
        async def go():
            srv = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
            try:
                async with srv.run([Multiaddr("/ip4/127.0.0.1/tcp/0")]):
                    bootstrap.serve_rendezvous(srv)
                    srv_addr = srv.get_addrs()[0]
                    cli = bootstrap.build_host(0, tempfile.mkdtemp(), enable_mdns=False)
                    try:
                        async with cli.run([Multiaddr("/ip4/127.0.0.1/tcp/0")]):
                            await cli.connect(PeerInfo(srv.get_id(), [srv_addr]))
                            rc = RendezvousClient(cli, srv.get_id())
                            await rc.register(bootstrap.NAMESPACE)
                            peers, _ = await rc.discover(bootstrap.NAMESPACE)
                            self.assertEqual([p.peer_id for p in peers], [cli.get_id()])
                            await rc.close()
                    finally:
                        await cli.close()
            finally:
                await srv.close()

        trio.run(go)


if __name__ == "__main__":
    unittest.main()
