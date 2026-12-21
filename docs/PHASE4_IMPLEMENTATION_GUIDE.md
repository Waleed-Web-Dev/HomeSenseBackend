# Phase 4: Step-by-Step Implementation Guide

This guide explains how to validate the existing Phase 4 work on Windows, then
deploy and verify the Linux-only production components. It is based on
[`PHASE4_AVAILABILITY_DR.md`](PHASE4_AVAILABILITY_DR.md) and
[`PHASE4_CHANGES_AND_TESTING.md`](PHASE4_CHANGES_AND_TESTING.md).

## First, the short version

You do not need to write the Phase 4 features from scratch: their code and
configuration templates are already in the project. Your main job is to test
them, set real server details, and deploy the server-only parts.

If you are presenting from a Windows laptop, the simplest useful proof is:

1. Run the Python tests and show that they pass.
2. Make an encrypted backup from a small sample file.
3. Check and extract that backup.
4. Change a copy of the encrypted file and show that verification rejects it.

That is a **local code demonstration**. It is not the same as testing a live
Linux server, cloud storage, MongoDB recovery, or the real 15-minute recovery
target.

### Beginner glossary

| Term | Simple meaning |
| --- | --- |
| API | The application interface that receives requests. |
| Rate limit | A cap on how many requests are allowed within a time period. |
| HTTP `429` | The server is telling the caller to slow down because it sent too many requests. |
| Backup | A copy of data kept so it can be recovered later. |
| Restore | Checking a backup and using it to recover data. |
| Encryption key | A secret needed to unlock an encrypted backup. Keep it private and keep a separate recovery copy. |
| Off-site copy | A backup stored separately from the main server. A temporary folder on the same laptop is only a local test copy. |
| RTO | Recovery Time Objective: the maximum recovery time the team is aiming for. |
| PowerShell | The Windows terminal. Commands marked `powershell` are for Windows. |
| Linux shell | The terminal used on the server. Commands marked `bash` are not Windows commands. |

## Important: what is already implemented

The Phase 4 code and deployment templates are already in this repository. The
remaining work is to test them, provide environment-specific settings, deploy
the Linux services, and run a real backup/restore drill. Do not copy production
commands into PowerShell: Nginx, UFW/nftables, Fail2ban, cron, and systemd
configuration must be tested on the Linux host.

In the command examples, `--skip-db` means that the backup should not connect
to MongoDB, and `--verify-only` means check the backup without restoring it.
Use these options for the safe local sample-file demo.

## Phase 1 - Check the repository and Python environment on Windows

Open PowerShell in the repository root:

```powershell
Set-Location "D:\University\Semester Three\CS 353 Information Security\Semester Project\HomeSenseBackend"
git status --short
git branch --show-current
python --version
```

The repository currently has no root `requirements.txt` or `pyproject.toml`.
Use the project's already-configured Python environment (for example, the
interpreter selected in VS Code). Do not install a guessed set of application
dependencies. If a Phase 4 test reports a missing package, check with the
project owner for the intended dependency setup before installing it.

If you already use a virtual environment, activate it, for example:

```powershell
.\.venv\Scripts\Activate.ps1
```

If PowerShell says script execution is disabled, do not change the machine-wide
execution policy just for this project. Use the already-configured VS Code
interpreter or follow your course's approved environment setup.

## Phase 2 - Run the Phase 4 automated tests

Run the syntax check:

```powershell
python -m py_compile `
  app\main.py `
  app\middleware\__init__.py `
  app\middleware\rate_limiter.py `
  scripts\backup\__init__.py `
  scripts\backup\crypto_utils.py `
  scripts\backup\backup.py `
  scripts\backup\restore.py
```

Then run the focused Phase 4 tests:

```powershell
python -m pytest -v `
  tests\test_phase4_rate_limiting.py `
  tests\test_phase4_backups.py
```

The expected result is 14 passing tests. If a command fails because a module is
missing, resolve the project's Python environment first; do not treat a failed
test run as a passing verification.

## Phase 3 - Prepare a safe local backup drill on Windows

This drill uses a new, uniquely named folder under the Windows temporary
directory. It does not use or overwrite a real backup directory.

In the same PowerShell window, create a scratch folder and an example upload:

```powershell
$testRoot = Join-Path $env:TEMP ("homesense-phase4-" + [guid]::NewGuid().ToString("N"))
$uploads = Join-Path $testRoot "uploads"
$backupDir = Join-Path $testRoot "backups"
$offsiteDir = Join-Path $testRoot "offsite"
$restoreDir = Join-Path $testRoot "restored"
New-Item -ItemType Directory -Force $uploads, $backupDir, $offsiteDir | Out-Null
"Phase 4 backup drill" | Set-Content (Join-Path $uploads "drill.txt")
```

Generate a temporary encryption key in the current PowerShell process:

```powershell
$env:BACKUP_ENCRYPTION_KEY = python -c "from scripts.backup.crypto_utils import generate_raw_key_b64; print(generate_raw_key_b64())"
```

Keep the key in this process only. Do not paste it into a file, commit it, or
use a temporary test key for production backups.

Create an encrypted backup without MongoDB, and replicate it to the local
off-site test directory:

```powershell
python -m scripts.backup.backup `
  --skip-db `
  --uploads-dir $uploads `
  --output-dir $backupDir `
  --offsite-backend local `
  --offsite-target $offsiteDir `
  --no-vault
