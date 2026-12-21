# Phase 4: Availability Changes and Testing

> **Project:** HomeSenseBackend / FloraTwin AI
> **Scope:** FastAPI request rate limiting and Nginx edge controls. Host
> firewall, Fail2ban, and backup/recovery tooling are not included.

## Beginner's overview

Phase 4 helps keep the API usable during excessive traffic:

- Nginx is the public front door and blocks excess requests before they reach
  the Python application.
- FastAPI checks requests again and applies route-specific limits.

An HTTP `429` response means a caller sent too many requests. A concurrency
limit controls how many expensive requests can run at once. The Windows tests
check the Python application behavior. Nginx must be validated on the Linux
server.

For beginner steps, use
[`PHASE4_IMPLEMENTATION_GUIDE.md`](PHASE4_IMPLEMENTATION_GUIDE.md). For a
presentation script, use
[`PHASE4_PRESENTATION_DIALOGUE.md`](PHASE4_PRESENTATION_DIALOGUE.md).

## 1. What changed

### Updated files

| File | Change |
| --- | --- |
| `app/main.py` | Registers the rate-limit middleware, exposes rate-limit response headers, and provides `GET /health`. |
| `.env.example` | Documents rate-limit, trusted-proxy, and optional Redis settings. |
| `.gitignore` | Continues to ignore local generated backup artifacts so they are not accidentally committed. These ignore rules do not implement a backup system. |

### Rate-limiting code and tests

| File | Purpose |
| --- | --- |
| `app/middleware/rate_limiter.py` | Applies per-user or per-IP request limits, concurrency caps, proxy checks, and structured rejection logs. |
| `app/middleware/__init__.py` | Exposes the middleware package. |
| `tests/test_phase4_rate_limiting.py` | Eight tests for rate-limit behavior and concurrency guards. |

### Linux deployment templates

| File or folder | Purpose |
| --- | --- |
| `deploy/nginx/nginx.conf` | Defines request/connection limit zones and general Nginx behavior. |
| `deploy/nginx/conf.d/homesense.conf` | Applies route-specific limits, HTTPS settings, and scanner blocking. |

## 2. Request path in plain language

1. Nginx receives the public request and applies its rate and connection
   limits.
2. Nginx forwards allowed requests to FastAPI.
3. FastAPI applies a second limit based on the route and, when safe, the
   verified user's identity.
4. Requests that exceed a limit receive `429 Too Many Requests`.

```mermaid
flowchart LR
    Client["Client"] --> Nginx["Nginx edge limits"]
    Nginx --> API["FastAPI rate-limit middleware"]
    API --> Routes["Application routes"]
```

## 3. How the application limiter works

### Route rules

The middleware uses stricter settings for login, image analysis, raycasting,
weather, and test-notification routes. Other routes use the general limit.
`5 / 60 seconds` means five requests in one minute.

### User and IP identification

For protected routes, a signed JWT (login token) is verified before its user
ID is used for counting. If the token is missing or invalid, requests are
counted by caller IP instead. Login and signup are always counted by IP to
help slow password guessing.

### Trusted proxy handling

The API uses the socket peer IP by default. It only trusts `X-Forwarded-For`
and `X-Real-IP` headers when proxy trust is enabled and the immediate peer is
in the configured trusted proxy networks. This helps prevent callers from
choosing their own rate-limit identity by sending fake headers.

### Concurrent expensive work

Image-analysis and raycasting routes have both per-user and global limits on
simultaneous work. The middleware releases a slot after a request finishes,
including when it errors.

### Optional Redis

Without Redis, rate counters are stored in the memory of one API worker. If
the API runs in multiple worker processes, configure Redis to share counters
between them.

## 4. Rate-limit settings

Settings are listed in [`.env.example`](../.env.example).

| Setting | Purpose |
| --- | --- |
| `RATE_LIMIT_ENABLED` | Enables or disables the application limiter. |
| `TRUST_PROXY_HEADERS` | Enables trusted proxy-IP handling. |
| `TRUSTED_PROXY_CIDRS` | Lists the trusted proxy network ranges. |
| `REDIS_URL` | Optional Redis connection string. |
| `RATE_LIMIT_FAIL_CLOSED` | Chooses the configured behavior when Redis is unavailable. |
| `RL_GENERAL_LIMIT` / `RL_GENERAL_WINDOW_SECONDS` | Default limit for other routes. |
| `RL_AUTH_LIMIT` / `RL_AUTH_WINDOW_SECONDS` | Login and signup limit. |
| `RL_INFERENCE_LIMIT` / `RL_INFERENCE_WINDOW_SECONDS` | Image-analysis limit. |
| `RL_INFERENCE_MAX_CONCURRENT_USER` / `RL_INFERENCE_MAX_CONCURRENT_GLOBAL` | Image-analysis simultaneous-work caps. |
| `RL_RAYCAST_LIMIT` / `RL_RAYCAST_WINDOW_SECONDS` | Raycasting limit. |
| `RL_RAYCAST_MAX_CONCURRENT_USER` / `RL_RAYCAST_MAX_CONCURRENT_GLOBAL` | Raycasting simultaneous-work caps. |
| `RL_WEATHER_LIMIT` / `RL_WEATHER_WINDOW_SECONDS` | Weather route limit. |
| `RL_NOTIFICATIONS_TEST_LIMIT` / `RL_NOTIFICATIONS_TEST_WINDOW_SECONDS` | Test-notification route limit. |
| `RL_MAX_BUCKETS` / `RL_PRUNE_INTERVAL_SECONDS` | Controls in-memory counter size and cleanup. |

## 5. Testing

### Automated tests on Windows or Linux

Run from the repository root:

```powershell
python -m py_compile app\main.py app\middleware\__init__.py app\middleware\rate_limiter.py
python -m pytest -v tests\test_phase4_rate_limiting.py
```

Expected result: **8 passing tests**. They cover:

- Separate counters for authenticated users.
- Invalid or expired tokens falling back to IP counting.
- Login limits remaining IP-based even with a valid token.
- Forged proxy headers being ignored when the proxy is untrusted.
- Trusted proxy header parsing.
- Health endpoints being exempt.
- Concurrent raycasting requests being capped.
- Expired in-memory counters being cleaned up.

### Optional local API check

If the backend's required services and environment are configured, start the
API locally and check `GET /health`. Use only a local test instance and a test
account for request-limit demonstrations. Do not test repeated login attempts
against production or another person's account.

### Linux server checks

These are Linux-only deployment checks:

- Run `sudo nginx -t` before reloading Nginx.
- Test Nginx rate limits using a staging API domain you own or are authorized
  to test.

## 6. Deployment checklist

- [ ] Replace the example domain and TLS paths in the Nginx configuration.
- [ ] Test Nginx configuration on the Linux host before reloading it.
- [ ] Enable trusted proxy headers only behind the correctly configured Nginx
      proxy.
- [ ] Configure Redis if the API runs in multiple worker processes.
- [ ] Run the rate-limit tests and record the result.

## Scope note

This document describes the Phase 4 availability components only. It does not
describe or provide host firewall configuration, intrusion-prevention
software, automated backup, backup scheduling, off-site replication, or
restore functionality.
