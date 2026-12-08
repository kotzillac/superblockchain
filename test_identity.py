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


class TestKeystore(unittest.TestCase):
    def test_keystore_encrypt_decrypt(self):
        """Test keystore encryption and decryption."""
        tmp = tempfile.mkdtemp(prefix="keystore-")
        path = os.path.join(tmp, "wallet.pem.enc")
        test_password = b"test-password-123"

        # Create wallet and save as keystore
        w = identity.Wallet.generate()
        w.save_encrypted(path, test_password)

        # Load from keystore
        w2 = identity.Wallet.load_encrypted(path, test_password)
        self.assertEqual(w2.address, w.address)
        self.assertEqual(w2.public_key, w.public_key)

        # Verify signing still works
        sig = w2.sign(b"test")
        self.assertTrue(identity.verify(w2.public_key, b"test", sig))

    def test_keystore_wrong_password(self):
        """Wrong password should fail to decrypt."""
        tmp = tempfile.mkdtemp(prefix="keystore-")
        path = os.path.join(tmp, "wallet.pem.enc")

        w = identity.Wallet.generate()
        w.save_encrypted(path, b"correct-password")

        with self.assertRaises(ValueError):
            identity.Wallet.load_encrypted(path, b"wrong-password")

    def test_keystore_change_password(self):
        """Test changing keystore password."""
        tmp = tempfile.mkdtemp(prefix="keystore-")
        path = os.path.join(tmp, "wallet.pem.enc")

        w = identity.Wallet.generate()
        w.save_encrypted(path, b"old-password")

        # Load with old password, save with new
        w2 = identity.Wallet.load_encrypted(path, b"old-password")
        w2.save_encrypted(path, b"new-password")

        # Old password should fail
        with self.assertRaises(ValueError):
            identity.Wallet.load_encrypted(path, b"old-password")

        # New password should work
        w3 = identity.Wallet.load_encrypted(path, b"new-password")
        self.assertEqual(w3.address, w.address)

    def test_keystore_version(self):
        """Keystore should have correct version byte."""
        tmp = tempfile.mkdtemp(prefix="keystore-")
        path = os.path.join(tmp, "wallet.pem.enc")

        w = identity.Wallet.generate()
        w.save_encrypted(path, b"password")

        with open(path, "rb") as f:
            data = f.read()

        self.assertEqual(data[0], 1)  # FORMAT_VERSION from keystore


if __name__ == "__main__":
    unittest.main()
