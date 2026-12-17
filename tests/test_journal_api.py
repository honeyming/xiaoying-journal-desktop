import base64
from datetime import datetime
import hashlib
from io import BytesIO
from types import SimpleNamespace
import wave

from fastapi import FastAPI, HTTPException
import pytest
from PIL import Image
from starlette.datastructures import Headers, UploadFile
from starlette.requests import Request

from app.auth import require_token
from app.journal_assistant import JournalActionAssistant
from app.journal_counsel import CounselMessage, JournalCounselor
from app.journal_events import JournalEventHub
from app.journal_api import (
    JournalActionsRequest,
    JournalAlbumRequest,
    JournalAttachmentBindRequest,
    JournalCounselRequest,
    JournalChunkedEntryRequest,
    JournalEncryptedBackupRequest,
    JournalEntryEditRequest,
    JournalEntryFlagsRequest,
    JournalAttachmentTextRequest,
    JournalEntryInsightRequest,
    JournalEntryLocationRequest,
    JournalEntryPrivacyRequest,
    JournalEntryRequest,
    JournalImageAiRequest,
    JournalMoodWordsRequest,
    JournalMemoryAskRequest,
    JournalMemorySummaryRequest,
    JournalReviewSpeechRequest,
    JournalRouteImportRequest,
    JournalStyleCaptureRequest,
    JournalUploadInitRequest,
    JournalZontesRouteRequest,
    create_journal_router,
)
from app.journal_memory import JournalMemoryService
from app.journal_markdown import JournalMarkdownWriter
from app.journal_media import JournalMediaStore
from app.journal_service import JournalService
from app.journal_store import JournalStore
from app.journal_route import route_from_points
from app.zontes_client import ZontesRouteResult


def journal_router(
    tmp_path,
    events=None,
    image_ai=None,
    memory_model=None,
    action_model=None,
    counsel_model=None,
    review_tts=None,
    album_service=None,
    style_capture=None,
    zontes_client_factory=None,
):
    store = JournalStore(tmp_path / "索引" / "sync.sqlite3")
    service = JournalService(
        store=store,
        media=JournalMediaStore(tmp_path),
        markdown=JournalMarkdownWriter(tmp_path / "日记"),
    )
    router = create_journal_router(
        service=service,
        store=store,
        lan_token="test-token",
        transcriber=lambda _payload: "语音转写测试",
        image_ai=image_ai,
        memory_ai=JournalMemoryService(store, model=memory_model),
        action_assistant=JournalActionAssistant(
            store,
            model=action_model,
        ),
        counselor=JournalCounselor(model=counsel_model),
        review_tts=review_tts,
        album_service=album_service,
        style_capture=style_capture,
        events=events,
        zontes_client_factory=zontes_client_factory,
    )
    return router, store


def endpoint(router, path: str, method: str):
    return next(
        route.endpoint
        for route in router.routes
        if route.path == path and method in route.methods
    )


def request_for(app: FastAPI, token: str | None = None) -> Request:
    headers = []
    if token:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/v1/journal/entries",
            "headers": headers,
            "app": app,
            "query_string": b"",
        }
    )


def test_journal_entries_require_auth():
    app = FastAPI()
    app.state.settings = SimpleNamespace(lan_token="test-token")

    with pytest.raises(HTTPException) as exc:
        require_token(request_for(app), None)

    assert exc.value.status_code == 401
    require_token(request_for(app, "test-token"), "Bearer test-token")


def test_style_capture_returns_normalized_preset(tmp_path):
    class Capture:
        def capture(self, url):
            assert url == "https://example.com/article"
            return {
                "name": "example.com",
                "source_url": url,
                "css": (
                    ".journal-document[data-theme] "
                    "{ font-size: 17px; }"
                ),
                "signals": {"p": {"font-size": "17px"}},
            }

    router, _ = journal_router(
        tmp_path,
        style_capture=Capture(),
    )
    endpoint_fn = endpoint(
        router,
        "/v1/journal/style-capture",
        "POST",
    )

    result = endpoint_fn(
        JournalStyleCaptureRequest(
            url="https://example.com/article",
        )
    )

    assert result["name"] == "example.com"
    assert "font-size: 17px" in result["css"]


def test_journal_text_entry_is_written_and_published(tmp_path):
    router, store = journal_router(tmp_path)
    submit = endpoint(
        router,
        "/v1/journal/entries",
        "POST",
    )
    list_entries = endpoint(
        router,
        "/v1/journal/entries",
        "GET",
    )
    request = JournalEntryRequest(
        client_entry_id="phone-1",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="测试记录",
        transcript="",
        tags=["生活"],
        created_at=datetime.fromisoformat(
            "2026-11-21T07:42:00+00:00"
        ),
    )

    created = submit(request)
    listed = list_entries(date="2026-11-21", after_sequence=0)

    assert created["status"] == "written"
    assert listed["items"][0]["body"] == "测试记录"
    assert listed["items"][0]["tags"] == ["生活"]
    assert store.count_entries("2026-11-21") == 1


def test_journal_entry_request_accepts_privacy(tmp_path):
    router, _store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")

    created = submit(
        JournalEntryRequest(
            client_entry_id="private-api-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="私密记录",
            transcript="",
            tags=[],
            created_at=datetime.fromisoformat(
                "2026-11-27T01:00:00+00:00"
            ),
            is_private=True,
        )
    )

    assert created["is_private"] is True


