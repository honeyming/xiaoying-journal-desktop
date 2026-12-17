from datetime import datetime, timezone
from io import BytesIO
import json
import sqlite3
import zipfile

from PIL import Image
import pytest

from app.journal_backup import (
    JournalBackupArchive,
    JournalBackupCipher,
    JournalBackupError,
)
from app.journal_markdown import JournalMarkdownWriter
from app.journal_media import JournalMediaStore
from app.journal_service import JournalService
from app.journal_store import JournalStore


def test_backup_contains_database_notes_and_media(tmp_path):
    store = JournalStore(tmp_path / "索引" / "sync.sqlite3")
    service = JournalService(
        store=store,
        media=JournalMediaStore(tmp_path),
        markdown=JournalMarkdownWriter(tmp_path / "日记"),
    )
    service.submit(
        client_entry_id="backup-1",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="备份内容",
        transcript="",
        tags=[],
        created_at=datetime(
            2026,
            11,
            24,
            8,
            tzinfo=timezone.utc,
        ),
        attachments=[],
    )
    (tmp_path / "心情词.md").write_text("安静\n", encoding="utf-8")
    destination = tmp_path / "backup.zip"

    result = JournalBackupArchive(tmp_path).create(destination)

    assert result["bytes"] > 0
    with zipfile.ZipFile(destination) as archive:
        names = set(archive.namelist())
        assert "索引/sync.sqlite3" in names
        assert "日记/2026-11-24.md" in names
        assert "心情词.md" in names
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["format"] == "xiaoying-journal-backup-v1"
        extracted = tmp_path / "restored.sqlite3"
        extracted.write_bytes(archive.read("索引/sync.sqlite3"))
    with sqlite3.connect(extracted) as connection:
        assert connection.execute(
            "SELECT body FROM journal_entries"
        ).fetchone()[0] == "备份内容"


def test_restore_merges_notes_media_and_is_idempotent(tmp_path):
    source_root = tmp_path / "source"
    source_store = JournalStore(source_root / "索引" / "sync.sqlite3")
    source_service = JournalService(
        store=source_store,
        media=JournalMediaStore(source_root),
        markdown=JournalMarkdownWriter(source_root / "日记"),
    )
    image = BytesIO()
    Image.new("RGB", (640, 480), "white").save(image, "JPEG")
    source_service.submit(
        client_entry_id="restore-image",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="带着照片的随记",
        transcript="",
        tags=["生活"],
        created_at=datetime(2026, 11, 24, 1, tzinfo=timezone.utc),
        attachments=[
            {
                "file_name": "photo.jpg",
                "mime_type": "image/jpeg",
                "payload": image.getvalue(),
            }
        ],
    )
    (source_root / "心情词.md").write_text("安静\n", encoding="utf-8")
    backup = source_root / "backup.zip"
    JournalBackupArchive(source_root).create(backup)

    destination_root = tmp_path / "destination"
    destination_store = JournalStore(
        destination_root / "索引" / "sync.sqlite3"
    )
    destination_service = JournalService(
        store=destination_store,
        media=JournalMediaStore(destination_root),
        markdown=JournalMarkdownWriter(destination_root / "日记"),
    )
    destination_service.submit(
        client_entry_id="existing",
        source_device="windows",
        source_name="Windows",
        kind="text",
        body="现有随记",
        transcript="",
        tags=[],
        created_at=datetime(2026, 11, 25, 1, tzinfo=timezone.utc),
        attachments=[],
    )
    archive = JournalBackupArchive(destination_root)

    first = archive.restore(backup, destination_service)
    second = archive.restore(backup, destination_service)

    assert first == {
        "status": "restored",
        "imported_count": 1,
        "skipped_existing_count": 0,
        "attachment_count": 1,
        "failed_count": 0,
        "failures": [],
    }
    assert second["imported_count"] == 0
    assert second["skipped_existing_count"] == 1
    assert destination_store.count_entries("2026-11-24") == 1
    restored = destination_store.list_entries(date="2026-11-24")[0]
    restored_attachment = destination_root / (
        restored["attachments"][0]["storage_path"]
    )
    assert restored["body"] == "带着照片的随记"
    assert restored_attachment.is_file()
    assert (destination_root / "心情词.md").read_text(
        encoding="utf-8"
    ) == "安静\n"


