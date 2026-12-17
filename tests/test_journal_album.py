from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
import base64
import re

from PIL import Image
import pytest

from app.journal_album import JournalAlbumError, JournalAlbumService
from app.journal_store import JournalStore


def album_store(tmp_path):
    root = tmp_path / "journal-sync-test"
    store = JournalStore(root / "索引" / "sync.sqlite3")
    first = store.create_entry(
        client_entry_id="album-1",
        created_at=datetime(2026, 11, 22, 1, tzinfo=timezone.utc),
        local_date="2026-11-22",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="今天去医院复查。",
        transcript="",
        tags=["医院", "生活"],
    )
    store.create_entry(
        client_entry_id="album-2",
        created_at=datetime(2026, 11, 23, 2, tzinfo=timezone.utc),
        local_date="2026-11-23",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="晚上好好休息。",
        transcript="",
        tags=["生活"],
    )
    image_only = store.create_entry(
        client_entry_id="album-image-only",
        created_at=datetime(2026, 11, 24, 3, tzinfo=timezone.utc),
        local_date="2026-11-24",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="",
        transcript="",
        tags=["影像"],
    )
    thumbnail = root / "缩略图" / "2026-11" / "album-thumb.jpg"
    thumbnail.parent.mkdir(parents=True)
    image = BytesIO()
    Image.new("RGB", (320, 200), "pink").save(image, "JPEG")
    thumbnail.write_bytes(image.getvalue())
    store.add_attachment(
        attachment_id="attachment-1",
        entry_id=first["id"],
        file_name="复查.jpg",
        mime_type="image/jpeg",
        byte_size=thumbnail.stat().st_size,
        sha256="hash",
        storage_path="附件/2026-11/review.jpg",
        thumbnail_path="缩略图/2026-11/album-thumb.jpg",
        width=320,
        height=200,
        duration_ms=None,
    )
    store.add_attachment(
        attachment_id="attachment-2",
        entry_id=image_only["id"],
        file_name="傍晚.jpg",
        mime_type="image/jpeg",
        byte_size=thumbnail.stat().st_size,
        sha256="hash-2",
        storage_path="附件/2026-11/evening.jpg",
        thumbnail_path="缩略图/2026-11/album-thumb.jpg",
        width=320,
        height=200,
        duration_ms=None,
    )
    return store, root


def test_album_contains_text_stats_and_embedded_thumbnail(tmp_path):
    store, root = album_store(tmp_path)
    service = JournalAlbumService(store, root, root / "纪念册")

    result = service.create("2026-11-01", "2026-11-30")
    content = Path(result["path"]).read_text(encoding="utf-8")

    assert "2026年11月" in content
    assert "今天去医院复查" in content
    assert "data:image/jpeg;base64," in content
    assert "图片随记" not in content
    assert "生成于" not in content
    assert "条随记" not in content
    assert '"Noto Sans SC"' in content
    assert '"Noto Serif SC"' in content
    assert "@media (max-width: 620px)" in content
    assert "object-fit: cover" in content
    assert "max-width: 18ch" not in content
    assert "white-space: nowrap" in content
    assert "text-overflow: ellipsis" not in content
    assert "function fitAlbumTitle" in content
    assert '<header class="cover ' in content
    assert 'class="date-rail"' in content
    assert 'class="memory reveal"' in content
    assert 'id="memoryProgress"' in content
    assert "@media (prefers-reduced-motion: reduce)" in content
    assert "memorySoundToggle" not in content
    assert "Play memory" not in content
    assert 'class="image-open"' in content
    assert 'id="imageViewer"' in content
    assert 'id="imageViewerImage"' in content
    assert "data-full-src=" in content
    assert "dataset.fullSrc" in content
    assert "border-radius: 18px" in content
    assert "clip-path: inset(0 round 18px)" in content
    assert 'id="saveAlbumButton"' in content
    assert "Save as HTML" in content
    assert content.index('id="saveAlbumButton"') > content.index('class="closing"')
    assert "data-autoplay=\"true\"" in content
    assert "startMemorySound" in content
    assert "pointerdown" in content
    assert "AudioContext" in content
    assert "IntersectionObserver" in content
    assert "new Blob(" in content
    assert "aspect-ratio: 4 / 3" in content
    assert content.count("object-fit: cover") >= 2
    assert "object-fit: contain" in content
    assert "margin: 0 0 clamp(28px, 4vh, 48px)" in content
    assert result["highlight_count"] == 3


def test_album_rejects_empty_period(tmp_path):
    store, root = album_store(tmp_path)
    service = JournalAlbumService(store, root, root / "纪念册")

    with pytest.raises(JournalAlbumError, match="No text notes"):
        service.create("2026-12-01", "2026-12-31")


def test_album_renders_voice_transcript_only_once(tmp_path):
    root = tmp_path / "journal-sync-test"
    store = JournalStore(root / "索引" / "sync.sqlite3")
    store.create_entry(
        client_entry_id="voice-once",
        created_at=datetime(2026, 11, 25, 1, tzinfo=timezone.utc),
        local_date="2026-11-25",
        source_device="phone",
        source_name="手机",
        kind="voice",
        body="今天想早点休息。",
        transcript="今天想早点休息。",
        tags=[],
    )
    service = JournalAlbumService(store, root, root / "纪念册")

    result = service.create("2026-11-01", "2026-11-30")
    content = Path(result["path"]).read_text(encoding="utf-8")

    assert content.count("今天想早点休息。") == 1


