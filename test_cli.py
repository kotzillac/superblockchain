# SPDX-License-Identifier: GPL-3.0-or-later
import argparse
import os
import tempfile
import unittest

import chain
import db
import identity
import main
import node


class TestCli(unittest.TestCase):
    def test_defaults(self):
        a = main.parse_args(["node"])
        self.assertEqual(a.port, 8080)
        self.assertFalse(a.headless)
        self.assertFalse(a.mine)
        self.assertIsNone(a.data_dir)
        self.assertEqual(a.bootstrap, [])
        self.assertFalse(a.no_mdns)
        self.assertEqual(a.command, "node")

    def test_flags(self):
        a = main.parse_args(["node", "--headless", "--mine", "--port", "9000",
                             "--data-dir", "x", "--bootstrap",
                             "/ip4/1.2.3.4/tcp/1/p2p/X"])
        self.assertTrue(a.headless)
        self.assertTrue(a.mine)
        self.assertEqual(a.port, 9000)
        self.assertEqual(a.data_dir, "x")
        self.assertEqual(a.bootstrap, ["/ip4/1.2.3.4/tcp/1/p2p/X"])
        self.assertEqual(a.command, "node")

    def test_data_dir_actually_configures_storage(self):
        # db.DB_PATH is computed at import time, so --data-dir must rewrite it,
        # otherwise every node writes into the same default directory.
        import db

        original = db.DB_PATH
        try:
            chosen = os.path.join(tempfile.mkdtemp(), "chain")
            resolved = main.configure_data_dir("9876")
            self.assertEqual(resolved, "9876")
            self.assertEqual(db.DB_PATH, "9876")
            self.assertEqual(os.environ["DOCHACOIN_DB_PATH"], "9876")
            resolved = main.configure_data_dir(chosen)
            self.assertEqual(db.DB_PATH, chosen)
            self.assertTrue(os.path.isdir(chosen))
        finally:
            db.DB_PATH = original


class TestWalletSubcommands(unittest.TestCase):
    def test_wallet_send_parsing(self):
        args = main.parse_args([
            "wallet", "send",
            "0x1234567890123456789012345678901234567890", "100"
        ])
        self.assertEqual(args.command, "wallet")
        self.assertEqual(args.wallet_command, "send")
        self.assertEqual(args.to, "0x1234567890123456789012345678901234567890")
        self.assertEqual(args.amount, "100")

    def test_wallet_deploy_parsing(self):
        args = main.parse_args(["wallet", "deploy", "contract.bin"])
        self.assertEqual(args.command, "wallet")
        self.assertEqual(args.wallet_command, "deploy")
        self.assertEqual(args.contract, "contract.bin")

    def test_wallet_call_parsing(self):
        args = main.parse_args([
            "wallet", "call",
            "0x1234567890123456789012345678901234567890", "0xabcdef"
        ])
        self.assertEqual(args.command, "wallet")
        self.assertEqual(args.wallet_command, "call")
        self.assertEqual(args.address, "0x1234567890123456789012345678901234567890")
        self.assertEqual(args.calldata, "0xabcdef")

    def test_wallet_balance_parsing(self):
        args = main.parse_args(["wallet", "balance"])
        self.assertEqual(args.command, "wallet")
        self.assertEqual(args.wallet_command, "balance")
        self.assertIsNone(args.address)

    def test_wallet_balance_with_address(self):
        args = main.parse_args([
            "wallet", "balance",
            "0x1234567890123456789012345678901234567890"
        ])
        self.assertEqual(args.command, "wallet")
        self.assertEqual(args.wallet_command, "balance")
        self.assertEqual(args.address, "0x1234567890123456789012345678901234567890")

    def test_wallet_nonce_parsing(self):
        args = main.parse_args(["wallet", "nonce"])
        self.assertEqual(args.command, "wallet")
        self.assertEqual(args.wallet_command, "nonce")
        self.assertIsNone(args.address)

    def test_wallet_nonce_with_address(self):
        args = main.parse_args([
            "wallet", "nonce",
            "0x1234567890123456789012345678901234567890"
        ])
        self.assertEqual(args.command, "wallet")
        self.assertEqual(args.wallet_command, "nonce")
        self.assertEqual(args.address, "0x1234567890123456789012345678901234567890")


