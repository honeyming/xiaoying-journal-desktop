import pytest

from app.journal_editor_director import (
    JournalEditorDirector,
    JournalEditorDirectorError,
)


class FakeModel:
    def __init__(self, payload):
        self.payload = payload
        self.messages = None

    def generate(self, messages):
        self.messages = messages
        return self.payload


def test_editor_director_returns_a_validated_multi_step_plan():
    model = FakeModel(
        {
            "version": 1,
            "scope": "document",
            "summary": "Soften the whole post.",
            "operations": [
                {"op": "set_theme", "themeId": "quiet-rose"},
                {
                    "op": "set_gallery_layout",
                    "blockId": "blk-gallery",
                    "layout": "carousel",
                },
            ],
        }
    )
    director = JournalEditorDirector(model)

    result = director.plan(
        {
            "documentHash": "doc-1",
            "blocks": [{"id": "blk-gallery", "type": "mediaGallery"}],
        },
        "整篇用 Quiet Rose，图片组改成左右滑动",
    )

    assert result["version"] == 1
    assert len(result["operations"]) == 2
    assert model.messages[0]["role"] == "system"
    assert "set_gallery_layout" in model.messages[0]["content"]
    assert "整篇用 Quiet Rose" in model.messages[1]["content"]


def test_editor_director_rejects_an_empty_plan():
    director = JournalEditorDirector(
        FakeModel({"version": 1, "scope": "document", "operations": []})
    )

    with pytest.raises(JournalEditorDirectorError):
        director.plan({"blocks": []}, "整理整篇")


def test_editor_director_requires_a_command():
    director = JournalEditorDirector(FakeModel({"operations": []}))

    with pytest.raises(JournalEditorDirectorError):
        director.plan({"blocks": []}, " ")
