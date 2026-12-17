from __future__ import annotations

import base64
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sqlite3
import struct
import tempfile
import zipfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from app.journal_service import JournalService


BACKUP_FORMAT = "xiaoying-journal-backup-v1"
ENCRYPTED_BACKUP_FORMAT = "xyjb-aes-256-gcm-v1"
RESTORE_FOLDERS = {"日记", "附件", "缩略图", "品牌", "索引"}
ENCRYPTED_BACKUP_MAGIC = b"XYJB2\0"
HASH_ITERATIONS = 210_000
TAG_LENGTH = 16
HEADER_LIMIT = 64 * 1024


class JournalBackupError(ValueError):
    pass


class JournalBackupCipher:
    @staticmethod
    def encrypt(
        source: Path,
        destination: Path,
        password: str,
    ) -> dict:
        if not source.is_file():
            raise JournalBackupError("备份源文件不存在")
        if len(password or "") < 8:
            raise JournalBackupError("备份密码至少需要 8 个字符")
        salt = os.urandom(16)
        nonce = os.urandom(12)
        header = {
            "cipher": "AES-256-GCM",
            "format": ENCRYPTED_BACKUP_FORMAT,
            "iterations": HASH_ITERATIONS,
            "kdf": "PBKDF2-HMAC-SHA256",
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "salt": base64.b64encode(salt).decode("ascii"),
            "tag_length": TAG_LENGTH,
        }
        header_bytes = json.dumps(
            header,
            ensure_ascii=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
        prefix = (
            ENCRYPTED_BACKUP_MAGIC
            + struct.pack(">I", len(header_bytes))
            + header_bytes
        )
        key = JournalBackupCipher._derive_key(
            password,
            salt,
            HASH_ITERATIONS,
        )
        encryptor = Cipher(
            algorithms.AES(key),
            modes.GCM(nonce),
        ).encryptor()
        encryptor.authenticate_additional_data(prefix)
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.tmp")
        try:
            with source.open("rb") as input_file:
                with temporary.open("wb") as output_file:
                    output_file.write(prefix)
                    while chunk := input_file.read(1024 * 1024):
                        output_file.write(encryptor.update(chunk))
                    output_file.write(encryptor.finalize())
                    output_file.write(encryptor.tag)
                    output_file.flush()
                    os.fsync(output_file.fileno())
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)
        return {
            "format": ENCRYPTED_BACKUP_FORMAT,
            "path": destination,
            "bytes": destination.stat().st_size,
        }

    @staticmethod
    def decrypt(
        source: Path,
        destination: Path,
        password: str,
    ) -> dict:
        if not source.is_file():
            raise JournalBackupError("加密备份不存在")
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.tmp")
        try:
            with source.open("rb") as input_file:
                magic = input_file.read(len(ENCRYPTED_BACKUP_MAGIC))
                if magic != ENCRYPTED_BACKUP_MAGIC:
                    raise JournalBackupError("不是受支持的加密备份")
                length_bytes = input_file.read(4)
                if len(length_bytes) != 4:
                    raise JournalBackupError("加密备份头不完整")
                header_length = struct.unpack(">I", length_bytes)[0]
                if header_length <= 0 or header_length > HEADER_LIMIT:
                    raise JournalBackupError("加密备份头无效")
                header_bytes = input_file.read(header_length)
                if len(header_bytes) != header_length:
                    raise JournalBackupError("加密备份头不完整")
                header = JournalBackupCipher._parse_header(header_bytes)
                prefix = magic + length_bytes + header_bytes
                file_size = source.stat().st_size
                header_size = len(prefix)
                tag_length = int(header["tag_length"])
                ciphertext_length = file_size - header_size - tag_length
                if ciphertext_length < 0:
                    raise JournalBackupError("加密备份内容不完整")
                salt = JournalBackupCipher._decode_field(
                    header,
                    "salt",
                    expected_length=16,
                )
                nonce = JournalBackupCipher._decode_field(
                    header,
                    "nonce",
                    expected_length=12,
                )
                key = JournalBackupCipher._derive_key(
                    password,
                    salt,
                    int(header["iterations"]),
                )
                decryptor = Cipher(
                    algorithms.AES(key),
                    modes.GCM(nonce),
                ).decryptor()
                decryptor.authenticate_additional_data(prefix)
                with temporary.open("wb") as output_file:
                    remaining = ciphertext_length
                    while remaining:
                        chunk = input_file.read(min(1024 * 1024, remaining))
                        if not chunk:
                            raise JournalBackupError("加密备份内容不完整")
                        remaining -= len(chunk)
                        output_file.write(decryptor.update(chunk))
                    tag = input_file.read(tag_length)
                    if len(tag) != tag_length:
                        raise JournalBackupError("加密备份校验码缺失")
                    decryptor.finalize_with_tag(tag)
                    output_file.flush()
                    os.fsync(output_file.fileno())
            os.replace(temporary, destination)
        except InvalidTag:
            raise JournalBackupError(
                "密码错误或加密备份已损坏"
            ) from None
        except (ValueError, TypeError, KeyError) as exc:
            raise JournalBackupError("加密备份头无效") from exc
        finally:
            temporary.unlink(missing_ok=True)
        return {
            "format": ENCRYPTED_BACKUP_FORMAT,
            "path": destination,
            "bytes": destination.stat().st_size,
        }

    @staticmethod
    def _parse_header(header_bytes: bytes) -> dict:
        header = json.loads(header_bytes.decode("utf-8"))
        if (
            header.get("format") != ENCRYPTED_BACKUP_FORMAT
            or header.get("cipher") != "AES-256-GCM"
            or header.get("kdf") != "PBKDF2-HMAC-SHA256"
            or int(header.get("tag_length", 0)) != TAG_LENGTH
            or int(header.get("iterations", 0)) != HASH_ITERATIONS
        ):
            raise JournalBackupError("不支持的加密备份参数")
        return header

    @staticmethod
    def _decode_field(
        header: dict,
        name: str,
        *,
        expected_length: int,
    ) -> bytes:
        try:
            value = base64.b64decode(
                str(header[name]),
                validate=True,
            )
        except (KeyError, ValueError) as exc:
            raise JournalBackupError(f"加密备份字段无效：{name}") from exc
        if len(value) != expected_length:
            raise JournalBackupError(f"加密备份字段无效：{name}")
        return value

    @staticmethod
    def _derive_key(
        password: str,
        salt: bytes,
        iterations: int,
    ) -> bytes:
        if not password:
            raise JournalBackupError("备份密码不能为空")
        return PBKDF2HMAC(
            algorithm=hashes.SHA256(),
            length=32,
            salt=salt,
            iterations=iterations,
        ).derive(password.encode("utf-8"))