class TestKeystore(unittest.TestCase):
    def test_encrypt_decrypt_wallet(self):
        import keystore
        wallet = identity.Wallet.generate()
        pwd = b"testpassword123"
        enc = keystore.encrypt_wallet(wallet, pwd)
        decrypted = keystore.decrypt_wallet(enc, pwd)
        self.assertEqual(decrypted.public_key, wallet.public_key)
        self.assertEqual(decrypted.address, wallet.address)

    def test_wrong_password_fails(self):
        import keystore
        wallet = identity.Wallet.generate()
        enc = keystore.encrypt_wallet(wallet, b"correct")
        with self.assertRaises(ValueError):
            keystore.decrypt_wallet(enc, b"wrong")

    def test_tampered_ciphertext_fails(self):
        import keystore
        wallet = identity.Wallet.generate()
        enc = bytearray(keystore.encrypt_wallet(wallet, b"pwd"))
        enc[10] ^= 0xFF  # corrupt ciphertext
        with self.assertRaises(ValueError):
            keystore.decrypt_wallet(bytes(enc), b"pwd")

    def test_empty_password_rejected(self):
        import keystore
        wallet = identity.Wallet.generate()
        with self.assertRaises(ValueError):
            keystore.encrypt_wallet(wallet, b"")

    def test_identity_save_load_encrypted(self):
        import os
        import tempfile
        wallet = identity.Wallet.generate()
        pwd = b"testpassword123"
        with tempfile.NamedTemporaryFile(suffix=".pem.enc", delete=False) as f:
            path = f.name
        try:
            wallet.save_encrypted(path, pwd)
            loaded = identity.Wallet.load_encrypted(path, pwd)
            self.assertEqual(loaded.public_key, wallet.public_key)
            self.assertEqual(loaded.address, wallet.address)
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_identity_load_encrypted_wrong_password(self):
        import os
        import tempfile
        wallet = identity.Wallet.generate()
        with tempfile.NamedTemporaryFile(suffix=".pem.enc", delete=False) as f:
            path = f.name
        try:
            wallet.save_encrypted(path, b"correct")
            with self.assertRaises(ValueError):
                identity.Wallet.load_encrypted(path, b"wrong")
        finally:
            if os.path.exists(path):
                os.unlink(path)


class TestWalletCommands(unittest.TestCase):
    def setUp(self):
        db.close()
        self.tmp = tempfile.mkdtemp(prefix="dochacoin-test-")
        db.DB_PATH = self.tmp
        os.environ["DOCHACOIN_DB_PATH"] = self.tmp
        chain.blockchain.clear()
        chain.mempool.clear()
        chain.loadblockchain()
        chain.create_genesis()

    def tearDown(self):
        db.close()

    def test_wallet_send(self):
        import cli
        controller = node.NodeController(self.tmp, port=0, bootstrap_addrs=[], enable_mdns=False)
        controller.start(offline=True)
        try:
            # Mine a block to give the wallet some balance
            chain.mine_once(miner=controller.wallet.address)

            # Send transaction
            to_addr = "0x" + "11" * 20
            result = cli.cmd_wallet_send(controller, argparse.Namespace(to=to_addr, amount="1000"))
            self.assertEqual(result, 0)
            # Verify in mempool
            self.assertEqual(len(chain.mempool), 1)
            self.assertEqual(chain.mempool[0].amount, 1000)
            self.assertEqual(chain.mempool[0].receiver.hex(), "11" * 20)
        finally:
            controller.stop()

    def test_wallet_balance(self):
        import cli
        controller = node.NodeController(self.tmp, port=0, bootstrap_addrs=[], enable_mdns=False)
        controller.start(offline=True)
        try:
            # Mine a block to give the wallet some balance
            chain.mine_once(miner=controller.wallet.address)

            # Check balance (default: wallet address)
            import io
            import sys
            captured = io.StringIO()
            sys.stdout = captured
            result = cli.cmd_wallet_balance(controller, argparse.Namespace(address=None))
            sys.stdout = sys.__stdout__
            self.assertEqual(result, 0)
            output = captured.getvalue().strip()
            self.assertIn(str(chain.BLOCK_REWARD), output)

            # Check balance of another address
            other_addr = "0x" + "22" * 20
            captured = io.StringIO()
            sys.stdout = captured
            result = cli.cmd_wallet_balance(controller,
                                            argparse.Namespace(address=other_addr))
            sys.stdout = sys.__stdout__
            self.assertEqual(result, 0)
            output = captured.getvalue().strip()
            self.assertIn("0 nanodoch", output)
        finally:
            controller.stop()

    def test_wallet_nonce(self):
        import cli
        controller = node.NodeController(self.tmp, port=0, bootstrap_addrs=[], enable_mdns=False)
        controller.start(offline=True)
        try:
            # Mine a block to give the wallet some balance
            chain.mine_once(miner=controller.wallet.address)

            # Check nonce (default: wallet address) - should be 0 initially
            import io
            import sys
            captured = io.StringIO()
            sys.stdout = captured
            result = cli.cmd_wallet_nonce(controller, argparse.Namespace(address=None))
            sys.stdout = sys.__stdout__
            self.assertEqual(result, 0)
            output = captured.getvalue().strip()
            self.assertEqual(output, "0")

            # Add a tx to mempool
            controller.submit_transfer("11" * 20, 100)

            captured = io.StringIO()
            sys.stdout = captured
            result = cli.cmd_wallet_nonce(controller, argparse.Namespace(address=None))
            sys.stdout = sys.__stdout__
            self.assertEqual(result, 0)
            output = captured.getvalue().strip()
            self.assertEqual(output, "1")
        finally:
            controller.stop()


if __name__ == "__main__":
    unittest.main()
