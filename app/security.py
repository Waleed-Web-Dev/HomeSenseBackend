import os
from datetime import datetime, timedelta, timezone
import jwt
from pwdlib import PasswordHash
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from beanie import PydanticObjectId
from app.schemas.models import User
from functools import lru_cache
import hvac
from hvac.exceptions import VaultError
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, InvalidHashError
from typing import Optional

SECRET_KEY = os.getenv("SECRET_KEY", "dev_secret_key")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", 1440))

ph = PasswordHasher(
    time_cost=3,        # Number of iterations
    memory_cost=65536,  # 64 MB RAM per hash
    parallelism=4,      # Number of parallel threads
    hash_len=32,
    salt_len=16,        # Automatic unique random salt per password
)
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

def get_password_hash(password: str) -> str:
    return ph.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    try:
        return ph.verify(hashed_password, plain_password)
    except (VerifyMismatchError, InvalidHashError):
        return False

def needs_rehash(hashed_password: str) -> bool:
    return ph.check_needs_rehash(hashed_password)


def _get_jwt_secret() -> str:
    # Pulls from Vault instead of falling back to "dev_secret_key"
    return get_secrets().get("JWT_SECRET_KEY", SECRET_KEY)

def create_access_token(
    data: dict,
    expires_delta: Optional[timedelta] = None,
) -> str:
    to_encode = data.copy()
    if "scope" not in to_encode:
        to_encode["scope"] = "access"
    expire = datetime.now(timezone.utc) + (
        expires_delta or timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    )
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, _get_jwt_secret(), algorithm=ALGORITHM)

def decode_token(token: str) -> Optional[dict]:
    try:
        return jwt.decode(token, _get_jwt_secret(), algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        return None

async def get_current_user(token: str = Depends(oauth2_scheme)) -> User:
    credentials_exception = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Could not validate credentials",
        headers={"WWW-Authenticate": "Bearer"},
    )
    payload = decode_token(token)
    if payload is None:
        raise credentials_exception

    # Block temporary MFA-pending tokens from accessing protected endpoints
    if payload.get("scope") != "access":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="MFA verification required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user_id: str = payload.get("sub")
    if user_id is None:
        raise credentials_exception

    try:
        user = await User.get(PydanticObjectId(user_id))
    except Exception:
        raise credentials_exception

    if user is None:
        raise credentials_exception
    return user




class SecretManager:
    def __init__(self) -> None:
        self.vault_addr = os.getenv("VAULT_ADDR", "http://127.0.0.1:8200")
        self.vault_token = os.environ["VAULT_TOKEN"]
        self.mount_point = os.getenv("VAULT_MOUNT_POINT", "secret")
        self.secret_path = os.getenv("VAULT_SECRET_PATH", "aiProj")

        self.client = hvac.Client(url=self.vault_addr, token=self.vault_token)

    def get_backend_secrets(self) -> dict[str, str]:
        try:
            if not self.client.is_authenticated():
                raise RuntimeError("Vault authentication failed: invalid or expired VAULT_TOKEN.")

            secret_response = self.client.secrets.kv.v2.read_secret_version(
                mount_point=self.mount_point,
                path=self.secret_path,
            )
            return secret_response["data"]["data"]
        except VaultError as exc:
            raise RuntimeError(f"Failed to retrieve secrets from Vault: {exc}") from exc


@lru_cache(maxsize=1)
def get_secrets() -> dict[str, str]:
    """Fetch and cache backend secrets from HashiCorp Vault."""
    return SecretManager().get_backend_secrets()


def refresh_secrets() -> dict[str, str]:
    """Clear the cached secrets and re-fetch from Vault (useful after key rotation)."""
    get_secrets.cache_clear()
    return get_secrets()
