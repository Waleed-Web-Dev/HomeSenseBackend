# Phase 4: Availability & Disaster Recovery

This document covers deployment, verification, and incident-response procedures for the Phase 4 controls added to **HomeSenseBackend (FloraTwin AI)**.

## Start Here: Plain-English Summary

Phase 4 adds two kinds of protection:

1. **Keep the API available:** slow down a caller that sends too many requests,
   limit simultaneous expensive work, and block direct public access to
   internal services.
2. **Recover safely after data loss:** make encrypted backups, copy them away
   from the application server, and check them before restoring.

The code and configuration files are already in the repository. This document
describes how the pieces fit together and how to deploy them. Since you are
working on Windows, you can run the Python tests and local backup demo there.
The Nginx, firewall, Fail2ban, and scheduled-backup instructions below are for
the production **Linux server**, not Windows PowerShell.

For a step-by-step Windows walkthrough, see
[`PHASE4_IMPLEMENTATION_GUIDE.md`](PHASE4_IMPLEMENTATION_GUIDE.md). For a
presentation script, see
[`PHASE4_PRESENTATION_DIALOGUE.md`](PHASE4_PRESENTATION_DIALOGUE.md).

### Words used in this document

| Word | Meaning |
| --- | --- |
| API | The part of the application that receives requests from the client. |
| Rate limit | A maximum number of requests allowed during a time period. |
| `429` | The HTTP response code meaning "too many requests." |
| Nginx | A front-door web server that receives public web traffic before the API. |
| Firewall | A set of rules controlling which network connections can reach the server. |
| Fail2ban | A Linux tool that blocks IP addresses after repeated suspicious activity. |
| Backup | A protected copy of data that can be used to recover after a failure. |
| Off-site | Stored somewhere separate from the application server. |
| AES-256-GCM | Encryption that hides backup contents and detects changes to them. |
| SHA-256 checksum | A fingerprint used to notice if a file has changed or been damaged. |
| RTO | Recovery Time Objective: the maximum recovery time we aim to meet. Here the target is 15 minutes. |

## Architecture Overview

The diagram shows the request path from the internet to the API. The firewall
and Nginx are the public-facing layers. MongoDB, Vault, and Redis are internal
services. The backup path is separate: it makes an encrypted copy and sends it
to off-site storage so it can be checked and restored later.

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

**In plain English:** requests are checked twice. Nginx checks them at the
public entrance. FastAPI checks them again inside the application. This gives
an early traffic filter and a second check that understands application routes
and authenticated users.

### Tier 1 — Nginx Edge (`deploy/nginx/`)
- `deploy/nginx/nginx.conf` sets request and simultaneous-connection limits per IP address. If a caller exceeds a limit, Nginx returns HTTP `429` and a `Retry-After` header.
- `deploy/nginx/conf.d/homesense.conf` applies stricter rules to selected routes, requires secure HTTPS settings, limits upload sizes and waiting times, adds browser security headers, and blocks common automated scans.

The table below gives the limits for each route group. For example,
`5 / 60s` means at most five requests in one minute at the FastAPI layer.
`2/user` means no more than two matching expensive requests can run at the
same time for one user. A dash means no separate simultaneous-request cap.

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
- FastAPI is the Python web framework used by the API. Middleware is code that checks requests before they reach a route.
- If a valid login token identifies a user, most limits are counted separately for that user. An invalid token does not create a new identity; the caller is counted by IP address instead.
- Login and signup are always counted by IP address. This helps slow password-guessing attempts.
- The API trusts forwarded client-IP headers only when explicitly configured to trust the proxy that sent them. Otherwise, a caller could fake those headers.
- Without Redis, limits are kept in the memory of one application process. If several API workers are running, Redis is needed to share those counters between them.
- When a request is rejected, the application writes a structured security log. It hashes user identifiers to avoid putting the actual identifier in that log.

`CORSMiddleware` is the part that adds browser cross-origin response headers.
The middleware order is arranged so a rate-limit response can still include
those headers.

### Deploy Nginx (Linux server only)

These are Linux shell commands. Do not paste them into Windows PowerShell.
Before copying, replace example domain and certificate paths in the Nginx
configuration and preserve any existing server configuration.

```bash
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
sudo cp deploy/nginx/conf.d/homesense.conf /etc/nginx/conf.d/homesense.conf
sudo nginx -t && sudo systemctl reload nginx
```
`nginx -t` checks the configuration. Reload only if that check succeeds.
Set `TRUST_PROXY_HEADERS=true` in the backend environment only after Nginx is
in front of FastAPI and outside users cannot connect directly to port `8000`.

## 2. Firewall & IPS Rules (`deploy/firewall/`)