def test_legacy_private_entries_are_visible_by_default(tmp_path):
    router, _store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    list_entries = endpoint(router, "/v1/journal/entries", "GET")
    private = submit(
        JournalEntryRequest(
            client_entry_id="private-list-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="私密记录",
            transcript="",
            tags=[],
            created_at=datetime.fromisoformat(
                "2026-11-27T01:00:00+00:00"
            ),
            is_private=True,
        )
    )
    ordinary = submit(
        JournalEntryRequest(
            client_entry_id="ordinary-list-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="普通记录",
            transcript="",
            tags=[],
            created_at=datetime.fromisoformat(
                "2026-11-27T01:01:00+00:00"
            ),
        )
    )

    visible = list_entries(date=None, after_sequence=0)
    hidden = list_entries(
        date=None,
        after_sequence=0,
        include_private=False,
    )

    assert [
        item["id"]
        for item in visible["items"]
    ] == [private["id"], ordinary["id"]]
    assert [item["id"] for item in hidden["items"]] == [ordinary["id"]]


def test_journal_entry_can_be_edited_with_revision_guard(tmp_path):
    router, store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    edit = endpoint(router, "/v1/journal/entries/{entry_id}", "PATCH")
    created = submit(
        JournalEntryRequest(
            client_entry_id="edit-api-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="编辑前",
            transcript="",
            tags=["旧"],
            created_at=datetime.fromisoformat(
                "2026-11-25T01:00:00+00:00"
            ),
        )
    )

    updated = edit(
        created["id"],
        JournalEntryEditRequest(
            body="编辑后",
            tags=["新", "生活"],
            expected_revision=created["markdown_revision"],
        ),
    )

    assert updated["body"] == "编辑后"
    assert updated["tags"] == ["新", "生活"]
    assert store.get_entry(created["id"])["body"] == "编辑后"
    with pytest.raises(HTTPException) as exc:
        edit(
            created["id"],
            JournalEntryEditRequest(
                body="覆盖冲突",
                tags=[],
                expected_revision=created["markdown_revision"],
            ),
        )
    assert exc.value.status_code == 409


def test_journal_entry_privacy_can_be_updated_with_revision_guard(tmp_path):
    router, store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    update = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/privacy",
        "PATCH",
    )
    created = submit(
        JournalEntryRequest(
            client_entry_id="private-update-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="私密正文",
            transcript="",
            tags=["私密"],
            created_at=datetime.fromisoformat(
                "2026-11-27T01:00:00+00:00"
            ),
        )
    )

    changed = update(
        created["id"],
        JournalEntryPrivacyRequest(
            is_private=True,
            expected_revision=created["markdown_revision"],
        ),
    )

    assert changed["is_private"] is True
    assert store.get_entry(created["id"])["is_private"] is True
    with pytest.raises(HTTPException) as exc:
        update(
            created["id"],
            JournalEntryPrivacyRequest(
                is_private=False,
                expected_revision=created["markdown_revision"],
            ),
        )
    assert exc.value.status_code == 409


def test_journal_entry_flags_can_be_updated_with_revision_guard(tmp_path):
    router, store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    update = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/flags",
        "PATCH",
    )
    created = submit(
        JournalEntryRequest(
            client_entry_id="flags-api-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="重要的随记",
            transcript="",
            tags=[],
            created_at=datetime.fromisoformat(
                "2026-11-28T02:00:00+00:00"
            ),
        )
    )

    changed = update(
        created["id"],
        JournalEntryFlagsRequest(
            favorite=True,
            pinned=True,
            archived=False,
            expected_revision=created["markdown_revision"],
        ),
    )

    assert changed["is_favorite"] is True
    assert changed["is_pinned"] is True
    assert changed["is_archived"] is False
    assert store.get_entry(created["id"])["is_favorite"] is True
    with pytest.raises(HTTPException) as exc:
        update(
            created["id"],
            JournalEntryFlagsRequest(
                favorite=False,
                pinned=False,
                archived=True,
                expected_revision=created["markdown_revision"],
            ),
        )
    assert exc.value.status_code == 409


def test_journal_attachment_text_can_be_indexed(tmp_path):
    router, store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    update = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/attachments/{attachment_id}/text",
        "PUT",
    )
    created = submit(
        JournalEntryRequest(
            client_entry_id="ocr-api-1",
            source_device="phone",
            source_name="手机",
            kind="image",
            body="",
            transcript="",
            tags=[],
            created_at=datetime.fromisoformat(
                "2026-11-28T03:00:00+00:00"
            ),
        )
    )
    store.add_attachment(
        attachment_id="ocr-api-attachment",
        entry_id=created["id"],
        file_name="report.pdf",
        mime_type="application/pdf",
        byte_size=123,
        sha256="d" * 64,
        storage_path="附件/2026-11/report.pdf",
        thumbnail_path="",
        width=None,
        height=None,
        duration_ms=None,
    )

    updated = update(
        created["id"],
        "ocr-api-attachment",
        JournalAttachmentTextRequest(
            text="影像报告显示恢复良好",
            source="pdf-ocr",
        ),
    )

    assert updated["extracted_text"] == "影像报告显示恢复良好"
    assert store.list_entries(query="恢复良好")[0]["id"] == created["id"]


