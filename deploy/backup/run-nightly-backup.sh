#!/usr/bin/env bash
# HomeSense / FloraTwin AI — Nightly Encrypted Off-Site Backup Wrapper
# Uses flock to prevent overlapping runs and umask 077 so backups are owner-only.

set -euo pipefail
umask 077

APP_DIR="${APP_DIR:-/opt/homesense/HomeSenseBackend}"
ENV_FILE="${ENV_FILE:-/etc/homesense/backup.env}"
LOCK_FILE="${LOCK_FILE:-/var/lock/homesense-backup.lock}"
LOG_FILE="${LOG_FILE:-/var/log/homesense-backup.log}"
PYTHON_BIN="${PYTHON_BIN:-${APP_DIR}/venv/bin/python}"

mkdir -p "$(dirname "$LOCK_FILE")" "$(dirname "$LOG_FILE")"

if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
fi

exec 200>"$LOCK_FILE"
if ! flock -n 200; then
    echo "$(date -u +"%Y-%m-%dT%H:%M:%SZ") [SKIP] Another backup job is already running." | tee -a "$LOG_FILE"
    exit 0
fi

cd "$APP_DIR"
echo "$(date -u +"%Y-%m-%dT%H:%M:%SZ") [START] Running nightly encrypted backup..." | tee -a "$LOG_FILE"

"$PYTHON_BIN" -m scripts.backup.backup \
    --output-dir "${BACKUP_LOCAL_DIR:-/var/backups/homesense}" \
    --offsite-backend "${BACKUP_OFFSITE_BACKEND:-s3}" \
    --offsite-target "${BACKUP_OFFSITE_TARGET:-}" \
    --retention-days "${BACKUP_RETENTION_DAYS:-30}" \
    --min-keep "${BACKUP_MIN_KEEP:-3}" \
    2>&1 | tee -a "$LOG_FILE"

# Optional automated integrity drill after backup (set BACKUP_VERIFY_AFTER=true)
if [[ "${BACKUP_VERIFY_AFTER:-true}" == "true" ]]; then
    echo "$(date -u +"%Y-%m-%dT%H:%M:%SZ") [VERIFY] Running verify-only DR drill on latest backup..." | tee -a "$LOG_FILE"
    "$PYTHON_BIN" -m scripts.backup.restore \
        --latest \
        --backup-dir "${BACKUP_LOCAL_DIR:-/var/backups/homesense}" \
        --verify-only \
        --rto-target-seconds 900 \
        2>&1 | tee -a "$LOG_FILE"
fi

echo "$(date -u +"%Y-%m-%dT%H:%M:%SZ") [DONE] Nightly backup cycle completed." | tee -a "$LOG_FILE"
