import base64
import hashlib
import hmac
import logging
import os
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from typing import Optional, Tuple
from urllib.parse import quote

import jwt
from pwdlib import PasswordHash
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from beanie import PydanticObjectId
from app.schemas.models import User
from functools import lru_cache
import hvac
from hvac.exceptions import VaultError
from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential
from azure.keyvault.secrets import SecretClient


logger = logging.getLogger("homesense.security")


SECRET_KEY = os.getenv("SECRET_KEY", "dev_secret_key")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", 1440))
MFA_CHALLENGE_EXPIRE_MINUTES = int(os.getenv("MFA_CHALLENGE_EXPIRE_MINUTES", 5))

# Brute-force protection
MAX_FAILED_LOGINS = int(os.getenv("MAX_FAILED_LOGINS", 5))
LOCKOUT_MINUTES = int(os.getenv("LOCKOUT_MINUTES", 15))

ROLE_USER = "user"
ROLE_ADMIN = "admin"
VALID_ROLES = {ROLE_USER, ROLE_ADMIN}

if SECRET_KEY == "dev_secret_key":
    logger.warning(
        "SECRET_KEY is using the insecure development default. "
        "Set a long random SECRET_KEY in your environment before deploying."
    )

# ---------------------------------------------------------------------------
# Password hashing: salted Argon2id (OWASP-recommended parameters)
# ---------------------------------------------------------------------------
# argon2-cffi's PasswordHasher (which pwdlib wraps) generates a fresh random
# 16-byte salt per hash and defaults to the Argon2id variant. We pass explicit
# cost parameters so the configuration is visible and auditable. If the
# installed pwdlib does not accept the keyword arguments we fall back to
# PasswordHash.recommended(), which is also Argon2id.
ARGON2_TIME_COST = int(os.getenv("ARGON2_TIME_COST", 3))
ARGON2_MEMORY_COST_KIB = int(os.getenv("ARGON2_MEMORY_COST_KIB", 65536))  # 64 MiB
ARGON2_PARALLELISM = int(os.getenv("ARGON2_PARALLELISM", 4))


def _build_password_hasher() -> PasswordHash:
    try:
        from pwdlib.hashers.argon2 import Argon2Hasher

        return PasswordHash(
            (
                Argon2Hasher(
                    time_cost=ARGON2_TIME_COST,
                    memory_cost=ARGON2_MEMORY_COST_KIB,
                    parallelism=ARGON2_PARALLELISM,
                ),
            )
        )
    except Exception as exc:  # pragma: no cover - defensive fallback
        logger.warning("Falling back to PasswordHash.recommended(): %s", exc)
        return PasswordHash.recommended()


password_hash = _build_password_hasher()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

# Pre-computed hash used to equalise timing when the e-mail does not exist
# (prevents user enumeration through response-time differences).
_DUMMY_HASH = password_hash.hash(secrets.token_urlsafe(16))


def get_password_hash(password: str) -> str:
    return password_hash.hash(password)


def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return password_hash.verify(plain_password, hashed_password)
    except Exception:
        return False


def verify_and_maybe_rehash(
    plain_password: str, hashed_password: Optional[str]
) -> Tuple[bool, Optional[str]]:
    """Verify a password and return (valid, new_hash_or_None).

    A new hash is returned when the stored hash uses weaker / older parameters
    than the current policy, so hashes migrate transparently at login.
    """
    if not hashed_password:
        password_hash.verify(plain_password, _DUMMY_HASH)  # constant-ish time
        return False, None
    try:
        valid, updated = password_hash.verify_and_update(plain_password, hashed_password)
        return bool(valid), updated
    except Exception:
        return False, None


def burn_dummy_verify(plain_password: str) -> None:
    """Spend the same time as a real verification (unknown e-mail path)."""
    try:
        password_hash.verify(plain_password, _DUMMY_HASH)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# JWT helpers
