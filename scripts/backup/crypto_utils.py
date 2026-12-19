"""
Authenticated AES-256-GCM + SHA-256 cryptographic primitives for backups.

Wire format (version 1, chunked AEAD):
    magic:      4 bytes   b"HSBK"
    version:    1 byte    0x01
    key_mode:   1 byte    0x01 = raw 256-bit key, 0x02 = Scrypt passphrase KDF
    salt_len:   1 byte    0 (raw key) or 16 (Scrypt salt)
    salt:       salt_len bytes
    base_nonce: 12 bytes  (96-bit CSPRNG nonce base)
    chunks*:    uint32_be(ciphertext_len) || AES-256-GCM(chunk, nonce_i, AAD_i)

Where:
    nonce_i = base_nonce[0:4] || (int.from_bytes(base_nonce[4:12], "big") ^ i).to_bytes(8, "big")
    AAD_i   = header || i.to_bytes(8, "big") || (1 if is_final else 0).to_bytes(1, "big")

This guarantees:
- Confidentiality via AES-256-GCM
- Integrity/authenticity of every chunk AND header (no bit-flip, swap, reorder, or truncation)
- Flat ~4 MiB memory footprint even for multi-GB backups (uploads + ML weights)
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

MAGIC = b"HSBK"
FORMAT_VERSION = 1
KEY_MODE_RAW = 0x01
KEY_MODE_SCRYPT = 0x02
NONCE_LEN = 12
SALT_LEN = 16
CHUNK_SIZE = 4 * 1024 * 1024  # 4 MiB plaintext per AEAD chunk
TAG_LEN = 16


class BackupCryptoError(Exception):
    """Raised when encryption, decryption, key parsing, or integrity verification fails."""


def sha256_file(path: Path, chunk_size: int = 1024 * 1024) -> str:
    """Compute lowercase hex SHA-256 digest of a file using constant memory."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            block = handle.read(chunk_size)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


def verify_sha256(path: Path, expected_hex: str) -> bool:
    """Verify file SHA-256 digest using constant-time comparison."""
    actual = sha256_file(path)
    return hmac.compare_digest(actual.lower(), expected_hex.strip().lower())


def generate_raw_key_b64() -> str:
    """Generate a CSPRNG 256-bit key encoded as base64."""
    return base64.b64encode(os.urandom(32)).decode("ascii")


def parse_raw_key(raw_key_str: str) -> bytes:
    """Parse a 256-bit AES key from either 64-char hex or base64."""
    cleaned = raw_key_str.strip()
    if len(cleaned) == 64:
        try:
            key = bytes.fromhex(cleaned)
            if len(key) == 32:
                return key
        except ValueError:
            pass
    try:
        key = base64.b64decode(cleaned, validate=True)
    except Exception as exc:
        raise BackupCryptoError("BACKUP_ENCRYPTION_KEY must be a valid 32-byte base64 or 64-char hex string.") from exc
    if len(key) != 32:
        raise BackupCryptoError(f"AES-256 requires a 32-byte key; got {len(key)} bytes.")
    return key


