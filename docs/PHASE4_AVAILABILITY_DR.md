# Phase 4: Availability & Disaster Recovery

This document covers deployment, verification, and incident-response procedures for the Phase 4 controls added to **HomeSenseBackend (FloraTwin AI)**.

## Architecture Overview

```mermaid
flowchart LR
    Client["Client App / Internet"] --> FW["Host Firewall\n(UFW / nftables + Fail2ban IPS)"]
    FW -->|"80/443 only"| Nginx["Tier 1: Nginx Edge\nlimit_req_zone / limit_conn_zone\nTLS 1.2/1.3 & Headers"]
    Nginx -->|"127.0.0.1:8000\nX-Forwarded-For"| API["Tier 2: FastAPI Middleware\nPer-User JWT / Per-IP Sliding Window\n+ Concurrency Guards"]
    API --> Heavy["Heavy Endpoints\n(ML Inference & Raycasting)"]
    API --> DB[("MongoDB\n(27017 internal)")]
    API --> Vault[("HashiCorp Vault\n(8200 internal)")]
    Backup["Nightly Cron / systemd Timer\n(02:00 UTC)"] -->|"mongodump + uploads\nAES-256-GCM + SHA-256"| Offsite[("Off-Site Storage\nS3 / rclone / NFS")]
    Offsite -->|"Sub-15-min RTO"| Restore["scripts/backup/restore.py\n(Verify + Decrypt + Restore)"]
```

## 1. Two-Tier Rate Limiting

### Tier 1 — Nginx Edge (`deploy/nginx/`)
- `deploy/nginx/nginx.conf` defines per-IP `limit_req_zone` and `limit_conn_zone` buckets and returns HTTP `429` with JSON bodies and `Retry-After`.
- `deploy/nginx/conf.d/homesense.conf` maps route classes, enforces TLS 1.2/1.3, tightens upload sizes/timeouts, adds security headers, and blocks scanner paths (`.env`, `.git`, `wp-admin`, traversal sequences).

| Tier | Nginx Zone | Nginx Rate (Burst) | FastAPI Tier 2 Limit | Concurrency Cap | Routes |
| --- | --- | --- | --- | --- | --- |
| Auth | `auth_strict` | `5r/m` (`burst=3`) | `5 / 60s` (IP-scoped) | — | `POST /auth/login`, `POST /auth/signup` |
| ML Inference | `heavy_inference` | `10r/m` (`burst=4`) | `10 / 60s` (user/IP) | 2/user, 6 global | `POST /plants/upload-identify`, `POST /plants/diagnose` |
| Raycasting | `heavy_raycast` | `6r/m` (`burst=2`) | `6 / 60s` (user/IP) | 1/user, 4 global | `/raycast/*`, `/plants/raycast/*`, `/lighting/raycast/*`, `/spatial/raycast/*` |
| Notify Test | `notify_test` | `5r/m` (`burst=2`) | `5 / 60s` (user/IP) | — | `POST /notifications/test-weather-relocation` |
| Weather Proxy | `weather_proxy` | `30r/m` (`burst=10`) | `20 / 60s` (user/IP) | — | `/weather/*` |
| General API | `api_general` | `10r/s` (`burst=20`) | `60 / 60s` (user/IP) | — | All other routes |
| Health | Exempt | Unlimited | Exempt | — | `GET /`, `GET /health` |

### Tier 2 — FastAPI Middleware (`app/middleware/rate_limiter.py`)
- Registered inside `app/main.py` before `CORSMiddleware` so even `429` responses carry CORS headers and expose `X-RateLimit-*` / `Retry-After`.
- **Per-user isolation**: Extracts `sub` only after verifying JWT signature & expiration (`HS256` / `SECRET_KEY`). Invalid or forged tokens fall back to the caller IP bucket.
- **Anti-spoofing**: Honors `X-Forwarded-For` / `X-Real-IP` only when `TRUST_PROXY_HEADERS=true` **and** the peer socket is within `TRUSTED_PROXY_CIDRS` (walks right-to-left to the first untrusted IP).
- **Horizontal scaling**: Set `REDIS_URL=redis://127.0.0.1:6379/0` to switch from bounded in-memory sliding windows to atomic Redis Lua scripts.
- **SIEM / IPS logging**: Emits structured JSON warning logs (`event: rate_limit_rejected`) on `429` and concurrency rejections, hashing user identifiers with SHA-256.

### Deployment Commands (Linux)
```bash
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
sudo cp deploy/nginx/conf.d/homesense.conf /etc/nginx/conf.d/homesense.conf
sudo nginx -t && sudo systemctl reload nginx
```
> Set `TRUST_PROXY_HEADERS=true` in the backend environment only when Nginx sits in front of FastAPI and port `8000` is blocked from direct external traffic.

## 2. Firewall & IPS Rules (`deploy/firewall/`)

