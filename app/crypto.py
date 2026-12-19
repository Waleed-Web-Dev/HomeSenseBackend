import base64
import os
from typing import Optional
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from app.security import get_secrets

def _get_aes_key() -> bytes:
    """Loads the 32-byte AES-256 key from the secrets cache."""
    key_hex = get_secrets()["AES_MASTER_KEY"]
    key = bytes.fromhex(key_hex)
    if len(key) != 32:
        raise ValueError("AES_MASTER_KEY must be a 64-character hex string (32 bytes).")
    return key

def encrypt_field(plaintext: str, context: str = "") -> str:
    """Encrypts a UTF-8 string using AES-256-GCM with a random 12-byte nonce."""
    nonce = os.urandom(12)
    aad = context.encode("utf-8") if context else None
    ciphertext = AESGCM(_get_aes_key()).encrypt(nonce, plaintext.encode("utf-8"), aad)
    return base64.b64encode(nonce + ciphertext).decode("utf-8")


def decrypt_field(token: str, context: str = "") -> str:
    """Decrypts a Base64 AES-256-GCM token back to a UTF-8 string."""
    raw = base64.b64decode(token)
    nonce, ciphertext = raw[:12], raw[12:]
    aad = context.encode("utf-8") if context else None
    return AESGCM(_get_aes_key()).decrypt(nonce, ciphertext, aad).decode("utf-8")


def encrypt_gps(
    lat: Optional[float], lon: Optional[float], context: str = "gps"
) -> Optional[str]:
    """Encrypts a lat/lon pair as a single ciphertext string."""
    if lat is None or lon is None:
        return None
    return encrypt_field(f"{lat},{lon}", context=context)


def decrypt_gps(
    token: Optional[str], context: str = "gps"
) -> tuple[Optional[float], Optional[float]]:
    """Decrypts a stored GPS ciphertext back to (lat, lon)."""
    if not token:
        return (None, None)
    lat_str, lon_str = decrypt_field(token, context=context).split(",", 1)
    return (float(lat_str), float(lon_str))
