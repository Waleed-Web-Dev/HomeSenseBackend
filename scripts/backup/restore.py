#!/usr/bin/env python3
"""
Automated Disaster Recovery Restore Script (Sub-15-Minute RTO Target).

Performs verified restoration from AES-256-GCM / SHA-256 encrypted backups:
  1. Starts wall-clock RTO timer (default SLA target: 900 seconds / 15 minutes).
  2. Resolves backup bundle (explicit file or newest valid bundle locally / off-site).
  3. Verifies `.sha256` sidecar AND `.manifest.json` encrypted digest (constant-time).
  4. Verifies HMAC-SHA256 manifest signature when signing key is available.
  5. Decrypts chunked AES-256-GCM archive (aborts on wrong key or 1-bit tampering).
  6. Verifies decrypted `.tar.gz` SHA-256 against manifest.
  7. Extracts safely with strict Tar-Slip / symlink / absolute-path blocking.
  8. Verifies SHA-256 of EVERY extracted file against the manifest.
  9. Optionally runs `mongorestore --archive --gzip --drop` (disabled in --verify-only mode).
 10. Reports structured JSON DR verification metrics including exact RTO seconds.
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
from pathlib import Path, PurePosixPath
from typing import Any, Dict, List, Optional, Sequence

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.backup.crypto_utils import (  # noqa: E402
    BackupCryptoError,
    KEY_MODE_RAW,
    decrypt_file,
    resolve_key_material,
    sha256_file,
    verify_manifest_signature,
    verify_sha256,
)

RTO_TARGET_SECONDS = 900  # 15 minutes
BACKUP_TS_REGEX = re.compile(r"^homesense_backup_(\d{8}T\d{6}Z)\.tar\.gz\.enc$")


class RestoreError(Exception):
    """Raised when backup verification, safe extraction, or restoration fails."""


def _find_latest_backup(directory: Path) -> Path:
    if not directory.exists():
        raise RestoreError(f"Backup directory does not exist: {directory}")
    candidates = [
        path for path in directory.iterdir() if path.is_file() and BACKUP_TS_REGEX.match(path.name)
    ]
    if not candidates:
        raise RestoreError(f"No encrypted backups found in {directory}")
    # ISO UTC timestamp names sort chronologically
    candidates.sort(key=lambda p: p.name, reverse=True)
    return candidates[0]


def _parse_sha256_sidecar(sidecar_path: Path) -> str:
    content = sidecar_path.read_text(encoding="utf-8").strip()
    if not content:
        raise RestoreError(f"Empty SHA-256 sidecar file: {sidecar_path}")
    digest = content.split()[0]
    if len(digest) != 64:
        raise RestoreError(f"Malformed SHA-256 digest in sidecar file: {sidecar_path}")
    return digest


def _validate_tar_member(member: tarfile.TarInfo, target_root: Path) -> Path:
    """Block Tar-Slip path traversal, absolute paths, links, and special device files."""
    if member.issym() or member.islnk():
        raise RestoreError(f"Refusing to extract link from backup archive: {member.name}")
    if member.isdev():
        raise RestoreError(f"Refusing to extract special device from backup archive: {member.name}")

    name = member.name.replace("\\", "/")
    posix_path = PurePosixPath(name)
    if posix_path.is_absolute() or ":" in posix_path.parts[0] if posix_path.parts else False:
        raise RestoreError(f"Refusing to extract absolute path from backup archive: {member.name}")
    if ".." in posix_path.parts:
        raise RestoreError(f"Path traversal detected in backup archive member: {member.name}")

    resolved_root = target_root.resolve()
    resolved_target = (resolved_root / Path(*posix_path.parts)).resolve()
    try:
        resolved_target.relative_to(resolved_root)
    except ValueError as exc:
        raise RestoreError(f"Archive member escapes target directory: {member.name}") from exc
    return resolved_target


def safe_extract_tar_gz(archive_path: Path, target_dir: Path) -> List[Path]:
    """Safely extract regular files and directories from a `.tar.gz` archive."""
    target_dir.mkdir(parents=True, exist_ok=True)
    extracted: List[Path] = []
    with tarfile.open(archive_path, mode="r:gz") as tar:
        for member in tar.getmembers():
            dest_path = _validate_tar_member(member, target_dir)
            if member.isdir():
                dest_path.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            src_stream = tar.extractfile(member)
            if src_stream is None:
                raise RestoreError(f"Unable to read archive member: {member.name}")
            with src_stream, dest_path.open("wb") as fout:
                shutil.copyfileobj(src_stream, fout)
            extracted.append(dest_path)
    return extracted


def _fetch_from_offsite(backend: str, source_spec: str, backup_name: str, dest_dir: Path) -> Path:
    """Download encrypted bundle and metadata sidecars from off-site storage."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = backup_name[: -len(".tar.gz.enc")] if backup_name.endswith(".tar.gz.enc") else backup_name
    filenames = [f"{stem}.tar.gz.enc", f"{stem}.manifest.json", f"{stem}.sha256"]

    if backend == "local":
        src_dir = Path(source_spec)
        for fname in filenames:
            src_file = src_dir / fname
            if src_file.exists():
                shutil.copy2(src_file, dest_dir / fname)
        return dest_dir / f"{stem}.tar.gz.enc"

    if backend == "s3":
        aws_bin = shutil.which("aws")
        if not aws_bin:
            raise RestoreError("`aws` CLI required for S3 restore download.")
        base_uri = source_spec.rstrip("/")
        for fname in filenames:
            cmd = [aws_bin, "s3", "cp", f"{base_uri}/{fname}", str(dest_dir / fname), "--only-show-errors"]
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if result.returncode != 0 and fname.endswith(".enc"):
                raise RestoreError(f"Failed to download {fname} from S3: {result.stderr.strip()}")
        return dest_dir / f"{stem}.tar.gz.enc"

    if backend == "rclone":
        rclone_bin = shutil.which("rclone")
        if not rclone_bin:
            raise RestoreError("`rclone` CLI required for rclone restore download.")
        base_uri = source_spec.rstrip("/")
        for fname in filenames:
            cmd = [rclone_bin, "copyto", f"{base_uri}/{fname}", str(dest_dir / fname)]
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if result.returncode != 0 and fname.endswith(".enc"):
                raise RestoreError(f"Failed to download {fname} via rclone: {result.stderr.strip()}")
        return dest_dir / f"{stem}.tar.gz.enc"

    raise RestoreError(f"Unsupported off-site backend: {backend}")


