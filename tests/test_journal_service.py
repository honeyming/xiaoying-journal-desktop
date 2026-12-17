from datetime import datetime, timezone
import hashlib
from io import BytesIO

from PIL import Image
import pytest

from app.journal_markdown import JournalMarkdownWriter
from app.journal_media import JournalMediaStore
from app.journal_service import JournalService
from app.journal_store import JournalStore


def make_service(tmp_path):
    store = JournalStore(tmp_path / "索引" / "sync.sqlite3")
    service = JournalService(
        store=store,
        media=JournalMediaStore(tmp_path),
        markdown=JournalMarkdownWriter(tmp_path / "日记"),
    )
    return service, store


def test_service_writes_text_once(tmp_path):
    service, store = make_service(tmp_path)
    values = dict(
        client_entry_id="phone-1",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="今天有点累",
        transcript="",
        tags=["生活"],
        created_at=datetime(
            2026,
            11,
            21,
            7,
            42,
            tzinfo=timezone.utc,
        ),
        attachments=[],
    )

    result = service.submit(**values)
    duplicate = service.submit(**values)

    assert result["status"] == "written"
    assert duplicate["id"] == result["id"]
    assert store.count_entries("2026-11-21") == 1
    text = (
        tmp_path / "日记" / "2026-11-21.md"
    ).read_text(encoding="utf-8")
    assert text.count("今天有点累") == 1


def test_service_writes_image_attachment(tmp_path):
    image = BytesIO()
    Image.new("RGB", (640, 480), "white").save(image, "JPEG")
    service, store = make_service(tmp_path)

    result = service.submit(
        client_entry_id="phone-image-1",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="",
        transcript="",
        tags=["生活"],
        created_at=datetime(
            2026,
            11,
            21,
            7,
            46,
            tzinfo=timezone.utc,
        ),
        attachments=[
            {
                "file_name": "照片.jpg",
                "mime_type": "image/jpeg",
                "payload": image.getvalue(),
            }
        ],
    )

    assert result["status"] == "written"
    assert len(result["attachments"]) == 1
    assert result["attachments"][0]["thumbnail_path"]
    text = (
        tmp_path / "日记" / "2026-11-21.md"
    ).read_text(encoding="utf-8")
    assert "![照片.jpg](../附件/2026-11/" in text
    assert store.count_entries("2026-11-21") == 1


def test_service_marks_failed_when_managed_block_missing(tmp_path):
    service, store = make_service(tmp_path)
    path = tmp_path / "日记" / "2026-11-21.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# 用户内容\n", encoding="utf-8")

    result = service.submit(
        client_entry_id="phone-conflict-1",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="无法写入",
        transcript="",
        tags=[],
        created_at=datetime(
            2026,
            11,
            21,
            8,
            tzinfo=timezone.utc,
        ),
        attachments=[],
    )

    assert result["status"] == "failed"
    assert "managed_block_missing" in result["error"]
    assert store.get_entry(result["id"])["status"] == "failed"


def test_service_recovers_ready_entry_after_restart(tmp_path):
    service, store = make_service(tmp_path)
    entry = store.create_entry(
        client_entry_id="ready-1",
        created_at=datetime(
            2026,
            11,
            21,
            7,
            42,
            tzinfo=timezone.utc,
        ),
        local_date="2026-11-21",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="恢复写入",
        transcript="",
        tags=[],
    )
    store.mark_status(entry["id"], "ready")

    service.recover_pending()

    assert store.get_entry(entry["id"])["status"] == "written"
    text = (
        tmp_path / "日记" / "2026-11-21.md"
    ).read_text(encoding="utf-8")
    assert text.count("恢复写入") == 1

    service.recover_pending()
    text = (
        tmp_path / "日记" / "2026-11-21.md"
    ).read_text(encoding="utf-8")
    assert text.count("恢复写入") == 1


