from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import threading


class JournalUploadError(ValueError):
    def __init__(self, code: str, *, status_code: int = 409) -> None:
        super().__init__(code)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class JournalUploadSession:
    upload_id: str
    upload_key: str
    file_name: str
    mime_type: str
    byte_size: int
    sha256: str
    write_offset: int
    completed: bool = False


class JournalUploadStore:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def create(
        self,
        *,
        upload_key: str,
        file_name: str,
        mime_type: str,
        byte_size: int,
        sha256: str,
    ) -> JournalUploadSession:
        key = str(upload_key or "").strip()
        name = Path(str(file_name or "attachment")).name.strip() or "attachment"
        mime = str(mime_type or "application/octet-stream").strip()
        expected_size = int(byte_size)
        expected_hash = str(sha256 or "").strip().lower()
        if not key:
            raise JournalUploadError("upload_key_required", status_code=422)
        if expected_size <= 0:
            raise JournalUploadError("empty_upload", status_code=422)
        if len(expected_hash) != 64:
            raise JournalUploadError("invalid_sha256", status_code=422)

        upload_id = hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]
        with self._lock:
            folder = self._folder(upload_id)
            folder.mkdir(parents=True, exist_ok=True)
            metadata_path = folder / "session.json"
            if metadata_path.is_file():
                session = self._read_session(upload_id)
                if (
                    session.upload_key != key
                    or session.file_name != name
                    or session.mime_type != mime
                    or session.byte_size != expected_size
                    or session.sha256 != expected_hash
                ):
                    raise JournalUploadError("upload_key_conflict")
                return session
            session = JournalUploadSession(
                upload_id=upload_id,
                upload_key=key,
                file_name=name,
                mime_type=mime,
                byte_size=expected_size,
                sha256=expected_hash,
                write_offset=0,
            )
            self._atomic_json(metadata_path, self._metadata(session))
            (folder / "payload.part").touch(exist_ok=True)
            return session

    def status(self, upload_id: str) -> dict:
        with self._lock:
            session = self._read_session(upload_id)
            return self._metadata(session)

    def write_chunk(
        self,
        upload_id: str,
        offset: int,
        payload: bytes,
    ) -> dict:
        with self._lock:
            session = self._read_session(upload_id)
            target = self._folder(upload_id) / "payload.part"
            current = target.stat().st_size if target.is_file() else 0
            chunk_offset = int(offset)
            chunk_size = len(payload)
            if chunk_offset < 0:
                raise JournalUploadError("invalid_offset", status_code=422)
            if chunk_offset > current:
                raise JournalUploadError(
                    f"offset_mismatch:{current}",
                )
            if chunk_offset < current:
                existing_end = min(current, chunk_offset + chunk_size)
                with target.open("rb") as handle:
                    handle.seek(chunk_offset)
                    existing = handle.read(existing_end - chunk_offset)
                if existing != payload[: len(existing)]:
                    raise JournalUploadError(f"chunk_conflict:{current}")
                if chunk_offset + chunk_size > current:
                    raise JournalUploadError(f"chunk_conflict:{current}")
                return {
                    "upload_id": upload_id,
                    "write_offset": current,
                    "byte_size": session.byte_size,
                    "completed": current == session.byte_size,
                }
            if current + chunk_size > session.byte_size:
                raise JournalUploadError(f"upload_too_large:{current}")
            with target.open("ab") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            write_offset = current + chunk_size
            return {
                "upload_id": upload_id,
                "write_offset": write_offset,
                "byte_size": session.byte_size,
                "completed": write_offset == session.byte_size,
            }

    def finish(self, upload_id: str) -> dict:
        with self._lock:
            session = self._read_session(upload_id)
            target = self._folder(upload_id) / "payload.part"
            if not target.is_file():
                raise JournalUploadError("upload_missing", status_code=404)
            actual_size = target.stat().st_size
            if actual_size != session.byte_size:
                raise JournalUploadError(
                    f"upload_incomplete:{actual_size}",
                )
            actual_hash = self._sha256(target)
            if actual_hash != session.sha256:
                raise JournalUploadError("content_hash_mismatch")
            completed = self._metadata(
                JournalUploadSession(
                    upload_id=session.upload_id,
                    upload_key=session.upload_key,
                    file_name=session.file_name,
                    mime_type=session.mime_type,
                    byte_size=session.byte_size,
                    sha256=session.sha256,
                    write_offset=actual_size,
                    completed=True,
                )
            )
            self._atomic_json(
                self._folder(upload_id) / "session.json",
                completed,
            )
            completed["path"] = target
            return completed

    def discard(self, upload_id: str) -> None:
        with self._lock:
            folder = self._folder(upload_id)
            for name in ("session.json", "payload.part"):
                (folder / name).unlink(missing_ok=True)
            folder.rmdir()

    def _read_session(self, upload_id: str) -> JournalUploadSession:
        metadata_path = self._folder(upload_id) / "session.json"
        if not metadata_path.is_file():
            raise JournalUploadError("upload_not_found", status_code=404)
        try:
            payload = json.loads(metadata_path.read_text(encoding="utf-8"))
            target = metadata_path.parent / "payload.part"
            write_offset = target.stat().st_size if target.is_file() else 0
            return JournalUploadSession(
                upload_id=str(payload["upload_id"]),
                upload_key=str(payload["upload_key"]),
                file_name=str(payload["file_name"]),
                mime_type=str(payload["mime_type"]),
                byte_size=int(payload["byte_size"]),
                sha256=str(payload["sha256"]),
                write_offset=write_offset,
                completed=bool(payload.get("completed")),
            )
        except (OSError, KeyError, TypeError, ValueError) as exc:
            raise JournalUploadError("invalid_upload_session") from exc

    def _folder(self, upload_id: str) -> Path:
        clean = str(upload_id or "").strip()
        if (
            not clean
            or clean.startswith(".")
            or "/" in clean
            or "\\" in clean
        ):
            raise JournalUploadError("invalid_upload_id", status_code=404)
        return self.root / clean

    @staticmethod
    def _sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    @staticmethod
    def _metadata(session: JournalUploadSession) -> dict:
        return {
            "upload_id": session.upload_id,
            "upload_key": session.upload_key,
            "file_name": session.file_name,
            "mime_type": session.mime_type,
            "byte_size": session.byte_size,
            "sha256": session.sha256,
            "write_offset": session.write_offset,
            "completed": session.completed,
        }

    @staticmethod
    def _atomic_json(target: Path, payload: dict) -> None:
        temporary = target.with_name(f".{target.name}.tmp")
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)
