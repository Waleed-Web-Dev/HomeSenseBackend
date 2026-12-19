# Phase 4: Availability & Disaster Recovery — Complete Changes, Architecture & Testing Guide

> **Course:** CS 353 Information Security — Semester Project (`HomeSenseBackend` / FloraTwin AI)  
> **Branch:** `Phase4(Abdur-Rahman)-Infosec`  
> **Commit:** `b7eefff` (`26 files changed, 3067 insertions(+), 2 deletions(-)`)  
> **Companion Quick Runbook:** [`docs/PHASE4_AVAILABILITY_DR.md`](PHASE4_AVAILABILITY_DR.md)

---

## Table of Contents

1. [Overview of Phase 4 Objectives](#1-overview-of-phase-4-objectives)
2. [Complete List of Changes (File-by-File)](#2-complete-list-of-changes-file-by-file)
3. [Architecture Overview](#3-architecture-overview)
4. [How Every Component Works](#4-how-every-component-works)
   - [4.1 Tier 1 — Nginx Edge Rate Limiting & Hardening](#41-tier-1--nginx-edge-rate-limiting--hardening)
   - [4.2 Tier 2 — FastAPI Per-User / Per-IP Rate Limiter](#42-tier-2--fastapi-per-user--per-ip-rate-limiter)
   - [4.3 Rate Limit Tier Matrix](#43-rate-limit-tier-matrix)
   - [4.4 Host Firewall (UFW & nftables)](#44-host-firewall-ufw--nftables)
   - [4.5 Intrusion Prevention System (Fail2ban)](#45-intrusion-prevention-system-fail2ban)
   - [4.6 Automated Nightly AES-256-GCM / SHA-256 Backups](#46-automated-nightly-aes-256-gcm--sha-256-backups)
   - [4.7 Automated Restore & Sub-15-Minute RTO](#47-automated-restore--sub-15-minute-rto)
5. [Environment Variables Reference](#5-environment-variables-reference)
6. [How to Test Everything](#6-how-to-test-everything)
   - [6.1 Automated Test Suite (Windows & Linux)](#61-automated-test-suite-windows--linux)
   - [6.2 Manual Encrypted Backup, Restore & Tamper Test (PowerShell)](#62-manual-encrypted-backup-restore--tamper-test-powershell)
   - [6.3 Live Tier 2 API Rate-Limit Test (PowerShell)](#63-live-tier-2-api-rate-limit-test-powershell)
   - [6.4 Fail2ban Filter Regex Check (Windows & Linux)](#64-fail2ban-filter-regex-check-windows--linux)
   - [6.5 Tier 1 Nginx, Firewall & Fail2ban Checks (Linux Server)](#65-tier-1-nginx-firewall--fail2ban-checks-linux-server)
   - [6.6 Nightly Backup Service & Full DR Drill (Linux Server)](#66-nightly-backup-service--full-dr-drill-linux-server)
7. [Implementation & Deployment Checklist](#7-implementation--deployment-checklist)
8. [Important Pre-Deployment Notes & Caveats](#8-important-pre-deployment-notes--caveats)

---

## 1. Overview of Phase 4 Objectives

Phase 4 hardens the **Availability** and **Disaster Recovery** pillars of the CIA triad for `HomeSenseBackend`:

1. **Two-Tier Rate Limiting & Firewall/IPS**
   - **Tier 1 (Edge):** Nginx `limit_req_zone` and `limit_conn_zone` rules throttle floods before they ever reach Python/Uvicorn, block common scanner paths, and harden TLS & HTTP headers.
   - **Tier 2 (Application):** FastAPI middleware enforces verified **per-JWT-user** (or safe per-IP fallback) sliding-window quotas and **concurrency caps** to protect CPU/GPU-heavy endpoints (ML image inference and raycasting) and authentication routes.
   - **Firewall & IPS:** UFW and `nftables` lock down internal ports (`8000`, `27017`, `8200`, `6379`) to loopback/internal traffic only, while Fail2ban jails progressively ban abusive IPs.
2. **Automated Nightly Encrypted Off-Site Backups & Sub-15-Min RTO**
   - Nightly scheduled backups archive MongoDB (`mongodump`) and uploaded plant images (plus optional `ml_weights/`), encrypt them using **chunked AES-256-GCM** with **SHA-256** integrity manifests (and optional HMAC-SHA256 signing), replicate off-site (`s3`, `rclone`, or `local`), and prune expired backups safely.
   - Automated restore tooling validates every integrity gate, blocks Tar-Slip path traversal, measures wall-clock **RTO against a 900-second (15-minute) target**, and supports non-destructive `--verify-only` DR drills.

---

## 2. Complete List of Changes (File-by-File)

### Modified Files (3)

| File | Changes | Summary |
| --- | --- | --- |
| `app/main.py` | `+16 / -1` | Registered `RateLimitMiddleware` before `CORSMiddleware` (so `429` responses include CORS headers), exposed `X-RateLimit-*` and `Retry-After` headers, and added lightweight `GET /health` liveness endpoint. |
| `.env.example` | `+37` | Documented all Phase 4 rate-limiting, trusted-proxy, Redis, and encrypted-backup environment variables (safe defaults, no secrets). |
| `.gitignore` | `+9 / -1` | Ignored local backup/restore artifacts (`backups/`, `restored/`, `.backup_offsite/`, `*.tar.gz.enc`, `*.sha256`, `*.manifest.json`). |

### Added Files (23)

#### Tier 2 — FastAPI Rate Limiting Middleware
| File | Lines | Purpose |
| --- | ---: | --- |
| `app/middleware/__init__.py` | 17 | Package exports for rate-limiting classes and config builder. |
| `app/middleware/rate_limiter.py` | 644 | Sliding-window per-user/IP middleware, verified JWT extractor, anti-spoofing XFF resolver, concurrency guards, bounded memory pruning, optional Redis Lua backend, and JSON security logging. |

#### Tier 1 — Nginx Edge Proxy & Rate Limiting
| File | Lines | Purpose |
| --- | ---: | --- |
| `deploy/nginx/nginx.conf` | 96 | Global Nginx settings, `limit_req_zone` / `limit_conn_zone` definitions, Slowloris timeouts, `429` status override, `server_tokens off`, and Fail2ban/JSON log formats. |
| `deploy/nginx/conf.d/homesense.conf` | 160 | HTTP→HTTPS redirect, TLS 1.2/1.3 hardening, security headers, route-specific rate/connection/body-size rules, scanner/dotfile/traversal blocking, and JSON `429` handler. |

#### Host Firewall & Fail2ban IPS
| File | Lines | Purpose |
| --- | ---: | --- |
| `deploy/firewall/ufw-setup.sh` | 67 | Hardened UFW setup script (`--dry-run` supported, rate-limited SSH, `80/443` only, explicit deny on `8000`/`27017`/`8200`/`6379`). |
| `deploy/firewall/nftables.conf` | 67 | Alternative `nftables` ruleset with invalid-packet drop, ICMP rate limiting, loopback spoof drop, and dynamic per-IP connection flood sets. |
| `deploy/firewall/fail2ban/jail.d/homesense.local` | 55 | Fail2ban jail definitions with progressive banning (`bantime.increment = true`, max `24h`). |
| `deploy/firewall/fail2ban/filter.d/homesense-nginx-limit-req.conf` | 5 | Matches repeated Nginx `429` / `limit_req` rejections. |
| `deploy/firewall/fail2ban/filter.d/homesense-nginx-badbots.conf` | 4 | Matches `.env`, `.git`, admin-panel, and path-traversal probes. |
| `deploy/firewall/fail2ban/filter.d/homesense-auth-bruteforce.conf` | 4 | Matches repeated `401`/`429` hits on `/auth/login` and `/auth/signup`. |
| `deploy/firewall/fail2ban/filter.d/homesense-heavy-abuse.conf` | 4 | Matches abusive bursts (`429`/`413`) on image inference and raycasting routes. |

#### Encrypted Backup & Disaster Recovery
| File | Lines | Purpose |
| --- | ---: | --- |
| `scripts/backup/__init__.py` | 1 | Package marker. |
| `scripts/backup/crypto_utils.py` | 326 | Chunked AES-256-GCM encrypt/decrypt, raw 256-bit key & Scrypt passphrase KDF, Vault key lookup, SHA-256 helpers, HMAC-SHA256 manifest signing, and atomic JSON writes. |
| `scripts/backup/backup.py` | 453 | Nightly backup orchestrator (`mongodump`, `uploads/`, optional `ml_weights/`), manifest + `.sha256` sidecar generation, off-site replication (`local`/`s3`/`rclone`), and retention pruning with `min_keep`. |
| `scripts/backup/restore.py` | 369 | Verified DR restore script with wall-clock RTO tracking (`900s` target), 5 integrity gates, Tar-Slip protection, `--verify-only` drills, and optional `mongorestore`. |
| `deploy/backup/run-nightly-backup.sh` | 51 | Linux wrapper using `flock` (no overlap), `umask 077` (owner-only files), and optional post-backup verify-only drill. |
| `deploy/backup/run-restore.sh` | 63 | One-command DR restore wrapper supporting `--latest`, `--verify-only`, and `--offsite`. |
| `deploy/backup/homesense-backup.cron` | 9 | Nightly `02:00 UTC` cron schedule. |
| `deploy/backup/homesense-backup.service` | 21 | Hardened systemd oneshot service (`NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`). |
| `deploy/backup/homesense-backup.timer` | 13 | Nightly `02:00 UTC` systemd timer (`Persistent=true`, `RandomizedDelaySec=5m`). |

#### Documentation & Tests
| File | Lines | Purpose |
| --- | ---: | --- |
| `docs/PHASE4_AVAILABILITY_DR.md` | 120 | Concise deployment & DR runbook. |
| `tests/test_phase4_rate_limiting.py` | 254 | 8 automated unit/integration tests for Tier 2 rate limiting and concurrency guards. |
| `tests/test_phase4_backups.py` | 202 | 6 automated unit/integration tests for encryption, off-site replication, tampering, Tar-Slip, and retention. |

---

## 3. Architecture Overview

### Request Path (Two-Tier Rate Limiting + Firewall/IPS)

```mermaid
flowchart LR
    Client["Client / Internet"] --> FW["Host Firewall\n(UFW / nftables)"]
    FW -->|"80 / 443 only"| Nginx["Tier 1: Nginx Edge\nlimit_req_zone & limit_conn_zone\nTLS 1.2/1.3 & Probe Blocking"]
    Nginx -->|"127.0.0.1:8000\nX-Forwarded-For"| API["Tier 2: FastAPI Middleware\nPer-User JWT / Per-IP Sliding Window\n+ Concurrency Guards"]
    Nginx -.->|"access & error logs"| F2B["Fail2ban IPS\n(Progressive Bans)"]
    F2B -.->|"nftables ban"| FW
    API --> Heavy["Heavy Endpoints\n(ML Inference & Raycasting)"]
    API --> Internal["Internal Services\nMongoDB :27017 | Vault :8200 | Redis :6379"]
```

### Backup & Disaster Recovery Path

```mermaid
flowchart LR
    Sched["Nightly Trigger (02:00 UTC)\nsystemd timer / cron"] --> Stage["Private Temp Stage (0700)\nmongodump + uploads/\n(+ optional ml_weights/)"]
    Stage --> Hash["SHA-256 per file\n+ tar.gz SHA-256"]
    Hash --> Enc["Chunked AES-256-GCM\n(4 MiB chunks + AAD)"]
    Enc --> Meta["manifest.json (HMAC-SHA256)\n+ .sha256 sidecar"]
    Meta --> Offsite["Off-Site Storage\nS3 / rclone / NFS"]
    Offsite --> Verify["restore.py (RTO <= 900s)\n5 Integrity Gates + Tar-Slip Guard"]
    Verify --> Live["Restored Assets + mongorestore"]
```

---

## 4. How Every Component Works

### 4.1 Tier 1 — Nginx Edge Rate Limiting & Hardening

Configured in `deploy/nginx/nginx.conf` and `deploy/nginx/conf.d/homesense.conf`:

- **Memory-bounded IP zones:** Uses `$binary_remote_addr` (`10m` per zone, storing ~160k IP states) with `limit_req_status 429` and `limit_conn_status 429`.
- **Connection exhaustion protection:** `conn_per_ip` caps total concurrent connections per IP at `20` (`5` on auth routes); `conn_heavy` caps heavy inference/raycast connections at `2–3` per IP.
- **Slowloris mitigation:** Tight timeouts (`client_body_timeout 15s`, `client_header_timeout 15s`, `send_timeout 30s`, `keepalive_timeout 30s`, `reset_timedout_connection on`).
- **Body size limits:** `1m` default, `64k` for auth/notification triggers, `2m` for raycasting, `10m` for image uploads (`upload-identify`, `diagnose`).
- **Transport & headers:** Enforces HTTPS (HTTP only serves ACME challenges + `301` redirect), TLS 1.2/1.3 only, HSTS, `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy`, `Permissions-Policy`, and `Content-Security-Policy`.
- **Probe & method filtering:** Rejects non-standard HTTP methods (`405`), dotfiles (`/.env`, `/.git`, `/.htaccess`) and CMS/script probes (`/wp-admin`, `/phpmyadmin`, `.php`, `.asp`, `.jsp`) with `403`, and traversal payloads (`../`, `%2e%2e`, `%00`) with `400`.
- **Proxy forwarding:** Passes `X-Real-IP`, `X-Forwarded-For`, and `X-Forwarded-Proto` to FastAPI so Tier 2 sees the true client IP.
- **Custom JSON `429` response:** Returns structured JSON with `Retry-After: 10` and `X-RateLimit-Tier: nginx-edge`.

### 4.2 Tier 2 — FastAPI Per-User / Per-IP Rate Limiter

Implemented in `app/middleware/rate_limiter.py` and registered in `app/main.py` **before** `CORSMiddleware` (Starlette runs middleware LIFO, so `CORSMiddleware` wraps `RateLimitMiddleware` and attaches CORS headers even on `429` rejections):

- **Caller identification & anti-evasion:**
  1. Checks `Authorization: Bearer <token>` and cryptographically verifies the JWT signature and expiration (`HS256` / `SECRET_KEY`).
  2. If valid (and the rule does not set `prefer_ip=True`), buckets requests under `user:<sub_id>` so users sharing a corporate/campus NAT IP do **not** starve each other.
  3. Forged, expired, or missing tokens **always** fall back to `ip:<client_ip>`—attackers cannot bypass rate limits by sending random Bearer tokens.
  4. Auth endpoints (`/auth/login`, `/auth/signup`) set `prefer_ip=True` to block credential-stuffing attacks even with valid tokens.
- **Trusted-proxy `X-Forwarded-For` extraction:**
  - Ignores `X-Forwarded-For` and `X-Real-IP` unless **both** `TRUST_PROXY_HEADERS=true` **and** the immediate socket peer is in `TRUSTED_PROXY_CIDRS`.
  - Walks `X-Forwarded-For` **from right to left** and picks the first untrusted IP, defeating client-injected header prefixes (e.g., `X-Forwarded-For: 1.2.3.4`).
- **Sliding-window algorithm:**
  - In-memory store (`InMemoryRateLimitStore`): async-locked per-bucket timestamp `deque` with periodic expiration pruning and a hard cap (`RL_MAX_BUCKETS`, default `50000`) to prevent memory exhaustion DoS from IP rotation.
  - Optional Redis store (`RedisRateLimitStore`): activated automatically when `REDIS_URL` is set; uses an **atomic Lua script** (`ZREMRANGEBYSCORE` + `ZCARD` + `ZADD`) for multi-worker deployments, with configurable fail-open/fail-closed behavior (`RATE_LIMIT_FAIL_CLOSED`).
- **Concurrency guards:**
  - Heavy compute tiers (`inference` and `raycast`) track active in-flight requests per key **and** globally per tier, releasing safely inside a `finally:` block even on exceptions or disconnects.
- **Response headers & logging:**
  - Attaches `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`, `X-RateLimit-Tier`, `X-RateLimit-Scope` (`user` or `ip`), and `Retry-After` (on `429`).
  - Emits structured JSON warning logs (`event: "rate_limit_rejected"`) to logger `homesense.security.ratelimit`, hashing the subject key with SHA-256 (first 12 hex chars) to avoid leaking user IDs while retaining `client_ip` for IPS correlation.
- **Exempt paths:** `OPTIONS` preflight requests, `/`, `/health`, `/docs`, `/redoc`, and `/openapi.json`.

### 4.3 Rate Limit Tier Matrix

| Tier | Nginx Zone | Nginx Rate (Burst / Conn) | FastAPI Tier 2 Limit | Concurrency Cap | Matched Routes |
| --- | --- | --- | --- | --- | --- |
| `auth` | `auth_strict` | `5r/m` (burst `3`, conn `5`) | `5 / 60s` (**IP-only**) | — | `POST /auth/login`, `POST /auth/signup` |
| `inference` | `heavy_inference` | `10r/m` (burst `4`, conn `3`) | `10 / 60s` (user/IP) | `2`/user, `6` global | `POST /plants/upload-identify`, `POST /plants/diagnose` |
| `raycast` | `heavy_raycast` | `6r/m` (burst `2`, conn `2`) | `6 / 60s` (user/IP) | `1`/user, `4` global | `/raycast/*`, `/plants/raycast/*`, `/lighting/raycast/*`, `/spatial/raycast/*` |
| `notifications_test` | `notify_test` | `5r/m` (burst `2`) | `5 / 60s` (user/IP) | — | `POST /notifications/test-weather-relocation` |
| `weather` | `weather_proxy` | `30r/m` (burst `10`) | `20 / 60s` (user/IP) | — | `/weather/*` |
| `general` | `api_general` | `10r/s` (burst `20`, conn `20`) | `60 / 60s` (user/IP) | — | All other routes |
| `exempt` | — | Unlimited (`/health`) | Exempt | — | `GET /`, `GET /health`, docs, `OPTIONS` |

### 4.4 Host Firewall (UFW & nftables)

Both `deploy/firewall/ufw-setup.sh` (easy Ubuntu/Debian setup) and `deploy/firewall/nftables.conf` (advanced alternative with dynamic flood sets) enforce the same port policy:

| Port / Protocol | Service | Policy |
| --- | --- | --- |
| `22/tcp` (configurable `SSH_PORT`) | SSH | Rate-limited (`ufw limit` / `5/min` in nftables; optional `ADMIN_CIDR` restriction) |
| `80/tcp` | Nginx HTTP | Allow public (ACME + redirect to HTTPS; `30 new/sec` flood guard in nftables) |
| `443/tcp` | Nginx HTTPS | Allow public (`30 new/sec` flood guard in nftables) |
| `8000/tcp` | FastAPI / Uvicorn | **DENY external** (loopback only via Nginx) |
| `27017/tcp` | MongoDB | **DENY external** (internal only) |
| `8200/tcp` | HashiCorp Vault | **DENY external** (internal only) |
| `6379/tcp` | Redis | **DENY external** (internal only) |
| Loopback (`lo`) | Local IPC | Allow; drop spoofed `127.0.0.0/8` / `::1` arriving on non-loopback interfaces |
| Everything else | — | **Default DENY incoming**, allow outgoing, medium/rate-limited logging |

### 4.5 Intrusion Prevention System (Fail2ban)

Configured in `deploy/firewall/fail2ban/jail.d/homesense.local` using `banaction = nftables-multiport` and progressive ban scaling (`bantime.increment = true`, `bantime.factor = 2`, `bantime.maxtime = 24h`). Private/loopback subnets are ignored to prevent self-lockout.

| Jail Name | Log Source | Window (`findtime`) | Threshold (`maxretry`) | Initial Ban (`bantime`) | Detects |
| --- | --- | --- | --- | --- | --- |
| `homesense-nginx-limit-req` | `homesense_access.log`, `error.log` | `2m` | `10` | `30m` | Repeated `429` / `limit_req` rejections |
| `homesense-nginx-badbots` | `homesense_access.log` | `5m` | `3` | `2h` | `.env`, `.git`, `wp-admin`, `phpmyadmin`, traversal probes |
| `homesense-auth-bruteforce` | `homesense_access.log` | `5m` | `6` | `1h` | Repeated `401` or `429` on `/auth/login` or `/auth/signup` |
| `homesense-heavy-abuse` | `homesense_access.log` | `3m` | `8` | `1h` | Repeated `429` or `413` on inference & raycasting endpoints |

### 4.6 Automated Nightly AES-256-GCM / SHA-256 Backups

Implemented in `scripts/backup/crypto_utils.py` and `scripts/backup/backup.py`, scheduled nightly at **`02:00 UTC`** via systemd timer (recommended) or cron.

#### Chunked AES-256-GCM Binary Wire Format (Version `1`)

| Field | Size | Details |
| --- | --- | --- |
| `magic` | `4 bytes` | ASCII `HSBK` |
| `version` | `1 byte` | `0x01` |
| `key_mode` | `1 byte` | `0x01` = raw 256-bit key, `0x02` = Scrypt passphrase KDF (`N=32768, r=8, p=1`) |
| `salt_len` | `1 byte` | `0` (raw key) or `16` (Scrypt random salt) |
| `salt` | `0` or `16 bytes` | Per-backup CSPRNG salt |
| `base_nonce` | `12 bytes` | CSPRNG 96-bit nonce base |
| `chunks*` | variable | Repeated `uint32_be(ct_len) \|\| AES-256-GCM(chunk, nonce_i, AAD_i)` (4 MiB plaintext/chunk) |

- `nonce_i = base_nonce[0:4] || (uint64_be(base_nonce[4:12]) ^ i)` prevents nonce reuse across chunks.
- `AAD_i = header || uint64_be(i) || is_final_byte` authenticates the header, chunk ordering, and exact end-of-stream—detecting **any** bit-flip, swap, reorder, or truncation.
- Flat ~4 MiB RAM footprint even for multi-GB backups including `ml_weights/`.

#### Key Resolution Priority (Zero Hardcoded Secrets)
1. Explicit CLI/function override (used in unit tests)
2. Environment: `BACKUP_ENCRYPTION_KEY` (32-byte base64 or 64-char hex) or `BACKUP_ENCRYPTION_PASSPHRASE`
3. HashiCorp Vault (`app.security.get_secrets()` when `VAULT_TOKEN` is set)

#### Output Artifacts per Backup (`homesense_backup_<YYYYMMDDTHHMMSSZ>.*`)
- `.tar.gz.enc` — Encrypted backup bundle (written atomically via `.tmp` + `os.replace`)
- `.manifest.json` — Metadata, component list, plaintext archive SHA-256, encrypted bundle SHA-256, per-file SHA-256 map, RTO target (`900s`), and optional `manifest_hmac_sha256` signature
- `.sha256` — Standard `sha256sum -c` compatible sidecar

#### Off-Site Replication & Retention
- **Backends:** `local` (NFS/NAS/test directory with post-copy SHA-256 check), `s3` (AWS S3 / R2 / MinIO via `aws` CLI or `boto3` with `--sse AES256`), `rclone` (`--checksum`).
- **Retention:** Removes bundles older than `BACKUP_RETENTION_DAYS` (default `30`), **always preserving** the newest `BACKUP_MIN_KEEP` (default `3`) backups so a bad run can never wipe the archive.
- **Locking & permissions:** `run-nightly-backup.sh` uses `flock` to prevent overlapping jobs, `umask 077` for owner-only files, cleans up temporary plaintext staging dirs on exit, and optionally runs a `--verify-only` drill after every backup.

### 4.7 Automated Restore & Sub-15-Minute RTO

Implemented in `scripts/backup/restore.py` and `deploy/backup/run-restore.sh`:

#### 5 Mandatory Security & Integrity Gates (Fail-Closed)
1. **Manifest HMAC-SHA256 verification** (when signed and signing key is available).
2. **Pre-decryption SHA-256 check** of `.tar.gz.enc` against both `.manifest.json` and `.sha256` sidecar using constant-time `hmac.compare_digest`.
3. **Authenticated AES-256-GCM decryption** (aborts immediately on wrong key or 1-bit tampering, leaving zero plaintext files).
4. **Post-decryption SHA-256 check** of the plaintext `.tar.gz` archive against the manifest.
5. **Safe extraction + per-file SHA-256 check**: Blocks Tar-Slip (`..`), absolute paths, Windows drive letters, symlinks/hardlinks, and device files; then verifies every extracted file's SHA-256 matches the manifest.

#### RTO Time Budget (Target: ≤ 900 seconds / 15 minutes)

| Phase | Expected Duration | Operation |
| --- | --- | --- |
| 1. Fetch off-site bundle | ~1–3 min | Download `.tar.gz.enc`, `.manifest.json`, `.sha256` |
| 2. Verify SHA-256 & HMAC | < 15 sec | Constant-time integrity verification |
| 3. Decrypt AES-256-GCM | < 1 min | Streaming chunked authenticated decryption |
| 4. Safe extract & file verify | < 2 min | Tar-Slip protected extract + per-file SHA-256 |
| 5. `mongorestore` & health check | ~2–5 min | Restore MongoDB archive (`--drop`) + probe `/health` |
| **Total** | **~6–11 min** | **Meets ≤ 15 min SLA (`rto_met: true`)** |

---

## 5. Environment Variables Reference

All added to `.env.example`:

| Variable | Default | Description |
| --- | --- | --- |
| `RATE_LIMIT_ENABLED` | `true` | Toggle Tier 2 middleware on/off |
| `TRUST_PROXY_HEADERS` | `false` | Set `true` **only** behind Nginx with port `8000` firewalled |
| `TRUSTED_PROXY_CIDRS` | loopback + RFC1918 | CIDRs allowed to supply `X-Forwarded-For` / `X-Real-IP` |
| `REDIS_URL` | *(empty)* | Optional Redis URL for shared multi-worker rate limiting |
| `RATE_LIMIT_FAIL_CLOSED` | `false` | If `true`, reject requests with `429` when Redis is down |
| `RL_GENERAL_LIMIT` / `RL_GENERAL_WINDOW_SECONDS` | `60` / `60` | Baseline quota for unlisted routes |
| `RL_AUTH_LIMIT` / `RL_AUTH_WINDOW_SECONDS` | `5` / `60` | Strict IP-scoped quota for login/signup |
| `RL_INFERENCE_LIMIT` / `RL_INFERENCE_WINDOW_SECONDS` | `10` / `60` | Quota for `/plants/upload-identify` and `/plants/diagnose` |
| `RL_INFERENCE_MAX_CONCURRENT_USER` / `_GLOBAL` | `2` / `6` | Active in-flight caps for image inference |
| `RL_RAYCAST_LIMIT` / `RL_RAYCAST_WINDOW_SECONDS` | `6` / `60` | Quota for raycasting route prefixes |
| `RL_RAYCAST_MAX_CONCURRENT_USER` / `_GLOBAL` | `1` / `4` | Active in-flight caps for raycasting |
| `RL_WEATHER_LIMIT` / `RL_WEATHER_WINDOW_SECONDS` | `20` / `60` | Quota for `/weather/*` proxy endpoints |
| `RL_NOTIFICATIONS_TEST_LIMIT` / `_WINDOW_SECONDS` | `5` / `60` | Quota for `/notifications/test-weather-relocation` |
| `RL_MAX_BUCKETS` | `50000` | Max in-memory rate-limit buckets before eviction |
| `RL_PRUNE_INTERVAL_SECONDS` | `60` | Interval for pruning expired in-memory buckets |
| `BACKUP_ENCRYPTION_KEY` | *(empty)* | 32-byte AES-256 key (base64 or 64-char hex; store in Vault) |
| `BACKUP_ENCRYPTION_PASSPHRASE` | *(empty)* | Alternative passphrase for Scrypt key derivation |
| `BACKUP_SIGNING_KEY` | *(empty)* | Optional separate HMAC-SHA256 manifest signing key |
| `BACKUP_LOCAL_DIR` | `backups` | Local encrypted backup directory |
| `BACKUP_OFFSITE_BACKEND` | `none` | `none`, `local`, `s3`, or `rclone` |
| `BACKUP_OFFSITE_TARGET` | *(empty)* | Local path, `s3://bucket/prefix`, or `rclone` remote |
| `BACKUP_RETENTION_DAYS` | `30` | Delete backups older than this (respecting `BACKUP_MIN_KEEP`) |
| `BACKUP_MIN_KEEP` | `3` | Minimum newest backups never deleted by pruning |
| `BACKUP_INCLUDE_WEIGHTS` | `false` | Set `true` to include `ml_weights/` in nightly archives |
| `BACKUP_VERIFY_AFTER` | `true` | Run `--verify-only` drill automatically after nightly backup |

---

## 6. How to Test Everything

### 6.1 Automated Test Suite (Windows & Linux)

Runs cleanly without MongoDB, Vault, Redis, or Nginx:

```powershell
# Syntax check all modified/added Python modules
python -m py_compile app/main.py app/middleware/__init__.py app/middleware/rate_limiter.py scripts/backup/__init__.py scripts/backup/crypto_utils.py scripts/backup/backup.py scripts/backup/restore.py

# Run all 14 Phase 4 tests
python -m pytest -v tests/test_phase4_rate_limiting.py tests/test_phase4_backups.py
```

**Expected result:** `14 passed` (~2–3 seconds):
- **Rate Limiting (8 tests):** per-user JWT bucket isolation, forged/expired JWT fallback to IP, auth IP scoping even with valid JWT, XFF spoofing blocked when untrusted, XFF right-to-left trust extraction, health endpoint exemption, parallel raycast concurrency guard (`[200, 429]`), expired bucket memory pruning.
- **Backups & Restore (6 tests):** full backup → local off-site copy → verify-only drill → bit-identical restore, 1-bit ciphertext tamper rejected by both SHA-256 and AES-256-GCM, wrong key leaves no plaintext, multi-chunk Scrypt passphrase encryption, Tar-Slip `../escape.txt` rejection, retention pruning preserving `min_keep`.

### 6.2 Manual Encrypted Backup, Restore & Tamper Test (PowerShell)

```powershell
# 1. Generate a temporary 256-bit AES key (never commit this)
$env:BACKUP_ENCRYPTION_KEY = python -c "from scripts.backup.crypto_utils import generate_raw_key_b64; print(generate_raw_key_b64())"

# 2. Run encrypted backup with local off-site replication (--skip-db if MongoDB isn't running)
python -m scripts.backup.backup `
  --skip-db `
  --output-dir .\backups `
  --offsite-backend local `
  --offsite-target .\.backup_offsite `
  --no-vault

# 3. Verify encrypted artifacts were created
Get-ChildItem .\backups, .\.backup_offsite

# 4. Run a non-destructive DR verification drill (confirm "rto_met": true)
python -m scripts.backup.restore `
  --latest `
  --backup-dir .\.backup_offsite `
  --verify-only `
  --no-vault

# 5. Full restore into .\restored
python -m scripts.backup.restore `
  --latest `
  --backup-dir .\.backup_offsite `
  --output-dir .\restored `
  --no-vault

# 6. Tamper test — flip 1 bit and confirm restore rejects with SHA-256 error (exit code 1)
$enc = (Get-ChildItem .\backups\*.tar.gz.enc | Select-Object -First 1).FullName
$bytes = [System.IO.File]::ReadAllBytes($enc)
$bytes[-1] = $bytes[-1] -bxor 1
[System.IO.File]::WriteAllBytes($enc, $bytes)
python -m scripts.backup.restore --backup-file $enc --verify-only --no-vault

# 7. Cleanup temporary test directories
Remove-Item -Recurse -Force .\backups, .\.backup_offsite, .\restored
```

### 6.3 Live Tier 2 API Rate-Limit Test (PowerShell)

Once the backend is running (`uvicorn app.main:app --port 8000` with Vault + MongoDB configured):

```powershell
# Expect requests 1-5 to be processed and request 6 to return HTTP 429 + Retry-After
1..6 | ForEach-Object {
  try {
    $r = Invoke-WebRequest -Method Post -Uri "http://127.0.0.1:8000/auth/login" -Body @{username="a@b.com"; password="wrong"} -UseBasicParsing
    "Req $_ : $($r.StatusCode) remaining=$($r.Headers['X-RateLimit-Remaining'])"
  } catch {
    $resp = $_.Exception.Response
    "Req $_ : $([int]$resp.StatusCode) tier=$($resp.Headers['X-RateLimit-Tier']) retry-after=$($resp.Headers['Retry-After'])"
  }
}

# Confirm /health is exempt (all 20 requests return 200)
1..20 | ForEach-Object { (Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing).StatusCode }
```

### 6.4 Fail2ban Filter Regex Check (Windows & Linux)

Validates all 4 filter files against realistic Nginx log lines without needing Fail2ban installed:

```powershell
@'
import re
from pathlib import Path

samples = {
    "homesense-nginx-limit-req.conf": [
        '203.0.113.5 - - [19/Dec/2026:12:00:00 +0000] "POST /plants/upload-identify HTTP/1.1" 429 102 "-" "curl/8.0" rt=0.001 lr=REJECTED',
        '2026/12/19 12:00:00 [warn] 123#123: *45 limiting requests, excess: 4.100 by zone "heavy_inference", client: 203.0.113.5, server: api.homesense.example.com',
    ],
    "homesense-nginx-badbots.conf": [
        '198.51.100.9 - - [19/Dec/2026:12:00:00 +0000] "GET /.env HTTP/1.1" 403 146 "-" "Scanner"',
        '198.51.100.9 - - [19/Dec/2026:12:00:00 +0000] "GET /api/../../etc/passwd HTTP/1.1" 400 150 "-" "Scanner"',
    ],
    "homesense-auth-bruteforce.conf": [
        '198.51.100.12 - - [19/Dec/2026:12:00:00 +0000] "POST /auth/login HTTP/1.1" 401 42 "-" "python-requests"',
        '198.51.100.12 - - [19/Dec/2026:12:00:00 +0000] "POST /auth/signup HTTP/1.1" 429 102 "-" "bot"',
    ],
    "homesense-heavy-abuse.conf": [
        '198.51.100.20 - - [19/Dec/2026:12:00:00 +0000] "POST /plants/upload-identify HTTP/1.1" 429 102 "-" "bot"',
        '198.51.100.20 - - [19/Dec/2026:12:00:00 +0000] "POST /plants/raycast HTTP/1.1" 429 102 "-" "bot"',
    ],
}

for fname, lines in samples.items():
    text = Path("deploy/firewall/fail2ban/filter.d", fname).read_text(encoding="utf-8")
    pats, in_fail = [], False
    for line in text.splitlines():
        if line.startswith("failregex ="):
            in_fail = True
            pats.append(line.split("=", 1)[1].strip())
        elif in_fail and line.startswith(" "):
            pats.append(line.strip())
        elif in_fail:
            break
    regexes = [re.compile(p.replace("<HOST>", r"(?:\d{1,3}\.){3}\d{1,3}")) for p in pats if p]
    for s in lines:
        assert any(r.search(s) for r in regexes), f"No match in {fname}: {s}"
print("All Fail2ban regex checks passed!")
'@ | python -
```

### 6.5 Tier 1 Nginx, Firewall & Fail2ban Checks (Linux Server)

```bash
# 1. Nginx configuration validation & reload
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
sudo cp deploy/nginx/conf.d/homesense.conf /etc/nginx/conf.d/homesense.conf
sudo nginx -t && sudo systemctl reload nginx

# 2. Verify edge 429 throttling on /auth/login
for i in $(seq 1 10); do
  curl -s -o /dev/null -w "Req $i: HTTP %{http_code}\n" -X POST https://api.homesense.example.com/auth/login
done

# 3. Verify scanner & traversal blocking
curl -s -o /dev/null -w "Dotenv probe: HTTP %{http_code}\n" https://api.homesense.example.com/.env
curl -s -o /dev/null -w "Traversal probe: HTTP %{http_code}\n" --path-as-is https://api.homesense.example.com/api/../../etc/passwd

# 4. Preview UFW rules safely before applying (or validate nftables syntax)
sudo bash deploy/firewall/ufw-setup.sh --dry-run
sudo nft -c -f deploy/firewall/nftables.conf

# 5. Validate Fail2ban jails and test filter matching against live logs
sudo cp deploy/firewall/fail2ban/jail.d/homesense.local /etc/fail2ban/jail.d/
sudo cp deploy/firewall/fail2ban/filter.d/*.conf /etc/fail2ban/filter.d/
sudo fail2ban-client -t && sudo systemctl reload fail2ban
sudo fail2ban-regex /var/log/nginx/homesense_access.log /etc/fail2ban/filter.d/homesense-nginx-limit-req.conf
sudo fail2ban-client status homesense-nginx-limit-req
```

### 6.6 Nightly Backup Service & Full DR Drill (Linux Server)

```bash
# Install systemd service & nightly timer (02:00 UTC)
sudo cp deploy/backup/homesense-backup.service deploy/backup/homesense-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now homesense-backup.timer
sudo systemctl list-timers homesense-backup.timer

# Trigger an immediate test backup (includes mongodump + off-site upload + verify drill)
sudo systemctl start homesense-backup.service
sudo journalctl -u homesense-backup.service -n 50 --no-pager

# Run a manual non-destructive DR drill
sudo bash deploy/backup/run-restore.sh --latest --verify-only

# Full recovery from off-site storage (only during actual DR or staging test)
sudo bash deploy/backup/run-restore.sh --backup-file homesense_backup_<TIMESTAMP>.tar.gz.enc --offsite
```

---

## 7. Implementation & Deployment Checklist

- [x] Tier 2 FastAPI `RateLimitMiddleware` implemented and wired into `app/main.py`
- [x] `GET /health` liveness endpoint added and exempted from throttling
- [x] Tier 1 Nginx `limit_req_zone` / `limit_conn_zone` configs created
- [x] UFW, `nftables`, and Fail2ban jail/filter configs created
- [x] Chunked AES-256-GCM / SHA-256 backup & restore scripts created
- [x] Nightly `cron` and `systemd` timer/service wrappers created
- [x] `.env.example` and `.gitignore` updated
- [x] Automated tests (14/14 passing) and Fail2ban regex checks passed locally
- [ ] Replace `api.homesense.example.com` and TLS cert paths in `deploy/nginx/conf.d/homesense.conf`
- [ ] Generate `BACKUP_ENCRYPTION_KEY`, store it in HashiCorp Vault (`secret/aiProj`), and save an offline escrow copy
- [ ] Set `TRUST_PROXY_HEADERS=true` in production backend env (only after Nginx is live and port `8000` is blocked)
- [ ] Configure off-site storage credentials (`BACKUP_OFFSITE_BACKEND=s3` or `rclone`) in `/etc/homesense/backup.env` (`chmod 600`)
- [ ] Run `nginx -t`, `ufw-setup.sh` (or `nft -c -f`), and `fail2ban-client -t` on the target Linux host
- [ ] Run one full live `mongodump` → off-site upload → `run-restore.sh --latest --verify-only` drill and record actual `rto_seconds`

---

## 8. Important Pre-Deployment Notes & Caveats

- **`SECRET_KEY` consistency:** `RateLimitMiddleware` reads `SECRET_KEY` / `ALGORITHM` from environment variables (matching `app/security.py`). If `SECRET_KEY` is later migrated into HashiCorp Vault instead of `.env`, update `extract_verified_user_id()` in `app/middleware/rate_limiter.py` to pull the same secret so valid user JWTs aren't downgraded to IP buckets.
- **Linux tools not run locally:** On Windows, `nginx -t`, `ufw-setup.sh`, `nft -c -f`, `fail2ban-client -t`, and live `mongodump`/`mongorestore`/Vault/S3/`rclone` executions must be verified on the target Linux host before production cutover.
- **Multi-worker deployments:** If running Gunicorn/Uvicorn with `--workers > 1`, configure `REDIS_URL` so Tier 2 counters and concurrency state are shared across all worker processes.
- **Backup key escrow:** Losing `BACKUP_ENCRYPTION_KEY` (or passphrase) makes encrypted backups **permanently unrecoverable** by design—always store an offline copy outside the server and Vault cluster.
- **Push status:** Changes are committed locally on branch `Phase4(Abdur-Rahman)-Infosec` (`b7eefff`). Run `git push origin Phase4(Abdur-Rahman)-Infosec` when ready to publish.