def test_journal_health_endpoint_returns_storage_summary(tmp_path):
    router, _store = journal_router(tmp_path)
    health = endpoint(
        router,
        "/v1/journal/health",
        "GET",
    )

    result = health()

    assert result["status"] == "ok"
    assert result["entry_count"] == 0
    assert result["attachment_count"] == 0
    assert result["missing_file_count"] == 0


def test_journal_memory_search_and_cited_answer(tmp_path):
    router, _store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    search = endpoint(router, "/v1/journal/memory/search", "GET")
    ask = endpoint(router, "/v1/journal/memory/ask", "POST")
    submit(
        JournalEntryRequest(
            client_entry_id="memory-api-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="下周陪家人去医院复诊",
            transcript="",
            tags=["医院"],
            created_at=datetime.fromisoformat(
                "2026-11-25T01:00:00+00:00"
            ),
        )
    )

    found = search(q="复诊", limit=20)
    asked = ask(
        JournalMemoryAskRequest(
            question="家人什么时候复诊？",
            limit=8,
        )
    )

    assert found["items"][0]["entry"]["client_entry_id"] == "memory-api-1"
    assert "[J1]" in asked["answer"]
    assert asked["citations"][0]["local_date"] == "2026-11-25"


def test_journal_memory_entity_index_defaults_to_local(tmp_path):
    router, _store = journal_router(tmp_path)
    entities = endpoint(
        router,
        "/v1/journal/memory/entities",
        "GET",
    )

    result = entities(cloud=False)

    assert result["mode"] == "local"
    assert isinstance(result["topics"], list)


def test_journal_actions_endpoint_defaults_to_local(tmp_path):
    router, _store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    actions = endpoint(
        router,
        "/v1/journal/assistant/actions",
        "POST",
    )
    submit(
        JournalEntryRequest(
            client_entry_id="actions-api-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="明天10点提醒我买药",
            transcript="",
            tags=[],
            created_at=datetime.fromisoformat(
                "2026-11-25T01:00:00+00:00"
            ),
        )
    )

    result = actions(
        JournalActionsRequest(
            start_date="2026-11-25",
            end_date="2026-11-25",
            cloud=False,
        )
    )

    assert result["mode"] == "local"
    assert result["items"][0]["kind"] in {"medication", "reminder"}


class FakeReviewTts:
    def __init__(self):
        self.calls = 0

    def get_or_create(self, _text):
        self.calls += 1
        return "/media/journal-review-tts/test.wav"


def test_journal_review_tts_endpoint_returns_cached_audio(tmp_path):
    tts = FakeReviewTts()
    router, _store = journal_router(tmp_path, review_tts=tts)
    speech = endpoint(router, "/v1/journal/review/tts", "POST")

    result = speech(
        JournalReviewSpeechRequest(text="本月你记录了三篇随记。")
    )

    assert result == {
        "audio_url": "/media/journal-review-tts/test.wav",
        "provider": "doubao",
    }
    assert tts.calls == 1


class FakeAlbumService:
    def __init__(self, directory):
        self.output_dir = directory
        self.entry_ids = []

    def create(self, start_date, end_date, title="", entry_ids=None):
        self.entry_ids = list(entry_ids or [])
        target = self.output_dir / "xiaoying-album-test.html"
        target.write_text("<html>album</html>", encoding="utf-8")
        return {
            "file_name": target.name,
            "path": str(target),
            "title": title or "纪念册",
            "entry_count": 1,
            "highlight_count": 1,
            "start_date": start_date,
            "end_date": end_date,
        }


def test_journal_album_endpoint_creates_and_downloads(tmp_path):
    output = tmp_path / "纪念册"
    output.mkdir()
    album_service = FakeAlbumService(output)
    router, _store = journal_router(
        tmp_path,
        album_service=album_service,
    )
    create = endpoint(router, "/v1/journal/albums", "POST")
    download = endpoint(
        router,
        "/v1/journal/albums/{file_name}",
        "GET",
    )

    result = create(
        JournalAlbumRequest(
            start_date="2026-11-01",
            end_date="2026-11-30",
            title="十一月纪念册",
        )
    )
    response = download(result["file_name"])

    assert result["download_url"].endswith(result["file_name"])
    assert response.path == output / result["file_name"]


def test_journal_album_endpoint_accepts_selected_entries(tmp_path):
    output = tmp_path / "纪念册"
    output.mkdir()
    album_service = FakeAlbumService(output)
    router, _store = journal_router(
        tmp_path,
        album_service=album_service,
    )
    create = endpoint(router, "/v1/journal/albums", "POST")

    create(
        JournalAlbumRequest(
            start_date="2026-11-01",
            end_date="2026-11-30",
            entry_ids=["entry-one", "entry-two"],
        )
    )

    assert album_service.entry_ids == ["entry-one", "entry-two"]


def test_journal_lunar_script_is_served(tmp_path):
    router, _store = journal_router(tmp_path)
    lunar_script = endpoint(router, "/v1/journal/lunar.js", "GET")

    response = lunar_script()

    assert response.path.name == "lunar.js"
    assert response.path.is_file()


