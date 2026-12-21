"""
Tier 2 Application-Level Per-User / Per-IP Rate Limiting Middleware.

Complements Tier 1 Nginx edge limits (`limit_req_zone` / `limit_conn_zone`) with:
- Authenticated per-user quotas keyed on verified JWT `sub` claims
- Safe per-IP fallback for unauthenticated routes and invalid/forged tokens
- Strict protection for heavy endpoints (image inference & raycasting)
- Per-user and global concurrency guards on heavy compute routes
- Sliding-window rate limiting with bounded in-memory pruning (plus optional Redis)
- Trusted-proxy-aware `X-Forwarded-For` extraction (resistant to header spoofing)
- Structured JSON security logging for monitoring / SIEM ingestion
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import math
import os
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable, Deque, Dict, List, Optional, Protocol, Sequence, Set, Tuple

import jwt
from fastapi import Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp

logger = logging.getLogger("homesense.security.ratelimit")

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


@dataclass(frozen=True)
class RateLimitRule:
    """Rate limit and optional concurrency rule for a route tier."""

    name: str
    limit: int
    window_seconds: int
    path_prefixes: Tuple[str, ...] = ()
    exact_paths: Tuple[str, ...] = ()
    methods: Optional[Tuple[str, ...]] = None
    prefer_ip: bool = False
    max_concurrent_per_key: Optional[int] = None
    max_global_concurrent: Optional[int] = None

    def matches(self, method: str, path: str) -> bool:
        if self.methods and method.upper() not in self.methods:
            return False
        if path in self.exact_paths:
            return True
        return any(path == prefix or path.startswith(prefix.rstrip("/") + "/") for prefix in self.path_prefixes)


@dataclass
class RateLimitDecision:
    allowed: bool
    limit: int
    remaining: int
    reset_epoch: int
    retry_after: int
    reason: str = "ok"


@dataclass
class RateLimitConfig:
    """Configuration for Tier 2 rate limiting middleware."""

    enabled: bool = True
    rules: List[RateLimitRule] = field(default_factory=list)
    default_rule: RateLimitRule = field(
        default_factory=lambda: RateLimitRule(name="general", limit=60, window_seconds=60)
    )
    exempt_paths: Set[str] = field(
        default_factory=lambda: {"/", "/health", "/docs", "/redoc", "/openapi.json"}
    )
    trust_proxy_headers: bool = False
    trusted_proxy_cidrs: Tuple[IPNetwork, ...] = field(
        default_factory=lambda: (
            ipaddress.ip_network("127.0.0.0/8"),
            ipaddress.ip_network("::1/128"),
            ipaddress.ip_network("10.0.0.0/8"),
            ipaddress.ip_network("172.16.0.0/12"),
            ipaddress.ip_network("192.168.0.0/16"),
        )
    )
    secret_key: Optional[str] = None
    algorithm: Optional[str] = None
    redis_url: Optional[str] = None
    fail_closed: bool = False
    max_buckets: int = 50_000
    prune_interval_seconds: int = 60

    def resolve_rule(self, method: str, path: str) -> RateLimitRule:
        for rule in self.rules:
            if rule.matches(method, path):
                return rule
        return self.default_rule


def _env_int(name: str, default: int, minimum: int = 1) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("Invalid integer for %s=%r; using default %d", name, raw, default)
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_cidrs(raw: str) -> Tuple[IPNetwork, ...]:
    networks: List[IPNetwork] = []
    for item in raw.split(","):
        token = item.strip()
        if not token:
            continue
        try:
            networks.append(ipaddress.ip_network(token, strict=False))
        except ValueError:
            logger.warning("Ignoring invalid CIDR in TRUSTED_PROXY_CIDRS: %r", token)
    return tuple(networks)


def build_default_rate_limit_config() -> RateLimitConfig:
    """Build production-aligned default Tier 2 rate limits from environment variables."""
    default_cidrs = "127.0.0.0/8,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16"
    raw_cidrs = os.getenv("TRUSTED_PROXY_CIDRS", default_cidrs)

    rules = [
        # Strict anti-brute-force protection for authentication endpoints
        RateLimitRule(
            name="auth",
            limit=_env_int("RL_AUTH_LIMIT", 5),
            window_seconds=_env_int("RL_AUTH_WINDOW_SECONDS", 60),
            exact_paths=("/auth/login", "/auth/signup"),
            methods=("POST",),
            prefer_ip=True,
        ),
        # Heavy ML image inference endpoints (species identification & disease diagnosis)
        RateLimitRule(
            name="inference",
            limit=_env_int("RL_INFERENCE_LIMIT", 10),
            window_seconds=_env_int("RL_INFERENCE_WINDOW_SECONDS", 60),
            exact_paths=("/plants/upload-identify", "/plants/diagnose"),
            path_prefixes=("/plants/upload-identify", "/plants/diagnose"),
            methods=("POST",),
            max_concurrent_per_key=_env_int("RL_INFERENCE_MAX_CONCURRENT_USER", 2),
            max_global_concurrent=_env_int("RL_INFERENCE_MAX_CONCURRENT_GLOBAL", 6),
        ),
        # Heavy spatial/lighting raycasting endpoints (covers current & future mounted paths)
        RateLimitRule(
            name="raycast",
            limit=_env_int("RL_RAYCAST_LIMIT", 6),
            window_seconds=_env_int("RL_RAYCAST_WINDOW_SECONDS", 60),
            path_prefixes=(
                "/raycast",
                "/plants/raycast",
                "/lighting/raycast",
                "/spatial/raycast",
            ),
            max_concurrent_per_key=_env_int("RL_RAYCAST_MAX_CONCURRENT_USER", 1),
            max_global_concurrent=_env_int("RL_RAYCAST_MAX_CONCURRENT_GLOBAL", 4),
        ),
        # Manual weather relocation sweep trigger
        RateLimitRule(
            name="notifications_test",
            limit=_env_int("RL_NOTIFICATIONS_TEST_LIMIT", 5),
            window_seconds=_env_int("RL_NOTIFICATIONS_TEST_WINDOW_SECONDS", 60),
            exact_paths=("/notifications/test-weather-relocation",),
            methods=("POST",),
        ),
        # External OpenWeatherMap proxy endpoints (protect upstream quota)
        RateLimitRule(
            name="weather",
            limit=_env_int("RL_WEATHER_LIMIT", 20),
            window_seconds=_env_int("RL_WEATHER_WINDOW_SECONDS", 60),
            path_prefixes=("/weather",),
        ),
    ]

    default_rule = RateLimitRule(
        name="general",
        limit=_env_int("RL_GENERAL_LIMIT", 60),
        window_seconds=_env_int("RL_GENERAL_WINDOW_SECONDS", 60),
    )

    return RateLimitConfig(
        enabled=_env_bool("RATE_LIMIT_ENABLED", True),
        rules=rules,
        default_rule=default_rule,
        trust_proxy_headers=_env_bool("TRUST_PROXY_HEADERS", False),
        trusted_proxy_cidrs=_parse_cidrs(raw_cidrs),
        redis_url=os.getenv("REDIS_URL") or None,
        fail_closed=_env_bool("RATE_LIMIT_FAIL_CLOSED", False),
        max_buckets=_env_int("RL_MAX_BUCKETS", 50_000, minimum=100),
        prune_interval_seconds=_env_int("RL_PRUNE_INTERVAL_SECONDS", 60, minimum=5),
    )


class RateLimitStore(Protocol):
    async def check_and_record(
        self, key: str, limit: int, window_seconds: int, now: Optional[float] = None
    ) -> RateLimitDecision: ...


class InMemoryRateLimitStore:
    """Thread/async-safe sliding-window store with bounded memory pruning."""

    def __init__(
        self,
        max_buckets: int = 50_000,
        prune_interval_seconds: int = 60,
        time_fn: Callable[[], float] = time.time,
    ) -> None:
        self._buckets: Dict[str, Tuple[Deque[float], int]] = {}
        self._lock = asyncio.Lock()
        self._max_buckets = max_buckets
        self._prune_interval = prune_interval_seconds
        self._last_prune = time_fn()
        self._time_fn = time_fn

    @property
    def bucket_count(self) -> int:
        return len(self._buckets)

    def _prune_locked(self, now: float) -> None:
        expired_keys: List[str] = []
        for bucket_key, (timestamps, window_seconds) in self._buckets.items():
            cutoff = now - window_seconds
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if not timestamps:
                expired_keys.append(bucket_key)
        for bucket_key in expired_keys:
            self._buckets.pop(bucket_key, None)

        # Hard memory cap fallback: evict oldest-seen buckets if still over capacity
        if len(self._buckets) >= self._max_buckets:
            overflow = len(self._buckets) - self._max_buckets + max(1, self._max_buckets // 10)
            oldest_keys = sorted(
                self._buckets.items(),
                key=lambda item: item[1][0][-1] if item[1][0] else 0.0,
            )[:overflow]
            for bucket_key, _ in oldest_keys:
                self._buckets.pop(bucket_key, None)

        self._last_prune = now

    async def prune(self, now: Optional[float] = None) -> int:
        current = self._time_fn() if now is None else now
        async with self._lock:
            before = len(self._buckets)
            self._prune_locked(current)
            return max(0, before - len(self._buckets))

    async def check_and_record(
        self, key: str, limit: int, window_seconds: int, now: Optional[float] = None
    ) -> RateLimitDecision:
        current = self._time_fn() if now is None else now
        async with self._lock:
            if current - self._last_prune >= self._prune_interval or len(self._buckets) >= self._max_buckets:
                self._prune_locked(current)

            entry = self._buckets.get(key)
            if entry is None:
                timestamps: Deque[float] = deque()
                self._buckets[key] = (timestamps, window_seconds)
            else:
                timestamps = entry[0]
                if entry[1] != window_seconds:
                    self._buckets[key] = (timestamps, window_seconds)

            cutoff = current - window_seconds
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()

            if len(timestamps) >= limit:
                oldest = timestamps[0]
                retry_after = max(1, math.ceil((oldest + window_seconds) - current))
                reset_epoch = math.ceil(oldest + window_seconds)
                return RateLimitDecision(
                    allowed=False,
                    limit=limit,
                    remaining=0,
                    reset_epoch=reset_epoch,
                    retry_after=retry_after,
                    reason="rate_limit_exceeded",
                )

            timestamps.append(current)
            remaining = max(0, limit - len(timestamps))
            reset_epoch = math.ceil(timestamps[0] + window_seconds)
            return RateLimitDecision(
                allowed=True,
                limit=limit,
                remaining=remaining,
                reset_epoch=reset_epoch,
                retry_after=0,
                reason="ok",
            )


class RedisRateLimitStore:
    """Optional Redis-backed atomic sliding-window store for multi-worker deployments."""

    _LUA_SCRIPT = """
    local key = KEYS[1]
    local now = tonumber(ARGV[1])
    local window = tonumber(ARGV[2])
    local limit = tonumber(ARGV[3])
    local member = ARGV[4]

    redis.call('ZREMRANGEBYSCORE', key, 0, now - window)
    local count = redis.call('ZCARD', key)
    if count >= limit then
        local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
        local oldest_ts = now
        if #oldest >= 2 then
            oldest_ts = tonumber(oldest[2])
        end
        return {0, 0, oldest_ts + window}
    end
    redis.call('ZADD', key, now, member)
    redis.call('EXPIRE', key, math.ceil(window) + 1)
    local oldest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local oldest_ts = now
    if #oldest >= 2 then
        oldest_ts = tonumber(oldest[2])
    end
    return {1, limit - count - 1, oldest_ts + window}
    """

    def __init__(self, redis_url: str, fallback: InMemoryRateLimitStore, fail_closed: bool = False) -> None:
        self._redis_url = redis_url
        self._fallback = fallback
        self._fail_closed = fail_closed
        self._client = None
        self._seq = 0

    async def _get_client(self):
        if self._client is None:
            import redis.asyncio as aioredis  # type: ignore[import-not-found]

            self._client = aioredis.from_url(
                self._redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
            )
        return self._client

    async def check_and_record(
        self, key: str, limit: int, window_seconds: int, now: Optional[float] = None
    ) -> RateLimitDecision:
        current = time.time() if now is None else now
        self._seq += 1
        member = f"{current}:{self._seq}"
        try:
            client = await self._get_client()
            allowed_int, remaining_int, reset_ts = await client.eval(
                self._LUA_SCRIPT, 1, f"hs:rl:{key}", current, window_seconds, limit, member
            )
            allowed = int(allowed_int) == 1
            reset_epoch = math.ceil(float(reset_ts))
            retry_after = 0 if allowed else max(1, math.ceil(float(reset_ts) - current))
            return RateLimitDecision(
                allowed=allowed,
                limit=limit,
                remaining=max(0, int(remaining_int)),
                reset_epoch=reset_epoch,
                retry_after=retry_after,
                reason="ok" if allowed else "rate_limit_exceeded",
            )
        except Exception as exc:
            logger.warning("Redis rate-limit store error (%s); fail_closed=%s", exc, self._fail_closed)
            if self._fail_closed:
                return RateLimitDecision(
                    allowed=False,
                    limit=limit,
                    remaining=0,
                    reset_epoch=math.ceil(current + window_seconds),
                    retry_after=min(window_seconds, 10),
                    reason="store_unavailable",
                )
            return await self._fallback.check_and_record(key, limit, window_seconds, now=current)


def _is_ip_trusted(ip_str: str, networks: Sequence[IPNetwork]) -> bool:
    try:
        addr = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(addr in net for net in networks)


def extract_client_ip(request: Request, config: RateLimitConfig) -> str:
    """
    Resolve client IP safely.
    Only trusts `X-Forwarded-For` / `X-Real-IP` when `trust_proxy_headers=True`
    AND the immediate peer address belongs to `trusted_proxy_cidrs`.
    """
    peer_ip = request.client.host if request.client and request.client.host else "unknown"
    if not config.trust_proxy_headers or not _is_ip_trusted(peer_ip, config.trusted_proxy_cidrs):
        return peer_ip

    xff = request.headers.get("x-forwarded-for")
    if xff:
        # Walk from right to left and return the first non-trusted IP to resist client-injected prefixes
        parts = [part.strip() for part in xff.split(",") if part.strip()]
        for candidate in reversed(parts):
            try:
                ipaddress.ip_address(candidate)
            except ValueError:
                continue
            if not _is_ip_trusted(candidate, config.trusted_proxy_cidrs):
                return candidate
        if parts:
            return parts[0]

    x_real_ip = request.headers.get("x-real-ip", "").strip()
    if x_real_ip:
        try:
            ipaddress.ip_address(x_real_ip)
            return x_real_ip
        except ValueError:
            pass

    return peer_ip


def extract_verified_user_id(request: Request, config: RateLimitConfig) -> Optional[str]:
    """Extract `sub` ONLY from a cryptographically verified, unexpired JWT."""
    auth_header = request.headers.get("authorization")
    if not auth_header:
        return None
    parts = auth_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    token = parts[1].strip()
    if not token:
        return None

    secret_key = config.secret_key if config.secret_key is not None else os.getenv("SECRET_KEY", "dev_secret_key")
    algorithm = config.algorithm if config.algorithm is not None else os.getenv("ALGORITHM", "HS256")
    try:
        payload = jwt.decode(token, secret_key, algorithms=[algorithm])
    except jwt.PyJWTError:
        return None

    sub = payload.get("sub")
    if not sub or not isinstance(sub, str):
        return None
    return sub


def _hash_key(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


class RateLimitMiddleware(BaseHTTPMiddleware):
    """FastAPI/Starlette middleware enforcing Tier 2 per-user/IP limits and concurrency caps."""

    def __init__(
        self,
        app: ASGIApp,
        config: Optional[RateLimitConfig] = None,
        store: Optional[RateLimitStore] = None,
    ) -> None:
        super().__init__(app)
        self.config = config or build_default_rate_limit_config()
        fallback = InMemoryRateLimitStore(
            max_buckets=self.config.max_buckets,
            prune_interval_seconds=self.config.prune_interval_seconds,
        )
        if store is not None:
            self.store: RateLimitStore = store
        elif self.config.redis_url:
            self.store = RedisRateLimitStore(
                redis_url=self.config.redis_url,
                fallback=fallback,
                fail_closed=self.config.fail_closed,
            )
        else:
            self.store = fallback

        self._concurrency_lock = asyncio.Lock()
        self._in_flight_key: Dict[str, int] = {}
        self._in_flight_tier: Dict[str, int] = {}

    async def _try_acquire_concurrency(self, rule: RateLimitRule, bucket_key: str) -> Optional[str]:
        if rule.max_concurrent_per_key is None and rule.max_global_concurrent is None:
            return None
        async with self._concurrency_lock:
            current_key = self._in_flight_key.get(bucket_key, 0)
            if rule.max_concurrent_per_key is not None and current_key >= rule.max_concurrent_per_key:
                return "per_key_concurrency_exceeded"
            current_tier = self._in_flight_tier.get(rule.name, 0)
            if rule.max_global_concurrent is not None and current_tier >= rule.max_global_concurrent:
                return "global_concurrency_exceeded"
            self._in_flight_key[bucket_key] = current_key + 1
            self._in_flight_tier[rule.name] = current_tier + 1
            return None

    async def _release_concurrency(self, rule: RateLimitRule, bucket_key: str) -> None:
        if rule.max_concurrent_per_key is None and rule.max_global_concurrent is None:
            return
        async with self._concurrency_lock:
            current_key = self._in_flight_key.get(bucket_key, 0)
            if current_key <= 1:
                self._in_flight_key.pop(bucket_key, None)
            else:
                self._in_flight_key[bucket_key] = current_key - 1

            current_tier = self._in_flight_tier.get(rule.name, 0)
            if current_tier <= 1:
                self._in_flight_tier.pop(rule.name, None)
            else:
                self._in_flight_tier[rule.name] = current_tier - 1

    def _rate_limit_headers(self, decision: RateLimitDecision, rule: RateLimitRule, scope: str) -> Dict[str, str]:
        headers = {
            "X-RateLimit-Limit": str(decision.limit),
            "X-RateLimit-Remaining": str(decision.remaining),
            "X-RateLimit-Reset": str(decision.reset_epoch),
            "X-RateLimit-Tier": rule.name,
            "X-RateLimit-Scope": scope,
        }
        if not decision.allowed:
            headers["Retry-After"] = str(max(1, decision.retry_after))
        return headers

    def _log_rejection(
        self,
        request: Request,
        rule: RateLimitRule,
        scope: str,
        subject_key: str,
        client_ip: str,
        reason: str,
        retry_after: int,
    ) -> None:
        event = {
            "event": "rate_limit_rejected",
            "tier": rule.name,
            "scope": scope,
            "key_hash": _hash_key(subject_key),
            "client_ip": client_ip,
            "method": request.method,
            "path": request.url.path,
            "reason": reason,
            "retry_after": retry_after,
        }
        logger.warning(json.dumps(event))

    async def dispatch(self, request: Request, call_next) -> Response:
        if not self.config.enabled:
            return await call_next(request)

        path = request.url.path
        if request.method.upper() == "OPTIONS" or path in self.config.exempt_paths:
            return await call_next(request)

        rule = self.config.resolve_rule(request.method, path)
        client_ip = extract_client_ip(request, self.config)

        scope = "ip"
        subject = f"ip:{client_ip}"
        if not rule.prefer_ip:
            user_id = extract_verified_user_id(request, self.config)
            if user_id is not None:
                scope = "user"
                subject = f"user:{user_id}"

        bucket_key = f"{rule.name}:{subject}"
        decision = await self.store.check_and_record(
            key=bucket_key,
            limit=rule.limit,
            window_seconds=rule.window_seconds,
        )

        if not decision.allowed:
            self._log_rejection(
                request, rule, scope, subject, client_ip, decision.reason, decision.retry_after
            )
            return JSONResponse(
                status_code=429,
                content={
                    "detail": f"Rate limit exceeded for tier '{rule.name}'. Retry in {decision.retry_after}s.",
                    "tier": rule.name,
                    "scope": scope,
                    "retry_after": decision.retry_after,
                },
                headers=self._rate_limit_headers(decision, rule, scope),
            )

        concurrency_err = await self._try_acquire_concurrency(rule, bucket_key)
        if concurrency_err is not None:
            retry_after = 5
            blocked_decision = RateLimitDecision(
                allowed=False,
                limit=decision.limit,
                remaining=decision.remaining,
                reset_epoch=decision.reset_epoch,
                retry_after=retry_after,
                reason=concurrency_err,
            )
            self._log_rejection(
                request, rule, scope, subject, client_ip, concurrency_err, retry_after
            )
            return JSONResponse(
                status_code=429,
                content={
                    "detail": f"Too many concurrent '{rule.name}' requests in progress. Retry shortly.",
                    "tier": rule.name,
                    "scope": scope,
                    "retry_after": retry_after,
                },
                headers=self._rate_limit_headers(blocked_decision, rule, scope),
            )

        try:
            response = await call_next(request)
        finally:
            await self._release_concurrency(rule, bucket_key)

        for header_name, header_value in self._rate_limit_headers(decision, rule, scope).items():
            response.headers[header_name] = header_value
        return response
