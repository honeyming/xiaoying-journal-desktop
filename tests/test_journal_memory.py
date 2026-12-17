from datetime import datetime, timezone

from app.journal_memory import JournalMemoryService
from app.journal_store import JournalStore


def memory_store(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    store.create_entry(
        client_entry_id="hospital-1",
        created_at=datetime(2026, 11, 22, 1, tzinfo=timezone.utc),
        local_date="2026-11-22",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="今天陪家人去医院复查，医生说下周复诊。",
        transcript="",
        tags=["医院", "家人"],
    )
    store.create_entry(
        client_entry_id="food-1",
        created_at=datetime(2026, 11, 23, 2, tzinfo=timezone.utc),
        local_date="2026-11-23",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="晚上吃了热汤面，心情安静了一些。",
        transcript="",
        tags=["生活"],
    )
    return store


def test_keyword_search_works_without_model(tmp_path):
    store = memory_store(tmp_path)
    service = JournalMemoryService(store, model=None)

    result = service.search("医院复诊")

    assert len(result["items"]) == 1
    assert result["items"][0]["entry"]["client_entry_id"] == "hospital-1"
    assert result["semantic_rerank"] is False


class FakeModel:
    def __init__(self, payload):
        self.payload = payload

    def generate(self, _messages):
        return self.payload


class MustNotCallModel:
    def generate(self, _messages):
        raise AssertionError("cloud model must not be called")


def test_search_and_ask_stay_local_without_consent(tmp_path):
    store = memory_store(tmp_path)
    service = JournalMemoryService(store, model=MustNotCallModel())

    search = service.search("医院")
    answer = service.ask("家人什么时候复诊？")

    assert search["semantic_rerank"] is False
    assert "[J1]" in answer["answer"]
    assert answer["citations"]


def test_semantic_model_can_rerank_candidates(tmp_path):
    store = memory_store(tmp_path)
    service = JournalMemoryService(
        store,
        model=FakeModel(
            {
                "results": [
                    {
                        "id": "J1",
                        "score": 0.98,
                        "reason": "情绪变化",
                    },
                    {
                        "id": "J2",
                        "score": 0.80,
                        "reason": "医院事件",
                    },
                ]
            }
        ),
    )

    result = service.search("最近心情怎么样", allow_cloud=True)

    assert result["semantic_rerank"] is True
    assert result["items"][0]["entry"]["client_entry_id"] == "food-1"


def test_ask_forces_valid_citations(tmp_path):
    store = memory_store(tmp_path)
    service = JournalMemoryService(
        store,
        model=FakeModel(
            {
                "answer": "下周需要复诊。",
                "citation_ids": ["J1"],
            }
        ),
    )

    result = service.ask(
        "家人什么时候复诊？",
        allow_cloud=True,
    )

    assert result["citations"][0]["entry_id"]
    assert "[J1]" in result["answer"]
    assert result["citations"][0]["local_date"]


def test_summary_is_cited_without_model(tmp_path):
    store = memory_store(tmp_path)
    service = JournalMemoryService(store, model=None)

    result = service.summary("2026-11-22", "2026-11-23")

    assert "[J1]" in result["summary"]
    assert len(result["citations"]) == 2
    assert result["start_date"] == "2026-11-22"
    assert result["end_date"] == "2026-11-23"


def test_long_term_review_adds_local_stats_tags_and_reflection_prompts(tmp_path):
    store = memory_store(tmp_path)
    hospital = next(
        item
        for item in store.list_entries()
        if item["client_entry_id"] == "hospital-1"
    )
    store.update_entry_location(
        hospital["id"],
        place={
            "place_name": "青岚市中心医院",
            "place_country": "中国",
            "place_region": "示例市",
            "place_city": "示例市",
            "place_address": "",
            "place_latitude": 39.144,
            "place_longitude": 117.201,
            "place_source": "amap",
        },
    )
    store.create_entry(
        client_entry_id="migration-empty-1",
        created_at=datetime(2026, 11, 23, 3, tzinfo=timezone.utc),
        local_date="2026-11-23",
        source_device="windows",
        source_name="Windows",
        kind="file",
        body="",
        transcript="",
        tags=["旧日记迁移"],
    )
    service = JournalMemoryService(store, model=None)

    result = service.review("2026-11-22", "2026-11-23")

    assert "[J1]" in result["summary"]
    assert len(result["citations"]) == 2
    assert result["entry_count"] == 2
    assert result["active_days"] == 2
    assert result["top_tags"][0]["count"] == 1
    assert all(
        item["name"] != "旧日记迁移"
        for item in result["top_tags"]
    )
    assert len(result["prompts"]) == 3
    assert any("它对你意味着什么" in prompt for prompt in result["prompts"])
    assert result["theme_mode"] == "local"
    assert any(
        theme["name"] in {"医院", "家人", "生活"}
        for theme in result["themes"]
    )
    assert all(theme["citations"] for theme in result["themes"])
    assert result["places"][0]["name"] == "青岚市中心医院"
    assert result["places"][0]["entries"][0]["id"] == hospital["id"]


def test_cloud_summary_returns_model_output_and_citations(tmp_path):
    store = memory_store(tmp_path)
    service = JournalMemoryService(
        store,
        model=FakeModel(
            {
                "summary": "这段时间主要围绕医院复查和在家休息。[J1]",
                "citation_ids": ["J1", "J2"],
            }
        ),
    )

    result = service.summary(
        "2026-11-22",
        "2026-11-23",
        allow_cloud=True,
    )

    assert result["mode"] == "cloud"
    assert "[J1]" in result["summary"]
    assert len(result["citations"]) == 2


def test_local_entity_index_groups_tags(tmp_path):
    store = memory_store(tmp_path)
    service = JournalMemoryService(store, model=None)

    result = service.entity_index()

    assert result["mode"] == "local"
    assert result["topics"][0]["name"] in {"医院", "家人"}
    assert result["topics"][0]["citations"]
    assert any(item["name"] == "家人" for item in result["people"])
    assert any(item["name"] == "医院" for item in result["places"])
    assert any(item["name"] in {"复诊", "复查"} for item in result["events"])


def test_single_entry_insight_is_local_and_cited(tmp_path):
    store = memory_store(tmp_path)
    entry = next(
        item
        for item in store.list_entries()
        if item["client_entry_id"] == "hospital-1"
    )
    service = JournalMemoryService(store, model=None)

    result = service.entry_insight(entry["id"])

    assert result["mode"] == "local"
    assert result["entry_id"] == entry["id"]
    assert result["title"]
    assert "医院" in result["summary"]
    assert any(item["name"] == "家人" for item in result["people"])
    assert any(item["name"] == "医院" for item in result["places"])
    assert any(item["name"] in {"复诊", "复查"} for item in result["events"])
    assert result["citations"][0]["entry_id"] == entry["id"]


def test_entry_insight_hides_migration_metadata_tag(tmp_path):
    store = memory_store(tmp_path)
    entry = store.create_entry(
        client_entry_id="insight-migration",
        created_at=datetime(2026, 11, 24, 1, tzinfo=timezone.utc),
        local_date="2026-11-24",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="整理旧日记。",
        transcript="",
        tags=["医院", "旧日记迁移"],
    )
    service = JournalMemoryService(store, model=None)

    result = service.entry_insight(entry["id"])

    assert [item["name"] for item in result["topics"]] == ["医院"]


def test_cloud_entry_insight_requires_consent(tmp_path):
    store = memory_store(tmp_path)
    entry = next(
        item
        for item in store.list_entries()
        if item["client_entry_id"] == "hospital-1"
    )
    service = JournalMemoryService(
        store,
        model=FakeModel(
            {
                "title": "陪家人复查",
                "summary": "今天陪家人到医院复查。[J1]",
                "people": [
                    {
                        "name": "家人",
                        "summary": "一起复诊",
                        "citation_ids": ["J1"],
                    }
                ],
                "places": [
                    {
                        "name": "医院",
                        "summary": "复查地点",
                        "citation_ids": ["J1"],
                    }
                ],
                "events": [
                    {
                        "name": "复查",
                        "summary": "当天检查",
                        "citation_ids": ["J1"],
                    }
                ],
            }
        ),
    )

    local = service.entry_insight(entry["id"])
    cloud = service.entry_insight(entry["id"], allow_cloud=True)

    assert local["mode"] == "local"
    assert cloud["mode"] == "cloud"
    assert cloud["title"] == "陪家人复查"
    assert cloud["people"][0]["name"] == "家人"
    assert cloud["citations"][0]["entry_id"] == entry["id"]


def test_cloud_entity_index_requires_valid_citations(tmp_path):
    store = memory_store(tmp_path)
    service = JournalMemoryService(
        store,
        model=FakeModel(
            {
                "people": [
                    {
                        "name": "家人",
                        "summary": "复诊相关",
                        "citation_ids": ["J1", "J99"],
                    }
                ],
                "places": [
                    {
                        "name": "医院",
                        "summary": "复查地点",
                        "citation_ids": ["J1"],
                    }
                ],
                "events": [],
            }
        ),
    )

    result = service.entity_index(allow_cloud=True)

    assert result["mode"] == "cloud"
    assert result["people"][0]["name"] == "家人"
    assert len(result["people"][0]["citations"]) == 1
    assert result["places"][0]["name"] == "医院"