def test_journal_review_endpoint_returns_local_stats_and_prompts(tmp_path):
    router, _store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    review = endpoint(router, "/v1/journal/memory/review", "POST")
    submit(
        JournalEntryRequest(
            client_entry_id="review-api-1",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="今天把家里收拾好了，心里安静了一点。",
            transcript="",
            tags=["生活"],
            created_at=datetime.fromisoformat(
                "2026-11-25T01:00:00+00:00"
            ),
        )
    )

    result = review(
        JournalMemorySummaryRequest(
            start_date="2026-11-25",
            end_date="2026-11-25",
            cloud=False,
        )
    )

    assert result["entry_count"] == 1
    assert result["active_days"] == 1
    assert result["top_tags"][0]["name"] == "生活"
    assert len(result["prompts"]) == 3


def test_journal_counsel_endpoint_defaults_to_local(tmp_path):
    router, _store = journal_router(tmp_path)
    counsel = endpoint(router, "/v1/journal/assistant/counsel", "POST")

    result = counsel(
        JournalCounselRequest(
            messages=[
                CounselMessage(
                    role="user",
                    content="今天真的很累，也有点舍不得。",
                )
            ],
            cloud=False,
        )
    )

    assert result["mode"] == "local"
    assert result["reply"]
    assert "?" not in result["reply"]


def test_journal_calendar_and_cross_date_search(tmp_path):
    router, store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    search = endpoint(router, "/v1/journal/entries", "GET")
    calendar = endpoint(router, "/v1/journal/calendar", "GET")
    for client_id, local_date, body in (
        ("phone-search-1", "2026-11-22T08:00:00+00:00", "医院复查"),
        ("phone-search-2", "2026-11-23T08:00:00+00:00", "普通随记"),
    ):
        submit(
            JournalEntryRequest(
                client_entry_id=client_id,
                source_device="phone",
                source_name="手机",
                kind="text",
                body=body,
                transcript="",
                tags=[],
                created_at=datetime.fromisoformat(local_date),
            )
        )

    searched = search(date=None, after_sequence=0, q="医院")
    route_entry_id = searched["items"][0]["id"]
    store.replace_entry_route(
        route_entry_id,
        route={
            "point_count": 2,
            "distance_m": 3150.4,
            "duration_s": 620,
            "bbox_lat_min": 39.1,
            "bbox_lat_max": 39.12,
            "bbox_lon_min": 117.2,
            "bbox_lon_max": 117.23,
            "points": [
                {"lat": 39.1, "lon": 117.2},
                {"lat": 39.12, "lon": 117.23},
            ],
        },
        source="zontes",
        source_ref="2026-11-22",
    )
    summary = calendar()

    assert [item["body"] for item in searched["items"]] == ["医院复查"]
    assert summary["entry_count"] == 2
    assert {item["date"] for item in summary["dates"]} == {
        "2026-11-22",
        "2026-11-23",
    }
    assert store.count_entries("2026-11-22") == 1
    assert summary["routes"][0]["entry_id"] == route_entry_id
    assert summary["routes"][0]["distance_m"] == 3150.4


def test_journal_backup_endpoint_exists(tmp_path):
    router, _store = journal_router(tmp_path)

    backup = endpoint(
        router,
        "/v1/journal/backup",
        "GET",
    )

    assert callable(backup)
    restore = endpoint(
        router,
        "/v1/journal/backup/restore",
        "POST",
    )
    assert callable(restore)


def test_journal_encrypted_backup_endpoints_exist(tmp_path):
    router, _store = journal_router(tmp_path)

    encrypted_backup = endpoint(
        router,
        "/v1/journal/backup/encrypted",
        "POST",
    )
    verify_backup = endpoint(
        router,
        "/v1/journal/backup/verify",
        "POST",
    )

    assert callable(encrypted_backup)
    assert callable(verify_backup)
    assert JournalEncryptedBackupRequest(
        password="strong password",
    ).password == "strong password"


def test_journal_entry_insight_endpoint_combines_memory_and_actions(tmp_path):
    router, store = journal_router(tmp_path)
    entry = store.create_entry(
        client_entry_id="insight-1",
        created_at=datetime.fromisoformat(
            "2026-11-25T01:00:00+00:00"
        ),
        local_date="2026-11-25",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="明天10点提醒我陪家人去医院复查。",
        transcript="",
        tags=["医院", "家人"],
    )
    store.mark_status(entry["id"], "written")
    insight = endpoint(
        router,
        "/v1/journal/insights/entry",
        "POST",
    )

    result = insight(JournalEntryInsightRequest(entry_id=entry["id"]))

    assert result["entry_id"] == entry["id"]
    assert result["title"]
    assert result["summary"]
    assert result["people"]
    assert result["places"]
    assert result["actions"]
    assert result["citations"][0]["entry_id"] == entry["id"]


