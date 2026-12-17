from __future__ import annotations

import json
from typing import Any

from app.coach_llm import OpenAICompatibleCoachModel


class JournalAgentError(RuntimeError):
    pass


class JournalAgentUnavailable(JournalAgentError):
    pass


class JournalAgentRequestError(JournalAgentError):
    pass


class JournalAgentStepService:
    def __init__(self, model: Any | None = None) -> None:
        self.model = model

    def step(self, messages: list[dict]) -> dict:
        if self.model is None:
            raise JournalAgentUnavailable(
                "Ying agent model is unavailable"
            )
        self._validate_messages(messages)
        try:
            payload = self.model.generate(messages)
        except Exception as exc:
            raise JournalAgentUnavailable(
                "Ying agent model request failed"
            ) from exc
        if not isinstance(payload, dict):
            raise JournalAgentRequestError(
                "Ying agent returned a non-object decision"
            )
        return {
            "content": json.dumps(
                payload,
                ensure_ascii=False,
                separators=(",", ":"),
            )
        }

    @staticmethod
    def _validate_messages(messages: list[dict]) -> None:
        if not isinstance(messages, list) or not messages:
            raise JournalAgentRequestError(
                "Ying agent messages are required"
            )
        if len(messages) > 40:
            raise JournalAgentRequestError(
                "Ying agent received too many messages"
            )
        allowed_roles = {"system", "user", "assistant"}
        for message in messages:
            if not isinstance(message, dict):
                raise JournalAgentRequestError(
                    "Ying agent messages must be objects"
                )
            role = str(message.get("role") or "").strip()
            content = message.get("content")
            if role not in allowed_roles:
                raise JournalAgentRequestError(
                    "Ying agent message role is invalid"
                )
            if not isinstance(content, str) or not content.strip():
                raise JournalAgentRequestError(
                    "Ying agent message content is required"
                )
            if len(content) > 20_000:
                raise JournalAgentRequestError(
                    "Ying agent message content is too large"
                )


def build_ying_minimax_model(settings: Any) -> OpenAICompatibleCoachModel:
    return OpenAICompatibleCoachModel(
        name="minimax",
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        model=settings.llm_model,
        request_options={"thinking": {"type": "disabled"}},
    )