- **Firewall in simple terms:** it decides which network ports can be reached. The supplied rules allow public web traffic but keep the API and data services private.
- **UFW:** a common Linux firewall tool. Run `sudo bash deploy/firewall/ufw-setup.sh --dry-run` to preview. Remove `--dry-run` only when ready to apply. The rules limit SSH and deny public access to ports `8000` (API), `27017` (MongoDB), `8200` (Vault), and `6379` (Redis).
- **nftables:** an alternative Linux firewall system. Do not enable both firewall configurations without understanding how they interact. `sudo nft -c -f deploy/firewall/nftables.conf` checks the rules without applying them.
- **Fail2ban:** watches server logs and temporarily blocks IP addresses that repeatedly trigger suspicious events. A jail is a named set of detection rules. These four jails watch:
  - `homesense-nginx-limit-req`: repeated `429` / `limit_req` rejections
  - `homesense-nginx-badbots`: dotfile, admin panel, and traversal probes
  - `homesense-auth-bruteforce`: repeated `401`/`429` on `/auth/login` or `/auth/signup`
  - `homesense-heavy-abuse`: abusive bursts against inference & raycasting endpoints

Check that SSH access will remain available before applying firewall rules.
Keep an existing server session open and ensure console access is available;
incorrect rules can lock you out.

The following commands are for a Linux server:

```bash
sudo cp deploy/firewall/fail2ban/jail.d/homesense.local /etc/fail2ban/jail.d/
sudo cp deploy/firewall/fail2ban/filter.d/*.conf /etc/fail2ban/filter.d/
sudo fail2ban-client -t && sudo systemctl reload fail2ban
```

## 3. Nightly Off-Site Encrypted Backups & Sub-15-Minute RTO

**In plain English:** on a schedule, the backup tool gathers selected data,
compresses it, encrypts it, creates checksums, and copies it to a separate
storage location. During recovery, it checks the files before it decrypts or
restores them.

### Cryptographic Design (`scripts/backup/crypto_utils.py`)
- **AES-256-GCM:** encrypts the backup and checks that encrypted data has not been changed. Large backups are processed in 4 MiB chunks to keep memory use manageable.
- **Encryption key:** supplied through `BACKUP_ENCRYPTION_KEY`, a passphrase in `BACKUP_ENCRYPTION_PASSPHRASE`, or the configured Vault lookup. The key must not be committed to Git. Losing the key means the backup cannot be decrypted.
- **Checksums:** SHA-256 creates a fingerprint of a file. The restore tool compares fingerprints at several stages to detect missing or changed files.
- **Manifest:** a JSON description of the backup, including which files it contains and their fingerprints. An optional HMAC signature helps confirm that the manifest itself has not been changed.

### Generate a Backup Key
```bash
python -c "from scripts.backup.crypto_utils import generate_raw_key_b64; print(generate_raw_key_b64())"
```
This command prints a secret key. Use it only when setting up production
backups. Store the key in HashiCorp Vault and keep a separate offline recovery
copy in an approved password manager or escrow. Never commit the printed key.

### Schedule Nightly Backups (02:00 UTC)

These scheduling instructions are for Linux. A systemd timer or cron starts
the backup automatically; they are not Windows Task Scheduler instructions.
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
- `s3`: compatible object storage, such as AWS S3, configured with credentials.
- `rclone`: a remote destination configured in rclone.
- `local`: a mounted separate drive, NFS, or NAS that can be reached by the server.

For a classroom Windows demo, `local` can point to a temporary test folder. That
proves the local backup flow only; it is not a real off-site or cloud backup.

### Disaster Recovery Runbook (Target RTO: ≤ 15 Minutes / 900s)

RTO means the maximum time the system aims to take to recover. The timings
below are estimates, not a guarantee. A real production recovery drill must
measure the complete process using the actual server, network, backup size,
and database.

| Phase | Target Time | Action |
| --- | --- | --- |
| 1. Fetch off-site bundle | ~1–3 min | Pull latest `.tar.gz.enc`, `.manifest.json`, `.sha256` |
| 2. Verify SHA-256 & HMAC | < 15 sec | Constant-time sidecar + manifest checks |
| 3. Decrypt AES-256-GCM | < 1 min | Authenticated chunked decryption |
| 4. Safe extract & file verify | < 2 min | Tar-Slip blocked extraction + per-file SHA-256 |
| 5. `mongorestore` & smoke test | ~2–5 min | Restore MongoDB archive & probe `/health` |
| **Total RTO** | **~6–11 min** | **≤ 15 min SLA (900s)** |

Run a non-destructive verification drill on the Linux server. It checks the
latest backup without restoring live files or the database:

```bash
sudo bash deploy/backup/run-restore.sh --latest --verify-only
```

Only during an approved recovery or staging test, perform a full recovery from
off-site storage. The full wrapper can restore MongoDB with `--drop`, which
may replace existing database contents. Verify the destination before running:

```bash
sudo bash deploy/backup/run-restore.sh --backup-file homesense_backup_<TIMESTAMP>.tar.gz.enc --offsite
```
