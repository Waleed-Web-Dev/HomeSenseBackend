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
from azure.core.exceptions import AzureError
from azure.identity import DefaultAzureCredential
from azure.keyvault.secrets import SecretClient



SECRET_KEY = os.getenv("SECRET_KEY", "dev_secret_key")
ALGORITHM = os.getenv("ALGORITHM", "HS256")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES", 1440))

password_hash = PasswordHash.recommended()
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/login")

def get_password_hash(password: str) -> str:
    return password_hash.hash(password)

def verify_password(plain_password: str, hashed_password: str) -> bool:
    return password_hash.verify(plain_password, hashed_password)

def create_access_token(data: dict) -> str:
    to_encode = data.copy()
    expire = datetime.now(timezone.utc) + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
    to_encode.update({"exp": expire})
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)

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
    except jwt.PyJWTError:
        raise credentials_exception

    try:
        user = await User.get(PydanticObjectId(user_id))
    except Exception:
        raise credentials_exception

    if user is None:
        raise credentials_exception
    return user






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
    return SecretManager().get_backend_secrets()

def refresh_secrets() -> dict[str, str]:
    """Clear the cached secrets and re-fetch from Azure Key Vault."""
    get_secrets.cache_clear()
    return get_secrets()