def test_bind_attachments_rolls_back_when_markdown_conflicts(tmp_path):
    service, store = make_service(tmp_path)
    entry = service.submit(
        client_entry_id="bind-conflict-1",
        source_device="phone",
        source_name="手机",
        kind="file",
        body="附件位置 attachment:local-bind-conflict-1-0",
        transcript="",
        tags=[],
        created_at=datetime(
            2026,
            12,
            15,
            8,
            30,
            tzinfo=timezone.utc,
        ),
        attachments=[],
    )
    markdown = tmp_path / "日记" / "2026-12-15.md"
    markdown.write_text(
        markdown.read_text(encoding="utf-8").replace(
            "附件位置 attachment:local-bind-conflict-1-0",
            "目标帖子正文已被外部修改",
        ),
        encoding="utf-8",
    )
    upload = tmp_path / "incoming.txt"
    upload.write_bytes(b"recovered-attachment")

    with pytest.raises(ValueError, match="entry_revision_conflict"):
        service.bind_attachments(
            entry["id"],
            attachments=[
                {
                    "file_name": "incoming.txt",
                    "mime_type": "text/plain",
                    "sha256": hashlib.sha256(
                        upload.read_bytes()
                    ).hexdigest(),
                    "path": upload,
                    "client_attachment_id": "local-bind-conflict-1-0",
                }
            ],
        )

    stored = store.get_entry(entry["id"])
    assert stored["attachments"] == []
    attachment_root = tmp_path / "附件"
    assert not attachment_root.exists() or not [
        path for path in attachment_root.rglob("*") if path.is_file()
    ]


def test_bind_attachments_preserves_edits_outside_target_block(tmp_path):
    service, _store = make_service(tmp_path)
    entry = service.submit(
        client_entry_id="bind-outside-1",
        source_device="phone",
        source_name="手机",
        kind="file",
        body="附件位置 attachment:local-bind-outside-1-0",
        transcript="",
        tags=[],
        created_at=datetime(
            2026,
            12,
            15,
            9,
            15,
            tzinfo=timezone.utc,
        ),
        attachments=[],
    )
    markdown = tmp_path / "日记" / "2026-12-15.md"
    markdown.write_text(
        markdown.read_text(encoding="utf-8") + "\n外部追加内容\n",
        encoding="utf-8",
    )
    upload = tmp_path / "outside.txt"
    upload.write_bytes(b"safe-reconciliation")

    updated = service.bind_attachments(
        entry["id"],
        attachments=[
            {
                "file_name": "outside.txt",
                "mime_type": "text/plain",
                "sha256": hashlib.sha256(
                    upload.read_bytes()
                ).hexdigest(),
                "path": upload,
                "client_attachment_id": "local-bind-outside-1-0",
            }
        ],
    )
    text = markdown.read_text(encoding="utf-8")
    stored = _store.get_entry(entry["id"])

    assert updated is not None
    assert len(updated["attachments"]) == 1
    assert "外部追加内容" in text
    assert f"attachment:{updated['attachments'][0]['id']}" in (
        updated["body"]
    )
    assert stored["markdown_revision"] == hashlib.sha256(
        markdown.read_bytes()
    ).hexdigest()


def test_bind_attachments_deduplicates_after_mime_normalization(
    tmp_path,
):
    service, _store = make_service(tmp_path)
    entry = service.submit(
        client_entry_id="bind-mime-1",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="![照片](attachment:local-bind-mime-1-0)",
        transcript="",
        tags=[],
        created_at=datetime(
            2026,
            12,
            15,
            10,
            0,
            tzinfo=timezone.utc,
        ),
        attachments=[],
    )
    image = BytesIO()
    Image.new("RGB", (32, 24), "white").save(image, "JPEG")
    upload = tmp_path / "same.jpg"
    upload.write_bytes(image.getvalue())
    payload = {
        "file_name": "same.jpg",
        "mime_type": "image/jpg",
        "sha256": hashlib.sha256(upload.read_bytes()).hexdigest(),
        "path": upload,
        "client_attachment_id": "local-bind-mime-1-0",
    }

    first = service.bind_attachments(
        entry["id"],
        attachments=[payload],
    )
    second = service.bind_attachments(
        entry["id"],
        attachments=[payload],
    )

    assert first is not None
    assert second is not None
    assert first["attachments"][0]["mime_type"] == "image/jpeg"
    assert len(second["attachments"]) == 1