def test_journal_entry_location_endpoint_updates_place(tmp_path):
    router, store = journal_router(tmp_path)
    entry = store.create_entry(
        client_entry_id="place-api-1",
        created_at=datetime.fromisoformat(
            "2026-11-26T01:00:00+00:00"
        ),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="今天到了天津之眼。",
        transcript="",
        tags=["旅行"],
    )
    update_location = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/location",
        "POST",
    )

    result = update_location(
        entry["id"],
        JournalEntryLocationRequest(
            place_name="天津之眼",
            country="中国",
            region="示例市",
            city="示例市",
            address="永乐桥",
            latitude=39.1533,
            longitude=117.1901,
            source="amap",
        ),
    )

    assert result["place_name"] == "天津之眼"
    assert result["place_city"] == "示例市"
    assert result["place_latitude"] == pytest.approx(39.1533)

    clear_location = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/location",
        "DELETE",
    )
    cleared = clear_location(entry["id"])

    assert cleared["body"] == "今天到了天津之眼。"
    assert cleared["place_name"] == ""
    assert cleared["place_latitude"] is None


def test_journal_route_endpoints_import_and_delete_gpx(tmp_path):
    router, store = journal_router(tmp_path)
    entry = store.create_entry(
        client_entry_id="route-api-1",
        created_at=datetime.fromisoformat("2026-11-26T01:00:00+00:00"),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="青岚湖骑行。",
        transcript="",
        tags=["摩旅"],
    )
    import_route = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/route",
        "POST",
    )
    get_route = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/route",
        "GET",
    )
    delete_route = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/route",
        "DELETE",
    )
    gpx_text = """<gpx><trk><trkseg>
      <trkpt lat="39.1" lon="117.2"><time>2026-11-26T01:00:00Z</time></trkpt>
      <trkpt lat="39.11" lon="117.21"><time>2026-11-26T01:02:00Z</time></trkpt>
    </trkseg></trk></gpx>"""

    result = import_route(
        entry["id"],
        JournalRouteImportRequest(
            gpx_text=gpx_text,
            source_ref="ride.gpx",
        ),
    )

    assert result["point_count"] == 2
    assert get_route(entry["id"])["id"] == result["id"]

    deleted = delete_route(entry["id"])

    assert deleted["entry"]["body"] == "青岚湖骑行。"
    assert deleted["entry"]["route_id"] == ""


def test_journal_route_endpoint_accepts_base64_kml(tmp_path):
    router, store = journal_router(tmp_path)
    entry = store.create_entry(
        client_entry_id="route-kml-1",
        created_at=datetime.fromisoformat("2026-11-26T03:00:00+00:00"),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="KML 骑行。",
        transcript="",
        tags=[],
    )
    import_route = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/route",
        "POST",
    )
    payload = b"""<kml><Document><Placemark><LineString><coordinates>
      117.2,39.1,0 117.21,39.11,0
    </coordinates></LineString></Placemark></Document></kml>"""

    result = import_route(
        entry["id"],
        JournalRouteImportRequest(
            route_base64=base64.b64encode(payload).decode("ascii"),
            file_name="ride.kml",
            source_ref="ride.kml",
        ),
    )

    assert result["source"] == "kml"
    assert result["point_count"] == 2


def test_journal_route_endpoint_imports_zontes_ride(tmp_path):
    class FakeZontesClient:
        def __init__(self, usercode, credential):
            assert usercode == "phone"
            assert credential == "password"

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def fetch_route(self, ride_date):
            return ZontesRouteResult(
                route=route_from_points(
                    [
                        {
                            "lat": 39.1,
                            "lon": 117.2,
                            "time": "2026-11-26T03:10:49+00:00",
                        },
                        {
                            "lat": 39.11,
                            "lon": 117.21,
                            "time": "2026-11-26T03:12:49+00:00",
                        },
                    ]
                ),
                ride_date=ride_date,
            )

    router, store = journal_router(
        tmp_path,
        zontes_client_factory=FakeZontesClient,
    )
    entry = store.create_entry(
        client_entry_id="zontes-api-1",
        created_at=datetime.fromisoformat("2026-11-26T01:00:00+00:00"),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="今天的骑行。",
        transcript="",
        tags=["摩旅"],
    )
    import_route = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/route/zontes",
        "POST",
    )

    result = import_route(
        entry["id"],
        JournalZontesRouteRequest(
            usercode="phone",
            credential="password",
            ride_date="2026-11-26",
        ),
    )

    assert result["source"] == "zontes"
    assert result["source_ref"] == "2026-11-26"
    assert result["point_count"] == 2
    assert store.get_entry(entry["id"])["route_id"] == result["id"]


def test_journal_place_groups_use_only_explicit_locations(tmp_path):
    router, store = journal_router(tmp_path)
    first = store.create_entry(
        client_entry_id="place-group-1",
        created_at=datetime.fromisoformat(
            "2026-11-26T01:00:00+00:00"
        ),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="天津之眼。",
        transcript="",
        tags=[],
    )
    second = store.create_entry(
        client_entry_id="place-group-2",
        created_at=datetime.fromisoformat(
            "2026-11-26T02:00:00+00:00"
        ),
        local_date="2026-11-26",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="没有地点。",
        transcript="",
        tags=[],
    )
    store.update_entry_location(
        first["id"],
        place={
            "place_name": "天津之眼",
            "place_country": "中国",
            "place_region": "示例市",
            "place_city": "示例市",
            "place_address": "",
            "place_latitude": 39.1533,
            "place_longitude": 117.1901,
            "place_source": "amap",
        },
    )
    places = endpoint(
        router,
        "/v1/journal/places",
        "GET",
    )

    result = places(start_date="2026-11-01", end_date="2026-11-30")

    assert result["groups"][0]["name"] == "天津之眼"
    assert result["groups"][0]["count"] == 1
    assert result["groups"][0]["entries"][0]["id"] == first["id"]
    assert all(
        entry["id"] != second["id"]
        for group in result["groups"]
        for entry in group["entries"]
    )