# ---------------------------------------------------------------------------
def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    to_encode.setdefault("typ", "access")
    now = datetime.now(timezone.utc)
    to_encode.update(
        {
            "exp": now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES),
            "iat": now,
            "jti": secrets.token_hex(8),
        }
    )
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def create_mfa_challenge_token(user_id: str) -> str:
    """Short-lived token proving the password step succeeded. Not usable as an API token."""
    now = datetime.now(timezone.utc)
    return jwt.encode(
        {
            "sub": user_id,
            "typ": "mfa",
            "iat": now,
            "exp": now + timedelta(minutes=MFA_CHALLENGE_EXPIRE_MINUTES),
        },
        SECRET_KEY,
        algorithm=ALGORITHM,
    )


def decode_mfa_challenge_token(token: str) -> str:
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="MFA challenge expired or invalid")
    if payload.get("typ") != "mfa" or not payload.get("sub"):
        raise HTTPException(status_code=401, detail="MFA challenge expired or invalid")
    return str(payload["sub"])


async def get_current_user(token: str = Depends(oauth2_scheme)) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        user_id: str = payload.get("sub")
        if user_id is None:
            raise credentials_exception
        # An MFA-challenge token must never work as an API credential.
        # (Tokens issued before this upgrade carry no "typ" and are still accepted.)
        if payload.get("typ", "access") != "access":
            raise credentials_exception
    except jwt.PyJWTError:
        raise credentials_exception

    try:
        user = await User.get(PydanticObjectId(user_id))
    except Exception:
        raise credentials_exception

    if user is None:
        raise credentials_exception
    return user


# ---------------------------------------------------------------------------
# RBAC
# ---------------------------------------------------------------------------
def require_roles(*allowed_roles: str):
    """FastAPI dependency factory: ``Depends(require_roles("admin"))``."""
    allowed = set(allowed_roles)

    async def _checker(current_user: User = Depends(get_current_user)) -> User:
        role = getattr(current_user, "role", ROLE_USER) or ROLE_USER
        if role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="You do not have permission to perform this action.",
            )
        return current_user

    return _checker


require_admin = require_roles(ROLE_ADMIN)


# ---------------------------------------------------------------------------
# TOTP (RFC 6238) - implemented with the standard library only
# ---------------------------------------------------------------------------
TOTP_DIGITS = 6
TOTP_PERIOD = 30
TOTP_ISSUER = os.getenv("TOTP_ISSUER", "HomeSense")


def generate_totp_secret() -> str:
    # 160-bit secret, base32 (the format authenticator apps expect)
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _hotp(secret_b32: str, counter: int) -> str:
    padded = secret_b32 + "=" * (-len(secret_b32) % 8)
    key = base64.b32decode(padded, casefold=True)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF) % (
        10**TOTP_DIGITS
    )
    return str(code).zfill(TOTP_DIGITS)