- **UFW**: `sudo bash deploy/firewall/ufw-setup.sh --dry-run` (remove `--dry-run` to apply). Default-deny incoming, rate-limits SSH (`22/tcp`), permits only `80/tcp` and `443/tcp`, and explicitly denies direct external access to `8000` (FastAPI), `27017` (MongoDB), `8200` (Vault), and `6379` (Redis).
- **nftables** (alternative): `sudo nft -c -f deploy/firewall/nftables.conf` validates syntax; provides dynamic per-source connection flood guards on `80/443` and SSH plus ICMP rate limiting.
- **Fail2ban IPS** (`deploy/firewall/fail2ban/`): Progressive banning (`bantime.increment = true`, up to `24h`) across four jails:
  - `homesense-nginx-limit-req`: repeated `429` / `limit_req` rejections
  - `homesense-nginx-badbots`: dotfile, admin panel, and traversal probes
  - `homesense-auth-bruteforce`: repeated `401`/`429` on `/auth/login` or `/auth/signup`
  - `homesense-heavy-abuse`: abusive bursts against inference & raycasting endpoints

```bash
sudo cp deploy/firewall/fail2ban/jail.d/homesense.local /etc/fail2ban/jail.d/
sudo cp deploy/firewall/fail2ban/filter.d/*.conf /etc/fail2ban/filter.d/
sudo fail2ban-client -t && sudo systemctl reload fail2ban
```

## 3. Nightly Off-Site Encrypted Backups & Sub-15-Minute RTO

### Cryptographic Design (`scripts/backup/crypto_utils.py`)
- **Confidentiality & Authenticity**: Chunked **AES-256-GCM** (4 MiB chunks) with per-chunk derived nonces and authenticated headers/final-chunk flags (`AAD`), preventing bit-flips, chunk reordering, swaps, and truncation.
- **Key Management**: Accepts a 32-byte raw key (`BACKUP_ENCRYPTION_KEY`, base64/hex) or passphrase via Scrypt (`BACKUP_ENCRYPTION_PASSPHRASE`), resolved from environment or HashiCorp Vault (`secret/aiProj`). Never hardcode keys in source control.
- **Integrity Chain**:
  1. Per-file SHA-256 digests inside `<id>.manifest.json`.
  2. Plaintext `.tar.gz` SHA-256 digest inside manifest.
  3. Encrypted `.tar.gz.enc` SHA-256 digest inside manifest **and** `<id>.sha256` sidecar (`sha256sum -c` compatible).
  4. Optional HMAC-SHA256 manifest signature (`BACKUP_SIGNING_KEY`, or raw AES key when used).

### Generate a Backup Key
```bash
python -c "from scripts.backup.crypto_utils import generate_raw_key_b64; print(generate_raw_key_b64())"
```
Store the output in HashiCorp Vault under `BACKUP_ENCRYPTION_KEY` (and keep an offline recovery copy in a password manager/escrow).

### Schedule Nightly Backups (02:00 UTC)
- **systemd timer** (recommended):
  ```bash
  sudo cp deploy/backup/homesense-backup.service deploy/backup/homesense-backup.timer /etc/systemd/system/
  sudo systemctl daemon-reload
  sudo systemctl enable --now homesense-backup.timer
  ```
- **cron** (alternative):
  ```bash
  sudo cp deploy/backup/homesense-backup.cron /etc/cron.d/homesense-backup
  sudo chmod 644 /etc/cron.d/homesense-backup
  ```

Supported off-site backends (`BACKUP_OFFSITE_BACKEND`):
- `s3` (AWS S3 / Cloudflare R2 / MinIO via `aws` CLI or `boto3`, with server-side `AES256`)
- `rclone` (any configured remote with `--checksum`)
- `local` (NFS/NAS/mounted off-site volume with post-copy SHA-256 verification)

### Disaster Recovery Runbook (Target RTO: ≤ 15 Minutes / 900s)

| Phase | Target Time | Action |
| --- | --- | --- |
| 1. Fetch off-site bundle | ~1–3 min | Pull latest `.tar.gz.enc`, `.manifest.json`, `.sha256` |
| 2. Verify SHA-256 & HMAC | < 15 sec | Constant-time sidecar + manifest checks |
| 3. Decrypt AES-256-GCM | < 1 min | Authenticated chunked decryption |
| 4. Safe extract & file verify | < 2 min | Tar-Slip blocked extraction + per-file SHA-256 |
| 5. `mongorestore` & smoke test | ~2–5 min | Restore MongoDB archive & probe `/health` |
| **Total RTO** | **~6–11 min** | **≤ 15 min SLA (900s)** |

Run a non-destructive DR verification drill (does not overwrite live files or DB):
```bash
sudo bash deploy/backup/run-restore.sh --latest --verify-only
```

Execute a full recovery from off-site storage:
```bash
sudo bash deploy/backup/run-restore.sh --backup-file homesense_backup_<TIMESTAMP>.tar.gz.enc --offsite
```
