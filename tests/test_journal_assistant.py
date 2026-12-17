from datetime import datetime, timezone

from app.journal_assistant import JournalActionAssistant
from app.journal_store import JournalStore


def action_store(tmp_path):
    store = JournalStore(tmp_path / "sync.sqlite3")
    store.create_entry(
        client_entry_id="actions-1",
        created_at=datetime(2026, 11, 25, 1, tzinfo=timezone.utc),
        local_date="2026-11-25",
        source_device="phone",
        source_name="手机",
        kind="text",
        body="明天10点提醒我点外卖包子。下周三陪家人去医院复诊。",
        transcript="",
        tags=[],
    )
    return store


def test_local_action_extraction_finds_reminder_and_follow_up(tmp_path):
    service = JournalActionAssistant(action_store(tmp_path), model=None)

    result = service.extract(
        start_date="2026-11-25",
        end_date="2026-11-25",
    )

    assert result["mode"] == "local"
    assert result["count"] == 2
    kinds = {item["kind"] for item in result["items"]}
    assert "reminder" in kinds
    assert "follow_up" in kinds
    assert all(item["citations"] for item in result["items"])
    assert any(
        item["due_at"] and item["due_at"].startswith("2026-11-26T10:00")
        for item in result["items"]
    )


def test_single_entry_action_extraction_stays_within_that_note(tmp_path):
    store = action_store(tmp_path)
    entry = store.list_entries()[0]
    service = JournalActionAssistant(store, model=None)

    result = service.extract_entry(entry["id"])

    assert result["count"] == 2
    assert all(
        item["citations"][0]["entry_id"] == entry["id"]
        for item in result["items"]
    )


def test_action_extraction_ignores_emotional_near_matches(tmp_path):
    service = JournalActionAssistant(action_store(tmp_path), model=None)

    assert not service._is_actionable("纵有万般不舍，也得接受家人的离去")
    assert service._is_actionable("一会儿去医院陪家人")


class FakeActionModel:
    def generate(self, _messages):
        return {
            "items": [
                {
                    "kind": "appointment",
                    "title": "下周三去医院复诊",
                    "due_at": "2026-12-02T09:00:00+08:00",
                    "evidence": "下周三陪家人去医院复诊",
                    "citation_ids": ["J1"],
                }
            ]
        }


def test_cloud_action_extraction_requires_valid_citation(tmp_path):
    service = JournalActionAssistant(
        action_store(tmp_path),
        model=FakeActionModel(),
    )

    result = service.extract(
        start_date="2026-11-25",
        end_date="2026-11-25",
        allow_cloud=True,
    )

    assert result["mode"] == "cloud"
    assert result["items"][0]["title"] == "下周三去医院复诊"
    assert result["items"][0]["citations"][0]["local_date"] == "2026-11-25"