def test_storage_health_reports_missing_attachment_file(tmp_path):
    image = BytesIO()
    Image.new("RGB", (320, 240), "white").save(image, "JPEG")
    service, _store = make_service(tmp_path)
    result = service.submit(
        client_entry_id="health-image-1",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="",
        transcript="",
        tags=[],
        created_at=datetime(
            2026,
            11,
            21,
            8,
            tzinfo=timezone.utc,
        ),
        attachments=[
            {
                "file_name": "health.jpg",
                "mime_type": "image/jpeg",
                "payload": image.getvalue(),
            }
        ],
    )
    attachment = result["attachments"][0]
    (tmp_path / attachment["storage_path"]).unlink()

    health = service.storage_health()

    assert health["status"] == "warning"
    assert health["entry_count"] == 1
    assert health["attachment_count"] == 1
    assert health["missing_file_count"] == 1
    assert health["issues"][0]["attachment_id"] == attachment["id"]


def test_storage_health_reports_orphans_and_database_check(tmp_path):
    service, _store = make_service(tmp_path)
    orphan = tmp_path / "附件" / "2026-11" / "orphan.jpg"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"orphan")

    health = service.storage_health()

    assert health["status"] == "warning"
    assert health["database_integrity"] == "ok"
    assert health["orphan_file_count"] == 1
    assert any(
        issue["kind"] == "orphan_file"
        and issue["path"] == "附件/2026-11/orphan.jpg"
        for issue in health["issues"]
    )


def test_service_edits_entry_and_markdown_atomically(tmp_path):
    service, store = make_service(tmp_path)
    result = service.submit(
        client_entry_id="edit-me",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="原来的文字",
        transcript="",
        tags=["旧"],
        created_at=datetime(2026, 11, 25, 8, tzinfo=timezone.utc),
        attachments=[],
    )

    updated = service.edit_entry(
        result["id"],
        body="修改后的文字",
        tags=["新", "生活"],
        expected_revision=result["markdown_revision"],
    )

    assert updated["body"] == "修改后的文字"
    assert updated["tags"] == ["新", "生活"]
    assert updated["edited_at"]
    text = (tmp_path / "日记" / "2026-11-25.md").read_text(
        encoding="utf-8"
    )
    assert "修改后的文字" in text
    assert "原来的文字" not in text
    assert "#新 #生活" in text
    with pytest.raises(ValueError, match="entry_revision_conflict"):
        service.edit_entry(
            result["id"],
            body="过期修改",
            tags=[],
            expected_revision=result["markdown_revision"],
        )


def test_service_updates_explicit_location_without_rewriting_body(tmp_path):
    service, _store = make_service(tmp_path)
    entry = service.submit(
        client_entry_id="location-service",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="今天到了天津之眼。",
        transcript="",
        tags=["旅行"],
        created_at=datetime(2026, 11, 26, 1, tzinfo=timezone.utc),
        attachments=[],
    )

    updated = service.update_entry_location(
        entry["id"],
        {
            "place_name": "天津之眼",
            "place_country": "中国",
            "place_region": "示例市",
            "place_city": "示例市",
            "place_address": "永乐桥",
            "place_latitude": 39.1533,
            "place_longitude": 117.1901,
            "place_source": "amap",
        },
    )

    assert updated["body"] == "今天到了天津之眼。"
    assert updated["place_name"] == "天津之眼"
    assert updated["place_latitude"] == pytest.approx(39.1533)

    cleared = service.clear_entry_location(entry["id"])

    assert cleared["body"] == "今天到了天津之眼。"
    assert cleared["place_name"] == ""
    assert cleared["place_latitude"] is None


def test_service_imports_gpx_route_without_rewriting_body(tmp_path):
    service, _store = make_service(tmp_path)
    entry = service.submit(
        client_entry_id="route-service",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="青岚湖骑行完成。",
        transcript="",
        tags=["摩旅"],
        created_at=datetime(2026, 11, 26, 1, tzinfo=timezone.utc),
        attachments=[],
    )
    gpx = b"""<gpx><trk><trkseg>
      <trkpt lat="39.1" lon="117.2"><time>2026-11-26T01:00:00Z</time></trkpt>
      <trkpt lat="39.11" lon="117.21"><time>2026-11-26T01:03:00Z</time></trkpt>
    </trkseg></trk></gpx>"""

    route = service.import_gpx_route(
        entry["id"],
        gpx,
        source_ref="ride.gpx",
    )

    assert route["point_count"] == 2
    assert route["duration_s"] == 180
    assert route["distance_m"] > 1_300
    assert service.get_entry_route(entry["id"])["id"] == route["id"]
    assert service.store.list_entries()[0]["body"] == "青岚湖骑行完成。"