def test_encrypted_backup_hides_content_and_round_trips(tmp_path):
    root = tmp_path / "journal"
    store = JournalStore(root / "索引" / "sync.sqlite3")
    service = JournalService(
        store=store,
        media=JournalMediaStore(root),
        markdown=JournalMarkdownWriter(root / "日记"),
    )
    service.submit(
        client_entry_id="encrypted-backup",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="这段内容不能以明文出现在备份中",
        transcript="",
        tags=[],
        created_at=datetime(2026, 11, 26, 1, tzinfo=timezone.utc),
        attachments=[],
    )
    archive = JournalBackupArchive(root)
    plain = tmp_path / "backup.zip"
    encrypted = tmp_path / "backup.xyjb"
    decrypted = tmp_path / "roundtrip.zip"
    archive.create(plain)

    result = JournalBackupCipher.encrypt(
        plain,
        encrypted,
        "correct horse battery staple",
    )
    JournalBackupCipher.decrypt(
        encrypted,
        decrypted,
        "correct horse battery staple",
    )

    assert result["format"] == "xyjb-aes-256-gcm-v1"
    assert encrypted.read_bytes().startswith(b"XYJB2\0")
    assert "这段内容不能以明文出现在备份中".encode() not in (
        encrypted.read_bytes()
    )
    with zipfile.ZipFile(decrypted) as restored:
        assert "索引/sync.sqlite3" in restored.namelist()


def test_encrypted_backup_rejects_wrong_password(tmp_path):
    source = tmp_path / "source.bin"
    source.write_bytes(b"private journal bytes")
    encrypted = tmp_path / "backup.xyjb"
    JournalBackupCipher.encrypt(source, encrypted, "right-password")

    with pytest.raises(JournalBackupError, match="密码错误|损坏"):
        JournalBackupCipher.decrypt(
            encrypted,
            tmp_path / "output.bin",
            "wrong-password",
        )


def test_restore_drill_validates_without_writing_live_data(tmp_path):
    root = tmp_path / "journal"
    store = JournalStore(root / "索引" / "sync.sqlite3")
    service = JournalService(
        store=store,
        media=JournalMediaStore(root),
        markdown=JournalMarkdownWriter(root / "日记"),
    )
    image = BytesIO()
    Image.new("RGB", (360, 240), "white").save(image, "JPEG")
    service.submit(
        client_entry_id="drill-note",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="恢复演练",
        transcript="",
        tags=[],
        created_at=datetime(2026, 11, 26, 2, tzinfo=timezone.utc),
        attachments=[
            {
                "file_name": "drill.jpg",
                "mime_type": "image/jpeg",
                "payload": image.getvalue(),
            }
        ],
    )
    archive = JournalBackupArchive(root)
    backup = tmp_path / "drill.zip"
    archive.create(backup)

    before = len(store.list_entries())
    result = archive.verify(backup)

    assert result["status"] == "validated"
    assert result["entry_count"] == 1
    assert result["attachment_count"] == 1
    assert result["included_files"] >= 4
    assert len(store.list_entries()) == before


@pytest.mark.parametrize(
    "unsafe_name",
    ["../outside.txt", "..\\outside.txt", "C:/outside.txt"],
)
def test_restore_rejects_unsafe_archive_paths(tmp_path, unsafe_name):
    archive_path = tmp_path / "unsafe.zip"
    with zipfile.ZipFile(archive_path, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {"format": "xiaoying-journal-backup-v1"}
            ),
        )
        archive.writestr(unsafe_name, "unsafe")
    store = JournalStore(tmp_path / "索引" / "sync.sqlite3")
    service = JournalService(
        store=store,
        media=JournalMediaStore(tmp_path),
        markdown=JournalMarkdownWriter(tmp_path / "日记"),
    )

    with pytest.raises(JournalBackupError, match="不安全路径"):
        JournalBackupArchive(tmp_path).restore(archive_path, service)
