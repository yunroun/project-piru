"""
core/encrypted_backup.py
피루(Piru) 로컬 데이터(data/) AES-256-GCM 암호화 자동 백업 · 검증 · 안전 복원 엔진
- PBKDF2-HMAC-SHA256 (390,000 iterations) + AES-256-GCM 인증 암호화 (`PIRUBK01` 포맷)
- SQLite DB는 `sqlite3.Connection.backup()`으로 안전 스냅샷 후 압축(WAL 손상 원천 방지)
- 로컬 안전 백업 폴더 + 선택적 클라우드 동기화 폴더(OneDrive/Google Drive 등) 자동 미러링 및 보존 기간 관리
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import secrets
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from core.config import BASE_DIR, settings

KST = timezone(timedelta(hours=9))
MAGIC_HEADER = b"PIRUBK01"
SALT_LEN = 16
NONCE_LEN = 12
PBKDF2_ITERATIONS = 390_000

DEFAULT_DATA_DIR = BASE_DIR / "data"
DEFAULT_BACKUP_DIR = DEFAULT_DATA_DIR / "backups"

EXCLUDED_DIRS = {"backups", "logs", "teleport", "__pycache__"}
EXCLUDED_SUFFIXES = (".db-wal", ".db-shm", ".tmp", ".lock", ".flag", ".log", ".pirubak")
EXCLUDED_FILES = {".backup_key", "calendar_cache.json"}


def _now_kst() -> datetime:
    return datetime.now(KST)


def _derive_key(passphrase: str, salt: bytes) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=PBKDF2_ITERATIONS,
    )
    return kdf.derive(passphrase.encode("utf-8"))


def encrypt_bytes(plaintext: bytes, passphrase: str) -> bytes:
    """평문 바이트를 AES-256-GCM으로 인증 암호화합니다."""
    if not passphrase:
        raise ValueError("암호화 패스프레이즈가 비어 있습니다.")
    salt = secrets.token_bytes(SALT_LEN)
    nonce = secrets.token_bytes(NONCE_LEN)
    key = _derive_key(passphrase, salt)
    aad = MAGIC_HEADER + salt + nonce
    ciphertext = AESGCM(key).encrypt(nonce, plaintext, aad)
    return aad + ciphertext


def decrypt_bytes(blob: bytes, passphrase: str) -> bytes:
    """`PIRUBK01` 암호화 블롭을 복호화하고 무결성을 검증합니다."""
    min_len = len(MAGIC_HEADER) + SALT_LEN + NONCE_LEN + 16
    if len(blob) < min_len or blob[: len(MAGIC_HEADER)] != MAGIC_HEADER:
        raise ValueError("유효한 피루 암호화 백업 파일(PIRUBK01)이 아닙니다.")
    if not passphrase:
        raise ValueError("복호화 패스프레이즈가 비어 있습니다.")

    offset = len(MAGIC_HEADER)
    salt = blob[offset : offset + SALT_LEN]
    offset += SALT_LEN
    nonce = blob[offset : offset + NONCE_LEN]
    offset += NONCE_LEN
    aad = blob[:offset]
    ciphertext = blob[offset:]
    key = _derive_key(passphrase, salt)
    try:
        return AESGCM(key).decrypt(nonce, ciphertext, aad)
    except InvalidTag as exc:
        raise ValueError("복호화 실패: 비밀번호가 일치하지 않거나 백업 파일이 변조되었습니다.") from exc


def _snapshot_sqlite_bytes(db_path: Path) -> bytes:
    """실행 중인 SQLite(WAL) DB를 손상 없이 일관된 스냅샷 바이트로 추출합니다."""
    tmp_fd, tmp_name = tempfile.mkstemp(suffix=".db")
    os.close(tmp_fd)
    tmp_path = Path(tmp_name)
    try:
        src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        dst = sqlite3.connect(str(tmp_path), timeout=5.0)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return tmp_path.read_bytes()
    finally:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass


class EncryptedBackupManager:
    """data/ 디렉터리의 암호화 스냅샷 생성 · 검증 · 복원 · 보존 정책을 관리합니다."""

    def __init__(
        self,
        data_dir: Optional[Path] = None,
        backup_dir: Optional[Path] = None,
        cloud_dir: Optional[Path] = None,
        passphrase: Optional[str] = None,
        retention_count: Optional[int] = None,
    ):
        self.data_dir = Path(data_dir) if data_dir else DEFAULT_DATA_DIR
        cfg_backup = getattr(settings, "BACKUP_DIR", "").strip()
        self.backup_dir = Path(backup_dir) if backup_dir else (Path(cfg_backup) if cfg_backup else DEFAULT_BACKUP_DIR)
        cfg_cloud = getattr(settings, "BACKUP_CLOUD_DIR", "").strip()
        self.cloud_dir = Path(cloud_dir) if cloud_dir else (Path(cfg_cloud) if cfg_cloud else None)
        self._explicit_passphrase = passphrase
        self.retention_count = max(
            1,
            int(retention_count if retention_count is not None else getattr(settings, "BACKUP_RETENTION_COUNT", 14)),
        )

    def _resolve_passphrase(self, override: Optional[str] = None, *, create: bool = True) -> Tuple[str, str]:
        """사용할 패스프레이즈와 출처('override'|'explicit'|'env'|'local_keyfile')를 반환합니다.
        create=False(검증·복원): 키 파일이 없으면 새 키를 만들지 않고 오류를 냅니다.
        (새 키로 복호화를 시도하면 '비밀번호 불일치'라는 엉뚱한 오류가 나기 때문)"""
        if override:
            return override, "override"
        if self._explicit_passphrase:
            return self._explicit_passphrase, "explicit"
        env_pass = getattr(settings, "BACKUP_PASSPHRASE", "").strip()
        if env_pass:
            return env_pass, "env"

        self.backup_dir.mkdir(parents=True, exist_ok=True)
        key_file = self.backup_dir / ".backup_key"
        if key_file.exists():
            stored = key_file.read_text(encoding="utf-8").strip()
            if stored:
                return stored, "local_keyfile"
        if not create:
            raise ValueError(
                f"복호화 키를 찾을 수 없습니다: .env의 BACKUP_PASSPHRASE도, 로컬 키 파일({key_file})도 없습니다. "
                "백업을 만들 때 쓴 BACKUP_PASSPHRASE를 .env에 설정한 뒤 다시 시도해 주세요."
            )

        generated = secrets.token_urlsafe(32)
        key_file.write_text(generated, encoding="utf-8")
        return generated, "local_keyfile"

    def _collect_source_files(self) -> List[Path]:
        if not self.data_dir.exists():
            return []
        collected: List[Path] = []
        for root, dirs, files in os.walk(self.data_dir):
            dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIRS and not d.startswith("."))
            root_path = Path(root)
            for fname in sorted(files):
                if fname in EXCLUDED_FILES or fname.startswith("."):
                    continue
                if fname.lower().endswith(EXCLUDED_SUFFIXES):
                    continue
                fpath = root_path / fname
                if fpath.is_file():
                    collected.append(fpath)
        return collected

    def create_backup(
        self,
        label: str = "manual",
        passphrase: Optional[str] = None,
    ) -> Dict[str, Any]:
        """data/ 전체(기억·프로필·지식 금고·할 일·가계부·DB 등)를 암호화 압축 스냅샷으로 저장합니다."""
        self.backup_dir.mkdir(parents=True, exist_ok=True)
        secret_key, key_source = self._resolve_passphrase(passphrase)
        files = self._collect_source_files()

        now = _now_kst()
        safe_label = "".join(c for c in (label or "manual").lower() if c.isalnum() or c in ("-", "_"))[:20] or "manual"
        filename = f"piru_backup_{now.strftime('%Y%m%d_%H%M%S')}_{safe_label}.pirubak"
        target_path = self.backup_dir / filename

        manifest_entries: List[Dict[str, Any]] = []
        raw_total_bytes = 0
        buf = io.BytesIO()

        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for fpath in files:
                rel_posix = fpath.relative_to(self.data_dir).as_posix()
                try:
                    if fpath.suffix.lower() == ".db":
                        data_bytes = _snapshot_sqlite_bytes(fpath)
                    else:
                        data_bytes = fpath.read_bytes()
                except Exception:
                    continue
                sha = hashlib.sha256(data_bytes).hexdigest()
                zf.writestr(f"data/{rel_posix}", data_bytes)
                raw_total_bytes += len(data_bytes)
                manifest_entries.append({
                    "path": rel_posix,
                    "size": len(data_bytes),
                    "sha256": sha,
                })

            manifest = {
                "format": "PIRUBK01",
                "created_at_kst": now.isoformat(timespec="seconds"),
                "label": safe_label,
                "file_count": len(manifest_entries),
                "raw_total_bytes": raw_total_bytes,
                "files": manifest_entries,
            }
            zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8"))

        zip_bytes = buf.getvalue()
        encrypted_blob = encrypt_bytes(zip_bytes, secret_key)
        target_path.write_bytes(encrypted_blob)
        blob_sha = hashlib.sha256(encrypted_blob).hexdigest()

        # 선택적 클라우드 동기화 폴더 미러링
        cloud_copied_path: Optional[str] = None
        if self.cloud_dir:
            try:
                self.cloud_dir.mkdir(parents=True, exist_ok=True)
                cloud_target = self.cloud_dir / filename
                shutil.copy2(target_path, cloud_target)
                cloud_copied_path = str(cloud_target)
                self._prune_old_backups(self.cloud_dir)
            except Exception as e:
                cloud_copied_path = f"복사 실패: {e}"

        pruned = self._prune_old_backups(self.backup_dir)

        key_warning = ""
        if key_source == "local_keyfile":
            key_notice = "(이 PC의 로컬 키 파일로 암호화되었습니다.)"
            key_warning = (
                f"키가 이 PC의 `{self.backup_dir / '.backup_key'}`에만 있어 PC가 고장 나면 "
                f"{'클라우드 사본을 포함한 ' if self.cloud_dir else ''}모든 백업을 복원할 수 없습니다. "
                ".env에 BACKUP_PASSPHRASE를 설정하고 그 비밀번호를 따로 보관해 주세요."
            )
        elif key_source == "env":
            key_notice = "(.env BACKUP_PASSPHRASE 키로 암호화되었습니다.)"
        else:
            key_notice = "(지정한 비밀번호로 암호화되었습니다.)"
        return {
            "status": "success",
            "filename": filename,
            "path": str(target_path),
            "created_at_kst": now.isoformat(timespec="seconds"),
            "label": safe_label,
            "file_count": len(manifest_entries),
            "raw_bytes": raw_total_bytes,
            "encrypted_bytes": len(encrypted_blob),
            "sha256": blob_sha[:16],
            "key_source": key_source,
            "cloud_mirror": cloud_copied_path,
            "pruned_old_count": len(pruned),
            "key_warning": key_warning,
            "message": (
                f"암호화 백업 '{filename}' 생성 완료 — 파일 {len(manifest_entries)}개 "
                f"({len(encrypted_blob) / 1024:.1f} KB, AES-256-GCM) {key_notice}"
                + (f"\n⚠️ {key_warning}" if key_warning else "")
            ),
        }

    def _prune_old_backups(self, directory: Path) -> List[str]:
        if not directory.exists():
            return []
        snaps = sorted(directory.glob("piru_backup_*.pirubak"), key=lambda p: p.stat().st_mtime, reverse=True)
        removed: List[str] = []
        for old in snaps[self.retention_count :]:
            try:
                old.unlink()
                removed.append(old.name)
            except OSError:
                pass
        return removed

    def list_backups(self) -> Dict[str, Any]:
        """보관 중인 암호화 백업 스냅샷 목록과 정책 상태를 반환합니다."""
        snaps: List[Dict[str, Any]] = []
        if self.backup_dir.exists():
            for p in sorted(self.backup_dir.glob("piru_backup_*.pirubak"), key=lambda x: x.stat().st_mtime, reverse=True):
                st = p.stat()
                snaps.append({
                    "filename": p.name,
                    "size_bytes": st.st_size,
                    "size_kb": round(st.st_size / 1024.0, 1),
                    "modified_kst": datetime.fromtimestamp(st.st_mtime, tz=KST).isoformat(timespec="seconds"),
                })

        has_env_pass = bool(getattr(settings, "BACKUP_PASSPHRASE", "").strip())
        today_prefix = f"piru_backup_{_now_kst().strftime('%Y%m%d')}_"
        has_today = any(s["filename"].startswith(today_prefix) for s in snaps)

        return {
            "status": "success",
            "backup_dir": str(self.backup_dir),
            "cloud_dir": str(self.cloud_dir) if self.cloud_dir else None,
            "retention_count": self.retention_count,
            "auto_backup_enabled": bool(getattr(settings, "BACKUP_ENABLED", True)),
            "has_env_passphrase": has_env_pass,
            "has_today_backup": has_today,
            "count": len(snaps),
            "backups": snaps,
        }

    def _resolve_backup_file(self, filename: Optional[str] = None) -> Path:
        if filename:
            safe_name = Path(filename).name
            candidate = (self.backup_dir / safe_name).resolve()
            if candidate.parent != self.backup_dir.resolve() or not candidate.exists():
                raise FileNotFoundError(f"백업 파일을 찾을 수 없습니다: {safe_name}")
            return candidate
        snaps = sorted(self.backup_dir.glob("piru_backup_*.pirubak"), key=lambda p: p.stat().st_mtime, reverse=True)
        if not snaps:
            raise FileNotFoundError("보관 중인 백업 스냅샷이 없습니다.")
        return snaps[0]

    def verify_backup(self, filename: Optional[str] = None, passphrase: Optional[str] = None) -> Dict[str, Any]:
        """암호화 백업 파일을 메모리에서 복호화·해시 대조하여 무결성을 검증합니다."""
        target = self._resolve_backup_file(filename)
        secret_key, _ = self._resolve_passphrase(passphrase, create=False)
        zip_bytes = decrypt_bytes(target.read_bytes(), secret_key)

        with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise ValueError(f"압축 손상 감지: {bad}")
            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            verified = 0
            for entry in manifest.get("files", []):
                arc_name = f"data/{entry['path']}"
                raw = zf.read(arc_name)
                if hashlib.sha256(raw).hexdigest() != entry["sha256"]:
                    raise ValueError(f"파일 해시 불일치: {entry['path']}")
                verified += 1

        return {
            "status": "success",
            "filename": target.name,
            "created_at_kst": manifest.get("created_at_kst"),
            "verified_files": verified,
            "raw_total_bytes": manifest.get("raw_total_bytes", 0),
            "message": f"백업 '{target.name}' 무결성 검증 통과 (AES-256-GCM 복호화 + 파일 {verified}개 SHA-256 100% 일치).",
        }

    def restore_backup(
        self,
        filename: Optional[str] = None,
        target_dir: Optional[Path] = None,
        passphrase: Optional[str] = None,
    ) -> Dict[str, Any]:
        """암호화 백업을 안전 스테이징 폴더(또는 지정 경로)로 복호화 해제합니다(Zip-Slip 차단)."""
        target = self._resolve_backup_file(filename)
        secret_key, _ = self._resolve_passphrase(passphrase, create=False)
        zip_bytes = decrypt_bytes(target.read_bytes(), secret_key)

        dest = Path(target_dir) if target_dir else (
            self.backup_dir / f"restored_{_now_kst().strftime('%Y%m%d_%H%M%S')}"
        )
        dest.mkdir(parents=True, exist_ok=True)
        dest_resolved = dest.resolve()

        restored_count = 0
        with zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r") as zf:
            for info in zf.infolist():
                if info.is_dir() or not info.filename.startswith("data/"):
                    continue
                rel = info.filename[len("data/") :]
                out_path = (dest_resolved / rel).resolve()
                # Zip-Slip 경로 이탈 방지
                if dest_resolved not in out_path.parents and out_path != dest_resolved:
                    raise ValueError(f"비정상 경로가 포함된 아카이브입니다: {info.filename}")
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(zf.read(info.filename))
                restored_count += 1

        return {
            "status": "success",
            "filename": target.name,
            "restored_to": str(dest_resolved),
            "restored_files": restored_count,
            "message": (
                f"백업 '{target.name}'에서 파일 {restored_count}개를 안전 폴더 `{dest_resolved}`로 복호화 복원했습니다. "
                f"(기존 라이브 data/는 덮어쓰지 않았습니다.)"
            ),
        }

    def has_today_backup(self) -> bool:
        today_prefix = f"piru_backup_{_now_kst().strftime('%Y%m%d')}_"
        if not self.backup_dir.exists():
            return False
        return any(p.name.startswith(today_prefix) for p in self.backup_dir.glob("piru_backup_*.pirubak"))


# 중앙 싱글톤 인스턴스
encrypted_backup = EncryptedBackupManager()