```

Confirm that the local and off-site directories contain the encrypted archive,
manifest, and SHA-256 sidecar:

```powershell
Get-ChildItem $backupDir
Get-ChildItem $offsiteDir
```

Run a non-destructive integrity and restore drill against the off-site copy:

```powershell
python -m scripts.backup.restore `
  --latest `
  --backup-dir $offsiteDir `
  --verify-only `
  --no-vault
```

Check the JSON output for successful verification and `rto_met: true`. This
measures the local test operation only; it is not evidence that production
recovery meets the 15-minute target.

To extract the test files without restoring a database:

```powershell
python -m scripts.backup.restore `
  --latest `
  --backup-dir $offsiteDir `
  --output-dir $restoreDir `
  --no-vault
Get-ChildItem $restoreDir -Recurse
```

The test directory is under `$env:TEMP` and has a unique name. After checking
that it contains only this drill's data, remove that exact folder if desired:

```powershell
Remove-Item -LiteralPath $testRoot -Recurse -Force
```

Do not run cleanup against the repository's `backups`, `.backup_offsite`, or
`restored` directories; they may contain data you need.

## Phase 4 - Test Tier 2 against a locally running API (optional)

Start the application using the project's normal local startup procedure. The
example below assumes the required application environment and services are
already configured:

```powershell
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a second PowerShell window, check the health endpoint:

```powershell
Invoke-WebRequest -Uri "http://127.0.0.1:8000/health" -UseBasicParsing
```

The health endpoint should return HTTP 200 and is exempt from rate limiting.
For a login rate-limit check, send six requests within one minute to
`POST /auth/login` using the request format expected by this application's
authentication route. With the default limit, the sixth request should be
rejected with HTTP 429 and a `Retry-After` header. The automated tests in Phase
2 are the reliable validation if local API dependencies or credentials are
not configured.

Do not set `TRUST_PROXY_HEADERS=true` for a direct local API test. Forwarded
headers are trusted only in production when requests arrive through the
configured trusted Nginx proxy and the API port is not publicly reachable.

## Phase 5 - Prepare the Linux production host

Perform these steps on the Linux host, not Windows:

1. Deploy the application and install its dependencies using the project's
   deployment procedure.
2. Set production environment variables in a protected environment file.
   Never commit keys, tokens, or cloud credentials.
3. Configure the real API domain and TLS certificate paths in
   `deploy/nginx/conf.d/homesense.conf`.
4. Configure a production `BACKUP_ENCRYPTION_KEY` in Vault and keep a separate
   offline recovery copy. Losing the key makes the encrypted backups
   unrecoverable.
5. Configure the selected off-site backend (`s3`, `rclone`, or `local`) and
   credentials.
6. If running multiple API workers, configure Redis so rate-limit state is
   shared between them.
7. Confirm there is a way to access the host console before changing firewall
   rules. A firewall mistake can disconnect SSH.

Only after Nginx is forwarding to FastAPI and external access to port 8000 is
blocked should the production backend environment set:

```env
TRUST_PROXY_HEADERS=true
```

Ensure `TRUSTED_PROXY_CIDRS` includes only the actual proxy networks. Do not
trust arbitrary client-supplied forwarding headers.

## Phase 6 - Deploy and validate Nginx

On the Linux host, first review the repository's Nginx configuration and back
up any existing host configuration. Replace the example hostname and TLS paths
before installation.

Install the files, validate the configuration, and reload only if validation
succeeds:

```bash
sudo cp deploy/nginx/nginx.conf /etc/nginx/nginx.conf
sudo cp deploy/nginx/conf.d/homesense.conf /etc/nginx/conf.d/homesense.conf
sudo nginx -t
sudo systemctl reload nginx
```

Verify HTTPS, the health endpoint, route rate limits, and blocked scanner paths
against your own staging or production host. Do not run probe tests against a
third-party system.

## Phase 7 - Apply the host firewall and Fail2ban

Choose the firewall system actually used by the host. Do not blindly enable
both UFW and nftables. Keep an existing SSH session open, confirm the SSH port
and any administrator allowlist, and have console access before applying
firewall changes.

For UFW, preview the supplied script before applying it:

```bash
sudo bash deploy/firewall/ufw-setup.sh --dry-run
```

Review the printed rules. Apply only after confirming they preserve your
administrative access:

```bash
sudo bash deploy/firewall/ufw-setup.sh
sudo ufw status verbose
```