def test_journal_multipart_entry_writes_image(tmp_path):
    hub = JournalEventHub()
    router, store = journal_router(tmp_path, hub)
    submit = endpoint(
        router,
        "/v1/journal/entries/multipart",
        "POST",
    )
    image = BytesIO()
    Image.new("RGB", (640, 480), "white").save(image, "JPEG")
    metadata = JournalEntryRequest(
        client_entry_id="phone-image-1",
        source_device="phone",
        source_name="手机",
        kind="image",
        body="",
        transcript="",
        tags=["生活"],
        created_at=datetime.fromisoformat(
            "2026-11-21T07:42:00+00:00"
        ),
    )
    upload = UploadFile(
        file=BytesIO(image.getvalue()),
        filename="photo.jpg",
        headers=Headers({"content-type": "image/jpeg"}),
    )

    class ImmediateLoop:
        def is_closed(self):
            return False

        def call_soon_threadsafe(self, callback, *args):
            callback(*args)

    subscriber = hub.subscribe(ImmediateLoop())
    result = submit(
        metadata=metadata.model_dump_json(),
        files=[upload],
    )
    event = subscriber.get_nowait()
    text = (
        tmp_path / "日记" / "2026-11-21.md"
    ).read_text(encoding="utf-8")

    assert result["status"] == "written"
    assert len(result["attachments"]) == 1
    assert "![photo.jpg](../附件/2026-11/" in text
    assert event["type"] == "entry_written"
    assert event["entry"]["id"] == result["id"]
    assert store.count_entries("2026-11-21") == 1


def test_journal_publishes_explicit_media_capabilities(tmp_path):
    router, _ = journal_router(tmp_path)
    capabilities = endpoint(
        router,
        "/v1/journal/capabilities",
        "GET",
    )()

    assert capabilities["max_attachments"] == 10
    assert capabilities["max_image_bytes"] == 25 * 1024 * 1024
    assert capabilities["max_file_bytes"] == 100 * 1024 * 1024
    assert capabilities["max_video_bytes"] == 500 * 1024 * 1024
    assert capabilities["max_aggregate_bytes"] == 1024 * 1024 * 1024
    assert capabilities["chunk_upload"] is True
    assert capabilities["chunk_size_bytes"] == 8 * 1024 * 1024
    assert capabilities["attachment_bind"] is True


def test_chunked_entry_upload_is_resumable_and_idempotent(tmp_path):
    router, store = journal_router(tmp_path)
    create_upload = endpoint(router, "/v1/journal/uploads", "POST")
    write_chunk = endpoint(
        router,
        "/v1/journal/uploads/{upload_id}/chunks",
        "PUT",
    )
    finish_upload = endpoint(
        router,
        "/v1/journal/uploads/{upload_id}/finish",
        "POST",
    )
    submit_chunked = endpoint(
        router,
        "/v1/journal/entries/chunked",
        "POST",
    )
    payload = b"resumable-attachment-bytes"
    upload = JournalUploadInitRequest(
        upload_key="phone-entry:video",
        file_name="notes.txt",
        mime_type="text/plain",
        byte_size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )
    session = create_upload(upload)

    first = write_chunk(
        session["upload_id"],
        payload=payload[:8],
        offset=0,
    )
    duplicate = write_chunk(
        session["upload_id"],
        payload=payload[:8],
        offset=0,
    )
    completed = write_chunk(
        session["upload_id"],
        payload=payload[8:],
        offset=8,
    )

    assert first["write_offset"] == 8
    assert duplicate["write_offset"] == 8
    assert completed["completed"] is True
    assert finish_upload(session["upload_id"])["sha256"] == hashlib.sha256(
        payload
    ).hexdigest()

    metadata = JournalEntryRequest(
        client_entry_id="phone-chunked-1",
        source_device="phone",
        source_name="手机",
        kind="file",
        body="",
        transcript="",
        tags=["video"],
        created_at=datetime.fromisoformat(
            "2026-12-08T07:42:00+00:00"
        ),
    )
    result = submit_chunked(
        JournalChunkedEntryRequest(
            metadata=metadata,
            upload_ids=[session["upload_id"]],
        )
    )

    assert result["status"] == "written"
    assert len(result["attachments"]) == 1
    assert store.count_entries("2026-12-08") == 1


