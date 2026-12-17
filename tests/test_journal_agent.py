import json
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from app.journal_api import JournalAgentStepRequest, create_journal_router
from app.journal_agent import (
    JournalAgentRequestError,
    JournalAgentStepService,
    JournalAgentUnavailable,
    build_ying_minimax_model,
)


class Model:
    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.messages = None

    def generate(self, messages):
        self.messages = messages
        if self.error:
            raise self.error
        return self.payload


def test_agent_step_returns_json_content():
    model = Model({"kind": "answer", "message": "ok", "citations": []})
    messages = [
        {"role": "system", "content": "Return JSON"},
        {"role": "user", "content": "hello"},
    ]

    result = JournalAgentStepService(model).step(messages)

    assert model.messages == messages
    assert json.loads(result["content"]) == model.payload
    assert "Owner" not in result["content"]


def test_agent_step_rejects_missing_model():
    with pytest.raises(JournalAgentUnavailable):
        JournalAgentStepService(None).step(
            [{"role": "user", "content": "hello"}]
        )


@pytest.mark.parametrize(
    "messages",
    [
        [],
        ["not-a-message"],
        [{"role": "", "content": "hello"}],
        [{"role": "user", "content": ""}],
        [{"role": "tool", "content": "not allowed"}],
    ],
)
def test_agent_step_rejects_invalid_messages(messages):
    with pytest.raises(JournalAgentRequestError):
        JournalAgentStepService(Model({"kind": "answer"})).step(messages)


def test_agent_step_rejects_non_object_response():
    with pytest.raises(JournalAgentRequestError):
        JournalAgentStepService(Model(["bad"])).step(
            [{"role": "user", "content": "hello"}]
        )


def test_agent_step_reports_model_failure():
    with pytest.raises(JournalAgentUnavailable):
        JournalAgentStepService(
            Model(error=RuntimeError("provider down"))
        ).step(
            [{"role": "user", "content": "hello"}]
        )


def test_ying_fallback_model_is_minimax_only():
    settings = SimpleNamespace(
        deepseek_base_url="https://deepseek.invalid/v1",
        deepseek_api_key="deepseek-secret",
        deepseek_model="deepseek-chat",
        llm_base_url="https://minimax.example/v1",
        llm_api_key="minimax-secret",
        llm_model="MiniMax-M3",
    )

    model = build_ying_minimax_model(settings)

    assert model.name == "minimax"
    assert model.base_url == "https://minimax.example/v1"
    assert model.model == "MiniMax-M3"
    assert model.request_options == {"thinking": {"type": "disabled"}}


def test_agent_step_route_uses_service():
    service = JournalAgentStepService(Model({"kind": "answer", "message": "ok"}))
    router = create_journal_router(
        service=None,
        store=None,
        lan_token="test-token",
        agent_step_service=service,
    )
    route = next(
        route
        for route in router.routes
        if route.path == "/v1/journal/agent/step"
        and "POST" in route.methods
    )

    result = route.endpoint(
        JournalAgentStepRequest(
            messages=[{"role": "user", "content": "hello"}],
        )
    )

    assert json.loads(result["content"]) == {
        "kind": "answer",
        "message": "ok",
    }


def test_agent_step_route_returns_503_without_service():
    router = create_journal_router(
        service=None,
        store=None,
        lan_token="test-token",
    )
    route = next(
        route
        for route in router.routes
        if route.path == "/v1/journal/agent/step"
        and "POST" in route.methods
    )

    with pytest.raises(HTTPException) as exc:
        route.endpoint(
            JournalAgentStepRequest(
                messages=[{"role": "user", "content": "hello"}],
            )
        )

    assert exc.value.status_code == 503
