"""Unit and integration tests for Tier 2 FastAPI RateLimitMiddleware."""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import httpx
import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.middleware.rate_limiter import (
    InMemoryRateLimitStore,
    RateLimitConfig,
    RateLimitMiddleware,
    RateLimitRule,
    build_default_rate_limit_config,
)

TEST_SECRET = "unit-test-secret-key-at-least-32-bytes-long!"
TEST_ALG = "HS256"


def _make_token(sub: str, secret: str = TEST_SECRET, expired: bool = False) -> str:
    delta = timedelta(minutes=-5 if expired else 30)
    payload = {"sub": sub, "exp": datetime.now(timezone.utc) + delta}
    return jwt.encode(payload, secret, algorithm=TEST_ALG)


def _build_test_app(config: RateLimitConfig) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RateLimitMiddleware, config=config)

    @app.get("/")
    async def root():
        return {"status": "online"}

    @app.get("/health")
    async def health():
        return {"status": "ok"}

    @app.post("/auth/login")
    async def login():
        return {"token": "ok"}

    @app.post("/plants/upload-identify")
    async def upload_identify():
        return {"status": "confirmed"}

    @app.post("/plants/diagnose")
    async def diagnose():
        return {"healthy": True}

    @app.post("/plants/raycast")
    async def raycast():
        await asyncio.sleep(0.15)
        return {"lux": 420}

    @app.get("/plants/my-plants")
    async def my_plants():
        return {"plants": []}

    @app.get("/weather/current")
    async def weather_current():
        return {"temp_c": 22}

    return app


def test_per_user_jwt_buckets_are_independent():
    config = build_default_rate_limit_config()
    config.secret_key = TEST_SECRET
    config.algorithm = TEST_ALG
    config.rules = [
        RateLimitRule(
            name="inference",
            limit=2,
            window_seconds=60,
            exact_paths=("/plants/upload-identify",),
            methods=("POST",),
        )
    ]
    client = TestClient(_build_test_app(config))
    tok_alice = _make_token("user-alice")
    tok_bob = _make_token("user-bob")

    # Alice exhausts her 2-request quota
    r1 = client.post("/plants/upload-identify", headers={"Authorization": f"Bearer {tok_alice}"})
    r2 = client.post("/plants/upload-identify", headers={"Authorization": f"Bearer {tok_alice}"})
    r3 = client.post("/plants/upload-identify", headers={"Authorization": f"Bearer {tok_alice}"})
    assert r1.status_code == 200
    assert r1.headers["X-RateLimit-Scope"] == "user"
    assert r1.headers["X-RateLimit-Tier"] == "inference"
    assert r1.headers["X-RateLimit-Remaining"] == "1"
    assert r2.status_code == 200
    assert r2.headers["X-RateLimit-Remaining"] == "0"
    assert r3.status_code == 429
    assert int(r3.headers["Retry-After"]) >= 1
    assert r3.json()["tier"] == "inference"

    # Bob behind the exact same IP still has his full quota
    rb1 = client.post("/plants/upload-identify", headers={"Authorization": f"Bearer {tok_bob}"})
    rb2 = client.post("/plants/upload-identify", headers={"Authorization": f"Bearer {tok_bob}"})
    assert rb1.status_code == 200
    assert rb2.status_code == 200


def test_forged_or_expired_jwt_falls_back_to_ip_bucket():
    config = RateLimitConfig(
        secret_key=TEST_SECRET,
        algorithm=TEST_ALG,
        rules=[
            RateLimitRule(
                name="inference",
                limit=2,
                window_seconds=60,
                exact_paths=("/plants/diagnose",),
                methods=("POST",),
            )
        ],
    )
    client = TestClient(_build_test_app(config))

    forged_1 = _make_token("fake-1", secret="wrong-secret-key-at-least-32-bytes!!")
    forged_2 = _make_token("fake-2", secret="wrong-secret-key-at-least-32-bytes!!")
    expired = _make_token("real-user", expired=True)

    r1 = client.post("/plants/diagnose", headers={"Authorization": f"Bearer {forged_1}"})
    r2 = client.post("/plants/diagnose", headers={"Authorization": f"Bearer {forged_2}"})
    r3 = client.post("/plants/diagnose", headers={"Authorization": f"Bearer {expired}"})
    assert r1.status_code == 200
    assert r1.headers["X-RateLimit-Scope"] == "ip"
    assert r2.status_code == 200
    assert r3.status_code == 429


