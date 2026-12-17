from __future__ import annotations

import base64
import binascii
import json
from typing import Literal

from app.coach_llm import OpenAICompatibleCoachModel


MAX_IMAGE_DATA_URL_CHARS = 16_000_000
MAX_IMAGE_BYTES = 10 * 1024 * 1024
ALLOWED_IMAGE_PREFIXES = (
    "data:image/jpeg;base64,",
    "data:image/png;base64,",
    "data:image/webp;base64,",
    "data:image/gif;base64,",
)

JournalImageTask = Literal[
    "describe",
    "summarize",
    "translate",
    "explain",
    "ask",
    "receipt",
    "medical_report",
    "medicine",
]

STRUCTURED_DOCUMENT_KINDS = {
    "receipt": "receipt",
    "medical_report": "medical_report",
    "medicine": "medicine",
}

STRUCTURED_DOCUMENT_SCHEMA = (
    "Return exactly one JSON object with these keys: "
    '"kind", "title", "date", "provider", "summary", "fields", '
    '"actions", and "warnings". '
    '"fields" is an array of objects with "label" and "value". '
    '"actions" is an array of objects with "kind", "title", and "due_at". '
    '"due_at" must use ISO-8601 with timezone when a time is visible, '
    "otherwise a date in YYYY-MM-DD form, otherwise an empty string. "
    'Use action kinds "reminder", "task", "appointment", "follow_up", '
    'or "medication". Use empty strings and empty arrays for missing data. '
    "Never use Markdown fences or add text outside the JSON object."
)

TASK_INSTRUCTIONS = {
    "describe": (
        "Describe the image accurately. Cover the main subject, setting, "
        "and any important visible details without inventing information."
    ),
    "summarize": (
        "Summarize what matters in this image. If it contains writing, "
        "capture the key facts, names, numbers, and requested actions."
    ),
    "translate": (
        "Read the visible text in the image and translate it into natural "
        "English. Preserve names, numbers, and formatting where practical."
    ),
    "explain": (
        "Explain what this image shows and what a reader should notice. "
        "Point out context, relationships, and anything easy to miss."
    ),
    "ask": "Answer the user's question using the image as evidence.",
    "receipt": (
        "Extract the factual details from this receipt or invoice: merchant, "
        "date, total, tax, currency, payment method, items, and order or "
        f"invoice number. {STRUCTURED_DOCUMENT_SCHEMA}"
    ),
    "medical_report": (
        "Extract the factual details from this medical report or clinical "
        "document: institution, document type/date, patient details only when "
        "visible, key measurements and results, diagnosis, recommendations, "
        "and follow-up dates. Do not diagnose or reinterpret the results. "
        f"{STRUCTURED_DOCUMENT_SCHEMA}"
    ),
    "medicine": (
        "Extract the factual details from this medicine package, prescription "
        "label, or medication instruction: medicine name, strength, form, "
        "dose, frequency, duration, directions, warnings, prescriber, and "
        f"date. Do not invent dosage instructions. {STRUCTURED_DOCUMENT_SCHEMA}"
    ),
}


class JournalImageAiError(RuntimeError):
    pass