class JournalBackupArchive:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()

    def create(self, destination: Path) -> dict:
        root = self.root
        database = root / "索引" / "sync.sqlite3"
        if not database.is_file():
            raise FileNotFoundError("journal database is missing")
        destination.parent.mkdir(parents=True, exist_ok=True)
        included = 0
        with tempfile.TemporaryDirectory(prefix="xiaoying-backup-") as temp:
            snapshot = Path(temp) / "sync.sqlite3"
            with closing(sqlite3.connect(database)) as source:
                with closing(sqlite3.connect(snapshot)) as target:
                    source.backup(target)
            with zipfile.ZipFile(
                destination,
                "w",
                compression=zipfile.ZIP_DEFLATED,
                compresslevel=6,
            ) as archive:
                archive.write(snapshot, "索引/sync.sqlite3")
                included += 1
                for relative in ("日记", "附件", "缩略图", "品牌"):
                    folder = root / relative
                    if not folder.is_dir():
                        continue
                    for file in sorted(folder.rglob("*")):
                        if not file.is_file():
                            continue
                        archive.write(
                            file,
                            file.relative_to(root).as_posix(),
                        )
                        included += 1
                mood_words = root / "心情词.md"
                if mood_words.is_file():
                    archive.write(mood_words, "心情词.md")
                    included += 1
                manifest = {
                    "format": BACKUP_FORMAT,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "root": str(root),
                    "included_files": included,
                }
                archive.writestr(
                    "manifest.json",
                    json.dumps(manifest, ensure_ascii=False, indent=2),
                )
        return {
            "path": destination,
            "bytes": destination.stat().st_size,
            "included_files": included,
        }

    def restore(self, source: Path, service: JournalService) -> dict:
        destination_root = self.root
        with tempfile.TemporaryDirectory(
            prefix="xiaoying-restore-"
        ) as temp:
            staged = Path(temp)
            self._extract_and_validate(source, staged)
            database = staged / "索引" / "sync.sqlite3"
            plan, skipped_existing = self._build_restore_plan(
                database,
                staged,
                service,
            )
            imported = 0
            restored_attachments = 0
            failures: list[dict] = []
            for item in plan:
                attachments = []
                for attachment in item["attachments"]:
                    payload = attachment["path"].read_bytes()
                    attachments.append(
                        {
                            "file_name": attachment["file_name"],
                            "mime_type": attachment["mime_type"],
                            "payload": payload,
                        }
                    )
                result = service.submit(
                    client_entry_id=item["client_entry_id"],
                    source_device=item["source_device"],
                    source_name=item["source_name"],
                    kind=item["kind"],
                    body=item["body"],
                    transcript=item["transcript"],
                    tags=item["tags"],
                    created_at=item["created_at"],
                    attachments=attachments,
                )
                if result.get("status") == "written":
                    imported += 1
                    restored_attachments += len(attachments)
                else:
                    failures.append(
                        {
                            "client_entry_id": item["client_entry_id"],
                            "error": result.get("error") or "restore_failed",
                        }
                    )

            mood_words = staged / "心情词.md"
            destination_mood_words = destination_root / "心情词.md"
            if mood_words.is_file() and not destination_mood_words.exists():
                destination_mood_words.parent.mkdir(
                    parents=True,
                    exist_ok=True,
                )
                temporary = destination_mood_words.with_name(
                    f".{destination_mood_words.name}.restore.tmp"
                )
                shutil.copyfile(mood_words, temporary)
                os.replace(temporary, destination_mood_words)

            return {
                "status": "partial" if failures else "restored",
                "imported_count": imported,
                "skipped_existing_count": skipped_existing,
                "attachment_count": restored_attachments,
                "failed_count": len(failures),
                "failures": failures[:100],
            }

    def verify(
        self,
        source: Path,
        *,
        password: str = "",
    ) -> dict:
        with tempfile.TemporaryDirectory(
            prefix="xiaoying-restore-drill-"
        ) as temp:
            staged = Path(temp)
            archive_path = source
            with source.open("rb") as input_file:
                magic = input_file.read(len(ENCRYPTED_BACKUP_MAGIC))
            if magic == ENCRYPTED_BACKUP_MAGIC:
                if not password:
                    raise JournalBackupError("加密备份需要密码")
                archive_path = staged / "decrypted.zip"
                JournalBackupCipher.decrypt(
                    source,
                    archive_path,
                    password,
                )
            self._extract_and_validate(archive_path, staged / "content")
            content = staged / "content"
            database = content / "索引" / "sync.sqlite3"
            try:
                with closing(sqlite3.connect(database)) as connection:
                    connection.row_factory = sqlite3.Row
                    check = connection.execute(
                        "PRAGMA quick_check"
                    ).fetchone()
                    if not check or check[0] != "ok":
                        raise JournalBackupError(
                            "备份数据库完整性检查失败"
                        )
                    entry_count = int(
                        connection.execute(
                            "SELECT COUNT(*) FROM journal_entries"
                        ).fetchone()[0]
                    )
                    attachments = connection.execute(
                        "SELECT * FROM journal_attachments"
                    ).fetchall()
                    attachment_count = len(attachments)
                    for attachment in attachments:
                        relative = PurePosixPath(
                            str(attachment["storage_path"] or "")
                        )
                        if (
                            not relative.parts
                            or relative.is_absolute()
                            or "\\" in str(attachment["storage_path"] or "")
                            or ":" in relative.parts[0]
                            or any(
                                part in {"", ".", ".."}
                                for part in relative.parts
                            )
                        ):
                            raise JournalBackupError(
                                "附件记录包含不安全路径"
                            )
                        attachment_path = content.joinpath(
                            *relative.parts
                        ).resolve()
                        if (
                            content.resolve()
                            not in attachment_path.parents
                            or not attachment_path.is_file()
                        ):
                            raise JournalBackupError(
                                f"备份缺少附件：{attachment['file_name']}"
                            )
                        payload = attachment_path.read_bytes()
                        expected_size = int(
                            attachment["byte_size"] or 0
                        )
                        if (
                            expected_size
                            and len(payload) != expected_size
                        ):
                            raise JournalBackupError(
                                f"附件大小不符：{attachment['file_name']}"
                            )
                        expected_sha = str(
                            attachment["sha256"] or ""
                        )
                        if (
                            expected_sha
                            and hashlib.sha256(payload).hexdigest()
                            != expected_sha
                        ):
                            raise JournalBackupError(
                                f"附件校验失败：{attachment['file_name']}"
                            )
            except sqlite3.DatabaseError as exc:
                raise JournalBackupError(
                    f"无法读取备份数据库：{exc}"
                ) from exc
            included_files = sum(
                1 for file in content.rglob("*") if file.is_file()
            )
        return {
            "status": "validated",
            "entry_count": entry_count,
            "attachment_count": attachment_count,
            "included_files": included_files,
            "bytes": source.stat().st_size,
        }

    def _extract_and_validate(
        self,
        source: Path,
        destination: Path,
    ) -> None:
        try:
            with zipfile.ZipFile(source) as archive:
                try:
                    manifest = json.loads(
                        archive.read("manifest.json").decode("utf-8")
                    )
                except (KeyError, UnicodeDecodeError, json.JSONDecodeError):
                    raise JournalBackupError(
                        "备份缺少有效的 manifest.json"
                    ) from None
                if manifest.get("format") != BACKUP_FORMAT:
                    raise JournalBackupError("不支持的备份格式")
                for info in archive.infolist():
                    relative = PurePosixPath(info.filename)
                    parts = relative.parts
                    if (
                        not parts
                        or relative.is_absolute()
                        or "\\" in info.filename
                        or ":" in parts[0]
                        or any(part in {"", ".", ".."} for part in parts)
                    ):
                        raise JournalBackupError("备份包含不安全路径")
                    if info.is_dir() or info.filename == "manifest.json":
                        continue
                    if not (
                        parts[0] in RESTORE_FOLDERS
                        or parts == ("心情词.md",)
                    ):
                        continue
                    target = destination.joinpath(*parts).resolve()
                    if (
                        target != destination
                        and destination.resolve() not in target.parents
                    ):
                        raise JournalBackupError("备份包含越界路径")
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with archive.open(info) as input_file:
                        with target.open("wb") as output_file:
                            shutil.copyfileobj(input_file, output_file)
        except zipfile.BadZipFile:
            raise JournalBackupError("备份文件不是有效的 ZIP") from None
        if not (destination / "索引" / "sync.sqlite3").is_file():
            raise JournalBackupError("备份缺少随记数据库")

    def _build_restore_plan(
        self,
        database: Path,
        staged: Path,
        service: JournalService,
    ) -> tuple[list[dict], int]:
        try:
            with closing(sqlite3.connect(database)) as connection:
                connection.row_factory = sqlite3.Row
                check = connection.execute(
                    "PRAGMA quick_check"
                ).fetchone()
                if not check or check[0] != "ok":
                    raise JournalBackupError("备份数据库完整性检查失败")
                rows = connection.execute(
                    """
                    SELECT * FROM journal_entries
                    ORDER BY sequence
                    """
                ).fetchall()
                plan = []
                skipped_existing = 0
                for row in rows:
                    client_entry_id = str(row["client_entry_id"] or "")
                    existing = service.store.get_entry_by_client_id(
                        client_entry_id
                    )
                    if existing and existing.get("status") == "written":
                        skipped_existing += 1
                        continue
                    attachment_rows = connection.execute(
                        """
                        SELECT * FROM journal_attachments
                        WHERE entry_id=?
                        ORDER BY rowid
                        """,
                        (row["id"],),
                    ).fetchall()
                    attachments = []
                    for attachment in attachment_rows:
                        relative = PurePosixPath(
                            str(attachment["storage_path"] or "")
                        )
                        if (
                            not relative.parts
                            or relative.is_absolute()
                            or "\\" in str(attachment["storage_path"] or "")
                            or ":" in relative.parts[0]
                            or any(
                                part in {"", ".", ".."}
                                for part in relative.parts
                            )
                        ):
                            raise JournalBackupError(
                                "附件记录包含不安全路径"
                            )
                        attachment_path = staged.joinpath(
                            *relative.parts
                        ).resolve()
                        if (
                            staged.resolve() not in attachment_path.parents
                            or not attachment_path.is_file()
                        ):
                            raise JournalBackupError(
                                f"备份缺少附件：{attachment['file_name']}"
                            )
                        payload = attachment_path.read_bytes()
                        expected_size = int(attachment["byte_size"] or 0)
                        if expected_size and len(payload) != expected_size:
                            raise JournalBackupError(
                                f"附件大小不符：{attachment['file_name']}"
                            )
                        expected_sha = str(attachment["sha256"] or "")
                        actual_sha = hashlib.sha256(payload).hexdigest()
                        if expected_sha and actual_sha != expected_sha:
                            raise JournalBackupError(
                                f"附件校验失败：{attachment['file_name']}"
                            )
                        attachments.append(
                            {
                                "path": attachment_path,
                                "file_name": str(
                                    attachment["file_name"]
                                    or "attachment"
                                ),
                                "mime_type": str(
                                    attachment["mime_type"]
                                    or "application/octet-stream"
                                ),
                            }
                        )
                    plan.append(
                        {
                            "client_entry_id": client_entry_id,
                            "source_device": str(row["source_device"]),
                            "source_name": str(row["source_name"]),
                            "kind": str(row["kind"]),
                            "body": str(row["body"] or ""),
                            "transcript": str(row["transcript"] or ""),
                            "tags": json.loads(row["tags_json"] or "[]"),
                            "created_at": datetime.fromisoformat(
                                str(row["created_at_utc"])
                            ),
                            "attachments": attachments,
                        }
                    )
                return plan, skipped_existing
        except sqlite3.DatabaseError as exc:
            raise JournalBackupError(
                f"无法读取备份数据库：{exc}"
            ) from exc