def test_binds_uploaded_attachments_to_existing_entry_idempotently(
    tmp_path,
):
    router, store = journal_router(tmp_path)
    submit = endpoint(router, "/v1/journal/entries", "POST")
    create_upload = endpoint(router, "/v1/journal/uploads", "POST")
    write_chunk = endpoint(
        router,
        "/v1/journal/uploads/{upload_id}/chunks",
        "PUT",
    )
    finish_upload = endpoint(
        router,
        "/v1/journal/uploads/{upload_id}/finish",
        "POST",
    )
    bind_attachments = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/attachments/bind",
        "POST",
    )
    metadata = JournalEntryRequest(
        client_entry_id="phone-bind-1",
        source_device="phone",
        source_name="手机",
        kind="mixed",
        body="开头 ![照片.jpg](attachment:local-phone-bind-1-0) 结尾",
        transcript="",
        tags=["照片"],
        created_at=datetime.fromisoformat(
            "2026-12-15T08:30:00+00:00"
        ),
    )
    created = submit(metadata)
    image = BytesIO()
    Image.new("RGB", (48, 32), "white").save(image, "JPEG")
    payload = image.getvalue()

    def upload_and_bind():
        session = create_upload(
            JournalUploadInitRequest(
                upload_key="phone-bind-1:photo.jpg",
                file_name="photo.jpg",
                mime_type="image/jpeg",
                byte_size=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
            )
        )
        write_chunk(session["upload_id"], payload=payload, offset=0)
        finish_upload(session["upload_id"])
        return bind_attachments(
            created["id"],
            JournalAttachmentBindRequest(
                upload_ids=[session["upload_id"]],
                client_attachment_ids=["local-phone-bind-1-0"],
            ),
        )

    first = upload_and_bind()
    second = upload_and_bind()
    stored = store.get_entry(created["id"])
    attachment_id = first["attachments"][0]["id"]
    markdown = (
        tmp_path / "日记" / "2026-12-15.md"
    ).read_text(encoding="utf-8")

    assert first["status"] == "written"
    assert len(first["attachments"]) == 1
    assert second["attachments"][0]["id"] == attachment_id
    assert len(stored["attachments"]) == 1
    assert f"attachment:{attachment_id}" in stored["body"]
    assert "attachment:local-phone-bind-1-0" not in stored["body"]
    assert markdown.count("![photo.jpg](../附件/2026-12/") == 1
    assert store.count_entries("2026-12-15") == 1


def test_deleting_one_attachment_keeps_the_note_and_other_images(tmp_path):
    router, store = journal_router(tmp_path)
    submit = endpoint(
        router,
        "/v1/journal/entries/multipart",
        "POST",
    )
    metadata = JournalEntryRequest(
        client_entry_id="phone-mixed-1",
        source_device="phone",
        source_name="手机",
        kind="mixed",
        body="正文必须保留",
        transcript="",
        tags=["生活"],
        created_at=datetime.fromisoformat(
            "2026-11-26T08:30:00+00:00"
        ),
    )
    uploads = []
    for name in ("first.jpg", "second.jpg"):
        image = BytesIO()
        Image.new("RGB", (40, 40), "white").save(image, "JPEG")
        uploads.append(
            UploadFile(
                file=BytesIO(image.getvalue()),
                filename=name,
                headers=Headers({"content-type": "image/jpeg"}),
            )
        )
    created = submit(
        metadata=metadata.model_dump_json(),
        files=uploads,
    )
    first_attachment = created["attachments"][0]
    delete_attachment = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/attachments/{attachment_id}",
        "DELETE",
    )

    updated = delete_attachment(
        created["id"],
        first_attachment["id"],
    )
    stored = store.get_entry(created["id"])

    assert updated["body"] == "正文必须保留"
    assert len(updated["attachments"]) == 1
    assert stored["body"] == "正文必须保留"
    assert len(stored["attachments"]) == 1
    assert first_attachment["file_name"] not in (
        tmp_path / "日记" / "2026-11-26.md"
    ).read_text(encoding="utf-8")


def test_journal_entry_rejects_blank_client_id():
    with pytest.raises(Exception):
        JournalEntryRequest(
            client_entry_id=" ",
            source_device="phone",
            source_name="手机",
            kind="text",
            body="测试",
            transcript="",
            tags=[],
            created_at=datetime.fromisoformat(
                "2026-11-21T07:42:00+00:00"
            ),
        )


def test_journal_transcribe_returns_text(tmp_path):
    router, _store = journal_router(tmp_path)
    transcribe = endpoint(
        router,
        "/v1/journal/transcribe",
        "POST",
    )
    audio = UploadFile(
        file=BytesIO(b"RIFF-test"),
        filename="voice.wav",
        headers=Headers({"content-type": "audio/wav"}),
    )

    result = transcribe(audio=audio)

    assert result == {
        "success": True,
        "text": "语音转写测试",
    }


def test_journal_image_ai_endpoint_returns_model_reply(tmp_path):
    class FakeImageAi:
        def analyze(self, **request):
            assert request["task"] == "explain"
            assert request["file_name"] == "photo.jpg"
            return {"text": "这是一张照片。", "model": "MiniMax-M3"}

    router, _store = journal_router(tmp_path, image_ai=FakeImageAi())
    analyze = endpoint(router, "/v1/journal/image-ai", "POST")

    result = analyze(
        JournalImageAiRequest(
            image_data_url="data:image/jpeg;base64,aW1hZ2U=",
            task="explain",
            file_name="photo.jpg",
        )
    )

    assert result["text"] == "这是一张照片。"
    assert result["model"] == "MiniMax-M3"


