# Phase 4: Availability and Deployment Guide

> **Scope:** This version of Phase 4 covers FastAPI rate limiting and Nginx
> edge controls. Host firewall configuration, Fail2ban, automated backups, and
> restore tooling are not included.

## Start here

The purpose of this phase is to help keep the API responsive when traffic gets
busy by limiting excessive requests at the edge and inside the application.

The protections work in two layers:

1. **Nginx** is the public front door. It can reject excessive traffic before
   requests reach the Python application.
2. **FastAPI middleware** checks requests again inside the application. It has
   different limits for login, image analysis, raycasting, weather, and other
   routes.
This project is being worked on from Windows. The Python tests can run on
Windows. Nginx must be installed and checked on the Linux server.

For a step-by-step workflow, see
[`PHASE4_IMPLEMENTATION_GUIDE.md`](PHASE4_IMPLEMENTATION_GUIDE.md). For a
presentation script, see
[`PHASE4_PRESENTATION_DIALOGUE.md`](PHASE4_PRESENTATION_DIALOGUE.md).

## Beginner glossary

| Term | Simple meaning |
| --- | --- |
| API | The application interface that receives requests. |
| Rate limit | The maximum number of requests allowed in a time period. |
| HTTP `429` | The server is telling the caller to slow down because it sent too many requests. |
| IP address | A network address used to identify where a connection came from. |
| JWT | A signed login token used to identify an authenticated user. |
| Concurrency limit | The maximum number of expensive requests allowed to run at the same time. |
| Proxy | A server that receives a request and forwards it to another server. |
| Redis | An optional shared store for rate counters when the API runs with multiple workers. |

## Request path

The browser or client connects to Nginx. Nginx forwards permitted requests to
FastAPI on the server. FastAPI then uses internal services such as MongoDB.
This project includes Nginx configuration but does not include host firewall
rules. In production, the host or cloud network must separately restrict
direct access to FastAPI and MongoDB.

```mermaid
flowchart LR
    Client["Client / Internet"] --> Nginx["Nginx: public front door"]
    Nginx -->|"local connection"| API["FastAPI + rate-limit middleware"]
    API --> DB[("MongoDB: internal only")]
```

## 1. Rate limits

The project checks requests twice. Nginx checks traffic at the public edge;
FastAPI applies application-specific rules. A `429` response means the caller
has reached a limit. The `Retry-After` header can tell the caller when to try
again.

### Route limits

`5 / 60s` means five requests in 60 seconds. A concurrency cap is different:
it limits how many matching requests can be running at the same time.

| Route group | Nginx limit | FastAPI limit | Simultaneous work cap | Example routes |
| --- | --- | --- | --- | --- |
| Login and signup | 5 per minute, burst 3 | 5 per 60 seconds per IP | None | `POST /auth/login`, `POST /auth/signup` |
| Image analysis | 10 per minute, burst 4 | 10 per 60 seconds per user or IP | 2 per user, 6 total | `POST /plants/upload-identify`, `POST /plants/diagnose` |
| Raycasting | 6 per minute, burst 2 | 6 per 60 seconds per user or IP | 1 per user, 4 total | `/raycast/*`, `/plants/raycast/*`, `/lighting/raycast/*`, `/spatial/raycast/*` |
| Test notification | 5 per minute, burst 2 | 5 per 60 seconds per user or IP | None | `POST /notifications/test-weather-relocation` |
| Weather | 30 per minute, burst 10 | 20 per 60 seconds per user or IP | None | `/weather/*` |
| Other API routes | 10 per second, burst 20 | 60 per 60 seconds per user or IP | None | Other routes |
| Health checks | No limit | Exempt | None | `GET /`, `GET /health` |

For most routes, a valid JWT is verified before using its user ID as the
limiting key. Missing or invalid tokens use the caller's IP instead. Login
and signup are always counted by IP to help slow password guessing.

Forwarded client-IP headers are trusted only when the immediate connection
comes from a configured trusted proxy. Do not enable proxy-header trust when
FastAPI is directly accessible from the internet.

## 2. Nginx (Linux server only)

The Nginx configuration defines the edge rate limits, HTTPS settings, request
size limits, and blocks common scanner paths. Before installing it, replace
the example domain and certificate paths. Back up any existing host config
before copying these files.

Run these commands in a Linux shell, not PowerShell:

```bash
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
sudo cp deploy/nginx/conf.d/homesense.conf /etc/nginx/conf.d/homesense.conf
sudo nginx -t
sudo systemctl reload nginx
```

`nginx -t` checks the configuration. Reload Nginx only if that check succeeds.
Set `TRUST_PROXY_HEADERS=true` in the backend environment only after Nginx is
forwarding requests to FastAPI and external traffic to port `8000` is blocked.

## 3. Settings

The example settings are in [`.env.example`](../.env.example). Important
rate-limit settings include:

| Setting | What it controls |
| --- | --- |
| `RATE_LIMIT_ENABLED` | Turns the FastAPI rate limiter on or off. |
| `TRUST_PROXY_HEADERS` | Allows trusted Nginx proxy headers when correctly deployed. |
| `TRUSTED_PROXY_CIDRS` | Lists network ranges allowed to act as trusted proxies. |
| `REDIS_URL` | Optional Redis address for sharing limits across API workers. |
| `RATE_LIMIT_FAIL_CLOSED` | Controls what happens if Redis is unavailable. |
| `RL_AUTH_LIMIT` / `RL_AUTH_WINDOW_SECONDS` | Login and signup request limit and time window. |
| `RL_INFERENCE_LIMIT` / `RL_INFERENCE_WINDOW_SECONDS` | Image-analysis request limit and time window. |
| `RL_RAYCAST_LIMIT` / `RL_RAYCAST_WINDOW_SECONDS` | Raycasting request limit and time window. |
| `RL_WEATHER_LIMIT` / `RL_WEATHER_WINDOW_SECONDS` | Weather request limit and time window. |
| `RL_MAX_BUCKETS` | Maximum number of caller counters held in memory. |

Do not set `TRUST_PROXY_HEADERS=true` until the API is behind Nginx and direct
public access to port `8000` is blocked. If the API uses multiple workers,
configure Redis so each worker sees the same counters.

## 4. Testing

### Windows or Linux: automated tests

Run these from the repository root:

```powershell
python -m py_compile app\main.py app\middleware\__init__.py app\middleware\rate_limiter.py
python -m pytest -v tests\test_phase4_rate_limiting.py
```

There are eight focused rate-limiting tests. They check user/IP separation,
invalid-token fallback, proxy-header safety, health-check exemptions,
concurrency limits, and memory cleanup.

### Linux server: Nginx

On the Linux server, check the Nginx configuration with `sudo nginx -t`.
Test the live API only on a server you own or have permission to test.

## What this Phase 4 version does not include

This Phase 4 scope includes the FastAPI rate limiter and Nginx templates only.
It does not include host firewall rules, Fail2ban, automated backups,
off-site replication, or restore tooling.