def verify_totp(
    secret_b32: str, code: str, last_used_step: Optional[int] = None, window: int = 1
) -> Optional[int]:
    """Return the matched time-step on success (else None).

    ``last_used_step`` blocks replay: a step that was already accepted (or an
    earlier one) is rejected.
    """
    code = (code or "").strip().replace(" ", "")
    if len(code) != TOTP_DIGITS or not code.isdigit():
        return None
    current = int(time.time() // TOTP_PERIOD)
    for step in range(current - window, current + window + 1):
        if last_used_step is not None and step <= last_used_step:
            continue
        if hmac.compare_digest(_hotp(secret_b32, step), code):
            return step
    return None


def build_otpauth_uri(secret_b32: str, account_email: str) -> str:
    label = quote(f"{TOTP_ISSUER}:{account_email}")
    return (
        f"otpauth://totp/{label}?secret={secret_b32}"
        f"&issuer={quote(TOTP_ISSUER)}&algorithm=SHA1&digits={TOTP_DIGITS}&period={TOTP_PERIOD}"
    )


# Encrypt the TOTP secret at rest (Fernet key derived from SECRET_KEY).
def _fernet():
    from cryptography.fernet import Fernet

    key = base64.urlsafe_b64encode(
        hashlib.sha256(("totp-at-rest|" + SECRET_KEY).encode()).digest()
    )
    return Fernet(key)


def encrypt_secret(plain: str) -> str:
    try:
        return "enc1:" + _fernet().encrypt(plain.encode()).decode()
    except ImportError:  # 'cryptography' not installed: degrade, don't crash
        logger.warning("cryptography not installed; TOTP secret stored unencrypted")
        return plain


def decrypt_secret(stored: str) -> str:
    if stored.startswith("enc1:"):
        return _fernet().decrypt(stored[5:].encode()).decode()
    return stored


# Backup (recovery) codes - stored only as SHA-256 digests, single use.
def generate_backup_codes(count: int = 8) -> Tuple[list, list]:
    plain = [
        f"{secrets.token_hex(2)}-{secrets.token_hex(2)}-{secrets.token_hex(2)}"
        for _ in range(count)
    ]
    return plain, [hash_backup_code(c) for c in plain]


def hash_backup_code(code: str) -> str:
    normalized = code.strip().lower().replace(" ", "")
    return hashlib.sha256(("backup|" + normalized).encode()).hexdigest()


# class SecretManager:
#     def __init__(self) -> None:
#         self.vault_addr = os.getenv("VAULT_ADDR", "http://127.0.0.1:8200")
#         self.vault_token = os.environ["VAULT_TOKEN"]
#         self.mount_point = os.getenv("VAULT_MOUNT_POINT", "secret")
#         self.secret_path = os.getenv("VAULT_SECRET_PATH", "aiProj")
#
#         self.client = hvac.Client(url=self.vault_addr, token=self.vault_token)
#
#     def get_backend_secrets(self) -> dict[str, str]:
#         try:
#             if not self.client.is_authenticated():
#                 raise RuntimeError("Vault authentication failed: invalid or expired VAULT_TOKEN.")
#
#             secret_response = self.client.secrets.kv.v2.read_secret_version(
#                 mount_point=self.mount_point,
#                 path=self.secret_path,
#             )
#             return secret_response["data"]["data"]
#         except VaultError as exc:
#             raise RuntimeError(f"Failed to retrieve secrets from Vault: {exc}") from exc
#
#
# @lru_cache(maxsize=1)
# def get_secrets() -> dict[str, str]:
#     """Fetch and cache backend secrets from HashiCorp Vault."""
#     return SecretManager().get_backend_secrets()
#
#
# def refresh_secrets() -> dict[str, str]:
#     """Clear the cached secrets and re-fetch from Vault (useful after key rotation)."""
#     get_secrets.cache_clear()
#     return get_secrets()


SECRET_NAMES = [
    "OWM-API-KEY",
    "MONGODB-URL",
    "SECRET-KEY",
    "AES-MASTER-KEY",
]

class SecretManager:
    def __init__(self) -> None:
        vault_name = os.getenv("AZURE_KEY_VAULT_NAME", "floratwin-kv-prod")
        self.vault_url = f"https://{vault_name}.vault.azure.net"
        self.credential = DefaultAzureCredential()
        self.client = SecretClient(vault_url=self.vault_url, credential=self.credential)

    def get_backend_secrets(self) -> dict[str, str]:
        try:
            secrets: dict[str, str] = {}
            for name in SECRET_NAMES:
                secret = self.client.get_secret(name)
                env_key = name.replace("-", "_")
                if secret.value is not None:
                    secrets[env_key] = secret.value
            return secrets
        except AzureError as exc:
            raise RuntimeError(f"Failed to retrieve secrets from Azure Key Vault: {exc}") from exc

@lru_cache(maxsize=1)
def get_secrets() -> dict[str, str]:
    """Fetch and cache backend secrets from Azure Key Vault."""
    """Fetch and cache backend secrets from HashiCorp Vault."""
    if not os.getenv("VAULT_TOKEN"):
        return {
            "MONGODB_URL": os.getenv("MONGODB_URL"),
            "DATABASE_NAME": os.getenv("DATABASE_NAME", "floratwin_db"),
            "OWM_API_KEY": os.getenv("OWM_API_KEY", ""),
            "SECRET_KEY": os.getenv("SECRET_KEY"),
            "ECDSA_PRIVATE_KEY_PEM": os.getenv("ECDSA_PRIVATE_KEY_PEM"),
        }
    return SecretManager().get_backend_secrets()

def refresh_secrets() -> dict[str, str]:
    """Clear the cached secrets and re-fetch from Azure Key Vault."""
    get_secrets.cache_clear()
    return get_secrets()