def test_journal_delete_moves_entry_to_recycle_and_restores(tmp_path):
    router, store = journal_router(tmp_path)
    submit = endpoint(
        router,
        "/v1/journal/entries/multipart",
        "POST",
    )
    delete = endpoint(
        router,
        "/v1/journal/entries/{entry_id}",
        "DELETE",
    )
    recycle = endpoint(router, "/v1/journal/recycle", "GET")
    restore = endpoint(
        router,
        "/v1/journal/entries/{entry_id}/restore",
        "POST",
    )
    audio = BytesIO()
    with wave.open(audio, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16_000)
        target.writeframes(b"\x00\x00" * 1_600)
    metadata = JournalEntryRequest(
        client_entry_id="phone-voice-delete",
        source_device="phone",
        source_name="手机",
        kind="voice",
        body="",
        transcript="",
        tags=[],
        created_at=datetime.fromisoformat(
            "2026-11-22T01:42:00+00:00"
        ),
    )
    upload = UploadFile(
        file=BytesIO(audio.getvalue()),
        filename="voice.wav",
        headers=Headers({"content-type": "audio/wav"}),
    )
    created = submit(
        metadata=metadata.model_dump_json(),
        files=[upload],
    )
    attachment = created["attachments"][0]
    attachment_path = tmp_path / attachment["storage_path"]

    result = delete(created["id"])
    trash = recycle()
    restored = restore(created["id"])

    assert result["success"] is True
    assert trash["count"] == 1
    assert trash["items"][0]["id"] == created["id"]
    assert attachment_path.exists()
    assert restored["id"] == created["id"]
    assert restored["deleted_at"] == ""
    assert store.list_entries(date="2026-11-22")[0]["id"] == created["id"]


def test_journal_existing_attachment_can_be_transcribed(tmp_path):
    router, _store = journal_router(tmp_path)
    submit = endpoint(
        router,
        "/v1/journal/entries/multipart",
        "POST",
    )
    transcribe = endpoint(
        router,
        "/v1/journal/attachments/{attachment_id}/transcribe",
        "POST",
    )
    audio = BytesIO()
    with wave.open(audio, "wb") as target:
        target.setnchannels(1)
        target.setsampwidth(2)
        target.setframerate(16_000)
        target.writeframes(b"\x00\x00" * 1_600)
    metadata = JournalEntryRequest(
        client_entry_id="phone-voice-transcribe",
        source_device="phone",
        source_name="手机",
        kind="voice",
        body="",
        transcript="",
        tags=[],
        created_at=datetime.fromisoformat(
            "2026-11-22T01:43:00+00:00"
        ),
    )
    upload = UploadFile(
        file=BytesIO(audio.getvalue()),
        filename="voice.wav",
        headers=Headers({"content-type": "audio/wav"}),
    )
    created = submit(
        metadata=metadata.model_dump_json(),
        files=[upload],
    )

    result = transcribe(created["attachments"][0]["id"])

    assert result == {
        "success": True,
        "text": "语音转写测试",
    }


def test_local_journal_view_renders_timeline_page(tmp_path):
    router, _store = journal_router(tmp_path)
    view = endpoint(
        router,
        "/v1/journal/view",
        "GET",
    )
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": "/v1/journal/view",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "app": FastAPI(),
            "query_string": b"",
        }
    )

    response = view(request)
    html = response.body.decode("utf-8")

    assert response.status_code == 200
    assert "小樱随记" in html
    assert "本机保存 · 可选与手机同步" in html
    assert "D:\\\\" not in html
    assert "const TOKEN = \"test-token\"" in html
    assert "data-audio-source" in html
    assert "audio-message" in html
    assert 'class="brand-mark"' in html
    assert 'id="datePicker"' in html
    assert 'id="composerAction"' in html
    assert 'id="sendButton"' in html
    assert 'id="sidebarClose"' in html
    assert "SpeechRecognition" in html
    assert "/v1/journal/app-icon.png" in html
    assert (
        'document.querySelectorAll("[data-audio]").forEach(button=>loadAudio(button));'
        not in html
    )


def test_local_journal_view_can_launch_editor(tmp_path, monkeypatch):
    router, _store = journal_router(tmp_path)
    open_editor = endpoint(
        router,
        "/v1/journal/view/open-editor",
        "POST",
    )
    calls = []
    monkeypatch.setattr(
        "app.journal_api.subprocess.Popen",
        lambda args, **kwargs: calls.append((args, kwargs)),
    )
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/v1/journal/view/open-editor",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "app": FastAPI(),
            "query_string": b"",
        }
    )

    response = open_editor(request)

    assert response == {"success": True}
    assert calls
    assert calls[0][0][0] in {"explorer.exe", "open", "xdg-open"}


def test_journal_mood_words_round_trip_in_sync_root(tmp_path):
    router, _store = journal_router(tmp_path)
    load = endpoint(
        router,
        "/v1/journal/mood-words",
        "GET",
    )
    save = endpoint(
        router,
        "/v1/journal/mood-words",
        "POST",
    )

    empty = load()
    saved = save(JournalMoodWordsRequest(content="# 自定义心情词\n\n- 星河入梦\n"))
    loaded = load()

    assert empty["exists"] is False
    assert saved["ok"] is True
    assert saved["path"].endswith("心情词.md")
    assert loaded["content"] == "# 自定义心情词\n\n- 星河入梦\n"
    assert loaded["exists"] is True