def resolve_key_material(
    raw_key_override: Optional[str] = None,
    passphrase_override: Optional[str] = None,
    use_vault: bool = True,
) -> Tuple[int, bytes]:
    """
    Resolve backup encryption material without hardcoding secrets.
    Priority: explicit argument -> env vars -> HashiCorp Vault (when VAULT_TOKEN is set).
    """
    if raw_key_override:
        return KEY_MODE_RAW, parse_raw_key(raw_key_override)
    if passphrase_override:
        return KEY_MODE_SCRYPT, passphrase_override.encode("utf-8")

    env_raw = os.getenv("BACKUP_ENCRYPTION_KEY", "").strip()
    if env_raw:
        return KEY_MODE_RAW, parse_raw_key(env_raw)

    env_pass = os.getenv("BACKUP_ENCRYPTION_PASSPHRASE", "").strip()
    if env_pass:
        return KEY_MODE_SCRYPT, env_pass.encode("utf-8")

    if use_vault and os.getenv("VAULT_TOKEN"):
        try:
            from app.security import get_secrets

            secrets = get_secrets()
            vault_raw = (secrets.get("BACKUP_ENCRYPTION_KEY") or "").strip()
            if vault_raw:
                return KEY_MODE_RAW, parse_raw_key(vault_raw)
            vault_pass = (secrets.get("BACKUP_ENCRYPTION_PASSPHRASE") or "").strip()
            if vault_pass:
                return KEY_MODE_SCRYPT, vault_pass.encode("utf-8")
        except Exception as exc:
            raise BackupCryptoError(f"Failed to retrieve backup key from Vault: {exc}") from exc

    raise BackupCryptoError(
        "No backup encryption key found. Set BACKUP_ENCRYPTION_KEY (32-byte base64/hex), "
        "BACKUP_ENCRYPTION_PASSPHRASE, or store BACKUP_ENCRYPTION_KEY in Vault."
    )


def _derive_scrypt_key(passphrase: bytes, salt: bytes) -> bytes:
    kdf = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1)
    return kdf.derive(passphrase)


def _chunk_nonce(base_nonce: bytes, index: int) -> bytes:
    counter = int.from_bytes(base_nonce[4:], "big") ^ index
    return base_nonce[:4] + counter.to_bytes(8, "big")


def _chunk_aad(header: bytes, index: int, is_final: bool) -> bytes:
    return header + index.to_bytes(8, "big") + (b"\x01" if is_final else b"\x00")