def test_auth_endpoint_strictly_uses_ip_even_with_valid_jwt():
    config = build_default_rate_limit_config()
    config.secret_key = TEST_SECRET
    config.algorithm = TEST_ALG
    client = TestClient(_build_test_app(config))

    tok = _make_token("user-1")
    for _ in range(5):
        resp = client.post("/auth/login", headers={"Authorization": f"Bearer {tok}"})
        assert resp.status_code == 200
        assert resp.headers["X-RateLimit-Scope"] == "ip"
        assert resp.headers["X-RateLimit-Tier"] == "auth"

    blocked = client.post("/auth/login", headers={"Authorization": f"Bearer {tok}"})
    assert blocked.status_code == 429
    assert blocked.headers["X-RateLimit-Tier"] == "auth"


def test_xff_spoofing_blocked_when_untrusted_proxy():
    config = RateLimitConfig(
        secret_key=TEST_SECRET,
        algorithm=TEST_ALG,
        trust_proxy_headers=False,
        rules=[RateLimitRule(name="auth", limit=2, window_seconds=60, exact_paths=("/auth/login",))],
    )
    client = TestClient(_build_test_app(config))

    assert client.post("/auth/login", headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 200
    assert client.post("/auth/login", headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 200
    assert client.post("/auth/login", headers={"X-Forwarded-For": "3.3.3.3"}).status_code == 429


def test_xff_honored_when_trusted_proxy_and_resists_left_injection():
    import ipaddress

    config = RateLimitConfig(
        secret_key=TEST_SECRET,
        algorithm=TEST_ALG,
        trust_proxy_headers=True,
        # TestClient peer host is "testclient"; simulate trust via direct extractor test + custom net
        trusted_proxy_cidrs=(ipaddress.ip_network("127.0.0.0/8"),),
    )
    from starlette.requests import Request
    from app.middleware.rate_limiter import extract_client_ip

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "client": ("127.0.0.1", 50000),
        "headers": [(b"x-forwarded-for", b"9.9.9.9, 203.0.113.42")],
    }
    assert extract_client_ip(Request(scope), config) == "203.0.113.42"

    scope_untrusted = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "client": ("198.51.100.7", 50000),
        "headers": [(b"x-forwarded-for", b"203.0.113.42")],
    }
    assert extract_client_ip(Request(scope_untrusted), config) == "198.51.100.7"


def test_health_endpoints_are_exempt():
    config = RateLimitConfig(default_rule=RateLimitRule(name="general", limit=1, window_seconds=60))
    client = TestClient(_build_test_app(config))
    for _ in range(10):
        assert client.get("/").status_code == 200
        assert client.get("/health").status_code == 200


@pytest.mark.anyio
async def test_raycast_concurrency_guard_blocks_parallel_abuse():
    config = RateLimitConfig(
        secret_key=TEST_SECRET,
        algorithm=TEST_ALG,
        rules=[
            RateLimitRule(
                name="raycast",
                limit=10,
                window_seconds=60,
                path_prefixes=("/plants/raycast", "/raycast"),
                max_concurrent_per_key=1,
                max_global_concurrent=2,
            )
        ],
    )
    app = _build_test_app(config)
    tok = _make_token("user-ray")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1, r2 = await asyncio.gather(
            client.post("/plants/raycast", headers={"Authorization": f"Bearer {tok}"}),
            client.post("/plants/raycast", headers={"Authorization": f"Bearer {tok}"}),
        )
    statuses = sorted([r1.status_code, r2.status_code])
    assert statuses == [200, 429]


@pytest.mark.anyio
async def test_store_prunes_expired_buckets():
    clock = [1000.0]
    store = InMemoryRateLimitStore(max_buckets=100, prune_interval_seconds=10, time_fn=lambda: clock[0])

    for i in range(20):
        decision = await store.check_and_record(f"ip:10.0.0.{i}", limit=5, window_seconds=30)
        assert decision.allowed is True
    assert store.bucket_count == 20

    clock[0] = 1040.0
    removed = await store.prune()
    assert removed == 20
    assert store.bucket_count == 0
