import json
import re
import threading

import httpx


class CoachModelError(RuntimeError):
    pass


def parse_json_object(content: str) -> dict:
    value = str(content or "").strip()
    if value.startswith("```"):
        value = re.sub(r"^```(?:json)?\s*", "", value)
        value = re.sub(r"\s*```$", "", value)
    start = value.find("{")
    end = value.rfind("}")
    if start < 0 or end <= start:
        raise CoachModelError("Coach model returned no JSON object")
    try:
        payload = json.loads(value[start : end + 1])
    except json.JSONDecodeError as exc:
        raise CoachModelError("Coach model returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise CoachModelError("Coach model returned non-object JSON")
    return payload


def _content_text(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "".join(
            str(item.get("text") or "")
            if isinstance(item, dict)
            else str(item)
            for item in value
        )
    return str(value or "")


class OpenAICompatibleCoachModel:
    def __init__(
        self,
        *,
        name: str,
        base_url: str,
        api_key: str,
        model: str,
        timeout: float = 30,
        request_options: dict | None = None,
    ) -> None:
        self.name = name
        self.base_url = str(base_url or "").rstrip("/")
        self.api_key = str(api_key or "").strip()
        self.model = str(model or "").strip()
        self.timeout = float(timeout)
        self.request_options = dict(request_options or {})
        self._client = None
        self._lock = threading.Lock()

    def complete(self, messages: list[dict]) -> str:
        if not (self.base_url and self.api_key and self.model):
            raise CoachModelError(f"{self.name} is not configured")
        with self._lock:
            if self._client is None:
                self._client = httpx.Client(timeout=self.timeout)
            client = self._client
        try:
            response = client.post(
                f"{self.base_url}/chat/completions",
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={
                    "model": self.model,
                    "temperature": 0.4,
                    "max_tokens": 900,
                    **self.request_options,
                    "messages": messages,
                },
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            return _content_text(content)
        except Exception as exc:
            raise CoachModelError(
                f"{self.name} request failed: {type(exc).__name__}"
            ) from exc

    def generate(self, messages: list[dict]) -> dict:
        return parse_json_object(self.complete(messages))


class CoachModelCascade:
    def __init__(self, models) -> None:
        self.models = [model for model in models if model is not None]

    @classmethod
    def from_settings(cls, settings) -> "CoachModelCascade":
        return cls(
            [
                OpenAICompatibleCoachModel(
                    name="deepseek",
                    base_url=settings.deepseek_base_url,
                    api_key=settings.deepseek_api_key,
                    model=settings.deepseek_model,
                ),
                OpenAICompatibleCoachModel(
                    name="minimax",
                    base_url=settings.llm_base_url,
                    api_key=settings.llm_api_key,
                    model=settings.llm_model,
                    request_options={"thinking": {"type": "disabled"}},
                ),
            ]
        )

    def generate(self, messages: list[dict]) -> dict:
        errors = []
        for model in self.models:
            try:
                if hasattr(model, "generate"):
                    payload = model.generate(messages)
                else:
                    payload = parse_json_object(model.complete(messages))
                if not isinstance(payload, dict):
                    raise CoachModelError("Coach model returned a non-object")
                return payload
            except Exception as exc:
                errors.append(f"{type(model).__name__}: {exc}")
        raise CoachModelError(
            "; ".join(errors) or "No coach model is available"
        )
