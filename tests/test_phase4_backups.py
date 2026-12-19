"""Unit and integration tests for AES-256-GCM / SHA-256 backup & restore pipeline."""

from __future__ import annotations

import json
import os
import tarfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from scripts.backup.backup import prune_backups, run_backup
from scripts.backup.crypto_utils import (
    BackupCryptoError,
    KEY_MODE_RAW,
    KEY_MODE_SCRYPT,
    decrypt_file,
    encrypt_file,
    generate_raw_key_b64,
    parse_raw_key,
    sha256_file,
)
from scripts.backup.restore import RestoreError, run_restore, safe_extract_tar_gz


def _seed_assets(base: Path) -> Path:
    uploads = base / "uploads" / "plants"
    uploads.mkdir(parents=True)
    (uploads / "monstera.jpg").write_bytes(os.urandom(4096))
    (uploads / "notes.txt").write_text("watering log: healthy\n", encoding="utf-8")
    return base / "uploads"


def test_backup_offsite_verify_and_restore_roundtrip(tmp_path: Path):
    uploads = _seed_assets(tmp_path / "live")
    local_bk = tmp_path / "backups"
    offsite_bk = tmp_path / "offsite"
    restore_dir = tmp_path / "restored"
    key_b64 = generate_raw_key_b64()

    report = run_backup(
        output_dir=local_bk,
        include_paths=[(uploads, "uploads")],
        include_db=False,
        offsite_backend="local",
        offsite_target=str(offsite_bk),
        raw_key_override=key_b64,
        use_vault=False,
        timestamp="20261219T020000Z",
    )
    assert report["status"] == "success"
    assert report["offsite"]["status"] == "verified"
    assert report["file_count"] == 2
    assert Path(report["encrypted_file"]).exists()
    assert (offsite_bk / Path(report["encrypted_file"]).name).exists()

    # Encrypted bundle must not leak plaintext contents
    enc_bytes = Path(report["encrypted_file"]).read_bytes()
    assert b"watering log: healthy" not in enc_bytes
    assert enc_bytes[:4] == b"HSBK"

    # Verify-only DR drill from off-site copy
    drill = run_restore(
        backup_file=None,
        backup_dir=offsite_bk,
        output_dir=restore_dir,
        verify_only=True,
        raw_key_override=key_b64,
        use_vault=False,
    )
    assert drill["status"] == "verified"
    assert drill["manifest_signature"] == "verified"
    assert drill["verified_file_count"] == 2
    assert drill["rto_met"] is True
    assert drill["rto_seconds"] < 900
    assert not restore_dir.exists()

    # Full restore extracts bit-for-bit identical files
    restored = run_restore(
        backup_file=None,
        backup_dir=offsite_bk,
        output_dir=restore_dir,
        verify_only=False,
        raw_key_override=key_b64,
        use_vault=False,
    )
    assert restored["status"] == "restored"
    assert restored["verified_file_count"] == 2
    assert restored["rto_met"] is True
    orig_img = uploads / "plants" / "monstera.jpg"
    rest_img = restore_dir / "assets" / "uploads" / "plants" / "monstera.jpg"
    assert sha256_file(orig_img) == sha256_file(rest_img)


def test_tampered_ciphertext_is_rejected_by_sha256_and_gcm(tmp_path: Path):
    uploads = _seed_assets(tmp_path / "live")
    local_bk = tmp_path / "backups"
    key_b64 = generate_raw_key_b64()

    report = run_backup(
        output_dir=local_bk,
        include_paths=[(uploads, "uploads")],
        include_db=False,
        raw_key_override=key_b64,
        use_vault=False,
        timestamp="20261219T030000Z",
    )
    enc_path = Path(report["encrypted_file"])
    data = bytearray(enc_path.read_bytes())
    data[-1] ^= 0x01  # Flip a single bit in the GCM auth tag
    enc_path.write_bytes(bytes(data))

    # Gate 1: Restore rejects via SHA-256 integrity gate
    with pytest.raises(RestoreError, match="SHA-256"):
        run_restore(
            backup_file=enc_path,
            backup_dir=None,
            output_dir=tmp_path / "restored",
            raw_key_override=key_b64,
            use_vault=False,
        )

    # Gate 2: Direct AES-256-GCM decryption independently rejects the bit flip
    out_plain = tmp_path / "plain.tar.gz"
    with pytest.raises(BackupCryptoError, match="authentication failed"):
        decrypt_file(enc_path, out_plain, KEY_MODE_RAW, parse_raw_key(key_b64))
    assert not out_plain.exists()


