from datetime import datetime, timezone

import pytest

from app.journal_store import JournalStore


def test_store_is_idempotent_by_client_entry_id(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    created = datetime(2026, 11, 21, 7, 42, tzinfo=timezone.utc)
    values = dict(
        client_entry_id="phone-1",
        created_at=created,
        local_date="2026-11-21",
        source_device="phone",
        source_name="Samsung Z Fold 7",
        kind="text",
        body="测试记录",
        transcript="",
        tags=["生活"],
    )

    first = store.create_entry(**values)
    second = store.create_entry(**values)

    assert first["id"] == second["id"]
    assert store.count_entries("2026-11-21") == 1
    assert first["tags"] == ["生活"]


def test_private_flag_round_trips_and_defaults_false(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    private = store.create_entry(
        client_entry_id="private-1",
        created_at=datetime(2026, 11, 27, tzinfo=timezone.utc),
        local_date="2026-11-27",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="私密记录",
        transcript="",
        tags=[],
        is_private=True,
    )
    ordinary = store.create_entry(
        client_entry_id="ordinary-1",
        created_at=datetime(2026, 11, 27, tzinfo=timezone.utc),
        local_date="2026-11-27",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="普通记录",
        transcript="",
        tags=[],
    )

    assert private["is_private"] is True
    assert ordinary["is_private"] is False


def test_legacy_private_entries_are_visible_by_default(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    created = datetime(2026, 11, 27, tzinfo=timezone.utc)
    private = store.create_entry(
        client_entry_id="private-hidden",
        created_at=created,
        local_date="2026-11-27",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="私密记录",
        transcript="",
        tags=[],
        is_private=True,
    )
    ordinary = store.create_entry(
        client_entry_id="ordinary-visible",
        created_at=created,
        local_date="2026-11-27",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="普通记录",
        transcript="",
        tags=[],
    )

    assert [
        item["id"]
        for item in store.list_entries()
    ] == [private["id"], ordinary["id"]]
    assert [
        item["id"]
        for item in store.list_entries(include_private=False)
    ] == [ordinary["id"]]
    assert store.list_date_counts() == [
        {"date": "2026-11-27", "count": 2},
    ]
    assert store.list_date_counts(include_private=False) == [
        {"date": "2026-11-27", "count": 1},
    ]

    store.soft_delete_entry(private["id"], created)
    store.soft_delete_entry(ordinary["id"], created)
    assert {
        item["id"]
        for item in store.list_deleted_entries()
    } == {private["id"], ordinary["id"]}
    assert [item["id"] for item in store.list_deleted_entries(
        include_private=False,
    )] == [ordinary["id"]]


def test_store_returns_entries_after_sequence(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    first = store.create_entry(
        client_entry_id="one",
        created_at=datetime(2026, 11, 21, tzinfo=timezone.utc),
        local_date="2026-11-21",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="一",
        transcript="",
        tags=[],
    )
    second = store.create_entry(
        client_entry_id="two",
        created_at=datetime(2026, 11, 21, 0, 1, tzinfo=timezone.utc),
        local_date="2026-11-21",
        source_device="windows",
        source_name="Windows",
        kind="text",
        body="二",
        transcript="",
        tags=[],
    )

    rows = store.list_entries(after_sequence=first["sequence"])

    assert [row["id"] for row in rows] == [second["id"]]


def test_store_attachment_and_pending_entries(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="image-1",
        created_at=datetime(2026, 11, 21, tzinfo=timezone.utc),
        local_date="2026-11-21",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="",
        transcript="",
        tags=["生活"],
    )
    store.add_attachment(
        attachment_id="attachment-1",
        entry_id=entry["id"],
        file_name="photo.jpg",
        mime_type="image/jpeg",
        byte_size=123,
        sha256="a" * 64,
        storage_path="附件/2026-11/photo.jpg",
        thumbnail_path="缩略图/2026-11/photo.jpg",
        width=800,
        height=600,
        duration_ms=None,
    )
    store.mark_status(entry["id"], "ready")

    pending = store.pending_writes()
    loaded = store.get_entry(entry["id"])

    assert pending[0]["id"] == entry["id"]
    assert loaded["attachments"][0]["id"] == "attachment-1"


def test_store_searches_all_dates_and_attachment_names(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    matching = store.create_entry(
        client_entry_id="matching",
        created_at=datetime(2026, 11, 23, tzinfo=timezone.utc),
        local_date="2026-11-23",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="复查安排",
        transcript="",
        tags=["医院"],
    )
    store.add_attachment(
        attachment_id="attachment-search",
        entry_id=matching["id"],
        file_name="家人检查单.jpg",
        mime_type="image/jpeg",
        byte_size=123,
        sha256="b" * 64,
        storage_path="附件/2026-11/photo.jpg",
        thumbnail_path="缩略图/2026-11/photo.jpg",
        width=800,
        height=600,
        duration_ms=None,
    )
    earlier = store.create_entry(
        client_entry_id="other",
        created_at=datetime(2026, 11, 24, tzinfo=timezone.utc),
        local_date="2026-11-22",
        source_device="windows",
        source_name="Windows",
        kind="text",
        body="普通随记",
        transcript="",
        tags=[],
    )

    by_tag = store.list_entries(query="医院")
    by_file = store.list_entries(query="家人")
    chronological = store.list_entries()
    dates = store.list_date_counts()

    assert [item["id"] for item in by_tag] == [matching["id"]]
    assert [item["id"] for item in by_file] == [matching["id"]]
    assert [item["id"] for item in chronological] == [
        earlier["id"],
        matching["id"],
    ]
    assert dates == [
        {"date": "2026-11-23", "count": 1},
        {"date": "2026-11-22", "count": 1},
    ]


def test_store_indexes_and_searches_attachment_text(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="ocr-1",
        created_at=datetime(2026, 11, 28, tzinfo=timezone.utc),
        local_date="2026-11-28",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="",
        transcript="",
        tags=[],
    )
    store.add_attachment(
        attachment_id="ocr-attachment",
        entry_id=entry["id"],
        file_name="receipt.jpg",
        mime_type="image/jpeg",
        byte_size=123,
        sha256="c" * 64,
        storage_path="附件/2026-11/receipt.jpg",
        thumbnail_path="",
        width=800,
        height=600,
        duration_ms=None,
    )

    indexed = store.set_attachment_text(
        entry["id"],
        "ocr-attachment",
        text="复诊时间是十二月三日",
        source="image-ocr",
    )

    assert indexed is not None
    assert indexed["extracted_text"] == "复诊时间是十二月三日"
    matches = store.list_entries(query="十二月三日")
    assert [item["id"] for item in matches] == [entry["id"]]
    assert (
        matches[0]["attachments"][0]["extracted_text"]
        == "复诊时间是十二月三日"
    )


def test_store_soft_delete_hides_and_restores_entry(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="trash-1",
        created_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
        local_date="2026-11-25",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="可恢复随记",
        transcript="",
        tags=[],
    )

    deleted = store.soft_delete_entry(
        entry["id"],
        datetime(2026, 11, 25, 1, tzinfo=timezone.utc),
    )

    assert deleted is not None
    assert deleted["deleted_at"]
    assert store.list_entries() == []
    assert store.list_date_counts() == []
    assert store.list_deleted_entries()[0]["id"] == entry["id"]

    restored = store.restore_entry(entry["id"])

    assert restored is not None
    assert restored["deleted_at"] == ""
    assert store.list_entries()[0]["id"] == entry["id"]


def test_store_updates_editable_content_with_revision_guard(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="edit-1",
        created_at=datetime(2026, 11, 25, tzinfo=timezone.utc),
        local_date="2026-11-25",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="原文",
        transcript="",
        tags=["旧"],
    )
    store.mark_status(entry["id"], "written", revision="revision-1")

    updated = store.update_entry_content(
        entry["id"],
        body="修改后",
        transcript="",
        tags=["新", "生活"],
        edited_at=datetime(2026, 11, 25, 1, tzinfo=timezone.utc),
        expected_revision="revision-1",
    )

    assert updated["body"] == "修改后"
    assert updated["tags"] == ["新", "生活"]
    assert updated["edited_at"]
    with pytest.raises(ValueError, match="entry_revision_conflict"):
        store.update_entry_content(
            entry["id"],
            body="错误覆盖",
            transcript="",
            tags=[],
            edited_at=datetime.now(timezone.utc),
            expected_revision="stale",
        )


def test_store_updates_explicit_entry_location(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="place-1",
        created_at=datetime(2026, 11, 26, tzinfo=timezone.utc),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="今天到了天津之眼。",
        transcript="",
        tags=["旅行"],
    )

    updated = store.update_entry_location(
        entry["id"],
        place={
            "place_name": "天津之眼",
            "place_country": "中国",
            "place_region": "示例市",
            "place_city": "示例市",
            "place_address": "河北区三岔河口永乐桥",
            "place_latitude": 39.1533,
            "place_longitude": 117.1901,
            "place_source": "amap",
        },
    )

    assert updated is not None
    assert updated["place_name"] == "天津之眼"
    assert updated["place_country"] == "中国"
    assert updated["place_latitude"] == pytest.approx(39.1533)
    assert updated["place_longitude"] == pytest.approx(117.1901)
    assert [item["id"] for item in store.list_entries(query="天津之眼")] == [
        entry["id"]
    ]
    assert [
        item["id"] for item in store.list_entries(query="三岔河口")
    ] == [entry["id"]]

    cleared = store.clear_entry_location(entry["id"])

    assert cleared is not None
    assert cleared["body"] == "今天到了天津之眼。"
    assert cleared["place_name"] == ""
    assert cleared["place_country"] == ""
    assert cleared["place_latitude"] is None
    assert cleared["place_longitude"] is None
    assert store.list_entries(query="三岔河口") == []


def test_store_roundtrips_one_route_per_entry(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="route-1",
        created_at=datetime(2026, 11, 26, tzinfo=timezone.utc),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="今天完成青岚湖摩旅。",
        transcript="",
        tags=["摩旅"],
    )
    route_data = {
        "points": [
            {"lat": 39.1, "lon": 117.2, "time": "2026-11-26T01:00:00+00:00"},
            {"lat": 39.11, "lon": 117.21, "time": "2026-11-26T01:02:00+00:00"},
        ],
        "point_count": 2,
        "distance_m": 1407.5,
        "duration_s": 120,
        "bbox_lat_min": 39.1,
        "bbox_lat_max": 39.11,
        "bbox_lon_min": 117.2,
        "bbox_lon_max": 117.21,
    }

    route = store.replace_entry_route(
        entry["id"],
        route=route_data,
        source="gpx",
        source_ref="chaobaihe.gpx",
    )

    assert route is not None
    assert route["entry_id"] == entry["id"]
    assert route["coordinate_system"] == "wgs84"
    assert route["point_count"] == 2
    assert route["points"][1]["lat"] == 39.11
    assert store.get_entry_route(entry["id"])["id"] == route["id"]
    timeline_entry = store.list_entries()[0]
    assert timeline_entry["route_id"] == route["id"]
    assert timeline_entry["route"]["coordinate_system"] == "wgs84"
    assert timeline_entry["route"]["point_count"] == 2
    assert timeline_entry["route"]["distance_m"] == 1407.5
    assert "points" not in timeline_entry["route"]
    assert timeline_entry["route"]["preview_points"][0] == {
        "lat": 39.1,
        "lon": 117.2,
    }

    replaced = store.replace_entry_route(
        entry["id"],
        route={
            **route_data,
            "point_count": 3,
            "points": route_data["points"]
            + [{"lat": 39.12, "lon": 117.22, "time": ""}],
        },
        source="gpx",
        source_ref="updated.gpx",
    )

    assert replaced["id"] == route["id"]
    assert replaced["point_count"] == 3

    cleared = store.delete_entry_route(entry["id"])

    assert cleared["id"] == entry["id"]
    assert cleared["route_id"] == ""
    assert store.get_entry_route(entry["id"]) is None


def test_store_labels_zontes_routes_as_gcj02(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="zontes-route-1",
        created_at=datetime(2026, 11, 26, tzinfo=timezone.utc),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="青岚湖湖滨路骑行。",
        transcript="",
        tags=["摩旅"],
    )
    route_data = {
        "points": [
            {"lat": 39.7043517, "lon": 117.2962748, "time": ""},
            {"lat": 39.7214157, "lon": 117.3182803, "time": ""},
        ],
        "point_count": 2,
        "distance_m": 2810.0,
        "duration_s": 0,
        "bbox_lat_min": 39.7043517,
        "bbox_lat_max": 39.7214157,
        "bbox_lon_min": 117.2962748,
        "bbox_lon_max": 117.3182803,
    }

    route = store.replace_entry_route(
        entry["id"],
        route=route_data,
        source="zontes",
        source_ref="2026-11-26",
    )

    assert route is not None
    assert route["coordinate_system"] == "gcj02"
    assert store.get_entry_route(entry["id"])["coordinate_system"] == "gcj02"
    assert (
        store.list_entries()[0]["route"]["coordinate_system"]
        == "gcj02"
    )


def test_store_roundtrips_note_flags(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    entry = store.create_entry(
        client_entry_id="flags-1",
        created_at=datetime(2026, 11, 28, tzinfo=timezone.utc),
        local_date="2026-11-28",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="收藏与归档测试。",
        transcript="",
        tags=[],
    )

    assert entry["is_favorite"] is False
    assert entry["is_pinned"] is False
    assert entry["is_archived"] is False

    updated = store.set_entry_flags(
        entry["id"],
        is_favorite=True,
        is_pinned=True,
        is_archived=False,
        expected_revision=entry["markdown_revision"],
    )

    assert updated is not None
    assert updated["is_favorite"] is True
    assert updated["is_pinned"] is True
    assert updated["is_archived"] is False
    assert store.get_entry(entry["id"]) == updated
