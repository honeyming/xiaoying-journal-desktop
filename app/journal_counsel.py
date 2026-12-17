from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.coach_llm import CoachModelCascade, CoachModelError


class CounselMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8_000)


class JournalCounselor:
    def __init__(self, model: CoachModelCascade | Any | None = None) -> None:
        self.model = model

    def respond(
        self,
        messages: list[CounselMessage],
        *,
        allow_cloud: bool = False,
    ) -> dict:
        clean = [
            message
            for message in messages[-30:]
            if message.content.strip()
        ]
        if allow_cloud and self.model is not None:
            cloud = self._cloud(clean)
            if cloud is not None:
                return cloud
        return self._local(clean)

    def _local(self, messages: list[CounselMessage]) -> dict:
        latest = next(
            (
                message.content.strip()
                for message in reversed(messages)
                if message.role == "user"
            ),
            "",
        )
        if not latest:
            return {"mode": "local", "reply": ""}
        text = latest.casefold()
        if any(word in text for word in ("累", "疲惫", "撑不住", "没力气")):
            reply = "听起来你真的很累。先让这一刻被记下来，不用马上逼自己振作。"
        elif any(word in text for word in ("难过", "舍不得", "告别", "失去", "想念")):
            reply = "这份难过和不舍很重。想说什么就慢慢写，我会陪你把它放在这里。"
        elif any(word in text for word in ("担心", "害怕", "焦虑", "不安")):
            reply = "这件事让你心里一直悬着。先写下最担心的那一部分，或许会稍微清楚一点。"
        elif any(word in text for word in ("生气", "委屈", "烦", "气死")):
            reply = "这件事让你很不好受。你的感受值得被看见，不必急着装作没事。"
        elif any(word in text for word in ("安心", "轻松", "高兴", "开心")):
            reply = "能听出你心里松开了一点。把这份安稳留在随记里很好。"
        else:
            reply = "我听见了。先把此刻最真实的感受留下来，不必急着整理成答案。"
        return {"mode": "local", "reply": reply}

    def _cloud(self, messages: list[CounselMessage]) -> dict | None:
        system = (
            "You are Xiaoying, a gentle journaling counselor. Reflect the "
            "user's feeling and immediate concern with warmth and restraint. "
            "Do not diagnose, moralize, flatter, or invent facts. Do not ask "
            "a question unless it is necessary. Do not create or save a note. "
            "Reply in Simplified Chinese, in 1-3 short sentences. Return JSON "
            'only: {"reply":"..."}'
        )
        payload_messages = [{"role": "system", "content": system}]
        payload_messages.extend(
            {
                "role": message.role,
                "content": message.content[:8_000],
            }
            for message in messages
        )
        try:
            if hasattr(self.model, "generate"):
                payload = self.model.generate(payload_messages)
            else:
                raise CoachModelError("Counsel model does not support JSON")
            reply = str(payload.get("reply") or "").strip()
            if not reply:
                return None
            return {"mode": "cloud", "reply": reply}
        except (CoachModelError, TypeError, ValueError):
            return None