If the host uses nftables instead, validate its ruleset first and apply it only
after review:

```bash
sudo nft -c -f deploy/firewall/nftables.conf
```

Install and validate Fail2ban:

```bash
sudo cp deploy/firewall/fail2ban/jail.d/homesense.local /etc/fail2ban/jail.d/
sudo cp deploy/firewall/fail2ban/filter.d/*.conf /etc/fail2ban/filter.d/
sudo fail2ban-client -t
sudo systemctl reload fail2ban
sudo fail2ban-client status
```

Check that the configured Nginx log paths match the actual paths on the host;
otherwise Fail2ban may start without monitoring the intended logs.

## Phase 8 - Enable nightly backups

On Linux, configure the backup environment file with restricted permissions.
Verify that the service's configured application path, Python executable,
backup directory, and writable paths match the actual deployment before
installing the systemd units.

Install the timer:

```bash
sudo cp deploy/backup/homesense-backup.service \
  deploy/backup/homesense-backup.timer \
  /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now homesense-backup.timer
sudo systemctl list-timers homesense-backup.timer
```

Trigger and inspect a test run:

```bash
sudo systemctl start homesense-backup.service
sudo journalctl -u homesense-backup.service -n 50 --no-pager
```

The timer is intended to run nightly at 02:00 UTC. Confirm the first backup
reached the off-site destination and its automatic verification completed.

## Phase 9 - Perform a disaster-recovery drill

Start with a verify-only drill. It checks the backup without writing restored
files or replacing the database:

```bash
sudo bash deploy/backup/run-restore.sh --latest --verify-only
```

For a full recovery, use a staging/recovery environment first. The wrapper's
full restore enables `mongorestore --drop`, which can replace existing
database contents. Confirm the destination, database, and operator approval
before running it:

```bash
sudo bash deploy/backup/run-restore.sh \
  --backup-file homesense_backup_<TIMESTAMP>.tar.gz.enc \
  --offsite
```

Record measured timings for retrieval, verification, decryption, extraction,
database restore, and health check. The target is an actual end-to-end RTO of
900 seconds or less; do not claim the target is met until a real drill has
measured it.

## Completion checklist

- [ ] Phase 4 Python tests pass on Windows.
- [ ] Local backup, off-site copy, and verify-only drill pass.
- [ ] Local `/health` endpoint responds with HTTP 200 (if API dependencies are
      available).
- [ ] Production hostname and TLS paths are configured.
- [ ] API port 8000 and database/service ports are not publicly reachable.
- [ ] Proxy headers are trusted only from the configured proxy networks.
- [ ] Firewall access was reviewed before application.
- [ ] Fail2ban is monitoring the correct Nginx logs.
- [ ] Encryption key is stored securely and has an offline recovery copy.
- [ ] Nightly backup timer is enabled and a backup reached off-site storage.
- [ ] Verify-only drill passes.
- [ ] Full restore was tested in staging and actual RTO was recorded.

## Presentation demo - Windows

For a short live demonstration, show the automated tests first, then the
encrypted backup drill from Phase 3. Run the backup drill from one PowerShell
window so its temporary key remains available for both backup and restore.
Use only the uniquely named `$testRoot` under `$env:TEMP`; do not point this
demo at real backups or a production database.

To demonstrate tamper detection without damaging the valid demo backup, copy
the encrypted archive and its two companion files into a separate folder, then
flip one byte in the copied archive:

```powershell
$archive = Get-ChildItem $backupDir -Filter '*.tar.gz.enc' | Select-Object -First 1
$stem = $archive.Name.Substring(0, $archive.Name.Length - '.tar.gz.enc'.Length)
New-Item -ItemType Directory -Force $tamperDir | Out-Null
Copy-Item $archive.FullName $tamperDir
Copy-Item (Join-Path $backupDir ($stem + '.manifest.json')) $tamperDir
Copy-Item (Join-Path $backupDir ($stem + '.sha256')) $tamperDir

$tamperedArchive = Join-Path $tamperDir $archive.Name
$bytes = [System.IO.File]::ReadAllBytes($tamperedArchive)
$bytes[$bytes.Length - 1] = $bytes[$bytes.Length - 1] -bxor 1
[System.IO.File]::WriteAllBytes($tamperedArchive, $bytes)

python -m scripts.backup.restore `
  --backup-file $tamperedArchive `
  --verify-only `
  --no-vault
```

The tamper command is expected to report a SHA-256 integrity failure and exit
with code 1. That failure is the successful security result; explain this
before running it. The original backup remains intact.

The Windows demonstration proves the code paths locally: rate-limit and backup
tests pass, a small local encrypted backup can be verified and extracted, and
tampering is detected. It does **not** prove live MongoDB recovery, Vault or
cloud off-site access, Linux firewall/Nginx/Fail2ban deployment, or the
production 15-minute RTO. A tiny local test's `rto_met: true` is functional
evidence only; the production RTO must be measured in a staging recovery drill.
