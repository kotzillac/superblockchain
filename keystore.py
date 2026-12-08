# SPDX-License-Identifier: GPL-3.0-or-later

"""Encrypted wallet keystore using AES-256-GCM + Argon2id."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from identity import Wallet

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

# Argon2id parameters
ARGON2_MEMORY = 64 * 1024  # 64 MB in KiB (cryptography uses KiB)
ARGON2_ITERATIONS = 3
ARGON2_PARALLELISM = 4
ARGON2_SALT_SIZE = 16
AES_KEY_SIZE = 32  # 256 bits
AES_NONCE_SIZE = 12  # 96 bits
AES_TAG_SIZE = 16  # 128 bits
FORMAT_VERSION = 1

_password_cache: bytes | None = None


def get_password() -> bytes:
    """Get wallet password from env var or interactive prompt, with caching."""
    global _password_cache
    if _password_cache is not None:
        return _password_cache

    # Check environment variable first
    env_pwd = os.environ.get("DOCHACOIN_PASSWORD")
    if env_pwd:
        _password_cache = env_pwd.encode()
        return _password_cache

    # Interactive prompt
    import getpass
    pwd = getpass.getpass("Wallet password: ")
    if not pwd:
        raise ValueError("Empty password not allowed")
    _password_cache = pwd.encode()
    return _password_cache


def clear_password_cache() -> None:
    """Clear the cached password."""
    global _password_cache
    _password_cache = None


def derive_key(password: bytes, salt: bytes) -> bytes:
    """Derive AES-256 key from password using Argon2id."""
    kdf = Argon2id(
        salt=salt,
        length=AES_KEY_SIZE,
        iterations=ARGON2_ITERATIONS,
        lanes=ARGON2_PARALLELISM,
        memory_cost=ARGON2_MEMORY,
    )
    return kdf.derive(password)


def encrypt_wallet(wallet: Wallet, password: bytes) -> bytes:
    """Encrypt wallet private key with AES-256-GCM.

    Format: version(1) | salt(16) | nonce(12) | ciphertext | tag(16)
    """
    if not password:
        raise ValueError("Empty password not allowed")

    # Serialize wallet private key to PKCS8 PEM
    from cryptography.hazmat.primitives import serialization
    pem = wallet._private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )

    # Generate salt and derive key
    salt = os.urandom(ARGON2_SALT_SIZE)
    key = derive_key(password, salt)

    # Generate nonce and encrypt
    nonce = os.urandom(AES_NONCE_SIZE)
    aesgcm = AESGCM(key)
    ciphertext = aesgcm.encrypt(nonce, pem, None)

    # Format: version | salt | nonce | ciphertext
    # ciphertext includes the tag at the end (AESGCM returns ciphertext+tag)
    return bytes([FORMAT_VERSION]) + salt + nonce + ciphertext


def decrypt_wallet(data: bytes, password: bytes) -> Wallet:
    """Decrypt wallet private key from encrypted data."""
    if not password:
        raise ValueError("Empty password not allowed")

    if len(data) < 1 + ARGON2_SALT_SIZE + AES_NONCE_SIZE + AES_TAG_SIZE:
        raise ValueError("Invalid encrypted wallet format")

    version = data[0]
    if version != FORMAT_VERSION:
        raise ValueError(f"Unsupported wallet format version: {version}")

    offset = 1
    salt = data[offset:offset + ARGON2_SALT_SIZE]
    offset += ARGON2_SALT_SIZE
    nonce = data[offset:offset + AES_NONCE_SIZE]
    offset += AES_NONCE_SIZE
    ciphertext = data[offset:]

    # Derive key and decrypt
    key = derive_key(password, salt)
    aesgcm = AESGCM(key)
    try:
        pem = aesgcm.decrypt(nonce, ciphertext, None)
    except Exception as e:
        raise ValueError("Decryption failed: wrong password or corrupted data") from e

    # Load private key from PEM
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    try:
        private_key = serialization.load_pem_private_key(pem, password=None)
    except Exception as e:
        raise ValueError("Failed to load private key from decrypted data") from e

    if not isinstance(private_key, Ed25519PrivateKey):
        raise ValueError("Decrypted key is not an Ed25519 private key")

    # Reconstruct wallet
    from identity import Wallet, address_from_pubkey
    public = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )
    return Wallet(public_key=public, address=address_from_pubkey(public), _private_key=private_key)


def save_encrypted_wallet(wallet: Wallet, path: str, password: bytes) -> None:
    """Save encrypted wallet to file."""
    enc = encrypt_wallet(wallet, password)
    # Write with restricted permissions
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)
        handle = os.fdopen(fd, "wb")
        fd = -1
        with handle as fh:
            fh.write(enc)
    finally:
        if fd >= 0:
            os.close(fd)
    if os.name == "nt":
        from identity import _restrict_windows_acl
        _restrict_windows_acl(path)


def load_encrypted_wallet(path: str, password: bytes) -> Wallet:
    """Load encrypted wallet from file."""
    with open(path, "rb") as fh:
        data = fh.read()
    return decrypt_wallet(data, password)

