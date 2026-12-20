#!/usr/bin/env python3
"""
Nightly Off-Site AES-256-GCM / SHA-256 Encrypted Backup Orchestrator.

Creates a timestamped backup bundle containing:
  - MongoDB logical dump (via `mongodump --archive --gzip`)
  - User-uploaded plant/checkup images (`uploads/`)
  - Optional ML weights (`ml_weights/`) and extra paths

Pipeline:
  1. Stage assets into a private temporary directory (mode 0700).
  2. Record per-file SHA-256 checksums.
  3. Build compressed `.tar.gz` archive and compute its SHA-256 digest.
  4. Encrypt with chunked AES-256-GCM (`crypto_utils.encrypt_file`).
  5. Write `<name>.manifest.json` (signed via HMAC-SHA256 when key allows) and `<name>.sha256`.
  6. Replicate encrypted artifacts off-site (local_offsite / S3 / rclone) and verify integrity.
  7. Enforce retention policy while guaranteeing `min_keep` newest backups remain.
  8. Securely remove plaintext staging files on exit.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Ensure repo root is importable when invoked directly as a script
REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.backup.crypto_utils import (  # noqa: E402
    KEY_MODE_RAW,
    encrypt_file,
    resolve_key_material,
    sha256_file,
    sign_manifest,
    verify_sha256,
    write_json_atomic,
)

BACKUP_PREFIX = "homesense_backup_"
BACKUP_TS_REGEX = re.compile(r"^homesense_backup_(\d{8}T\d{6}Z)\.tar\.gz\.enc$")


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _resolve_mongodb_url() -> Optional[str]:
    env_url = os.getenv("MONGODB_URL", "").strip()
    if env_url:
        return env_url
    if os.getenv("VAULT_TOKEN"):
        try:
            from app.security import get_secrets

            return (get_secrets().get("MONGODB_URL") or "").strip() or None
        except Exception as exc:
            print(f"[WARN] Could not fetch MONGODB_URL from Vault: {exc}", file=sys.stderr)
    return None


def _run_mongodump(stage_dir: Path, database_name: str, mongo_url: str) -> Path:
    mongodump_bin = shutil.which("mongodump")
    if not mongodump_bin:
        raise RuntimeError("`mongodump` binary not found in PATH. Install MongoDB Database Tools or pass --skip-db.")

    db_dir = stage_dir / "db"
    db_dir.mkdir(parents=True, exist_ok=True)
    archive_path = db_dir / f"{database_name}.archive.gz"

    cmd = [
        mongodump_bin,
        f"--uri={mongo_url}",
        f"--db={database_name}",
        f"--archive={archive_path}",
        "--gzip",
        "--quiet",
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"mongodump failed (exit {result.returncode}): {result.stderr.strip()}")
    if not archive_path.exists() or archive_path.stat().st_size == 0:
        raise RuntimeError("mongodump completed but produced an empty archive.")
    return archive_path


def _copy_asset_path(src: Path, dst_root: Path, label: str) -> int:
    """Copy a file or directory tree into the staging area, returning file count."""
    if not src.exists():
        return 0
    target = dst_root / label
    count = 0
    if src.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        return 1

    for root, _, files in os.walk(src):
        root_path = Path(root)
        rel_dir = root_path.relative_to(src)
        (target / rel_dir).mkdir(parents=True, exist_ok=True)
        for fname in files:
            src_file = root_path / fname
            shutil.copy2(src_file, target / rel_dir / fname)
            count += 1
    return count


def _collect_file_hashes(root: Path) -> Dict[str, str]:
    """Return sorted relative POSIX path -> SHA-256 hex digest for every staged file."""
    hashes: Dict[str, str] = {}
    for file_path in sorted(root.rglob("*")):
        if file_path.is_file():
            rel = file_path.relative_to(root).as_posix()
            hashes[rel] = sha256_file(file_path)
    return hashes


def _build_tar_gz(stage_dir: Path, archive_path: Path) -> None:
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = archive_path.with_suffix(archive_path.suffix + ".tmp")
    try:
        with tarfile.open(tmp_path, mode="w:gz", format=tarfile.PAX_FORMAT) as tar:
            for item in sorted(stage_dir.rglob("*")):
                if item.is_file():
                    rel = item.relative_to(stage_dir).as_posix()
                    tar.add(item, arcname=rel, recursive=False)
        os.replace(tmp_path, archive_path)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def _upload_offsite(
    artifacts: Sequence[Path],
    encrypted_file: Path,
    encrypted_sha256: str,
    target_spec: Optional[str],
    backend: str,
) -> Dict[str, Any]:
    """Replicate encrypted backup artifacts to off-site storage and verify integrity."""
    if not target_spec or backend == "none":
        return {"status": "skipped", "backend": "none", "target": None}

    if backend == "local":
        offsite_dir = Path(target_spec)
        offsite_dir.mkdir(parents=True, exist_ok=True)
        copied: List[str] = []
        for art in artifacts:
            dst = offsite_dir / art.name
            tmp_dst = dst.with_suffix(dst.suffix + ".tmp")
            shutil.copy2(art, tmp_dst)
            os.replace(tmp_dst, dst)
            copied.append(str(dst))
        remote_enc = offsite_dir / encrypted_file.name
        if not verify_sha256(remote_enc, encrypted_sha256):
            raise RuntimeError(f"Off-site SHA-256 verification failed for {remote_enc}")
        return {
            "status": "verified",
            "backend": "local",
            "target": str(offsite_dir),
            "files": copied,
        }

    if backend == "s3":
        base_uri = target_spec.rstrip("/")
        aws_bin = shutil.which("aws")
        if aws_bin:
            uploaded: List[str] = []
            for art in artifacts:
                dest_uri = f"{base_uri}/{art.name}"
                cmd = [aws_bin, "s3", "cp", str(art), dest_uri, "--sse", "AES256", "--only-show-errors"]
                result = subprocess.run(cmd, capture_output=True, text=True, check=False)
                if result.returncode != 0:
                    raise RuntimeError(f"S3 upload failed for {art.name}: {result.stderr.strip()}")
                uploaded.append(dest_uri)
            return {"status": "uploaded", "backend": "s3", "target": base_uri, "files": uploaded}

        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError("S3 off-site backup requires either `aws` CLI or `boto3`.") from exc

        if not base_uri.startswith("s3://"):
            raise RuntimeError(f"Invalid S3 URI: {target_spec}")
        bucket_and_prefix = base_uri[5:]
        bucket, _, prefix = bucket_and_prefix.partition("/")
        client = boto3.client("s3")
        uploaded = []
        for art in artifacts:
            key = f"{prefix}/{art.name}".lstrip("/")
            client.upload_file(
                str(art),
                bucket,
                key,
                ExtraArgs={
                    "ServerSideEncryption": "AES256",
                    "Metadata": {"sha256": encrypted_sha256 if art == encrypted_file else sha256_file(art)},
                },
            )
            uploaded.append(f"s3://{bucket}/{key}")
        return {"status": "uploaded", "backend": "s3", "target": base_uri, "files": uploaded}

    if backend == "rclone":
        rclone_bin = shutil.which("rclone")
        if not rclone_bin:
            raise RuntimeError("`rclone` binary not found in PATH.")
        dest = target_spec.rstrip("/")
        for art in artifacts:
            cmd = [rclone_bin, "copyto", str(art), f"{dest}/{art.name}", "--checksum"]
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if result.returncode != 0:
                raise RuntimeError(f"rclone upload failed for {art.name}: {result.stderr.strip()}")
        return {"status": "uploaded", "backend": "rclone", "target": dest}

    raise RuntimeError(f"Unsupported off-site backend: {backend}")


def prune_backups(
    backup_dir: Path,
    retention_days: int,
    min_keep: int = 3,
    now: Optional[datetime] = None,
) -> List[str]:
    """Delete backup bundles older than `retention_days`, always preserving `min_keep` newest."""
    if not backup_dir.exists():
        return []
    current = now or datetime.now(timezone.utc)
    cutoff = current - timedelta(days=max(0, retention_days))

    entries: List[Tuple[datetime, Path]] = []
    for path in backup_dir.iterdir():
        match = BACKUP_TS_REGEX.match(path.name)
        if match and path.is_file():
            ts = datetime.strptime(match.group(1), "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            entries.append((ts, path))

    # Sort newest first
    entries.sort(key=lambda item: item[0], reverse=True)
    removed: List[str] = []
    for idx, (ts, enc_path) in enumerate(entries):
        if idx < min_keep:
            continue
        if ts < cutoff:
            stem = enc_path.name[: -len(".tar.gz.enc")]
            sidecars = [
                enc_path,
                backup_dir / f"{stem}.manifest.json",
                backup_dir / f"{stem}.sha256",
            ]
            for sc in sidecars:
                if sc.exists():
                    sc.unlink()
                    removed.append(str(sc))
    return removed


def run_backup(
    output_dir: Path,
    include_paths: Sequence[Tuple[Path, str]],
    include_db: bool = True,
    database_name: Optional[str] = None,
    mongo_url: Optional[str] = None,
    offsite_backend: str = "none",
    offsite_target: Optional[str] = None,
    retention_days: int = 30,
    min_keep: int = 3,
    raw_key_override: Optional[str] = None,
    passphrase_override: Optional[str] = None,
    use_vault: bool = True,
    timestamp: Optional[str] = None,
) -> Dict[str, Any]:
    """Execute one full encrypted backup cycle and return a structured JSON report."""
    started = time.monotonic()
    ts = timestamp or _utc_timestamp()
    bundle_stem = f"{BACKUP_PREFIX}{ts}"

    key_mode, key_material = resolve_key_material(
        raw_key_override=raw_key_override,
        passphrase_override=passphrase_override,
        use_vault=use_vault,
    )

    output_dir.mkdir(parents=True, exist_ok=True)
    enc_path = output_dir / f"{bundle_stem}.tar.gz.enc"
    manifest_path = output_dir / f"{bundle_stem}.manifest.json"
    sha_sidecar_path = output_dir / f"{bundle_stem}.sha256"

    with tempfile.TemporaryDirectory(prefix="homesense_bk_") as tmp_str:
        tmp_root = Path(tmp_str)
        try:
            os.chmod(tmp_root, 0o700)
        except OSError:
            pass

        stage_dir = tmp_root / "payload"
        stage_dir.mkdir(parents=True, exist_ok=True)

        components: List[str] = []
        db_meta: Dict[str, Any] = {"included": False}
        if include_db:
            db_name = database_name or os.getenv("DATABASE_NAME", "floratwin_db")
            resolved_url = mongo_url or _resolve_mongodb_url()
            if not resolved_url:
                raise RuntimeError("MONGODB_URL is not configured (env or Vault). Use --skip-db to omit DB dump.")
            dump_path = _run_mongodump(stage_dir, db_name, resolved_url)
            db_meta = {
                "included": True,
                "database": db_name,
                "archive_relpath": dump_path.relative_to(stage_dir).as_posix(),
                "size_bytes": dump_path.stat().st_size,
            }
            components.append("mongodb")

        for src_path, label in include_paths:
            copied_count = _copy_asset_path(src_path, stage_dir / "assets", label)
            if copied_count > 0:
                components.append(label)

        file_hashes = _collect_file_hashes(stage_dir)
        plaintext_archive = tmp_root / f"{bundle_stem}.tar.gz"
        _build_tar_gz(stage_dir, plaintext_archive)
        plaintext_size = plaintext_archive.stat().st_size
        plaintext_sha256 = sha256_file(plaintext_archive)

        enc_meta = encrypt_file(plaintext_archive, enc_path, key_mode, key_material)

    manifest: Dict[str, Any] = {
        "schema_version": 1,
        "backup_id": bundle_stem,
        "created_at_utc": ts,
        "components": components,
        "database": db_meta,
        "rto_target_seconds": 900,
        "plaintext_archive_name": f"{bundle_stem}.tar.gz",
        "plaintext_size_bytes": plaintext_size,
        "plaintext_sha256": plaintext_sha256,
        "encrypted_file_name": enc_path.name,
        "encryption": enc_meta,
        "file_count": len(file_hashes),
        "file_sha256": file_hashes,
    }

    # Sign manifest with HMAC-SHA256 when BACKUP_SIGNING_KEY is provided or raw 256-bit key is active
    signing_key_env = os.getenv("BACKUP_SIGNING_KEY", "").strip()
    if signing_key_env:
        manifest["manifest_hmac_sha256"] = sign_manifest(manifest, signing_key_env.encode("utf-8"))
    elif key_mode == KEY_MODE_RAW:
        manifest["manifest_hmac_sha256"] = sign_manifest(manifest, key_material)

    write_json_atomic(manifest_path, manifest)

    sidecar_tmp = sha_sidecar_path.with_suffix(".sha256.tmp")
    sidecar_tmp.write_text(f"{enc_meta['encrypted_sha256']}  {enc_path.name}\n", encoding="utf-8")
    os.replace(sidecar_tmp, sha_sidecar_path)

    offsite_result = _upload_offsite(
        artifacts=[enc_path, manifest_path, sha_sidecar_path],
        encrypted_file=enc_path,
        encrypted_sha256=enc_meta["encrypted_sha256"],
        target_spec=offsite_target,
        backend=offsite_backend,
    )

    pruned_local = prune_backups(output_dir, retention_days=retention_days, min_keep=min_keep)
    pruned_offsite: List[str] = []
    if offsite_backend == "local" and offsite_target:
        pruned_offsite = prune_backups(Path(offsite_target), retention_days=retention_days, min_keep=min_keep)

    elapsed = round(time.monotonic() - started, 3)
    return {
        "status": "success",
        "backup_id": bundle_stem,
        "duration_seconds": elapsed,
        "encrypted_file": str(enc_path),
        "manifest_file": str(manifest_path),
        "sha256_file": str(sha_sidecar_path),
        "encrypted_sha256": enc_meta["encrypted_sha256"],
        "plaintext_size_bytes": plaintext_size,
        "encrypted_size_bytes": enc_meta["encrypted_size_bytes"],
        "file_count": len(file_hashes),
        "components": components,
        "offsite": offsite_result,
        "pruned_local": pruned_local,
        "pruned_offsite": pruned_offsite,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Create an AES-256-GCM / SHA-256 encrypted HomeSense backup.")
    parser.add_argument("--output-dir", default=os.getenv("BACKUP_LOCAL_DIR", "backups"), help="Local backup directory.")
    parser.add_argument("--skip-db", action="store_true", help="Skip mongodump step.")
    parser.add_argument("--database-name", default=os.getenv("DATABASE_NAME", "floratwin_db"))
    parser.add_argument("--uploads-dir", default="uploads", help="Uploads directory to include.")
    parser.add_argument("--include-weights", action="store_true", help="Also archive ml_weights/ directory.")
    parser.add_argument("--weights-dir", default="ml_weights")
    parser.add_argument("--extra-path", action="append", default=[], help="Extra file or directory path to back up.")
    parser.add_argument(
        "--offsite-backend",
        choices=("none", "local", "s3", "rclone"),
        default=os.getenv("BACKUP_OFFSITE_BACKEND", "none"),
    )
    parser.add_argument("--offsite-target", default=os.getenv("BACKUP_OFFSITE_TARGET"))
    parser.add_argument("--retention-days", type=int, default=int(os.getenv("BACKUP_RETENTION_DAYS", "30")))
    parser.add_argument("--min-keep", type=int, default=int(os.getenv("BACKUP_MIN_KEEP", "3")))
    parser.add_argument("--no-vault", action="store_true", help="Do not attempt HashiCorp Vault key lookup.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    include_paths: List[Tuple[Path, str]] = [(Path(args.uploads_dir), "uploads")]
    if args.include_weights or os.getenv("BACKUP_INCLUDE_WEIGHTS", "").lower() == "true":
        include_paths.append((Path(args.weights_dir), "ml_weights"))
    for idx, extra in enumerate(args.extra_path):
        extra_path = Path(extra)
        include_paths.append((extra_path, extra_path.name or f"extra_{idx}"))

    try:
        report = run_backup(
            output_dir=Path(args.output_dir),
            include_paths=include_paths,
            include_db=not args.skip_db,
            database_name=args.database_name,
            offsite_backend=args.offsite_backend,
            offsite_target=args.offsite_target,
            retention_days=args.retention_days,
            min_keep=args.min_keep,
            use_vault=not args.no_vault,
        )
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
