#!/usr/bin/env bash
# HomeSense / FloraTwin AI — One-Command Disaster Recovery Restore (Sub-15-Min RTO)
#
# Usage:
#   sudo bash deploy/backup/run-restore.sh --latest
#   sudo bash deploy/backup/run-restore.sh --latest --verify-only
#   sudo bash deploy/backup/run-restore.sh --backup-file homesense_backup_20261219T020000Z.tar.gz.enc --offsite

set -euo pipefail
umask 077

APP_DIR="${APP_DIR:-/opt/homesense/HomeSenseBackend}"
ENV_FILE="${ENV_FILE:-/etc/homesense/backup.env}"
PYTHON_BIN="${PYTHON_BIN:-${APP_DIR}/venv/bin/python}"
RESTORE_TARGET="${RESTORE_TARGET:-/var/lib/homesense/restored}"
RESTORE_ARGS=()
RESTORE_DB=true
USE_OFFSITE=false

if [[ -f "$ENV_FILE" ]]; then
    set -a
    # shellcheck disable=SC1090
    source "$ENV_FILE"
    set +a
fi

for arg in "$@"; do
    case "$arg" in
        --verify-only)
            RESTORE_DB=false
            RESTORE_ARGS+=("--verify-only")
            ;;
        --offsite)
            USE_OFFSITE=true
            ;;
        *)
            RESTORE_ARGS+=("$arg")
            ;;
    esac
done

if [[ "$USE_OFFSITE" == "true" ]]; then
    RESTORE_ARGS+=("--offsite-backend" "${BACKUP_OFFSITE_BACKEND:-s3}")
    RESTORE_ARGS+=("--offsite-target" "${BACKUP_OFFSITE_TARGET:-}")
fi

if [[ "$RESTORE_DB" == "true" ]]; then
    RESTORE_ARGS+=("--restore-db")
fi

cd "$APP_DIR"
START_TS=$(date +%s)
echo "$(date -u +"%Y-%m-%dT%H:%M:%SZ") [DR START] Initiating restore (RTO target: <= 900s)..."

"$PYTHON_BIN" -m scripts.backup.restore \
    --backup-dir "${BACKUP_LOCAL_DIR:-/var/backups/homesense}" \
    --output-dir "$RESTORE_TARGET" \
    --rto-target-seconds 900 \
    "${RESTORE_ARGS[@]}"

END_TS=$(date +%s)
ELAPSED=$((END_TS - START_TS))
echo "$(date -u +"%Y-%m-%dT%H:%M:%SZ") [DR DONE] Total wrapper elapsed time: ${ELAPSED}s (target <= 900s)."