def test_album_always_includes_the_latest_note(tmp_path):
    store, root = album_store(tmp_path)
    for index in range(6):
        store.create_entry(
            client_entry_id=f"later-{index}",
            created_at=datetime(2026, 11, 25, index, tzinfo=timezone.utc),
            local_date="2026-11-25",
            source_device="phone",
            source_name="手机",
            kind="text",
            body=f"新增随记 {index}",
            transcript="",
            tags=[],
        )
    latest = "这是刚刚新增的最新随记"
    store.create_entry(
        client_entry_id="latest-note",
        created_at=datetime(2026, 11, 25, 8, tzinfo=timezone.utc),
        local_date="2026-11-25",
        source_device="phone",
        source_name="手机",
        kind="text",
        body=latest,
        transcript="",
        tags=[],
    )
    service = JournalAlbumService(store, root, root / "纪念册")

    result = service.create("2026-11-01", "2026-11-30")
    content = Path(result["path"]).read_text(encoding="utf-8")

    assert latest in content


def test_album_filename_changes_when_content_changes(tmp_path):
    store, root = album_store(tmp_path)
    service = JournalAlbumService(store, root, root / "纪念册")
    first = service.create("2026-11-01", "2026-11-30")
    store.create_entry(
        client_entry_id="fresh-content",
        created_at=datetime(2026, 11, 25, 9, tzinfo=timezone.utc),
        local_date="2026-11-25",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="这一条让纪念册必须刷新",
        transcript="",
        tags=[],
    )

    second = service.create("2026-11-01", "2026-11-30")

    assert second["file_name"] != first["file_name"]
    assert not Path(first["path"]).exists()
    assert "这一条让纪念册必须刷新" in Path(
        second["path"]
    ).read_text(encoding="utf-8")


def test_album_default_includes_all_notes(tmp_path):
    store, root = album_store(tmp_path)
    for index in range(10):
        store.create_entry(
            client_entry_id=f"all-notes-{index}",
            created_at=datetime(2026, 11, 25, index, tzinfo=timezone.utc),
            local_date="2026-11-25",
            source_device="phone",
            source_name="手机",
            kind="text",
            body=f"完整收录随记 {index}",
            transcript="",
            tags=[],
        )
    service = JournalAlbumService(store, root, root / "纪念册")

    result = service.create("2026-11-01", "2026-11-30")
    content = Path(result["path"]).read_text(encoding="utf-8")

    assert "完整收录随记 0" in content
    assert "完整收录随记 9" in content
    assert result["highlight_count"] == 13


def test_album_can_export_only_selected_entries(tmp_path):
    store, root = album_store(tmp_path)
    entries = store.list_entries()
    selected = next(entry for entry in entries if entry["body"] == "晚上好好休息。")
    service = JournalAlbumService(store, root, root / "纪念册")

    result = service.create(
        "2026-11-01",
        "2026-11-30",
        entry_ids=[selected["id"]],
    )
    content = Path(result["path"]).read_text(encoding="utf-8")

    assert "晚上好好休息。" in content
    assert "今天去医院复查。" not in content


def test_small_selected_album_uses_compact_cover(tmp_path):
    store, root = album_store(tmp_path)
    entries = store.list_entries()
    selected = next(entry for entry in entries if entry["body"] == "晚上好好休息。")
    service = JournalAlbumService(store, root, root / "纪念册")

    result = service.create(
        "2026-11-01",
        "2026-11-30",
        entry_ids=[selected["id"]],
    )
    content = Path(result["path"]).read_text(encoding="utf-8")

    assert 'class="cover cover-text-only compact-cover"' in content


def test_full_image_viewer_stays_inside_viewport(tmp_path):
    store, root = album_store(tmp_path)
    service = JournalAlbumService(store, root, root / "纪念册")

    result = service.create("2026-11-01", "2026-11-30")
    content = Path(result["path"]).read_text(encoding="utf-8")
    viewer_css = content.split(".image-viewer img {", 1)[1].split("}", 1)[0]

    assert "max-width: 100%;" in viewer_css
    assert "max-height: calc(100vh - 92px);" in viewer_css
    assert "max-height: calc(100dvh - 92px);" in viewer_css


def test_album_embeds_a_phone_sized_full_image(tmp_path):
    root = tmp_path / "journal-sync-test"
    store = JournalStore(root / "索引" / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="large-image",
        created_at=datetime(2026, 11, 25, 1, tzinfo=timezone.utc),
        local_date="2026-11-25",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="一张需要放大的照片。",
        transcript="",
        tags=[],
    )
    original_path = root / "附件" / "2026-11" / "large.jpg"
    thumbnail_path = root / "缩略图" / "2026-11" / "large-thumb.jpg"
    original_path.parent.mkdir(parents=True)
    thumbnail_path.parent.mkdir(parents=True)
    original = Image.effect_noise((3000, 2000), 70).convert("RGB")
    original.save(original_path, "JPEG", quality=92)
    original.resize((480, 320)).save(thumbnail_path, "JPEG", quality=82)
    store.add_attachment(
        attachment_id="large-attachment",
        entry_id=entry["id"],
        file_name="large.jpg",
        mime_type="image/jpeg",
        byte_size=original_path.stat().st_size,
        sha256="large-hash",
        storage_path="附件/2026-11/large.jpg",
        thumbnail_path="缩略图/2026-11/large-thumb.jpg",
        width=3000,
        height=2000,
        duration_ms=None,
    )
    service = JournalAlbumService(store, root, root / "纪念册")

    result = service.create("2026-11-01", "2026-11-30")
    content = Path(result["path"]).read_text(encoding="utf-8")
    match = re.search(
        r'data-full-src="data:image/jpeg;base64,([^"]+)"',
        content,
    )

    assert match is not None
    embedded = Image.open(BytesIO(base64.b64decode(match.group(1))))
    assert max(embedded.size) <= 2400
