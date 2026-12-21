# Phase 4: Availability and Deployment Guide

> **Scope:** This version of Phase 4 covers API availability, rate limiting,
> Nginx, firewall rules, and Fail2ban. Automated backups and restore tooling
> are not included.

## Start here

The purpose of this phase is to keep the API responsive when traffic gets
busy, and to keep internal services away from direct public access.

The protections work in layers:

1. **Nginx** is the public front door. It can reject excessive traffic before
   requests reach the Python application.
2. **FastAPI middleware** checks requests again inside the application. It has
   different limits for login, image analysis, raycasting, weather, and other
   routes.
3. **A firewall** controls which server ports outside computers can reach.
4. **Fail2ban** watches server logs and can temporarily block IP addresses
   that repeatedly trigger suspicious rules.

This project is being worked on from Windows. The Python tests can run on
Windows. Nginx, UFW/nftables, and Fail2ban must be installed and checked on the
Linux server.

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
| UFW / nftables | Two alternative firewall systems for Linux. |
| Fail2ban | A Linux tool that watches logs and temporarily blocks repeat offenders. |

## Request path

The browser or client connects to Nginx. Nginx forwards permitted requests to
FastAPI on the server. FastAPI then uses internal services such as MongoDB.
Public traffic should not connect directly to FastAPI or MongoDB.

```mermaid
flowchart LR
    Client["Client / Internet"] --> FW["Linux firewall"]
    FW -->|"80 / 443"| Nginx["Nginx: public front door"]
    Nginx -->|"local connection"| API["FastAPI + rate-limit middleware"]
    API --> DB[("MongoDB: internal only")]
    Nginx -.-> Logs["Nginx logs"]
    Logs -.-> F2B["Fail2ban"]
    F2B -.-> FW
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

## 3. Firewall and Fail2ban (Linux server only)

The firewall rules allow public web traffic on ports `80` and `443`, while
keeping service ports such as API `8000`, MongoDB `27017`, Vault `8200`, and
Redis `6379` private.

Choose **one** firewall system: UFW or nftables. Do not blindly enable both.
Before applying firewall rules:

- Confirm the server's SSH port and administrator allowlist.
- Keep an existing SSH session open.
- Make sure console access is available in case a rule blocks SSH.

Preview UFW rules without applying them:

```bash
sudo bash deploy/firewall/ufw-setup.sh --dry-run
```

Apply UFW only after reviewing the preview and confirming SSH access will
remain available:

```bash
sudo bash deploy/firewall/ufw-setup.sh
sudo ufw status verbose
```

For a server that uses nftables, validate the rules before applying them:

```bash
sudo nft -c -f deploy/firewall/nftables.conf
```

Fail2ban watches Nginx logs and has separate rules for repeated rate-limit
rejections, scanner probes, login abuse, and heavy-endpoint abuse. Its log
paths must match the Nginx log paths on the server.

```bash
sudo cp deploy/firewall/fail2ban/jail.d/homesense.local /etc/fail2ban/jail.d/
sudo cp deploy/firewall/fail2ban/filter.d/*.conf /etc/fail2ban/filter.d/
sudo fail2ban-client -t
sudo systemctl reload fail2ban
sudo fail2ban-client status
```

## 4. Settings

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

## 5. Testing

### Windows or Linux: automated tests

Run these from the repository root:

```powershell
python -m py_compile app\main.py app\middleware\__init__.py app\middleware\rate_limiter.py
python -m pytest -v tests\test_phase4_rate_limiting.py
```

There are eight focused rate-limiting tests. They check user/IP separation,
invalid-token fallback, proxy-header safety, health-check exemptions,
concurrency limits, and memory cleanup.

### Linux server: deployed controls

On the Linux server, check Nginx configuration with `sudo nginx -t`, review
the firewall status, and validate Fail2ban with `sudo fail2ban-client -t`.
Test the live API only on a server you own or have permission to test.

## What this Phase 4 version does not include

This Phase 4 scope does not include automated backup, off-site replication,
or restore tooling. Existing user backup files are not part of this source
code change and should not be deleted as a side effect.
