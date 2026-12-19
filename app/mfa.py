import base64
import os
import pyotp
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from app.core.secrets import get_secrets


def _get_aes_key() -> bytes:
    return bytes.fromhex(get_secrets()["AES_MASTER_KEY"])


def encrypt_mfa_secret(secret: str) -> str:
    aesgcm = AESGCM(_get_aes_key())
    nonce = os.urandom(12)
    ciphertext = aesgcm.encrypt(nonce, secret.encode("utf-8"), None)
    return base64.b64encode(nonce + ciphertext).decode("utf-8")


def decrypt_mfa_secret(encrypted_secret: str) -> str:
    raw = base64.b64decode(encrypted_secret)
    nonce, ciphertext = raw[:12], raw[12:]
    aesgcm = AESGCM(_get_aes_key())
    return aesgcm.decrypt(nonce, ciphertext, None).decode("utf-8")


def generate_mfa_secret() -> str:
    return pyotp.random_base32()


def get_provisioning_uri(secret: str, user_email: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(
        name=user_email,
        issuer_name="FloraTwin",
    )


def verify_totp_code(encrypted_secret: str, code: str) -> bool:
    secret = decrypt_mfa_secret(encrypted_secret)
    totp = pyotp.TOTP(secret)
    # valid_window=1 allows ±30s clock drift between phone and server
    return totp.verify(code.strip(), valid_window=1)