def encrypt_file(
    src_path: Path,
    dst_path: Path,
    key_mode: int,
    key_material: bytes,
    chunk_size: int = CHUNK_SIZE,
) -> Dict[str, Any]:
    """Encrypt `src_path` to `dst_path` atomically using chunked AES-256-GCM."""
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")

    if key_mode == KEY_MODE_RAW:
        if len(key_material) != 32:
            raise BackupCryptoError("AES-256 raw key must be 32 bytes.")
        salt = b""
        aes_key = key_material
    elif key_mode == KEY_MODE_SCRYPT:
        salt = os.urandom(SALT_LEN)
        aes_key = _derive_scrypt_key(key_material, salt)
    else:
        raise BackupCryptoError(f"Unsupported key mode: {key_mode}")

    base_nonce = os.urandom(NONCE_LEN)
    header = MAGIC + bytes([FORMAT_VERSION, key_mode, len(salt)]) + salt + base_nonce
    aesgcm = AESGCM(aes_key)

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_path.with_suffix(dst_path.suffix + ".tmp")

    chunk_count = 0
    try:
        with src_path.open("rb") as fin, tmp_path.open("wb") as fout:
            fout.write(header)
            # Read one chunk ahead so we can authenticate the exact final chunk flag
            current = fin.read(chunk_size)
            while True:
                nxt = fin.read(chunk_size)
                is_final = len(nxt) == 0
                nonce = _chunk_nonce(base_nonce, chunk_count)
                aad = _chunk_aad(header, chunk_count, is_final)
                ciphertext = aesgcm.encrypt(nonce, current, aad)
                fout.write(struct.pack(">I", len(ciphertext)))
                fout.write(ciphertext)
                chunk_count += 1
                if is_final:
                    break
                current = nxt
            fout.flush()
            os.fsync(fout.fileno())
        os.replace(tmp_path, dst_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    return {
        "cipher": "AES-256-GCM",
        "format_version": FORMAT_VERSION,
        "key_mode": "raw-256" if key_mode == KEY_MODE_RAW else "scrypt-aes256",
        "chunk_size": chunk_size,
        "chunk_count": chunk_count,
        "encrypted_size_bytes": dst_path.stat().st_size,
        "encrypted_sha256": sha256_file(dst_path),
    }


def decrypt_file(
    src_path: Path,
    dst_path: Path,
    key_mode_hint: Optional[int],
    key_material: bytes,
) -> Dict[str, Any]:
    """Decrypt and authenticate chunked AES-256-GCM backup file atomically."""
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dst_path.with_suffix(dst_path.suffix + ".tmp")

    chunk_count = 0
    try:
        with src_path.open("rb") as fin:
            prefix = fin.read(7)
            if len(prefix) != 7 or prefix[:4] != MAGIC:
                raise BackupCryptoError("Invalid backup header magic bytes.")
            version, file_key_mode, salt_len = prefix[4], prefix[5], prefix[6]
            if version != FORMAT_VERSION:
                raise BackupCryptoError(f"Unsupported backup format version: {version}")
            if key_mode_hint is not None and file_key_mode != key_mode_hint:
                raise BackupCryptoError("Encryption key mode does not match backup header.")

            salt = fin.read(salt_len)
            if len(salt) != salt_len:
                raise BackupCryptoError("Truncated backup header salt.")
            base_nonce = fin.read(NONCE_LEN)
            if len(base_nonce) != NONCE_LEN:
                raise BackupCryptoError("Truncated backup header nonce.")

            header = prefix + salt + base_nonce
            if file_key_mode == KEY_MODE_RAW:
                if len(key_material) != 32:
                    raise BackupCryptoError("AES-256 raw key must be 32 bytes.")
                aes_key = key_material
            elif file_key_mode == KEY_MODE_SCRYPT:
                if salt_len != SALT_LEN:
                    raise BackupCryptoError("Invalid Scrypt salt length in backup header.")
                aes_key = _derive_scrypt_key(key_material, salt)
            else:
                raise BackupCryptoError(f"Unsupported key mode in header: {file_key_mode}")

            aesgcm = AESGCM(aes_key)
            with tmp_path.open("wb") as fout:
                len_buf = fin.read(4)
                if not len_buf:
                    raise BackupCryptoError("Backup contains zero encrypted chunks.")

                while len_buf:
                    if len(len_buf) != 4:
                        raise BackupCryptoError("Truncated chunk length prefix.")
                    (ct_len,) = struct.unpack(">I", len_buf)
                    if ct_len < TAG_LEN:
                        raise BackupCryptoError("Corrupted encrypted chunk length.")
                    ciphertext = fin.read(ct_len)
                    if len(ciphertext) != ct_len:
                        raise BackupCryptoError("Truncated encrypted chunk payload.")

                    next_len_buf = fin.read(4)
                    is_final = len(next_len_buf) == 0
                    nonce = _chunk_nonce(base_nonce, chunk_count)
                    aad = _chunk_aad(header, chunk_count, is_final)
                    try:
                        plaintext = aesgcm.decrypt(nonce, ciphertext, aad)
                    except InvalidTag as exc:
                        raise BackupCryptoError(
                            "AES-256-GCM authentication failed: wrong key, tampering, or corruption detected."
                        ) from exc

                    fout.write(plaintext)
                    chunk_count += 1
                    len_buf = next_len_buf

                fout.flush()
                os.fsync(fout.fileno())
        os.replace(tmp_path, dst_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise

    return {
        "chunk_count": chunk_count,
        "decrypted_size_bytes": dst_path.stat().st_size,
        "decrypted_sha256": sha256_file(dst_path),
    }


def sign_manifest(manifest: Dict[str, Any], signing_key: bytes) -> str:
    """Compute HMAC-SHA256 signature over canonical JSON manifest (excluding signature field)."""
    canonical = {k: v for k, v in manifest.items() if k != "manifest_hmac_sha256"}
    payload = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hmac.new(signing_key, payload, hashlib.sha256).hexdigest()


def verify_manifest_signature(manifest: Dict[str, Any], signing_key: bytes) -> bool:
    provided = manifest.get("manifest_hmac_sha256")
    if not isinstance(provided, str) or not provided:
        return False
    expected = sign_manifest(manifest, signing_key)
    return hmac.compare_digest(provided.lower(), expected.lower())


def write_json_atomic(path: Path, data: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp_path, path)
