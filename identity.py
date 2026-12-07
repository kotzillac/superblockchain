# SPDX-License-Identifier: GPL-3.0-or-later

"""Ed25519 identities for Dochacoin.

A ``Wallet`` is a private key plus the public key and the 20-byte chain
address derived from it.  Transactions are signed with the private key and
verified against the address alone, so holding the keys is the only way to
spend from an address.

Address derivation::

    address = BLAKE3(b"dochacoin:address:" + public_key)[:20]
"""

from __future__ import annotations

import contextlib
import os
import secrets
from dataclasses import dataclass

import blake3
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

ADDRESS_PREFIX = b"dochacoin:address:"


def address_from_pubkey(public_key: bytes) -> bytes:
    """20-byte chain address derived from a 32-byte ed25519 public key."""
    return blake3.blake3(ADDRESS_PREFIX + bytes(public_key)).digest()[:20]


def verify(public_key: bytes, message: bytes, signature: bytes) -> bool:
    """True when ``signature`` is a valid ed25519 signature of ``message``.

    Any malformed input (wrong key length, corrupted signature) is a
    verification failure, not an exception.
    """
    try:
        key = Ed25519PublicKey.from_public_bytes(bytes(public_key))
        key.verify(bytes(signature), bytes(message))
    except Exception:
        return False
    return True


def _restrict_windows_acl(path: str) -> None:
    """Best-effort owner-only ACL for the wallet file on Windows.

    ``icacls`` is present on every supported Windows version; a failure here
    must not make wallet creation fail, so it is swallowed.
    """
    with contextlib.suppress(Exception):  # the ACL is best-effort by design
        import subprocess

        user = os.environ.get("USERNAME")
        if not user:
            return
        # Fixed executable and argument list: no shell, no untrusted input.
        subprocess.run(  # noqa: S603
            ["icacls", path, "/inheritance:r", "/grant:r", f"{user}:F"],  # noqa: S607
            check=False,
            capture_output=True,
            timeout=10,
        )


@dataclass
class Wallet:
    public_key: bytes
    address: bytes
    _private_key: Ed25519PrivateKey

    @classmethod
    def generate(cls) -> Wallet:
        private = Ed25519PrivateKey.generate()
        public = private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return cls(public_key=public, address=address_from_pubkey(public),
                   _private_key=private)

    def sign(self, message: bytes) -> bytes:
        return self._private_key.sign(bytes(message))

    def save(self, path: str) -> None:
        pem = self._private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
        directory = os.path.dirname(os.path.abspath(path)) or "."
        os.makedirs(directory, exist_ok=True)
        # Create with 0o600 from the start (no chmod window) and never follow a
        # symlink planted at the wallet path.
        flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
        flags |= getattr(os, "O_BINARY", 0)
        fd = os.open(path, flags, 0o600)
        try:
            if hasattr(os, "fchmod"):
                os.fchmod(fd, 0o600)
            handle = os.fdopen(fd, "wb")
            fd = -1
            with handle as fh:
                fh.write(pem)
        finally:
            if fd >= 0:
                os.close(fd)
        if os.name == "nt":
            _restrict_windows_acl(path)

    @classmethod
    def load(cls, path: str) -> Wallet:
        """Load the wallet at ``path``; create and persist one if absent."""
        if not os.path.exists(path):
            wallet = cls.generate()
            wallet.save(path)
            return wallet
        with open(path, "rb") as fh:
            loaded = serialization.load_pem_private_key(fh.read(), password=None)
        if not isinstance(loaded, Ed25519PrivateKey):
            raise ValueError(f"{path}: not an ed25519 private key")
        private = loaded
        public = private.public_key().public_bytes(
            encoding=serialization.Encoding.Raw,
            format=serialization.PublicFormat.Raw,
        )
        return cls(public_key=public, address=address_from_pubkey(public),
                   _private_key=private)

    # Encrypted keystore methods (delegate to keystore module)
    def save_encrypted(self, path: str, password: bytes) -> None:
        """Save wallet as encrypted keystore using AES-256-GCM + Argon2id."""
        from keystore import save_encrypted_wallet
        save_encrypted_wallet(self, path, password)

    @classmethod
    def load_encrypted(cls, path: str, password: bytes) -> Wallet:
        """Load wallet from encrypted keystore."""
        from keystore import load_encrypted_wallet
        return load_encrypted_wallet(path, password)
