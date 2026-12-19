#!/usr/bin/env bash
# HomeSense / FloraTwin AI — Hardened UFW Host Firewall Setup
# Usage:
#   sudo bash deploy/firewall/ufw-setup.sh --dry-run   # preview rules
#   sudo bash deploy/firewall/ufw-setup.sh             # apply rules
#
# Optional env vars:
#   SSH_PORT=22                SSH daemon port (rate-limited)
#   ADMIN_CIDR=203.0.113.0/24  Restrict SSH to an admin/VPN CIDR when set

set -euo pipefail

DRY_RUN=false
if [[ "${1:-}" == "--dry-run" ]]; then
    DRY_RUN=true
fi

SSH_PORT="${SSH_PORT:-22}"
ADMIN_CIDR="${ADMIN_CIDR:-}"

run_cmd() {
    if [[ "$DRY_RUN" == "true" ]]; then
        echo "[DRY-RUN] $*"
    else
        "$@"
    fi
}

echo "==> Configuring UFW firewall for HomeSenseBackend (dry_run=${DRY_RUN})"

# Reset to clean baseline (comment out if preserving existing custom host rules)
run_cmd ufw --force reset

# Default-deny all inbound; allow outbound (tighten egress in production if desired)
run_cmd ufw default deny incoming
run_cmd ufw default allow outgoing

# Allow loopback traffic
run_cmd ufw allow in on lo
run_cmd ufw deny in from 127.0.0.0/8
run_cmd ufw deny in from ::1

# Rate-limited SSH (prevents SSH brute force; restrict to ADMIN_CIDR if provided)
if [[ -n "$ADMIN_CIDR" ]]; then
    run_cmd ufw limit in from "$ADMIN_CIDR" to any port "$SSH_PORT" proto tcp comment "SSH admin VPN (rate-limited)"
else
    run_cmd ufw limit in "${SSH_PORT}/tcp" comment "SSH (rate-limited)"
fi

# Public HTTP/HTTPS edge (served strictly by Nginx Tier 1 reverse proxy)
run_cmd ufw allow in 80/tcp comment "Nginx HTTP (ACME + redirect to HTTPS)"
run_cmd ufw allow in 443/tcp comment "Nginx HTTPS API edge"

# Explicitly block direct external access to internal services
run_cmd ufw deny in 8000/tcp comment "Block direct access to FastAPI backend"
run_cmd ufw deny in 27017/tcp comment "Block direct access to MongoDB"
run_cmd ufw deny in 8200/tcp comment "Block direct access to HashiCorp Vault"
run_cmd ufw deny in 6379/tcp comment "Block direct access to Redis rate-limit store"

# Enable medium logging (feeds host IPS/monitoring without flooding disk)
run_cmd ufw logging medium

# Enable firewall
run_cmd ufw --force enable
run_cmd ufw status verbose

echo "==> UFW configuration complete."
