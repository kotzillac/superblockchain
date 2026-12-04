# SPDX-License-Identifier: GPL-3.0-or-later
import os
import tempfile
import unittest

import identity


class TestWallet(unittest.TestCase):
    def test_create_save_load_roundtrip(self):
        tmp = tempfile.mkdtemp(prefix="wallet-")
        path = os.path.join(tmp, "wallet.pem")
        w = identity.Wallet.load(path)
        self.assertEqual(len(w.public_key), 32)
        self.assertEqual(len(w.address), 20)
        self.assertTrue(os.path.exists(path))
        w2 = identity.Wallet.load(path)
        self.assertEqual(w2.address, w.address)

    def test_address_derivation(self):
        w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
        self.assertEqual(identity.address_from_pubkey(w.public_key), w.address)

    def test_sign_and_verify(self):
        w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
        sig = w.sign(b"payload")
        self.assertEqual(len(sig), 64)
        self.assertTrue(identity.verify(w.public_key, b"payload", sig))
        self.assertFalse(identity.verify(w.public_key, b"payload!", sig))

    def test_verify_rejects_garbage(self):
        w = identity.Wallet.load(os.path.join(tempfile.mkdtemp(), "w.pem"))
        self.assertFalse(identity.verify(b"\x00" * 5, b"x", b"\x01" * 64))
        self.assertFalse(identity.verify(w.public_key, b"x", b"\x01" * 64))


if __name__ == "__main__":
    unittest.main()