class JournalImageAiService:
    def __init__(
        self,
        model: OpenAICompatibleCoachModel,
        *,
        max_data_url_chars: int = MAX_IMAGE_DATA_URL_CHARS,
        max_image_bytes: int = MAX_IMAGE_BYTES,
    ) -> None:
        self.model = model
        self.max_data_url_chars = int(max_data_url_chars)
        self.max_image_bytes = int(max_image_bytes)

    @classmethod
    def from_settings(cls, settings) -> "JournalImageAiService":
        return cls(
            OpenAICompatibleCoachModel(
                name="minimax",
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key,
                model=settings.llm_model,
                timeout=60,
                request_options={"thinking": {"type": "disabled"}},
            )
        )

    def analyze(
        self,
        *,
        image_data_url: str,
        task: JournalImageTask,
        prompt: str = "",
        file_name: str = "",
    ) -> dict:
        data_url = self._validated_data_url(image_data_url)
        instruction = TASK_INSTRUCTIONS[task]
        user_text = instruction
        clean_prompt = str(prompt or "").strip()
        if clean_prompt:
            user_text += f"\n\nUser request:\n{clean_prompt[:4000]}"
        clean_name = str(file_name or "").strip()
        if clean_name:
            user_text += f"\n\nImage filename: {clean_name[:255]}"
        messages = [
            {
                "role": "system",
                "content": (
                    "You are Xiaoying, a precise visual assistant. Analyze the "
                    "actual image supplied by the user. Do not claim to see "
                    "details that are not visible. Reply in the language of the "
                    "user's request; when there is no clear language cue, use "
                    "Simplified Chinese. Be useful and concise. For structured "
                    "document extraction, return only valid JSON."
                ),
            },
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": user_text},
                    {
                        "type": "image_url",
                        "image_url": {"url": data_url},
                    },
                ],
            },
        ]
        try:
            reply = self.model.complete(messages).strip()
        except Exception as exc:
            raise JournalImageAiError(
                f"Image AI request failed: {type(exc).__name__}"
            ) from exc
        if not reply:
            raise JournalImageAiError("Image AI returned an empty response")
        if task in STRUCTURED_DOCUMENT_KINDS:
            structured = self._parse_structured(
                reply,
                STRUCTURED_DOCUMENT_KINDS[task],
            )
            return {
                "text": structured["summary"],
                "task": task,
                "model": self.model.model,
                "structured": structured,
            }
        return {
            "text": reply,
            "task": task,
            "model": self.model.model,
        }

    def _parse_structured(self, reply: str, kind: str) -> dict:
        text = reply.strip()
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise JournalImageAiError(
                "Image AI returned invalid structured data"
            )
        try:
            payload = json.loads(text[start : end + 1])
        except (json.JSONDecodeError, TypeError) as exc:
            raise JournalImageAiError(
                "Image AI returned invalid structured data"
            ) from exc
        if not isinstance(payload, dict):
            raise JournalImageAiError(
                "Image AI returned invalid structured data"
            )
        return self._normalize_structured(payload, kind)

    @staticmethod
    def _normalize_structured(payload: dict, kind: str) -> dict:
        def text(value, limit=1_000) -> str:
            if value is None:
                return ""
            return str(value).strip()[:limit]

        fields = []
        for item in payload.get("fields") or []:
            if isinstance(item, dict):
                label = text(item.get("label"), 120)
                value = text(item.get("value"), 800)
                if label or value:
                    fields.append({"label": label, "value": value})
            elif isinstance(item, str) and item.strip():
                fields.append({"label": "", "value": text(item, 800)})
            if len(fields) >= 30:
                break

        actions = []
        for item in payload.get("actions") or []:
            if not isinstance(item, dict):
                continue
            title = text(item.get("title"), 500)
            if not title:
                continue
            action_kind = text(
                item.get("kind") or item.get("type") or "task",
                40,
            )
            if action_kind not in {
                "reminder",
                "task",
                "appointment",
                "follow_up",
                "medication",
            }:
                action_kind = "task"
            actions.append(
                {
                    "kind": action_kind,
                    "title": title,
                    "due_at": text(item.get("due_at"), 80),
                }
            )
            if len(actions) >= 12:
                break

        warnings = []
        for item in payload.get("warnings") or []:
            warning = text(item, 400)
            if warning:
                warnings.append(warning)
            if len(warnings) >= 8:
                break

        summary = text(payload.get("summary"), 2_000)
        if not summary:
            summary = " · ".join(
                value
                for value in (
                    text(payload.get("title"), 200),
                    *(
                        item["value"]
                        for item in fields[:3]
                        if item["value"]
                    ),
                )
                if value
            )
        return {
            "kind": kind,
            "title": text(payload.get("title"), 200),
            "date": text(payload.get("date"), 80),
            "provider": text(payload.get("provider"), 200),
            "summary": summary,
            "fields": fields,
            "actions": actions,
            "warnings": warnings,
        }

    def _validated_data_url(self, value: str) -> str:
        data_url = str(value or "").strip()
        if not data_url:
            raise JournalImageAiError("Image data is required")
        if len(data_url) > self.max_data_url_chars:
            raise JournalImageAiError("Image data is too large")
        prefix = next(
            (
                candidate
                for candidate in ALLOWED_IMAGE_PREFIXES
                if data_url.startswith(candidate)
            ),
            None,
        )
        if prefix is None:
            raise JournalImageAiError("Unsupported image format")
        try:
            payload = base64.b64decode(
                data_url[len(prefix) :],
                validate=True,
            )
        except (binascii.Error, ValueError) as exc:
            raise JournalImageAiError("Image data is invalid") from exc
        if not payload or len(payload) > self.max_image_bytes:
            raise JournalImageAiError("Image data is empty or too large")
        return data_url