def _run_mongorestore(dump_path: Path, mongo_url: str, database_name: str, drop: bool = True) -> None:
    mongorestore_bin = shutil.which("mongorestore")
    if not mongorestore_bin:
        raise RestoreError("`mongorestore` binary not found in PATH.")
    cmd = [
        mongorestore_bin,
        f"--uri={mongo_url}",
        f"--archive={dump_path}",
        "--gzip",
        f"--nsInclude={database_name}.*",
    ]
    if drop:
        cmd.append("--drop")
    result = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise RestoreError(f"mongorestore failed (exit {result.returncode}): {result.stderr.strip()}")


def run_restore(
    backup_file: Optional[Path],
    backup_dir: Optional[Path],
    output_dir: Path,
    verify_only: bool = False,
    restore_db: bool = False,
    mongo_url: Optional[str] = None,
    rto_target_seconds: int = RTO_TARGET_SECONDS,
    raw_key_override: Optional[str] = None,
    passphrase_override: Optional[str] = None,
    use_vault: bool = True,
) -> Dict[str, Any]:
    """Execute verified AES-256-GCM / SHA-256 restore and measure RTO."""
    started = time.monotonic()

    if backup_file is None:
        if backup_dir is None:
            raise RestoreError("Either --backup-file or --backup-dir must be specified.")
        enc_path = _find_latest_backup(backup_dir)
    else:
        enc_path = backup_file

    if not enc_path.exists():
        raise RestoreError(f"Encrypted backup file not found: {enc_path}")

    stem = enc_path.name[: -len(".tar.gz.enc")] if enc_path.name.endswith(".tar.gz.enc") else enc_path.stem
    manifest_path = enc_path.parent / f"{stem}.manifest.json"
    sidecar_path = enc_path.parent / f"{stem}.sha256"

    if not manifest_path.exists():
        raise RestoreError(f"Backup manifest missing: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    key_mode, key_material = resolve_key_material(
        raw_key_override=raw_key_override,
        passphrase_override=passphrase_override,
        use_vault=use_vault,
    )

    # Gate 1: Optional HMAC-SHA256 manifest signature verification
    signing_key_env = os.getenv("BACKUP_SIGNING_KEY", "").strip()
    manifest_sig_status = "not_signed"
    if manifest.get("manifest_hmac_sha256"):
        signing_key = signing_key_env.encode("utf-8") if signing_key_env else (key_material if key_mode == KEY_MODE_RAW else None)
        if signing_key is not None:
            if not verify_manifest_signature(manifest, signing_key):
                raise RestoreError("Manifest HMAC-SHA256 signature verification failed.")
            manifest_sig_status = "verified"
        else:
            manifest_sig_status = "skipped_no_signing_key"

    # Gate 2: Pre-decryption SHA-256 verification of encrypted bundle
    expected_enc_sha = manifest.get("encryption", {}).get("encrypted_sha256", "")
    if not expected_enc_sha or not verify_sha256(enc_path, expected_enc_sha):
        raise RestoreError("Encrypted bundle SHA-256 check failed against manifest (tampered or corrupted).")

    if sidecar_path.exists():
        sidecar_sha = _parse_sha256_sidecar(sidecar_path)
        if not verify_sha256(enc_path, sidecar_sha):
            raise RestoreError("Encrypted bundle SHA-256 check failed against .sha256 sidecar.")

    with tempfile.TemporaryDirectory(prefix="homesense_rst_") as tmp_str:
        tmp_root = Path(tmp_str)
        try:
            os.chmod(tmp_root, 0o700)
        except OSError:
            pass

        decrypted_archive = tmp_root / "restored.tar.gz"
        try:
            decrypt_meta = decrypt_file(enc_path, decrypted_archive, key_mode_hint=None, key_material=key_material)
        except BackupCryptoError as exc:
            raise RestoreError(str(exc)) from exc

        # Gate 3: Post-decryption plaintext archive SHA-256 check
        expected_plain_sha = manifest.get("plaintext_sha256", "")
        if not expected_plain_sha or not verify_sha256(decrypted_archive, expected_plain_sha):
            raise RestoreError("Decrypted archive SHA-256 mismatch against manifest.")

        # Gate 4: Safe extraction into either temp dir (drill) or live target directory
        extract_target = tmp_root / "extracted" if verify_only else output_dir
        extracted_files = safe_extract_tar_gz(decrypted_archive, extract_target)

        # Gate 5: Verify every restored file's SHA-256 against manifest
        expected_files: Dict[str, str] = manifest.get("file_sha256", {})
        verified_count = 0
        for rel_path, expected_digest in expected_files.items():
            full_path = extract_target / Path(*PurePosixPath(rel_path).parts)
            if not full_path.exists():
                raise RestoreError(f"Expected file missing after extraction: {rel_path}")
            if not verify_sha256(full_path, expected_digest):
                raise RestoreError(f"Per-file SHA-256 verification failed for: {rel_path}")
            verified_count += 1

        db_restored = False
        if restore_db and not verify_only:
            db_info = manifest.get("database", {})
            if not db_info.get("included"):
                raise RestoreError("Backup manifest does not contain a MongoDB dump.")
            dump_rel = db_info["archive_relpath"]
            dump_path = extract_target / Path(*PurePosixPath(dump_rel).parts)
            resolved_url = mongo_url or os.getenv("MONGODB_URL", "").strip()
            if not resolved_url and os.getenv("VAULT_TOKEN"):
                from app.security import get_secrets

                resolved_url = (get_secrets().get("MONGODB_URL") or "").strip()
            if not resolved_url:
                raise RestoreError("MONGODB_URL required when --restore-db is set.")
            _run_mongorestore(dump_path, resolved_url, db_info["database"], drop=True)
            db_restored = True

    elapsed = round(time.monotonic() - started, 3)
    rto_met = elapsed <= rto_target_seconds
    return {
        "status": "verified" if verify_only else "restored",
        "backup_id": manifest.get("backup_id", stem),
        "encrypted_file": str(enc_path),
        "manifest_signature": manifest_sig_status,
        "chunks_decrypted": decrypt_meta["chunk_count"],
        "extracted_file_count": len(extracted_files),
        "verified_file_count": verified_count,
        "database_restored": db_restored,
        "rto_seconds": elapsed,
        "rto_target_seconds": rto_target_seconds,
        "rto_met": rto_met,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verify and restore an encrypted HomeSense backup (sub-15-min RTO).")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--backup-file", help="Path to a specific .tar.gz.enc backup file.")
    group.add_argument("--latest", action="store_true", help="Restore the newest backup from --backup-dir.")
    parser.add_argument("--backup-dir", default=os.getenv("BACKUP_LOCAL_DIR", "backups"))
    parser.add_argument("--offsite-backend", choices=("none", "local", "s3", "rclone"), default="none")
    parser.add_argument("--offsite-target", default=os.getenv("BACKUP_OFFSITE_TARGET"))
    parser.add_argument("--output-dir", default="restored", help="Destination directory for extracted assets.")
    parser.add_argument("--verify-only", action="store_true", help="Run full DR drill without modifying target dir or DB.")
    parser.add_argument("--restore-db", action="store_true", help="Execute mongorestore on the extracted DB archive.")
    parser.add_argument("--rto-target-seconds", type=int, default=RTO_TARGET_SECONDS)
    parser.add_argument("--no-vault", action="store_true", help="Do not attempt HashiCorp Vault key lookup.")
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        backup_file: Optional[Path] = Path(args.backup_file) if args.backup_file else None
        if args.offsite_backend != "none" and args.offsite_target and backup_file is not None:
            staging = Path(tempfile.mkdtemp(prefix="homesense_dl_"))
            try:
                downloaded = _fetch_from_offsite(
                    backend=args.offsite_backend,
                    source_spec=args.offsite_target,
                    backup_name=backup_file.name,
                    dest_dir=staging,
                )
                report = run_restore(
                    backup_file=downloaded,
                    backup_dir=None,
                    output_dir=Path(args.output_dir),
                    verify_only=args.verify_only,
                    restore_db=args.restore_db,
                    rto_target_seconds=args.rto_target_seconds,
                    use_vault=not args.no_vault,
                )
            finally:
                shutil.rmtree(staging, ignore_errors=True)
        else:
            report = run_restore(
                backup_file=backup_file,
                backup_dir=Path(args.backup_dir) if args.latest else None,
                output_dir=Path(args.output_dir),
                verify_only=args.verify_only,
                restore_db=args.restore_db,
                rto_target_seconds=args.rto_target_seconds,
                use_vault=not args.no_vault,
            )
    except Exception as exc:
        print(json.dumps({"status": "failed", "error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
