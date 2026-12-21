# Phase 4: Beginner Implementation Guide

This guide covers the availability protections that remain in Phase 4:
application rate limiting and Nginx. Host firewall, Fail2ban, backup, and
restore systems are not part of this version.

## What you are implementing

The project already contains the application rate limiter and Linux deployment
templates. Your job is to test the Python code, then configure and verify the
Linux server components.

In everyday terms:

- **Rate limit:** a cap on how many requests are allowed within a period.
- **HTTP 429:** the server is telling a caller to slow down.
- **Nginx:** the public front door in front of the Python API.
- **Redis:** an optional shared counter store when multiple API workers run.

## Step 1 - Open the project in PowerShell

Open PowerShell in the repository folder:

```powershell
Set-Location "D:\University\Semester Three\CS 353 Information Security\Semester Project\HomeSenseBackend"
git status --short
python --version
```

The repository does not have a root `requirements.txt` or `pyproject.toml`.
Use the Python environment already configured for the project in VS Code or
follow the dependency setup provided by your project team. Do not install a
guessed set of packages.

If the project already uses a virtual environment, activate it:

```powershell
.\.venv\Scripts\Activate.ps1
```

## Step 2 - Run the application rate-limit tests

These commands work on Windows and Linux when run from the project root:

```powershell
python -m py_compile app\main.py app\middleware\__init__.py app\middleware\rate_limiter.py
python -m pytest -v tests\test_phase4_rate_limiting.py
```

Expected result: eight tests pass. They check user/IP rate counting, login
limits, trusted proxy behavior, health-check exemptions, concurrency caps,
and cleanup of old counters.

If a test fails because a Python package is missing, use the project's
approved dependency setup. Do not count a failed run as successful evidence.

## Step 3 - Optional local API check

If the API's dependencies and environment are configured, start it on the
local computer:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open another PowerShell window and check the health route:

```powershell
Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing
```

The health endpoint should respond with HTTP 200 and is exempt from rate
limits. A repeated-login demonstration is optional; use a local test account
only, and do not send repeated login attempts to a production service.

For local development, leave `TRUST_PROXY_HEADERS=false`. Only enable proxy
header trust after Nginx is in front of FastAPI and the public cannot connect
directly to port `8000`.

## Step 4 - Configure rate-limit settings

The example values are in [`.env.example`](../.env.example). The main settings
to understand are:

- `RATE_LIMIT_ENABLED`: turns the application limiter on or off.
- `RL_AUTH_LIMIT` and `RL_AUTH_WINDOW_SECONDS`: login/signup limit.
- `RL_INFERENCE_LIMIT` and `RL_INFERENCE_WINDOW_SECONDS`: image-analysis
  limit.
- `RL_RAYCAST_LIMIT` and `RL_RAYCAST_WINDOW_SECONDS`: raycasting limit.
- `TRUST_PROXY_HEADERS` and `TRUSTED_PROXY_CIDRS`: control which proxy IP
  information the application trusts.
- `REDIS_URL`: optional Redis address for a multi-worker deployment.

Do not place secrets in `.env.example` or commit them to Git.

## Step 5 - Deploy Nginx on Linux

The following are Linux commands. Do not run them in Windows PowerShell.

Before installation:

1. Replace the example hostname and TLS certificate paths in
   `deploy/nginx/conf.d/homesense.conf`.
2. Back up the host's current Nginx configuration.
3. Confirm the application is listening on the expected local address and
   port.

Install and validate:

```bash
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
sudo cp deploy/nginx/conf.d/homesense.conf /etc/nginx/conf.d/homesense.conf
sudo nginx -t
sudo systemctl reload nginx
```

`sudo nginx -t` checks the configuration. Only reload when the check succeeds.

## Step 6 - Verify Nginx on Linux

After Nginx passes `sudo nginx -t` and has been reloaded, test route limits
using a staging API domain that you own or are authorized to test. Do not send
repeated test requests to an unrelated service.

## Completion checklist

- [ ] The rate-limit tests pass on Windows or Linux.
- [ ] The real hostname and TLS paths are set on the Linux server.
- [ ] Nginx configuration passes `sudo nginx -t`.
- [ ] Proxy headers are trusted only from the configured Nginx network.

## What this guide does not cover

This guide does not include host firewall configuration, Fail2ban, automated
backups, off-site copies, backup scheduling, or database/file restore
procedures. Those components have been removed from this Phase 4 scope.