def test_wrong_key_leaves_no_plaintext(tmp_path: Path):
    uploads = _seed_assets(tmp_path / "live")
    local_bk = tmp_path / "backups"
    good_key = generate_raw_key_b64()
    wrong_key = generate_raw_key_b64()

    report = run_backup(
        output_dir=local_bk,
        include_paths=[(uploads, "uploads")],
        include_db=False,
        raw_key_override=good_key,
        use_vault=False,
        timestamp="20261219T040000Z",
    )
    enc_path = Path(report["encrypted_file"])
    restore_dir = tmp_path / "restored"

    with pytest.raises(RestoreError, match="authentication failed|signature"):
        run_restore(
            backup_file=enc_path,
            backup_dir=None,
            output_dir=restore_dir,
            raw_key_override=wrong_key,
            use_vault=False,
        )
    assert not restore_dir.exists()


def test_scrypt_passphrase_and_multichunk_encryption(tmp_path: Path):
    src = tmp_path / "large.bin"
    payload = os.urandom(300_000)  # Forces multiple chunks when chunk_size=65536
    src.write_bytes(payload)
    enc = tmp_path / "large.bin.enc"
    dec = tmp_path / "large.bin.dec"

    enc_meta = encrypt_file(src, enc, KEY_MODE_SCRYPT, b"strong-dr-passphrase", chunk_size=65536)
    assert enc_meta["chunk_count"] == 5

    dec_meta = decrypt_file(enc, dec, KEY_MODE_SCRYPT, b"strong-dr-passphrase")
    assert dec_meta["chunk_count"] == 5
    assert dec.read_bytes() == payload


def test_safe_extract_blocks_tar_slip_traversal(tmp_path: Path):
    evil_tar = tmp_path / "evil.tar.gz"
    evil_payload = tmp_path / "pwned.txt"
    evil_payload.write_text("oops", encoding="utf-8")

    with tarfile.open(evil_tar, "w:gz") as tar:
        tar.add(evil_payload, arcname="../escape.txt")

    with pytest.raises(RestoreError, match="Path traversal"):
        safe_extract_tar_gz(evil_tar, tmp_path / "extract_here")
    assert not (tmp_path / "escape.txt").exists()


def test_retention_policy_preserves_min_keep(tmp_path: Path):
    bk_dir = tmp_path / "backups"
    bk_dir.mkdir()
    now = datetime(2026, 12, 19, 2, 0, 0, tzinfo=timezone.utc)

    for days_ago in (1, 10, 40, 50, 60):
        ts = (now - timedelta(days=days_ago)).strftime("%Y%m%dT%H%M%SZ")
        stem = f"homesense_backup_{ts}"
        (bk_dir / f"{stem}.tar.gz.enc").write_bytes(b"enc")
        (bk_dir / f"{stem}.manifest.json").write_text(json.dumps({}), encoding="utf-8")
        (bk_dir / f"{stem}.sha256").write_text("0" * 64, encoding="utf-8")

    removed = prune_backups(bk_dir, retention_days=30, min_keep=3, now=now)
    remaining_enc = sorted(p.name for p in bk_dir.glob("*.tar.gz.enc"))
    assert len(remaining_enc) == 3
    assert len(removed) == 6  # 2 expired backups * 3 files each
