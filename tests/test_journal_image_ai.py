import base64

import pytest

from app.journal_image_ai import (
    JournalImageAiError,
    JournalImageAiService,
)


IMAGE_DATA_URL = (
    "data:image/jpeg;base64,"
    + base64.b64encode(b"fake-image").decode("ascii")
)


class FakeVisionModel:
    model = "MiniMax-M3"

    def __init__(self):
        self.messages = None

    def complete(self, messages):
        self.messages = messages
        return "图片里是一张测试图片。"


class FakeStructuredModel(FakeVisionModel):
    def __init__(self, reply):
        super().__init__()
        self.reply = reply

    def complete(self, messages):
        self.messages = messages
        return self.reply


def test_image_ai_sends_actual_image_to_multimodal_model():
    model = FakeVisionModel()
    service = JournalImageAiService(model)

    result = service.analyze(
        image_data_url=IMAGE_DATA_URL,
        task="describe",
        file_name="test.jpg",
    )

    assert result["text"] == "图片里是一张测试图片。"
    assert result["model"] == "MiniMax-M3"
    user_content = model.messages[1]["content"]
    assert user_content[0]["type"] == "text"
    assert user_content[1] == {
        "type": "image_url",
        "image_url": {"url": IMAGE_DATA_URL},
    }
    assert "structured" not in result


def test_image_ai_rejects_non_image_data_url():
    service = JournalImageAiService(FakeVisionModel())

    with pytest.raises(JournalImageAiError, match="Unsupported image format"):
        service.analyze(
            image_data_url="data:text/plain;base64,aGVsbG8=",
            task="describe",
        )


def test_receipt_extraction_returns_normalized_fields_and_actions():
    model = FakeStructuredModel(
        "```json\n"
        '{"kind":"receipt","title":"Dinner",'
        '"date":"2026-11-25","provider":"Small Pond",'
        '"summary":"Dinner receipt for ¥86.",'
        '"fields":[{"label":"Total","value":"¥86"}],'
        '"actions":[{"kind":"reminder","title":"Submit receipt",'
        '"due_at":"2026-11-27"}],'
        '"warnings":[]}\n'
        "```"
    )
    service = JournalImageAiService(model)

    result = service.analyze(
        image_data_url=IMAGE_DATA_URL,
        task="receipt",
    )

    assert result["text"] == "Dinner receipt for ¥86."
    assert result["structured"] == {
        "kind": "receipt",
        "title": "Dinner",
        "date": "2026-11-25",
        "provider": "Small Pond",
        "summary": "Dinner receipt for ¥86.",
        "fields": [{"label": "Total", "value": "¥86"}],
        "actions": [
            {
                "kind": "reminder",
                "title": "Submit receipt",
                "due_at": "2026-11-27",
            }
        ],
        "warnings": [],
    }


def test_medicine_extraction_rejects_invalid_json():
    service = JournalImageAiService(
        FakeStructuredModel("The medicine name is probably Aspirin.")
    )

    with pytest.raises(
        JournalImageAiError,
        match="invalid structured data",
    ):
        service.analyze(
            image_data_url=IMAGE_DATA_URL,
            task="medicine",
        )
