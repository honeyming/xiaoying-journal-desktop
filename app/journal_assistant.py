from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import re
from typing import Any

from app.coach_llm import CoachModelCascade, CoachModelError
from app.journal_store import JournalStore


SHANGHAI = timezone(timedelta(hours=8))
MAX_NOTES = 120


class JournalAssistantError(RuntimeError):
    pass


class JournalActionAssistant:
    def __init__(
        self,
        store: JournalStore,
        model: CoachModelCascade | Any | None = None,
    ) -> None:
        self.store = store
        self.model = model

    def extract(
        self,
        *,
        start_date: str,
        end_date: str,
        allow_cloud: bool = False,
    ) -> dict:
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except ValueError as exc:
            raise JournalAssistantError(
                "Dates must use YYYY-MM-DD"
            ) from exc
        if end < start:
            raise JournalAssistantError("End date must precede start date")
        entries = [
            entry
            for entry in self.store.list_entries()
            if start.isoformat()
            <= str(entry.get("local_date") or "")
            <= end.isoformat()
        ][:MAX_NOTES]
        if allow_cloud and self.model is not None and entries:
            cloud = self._extract_cloud(entries)
            if cloud is not None:
                return cloud
        return self._extract_local(entries)

    def extract_entry(
        self,
        entry_id: str,
        *,
        allow_cloud: bool = False,
    ) -> dict:
        entry = self.store.get_entry(entry_id)
        if entry is None or entry.get("deleted_at"):
            raise JournalAssistantError("entry_not_found")
        if allow_cloud and self.model is not None:
            cloud = self._extract_cloud([entry])
            if cloud is not None:
                return cloud
        return self._extract_local([entry])

    def _extract_local(self, entries: list[dict]) -> dict:
        items = []
        seen = set()
        for entry in entries:
            text = self._entry_text(entry)
            for sentence in re.split(r"[。！？!?\n]+", text):
                clean = sentence.strip()
                if not clean or not self._is_actionable(clean):
                    continue
                kind = self._kind(clean)
                due_at = self._due_at(clean, entry)
                title = self._title(clean)
                key = (kind, title, due_at)
                if key in seen:
                    continue
                seen.add(key)
                items.append(
                    {
                        "kind": kind,
                        "title": title,
                        "due_at": due_at,
                        "evidence": clean[:500],
                        "citations": [
                            {
                                "entry_id": entry["id"],
                                "local_date": entry["local_date"],
                                "excerpt": clean[:360],
                            }
                        ],
                    }
                )
        items.sort(
            key=lambda item: (
                item["due_at"] is None,
                item["due_at"] or "",
                item["title"],
            )
        )
        return {
            "mode": "local",
            "items": items,
            "count": len(items),
        }

    def _extract_cloud(self, entries: list[dict]) -> dict | None:
        labels = {
            f"J{index}": entry
            for index, entry in enumerate(entries, start=1)
        }
        context = "\n\n".join(
            (
                f"[{label}] {entry.get('local_date')}\n"
                f"{self._entry_text(entry)[:1200]}"
            )
            for label, entry in labels.items()
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "Extract concrete reminders, tasks, appointments, "
                    "follow-ups, and medication actions from journal excerpts. "
                    "Return JSON only: "
                    '{"items":[{"kind":"reminder|task|appointment|follow_up|'
                    'medication","title":"...","due_at":"ISO-8601 or empty",'
                    '"evidence":"...","citation_ids":["J1"]}]}. '
                    "Use Asia/Shanghai dates. Do not invent dates, diagnoses, "
                    "or actions. Omit uncertain items."
                ),
            },
            {"role": "user", "content": context},
        ]
        try:
            if hasattr(self.model, "generate"):
                payload = self.model.generate(messages)
            else:
                raise JournalAssistantError(
                    "Assistant model does not support JSON"
                )
            rows = payload.get("items")
            if not isinstance(rows, list):
                return None
            items = []
            for row in rows[:100]:
                if not isinstance(row, dict):
                    continue
                citation_ids = [
                    str(item)
                    for item in row.get("citation_ids") or []
                    if str(item) in labels
                ]
                if not citation_ids:
                    continue
                title = str(row.get("title") or "").strip()
                if not title:
                    continue
                items.append(
                    {
                        "kind": str(row.get("kind") or "task")[:40],
                        "title": title[:300],
                        "due_at": str(row.get("due_at") or "").strip()[:80],
                        "evidence": str(row.get("evidence") or "")[:500],
                        "citations": [
                            {
                                "entry_id": labels[label]["id"],
                                "local_date": labels[label]["local_date"],
                                "excerpt": str(
                                    row.get("evidence") or ""
                                )[:360],
                            }
                            for label in dict.fromkeys(citation_ids)
                        ],
                    }
                )
            return {
                "mode": "cloud",
                "items": items,
                "count": len(items),
            }
        except (CoachModelError, JournalAssistantError):
            return None

    @staticmethod
    def _is_actionable(text: str) -> bool:
        markers = (
            "提醒",
            "记得",
            "别忘",
            "预约",
            "复诊",
            "复查",
            "住院",
            "出院",
            "买",
            "吃药",
            "服药",
            "打电话",
            "缴费",
            "交费",
            "拿药",
            "取药",
        )
        if any(marker in text for marker in markers):
            return True
        return re.search(
            r"去(?:医院|火葬场|殡仪馆|公园|超市|银行|公司|学校|"
            r"机场|车站|药店|诊所|看|见|买|拿|办)",
            text,
        ) is not None

    @staticmethod
    def _kind(text: str) -> str:
        if "药" in text or "服药" in text:
            return "medication"
        if "复诊" in text or "复查" in text:
            return "follow_up"
        if "预约" in text or "挂号" in text:
            return "appointment"
        if "提醒" in text or "记得" in text or "别忘" in text:
            return "reminder"
        return "task"

    @staticmethod
    def _title(text: str) -> str:
        value = re.sub(
            r"^(?:请|记得|提醒我|别忘记|别忘了)+",
            "",
            text.strip(),
        )
        return value[:300] or text[:300]

    @staticmethod
    def _due_at(text: str, entry: dict) -> str | None:
        base = date.fromisoformat(str(entry["local_date"]))
        explicit = re.search(r"(20\d{2})-(\d{1,2})-(\d{1,2})", text)
        if explicit:
            base = date(
                int(explicit.group(1)),
                int(explicit.group(2)),
                int(explicit.group(3)),
            )
        else:
            month_day = re.search(r"(\d{1,2})月(\d{1,2})日?", text)
            if month_day:
                base = date(
                    base.year,
                    int(month_day.group(1)),
                    int(month_day.group(2)),
                )
            elif "后天" in text:
                base += timedelta(days=2)
            elif "明天" in text or "明日" in text:
                base += timedelta(days=1)
            elif "今天" in text or "今日" in text:
                pass
            else:
                weekday = re.search(r"(?:下|本)?周([一二三四五六日天])", text)
                if weekday:
                    values = {
                        "一": 0,
                        "二": 1,
                        "三": 2,
                        "四": 3,
                        "五": 4,
                        "六": 5,
                        "日": 6,
                        "天": 6,
                    }
                    target = values[weekday.group(1)]
                    monday = base - timedelta(days=base.weekday())
                    if "下" in weekday.group(0):
                        monday += timedelta(days=7)
                    base = monday + timedelta(days=target)
        hour = 9
        minute = 0
        clock = re.search(
            r"(\d{1,2})(?:点|:：)(半|\d{1,2}分?)?",
            text,
        )
        has_time = clock is not None
        if clock:
            hour = min(23, max(0, int(clock.group(1))))
            suffix = clock.group(2) or ""
            if suffix == "半":
                minute = 30
            elif suffix:
                minute = min(59, max(0, int(re.sub(r"\D", "", suffix) or 0)))
        has_date = any(
            marker in text
            for marker in ("明天", "今日", "今天", "后天", "周", "月", "日")
        )
        if not has_date and not has_time:
            return None
        return datetime.combine(
            base,
            time(hour=hour, minute=minute),
            tzinfo=SHANGHAI,
        ).isoformat()

    @staticmethod
    def _entry_text(entry: dict) -> str:
        return " ".join(
            value
            for value in (
                str(entry.get("body") or ""),
                str(entry.get("transcript") or ""),
            )
            if value
        ).strip()
