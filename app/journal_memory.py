from __future__ import annotations

from dataclasses import dataclass
from datetime import date
import re
from typing import Any

from app.coach_llm import CoachModelCascade, CoachModelError
from app.journal_store import JournalStore


MAX_CANDIDATES = 60
MAX_CONTEXT_CHARS = 1_200
IGNORED_TAGS = {"旧日记迁移", "日记迁移", "迁移", "导入"}


class JournalMemoryError(RuntimeError):
    pass


@dataclass(frozen=True)
class MemoryHit:
    entry: dict
    score: float
    reason: str


class JournalMemoryService:
    def __init__(
        self,
        store: JournalStore,
        model: CoachModelCascade | Any | None = None,
    ) -> None:
        self.store = store
        self.model = model

    def search(
        self,
        query: str,
        limit: int = 20,
        *,
        allow_cloud: bool = False,
    ) -> dict:
        clean = str(query or "").strip()
        if not clean:
            raise JournalMemoryError("Search query is required")
        entries = self.store.list_entries()
        lexical = self._lexical_hits(clean, entries)
        active_model = self.model if allow_cloud else None
        if active_model is None:
            selected = lexical[: max(1, min(int(limit), 50))]
            return {
                "query": clean,
                "items": [
                    self._hit_payload(hit)
                    for hit in selected
                ],
                "semantic_rerank": False,
                "mode": "local",
            }
        candidates = self._candidate_pool(lexical, entries)
        reranked, cloud_used = self._rerank(
            clean,
            candidates,
            active_model,
        )
        selected = reranked[: max(1, min(int(limit), 50))]
        return {
            "query": clean,
            "items": [
                self._hit_payload(hit)
                for hit in selected
            ],
            "semantic_rerank": cloud_used,
            "mode": "cloud" if cloud_used else "local",
        }

    def ask(
        self,
        question: str,
        limit: int = 8,
        *,
        allow_cloud: bool = False,
    ) -> dict:
        clean = str(question or "").strip()
        if not clean:
            raise JournalMemoryError("Question is required")
        entries = self.store.list_entries()
        lexical = self._lexical_hits(clean, entries)
        candidates = self._candidate_pool(lexical, entries)
        selected = candidates[: max(1, min(int(limit), 12))]
        if not selected:
            return {
                "answer": "随记里暂时没有足够的相关内容可供引用。",
                "citations": [],
                "query": clean,
                "mode": "local",
            }
        labels = {
            f"J{index}": hit.entry
            for index, hit in enumerate(selected, start=1)
        }
        if not allow_cloud or self.model is None:
            return self._extractive_answer(clean, labels)
        messages = [
            {
                "role": "system",
                "content": (
                    "You answer questions about the user's personal journal. "
                    "Use only the supplied journal excerpts. Never invent facts. "
                    "Return JSON only: "
                    '{"answer":"...","citation_ids":["J1","J2"]}. '
                    "Every factual sentence in answer must cite one or more "
                    "supplied labels such as [J1]. Reply in Simplified Chinese "
                    "unless the question clearly requests another language."
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Question:\n{clean}\n\nJournal excerpts:\n"
                    + self._context(labels)
                ),
            },
        ]
        try:
            payload = self._generate(messages)
            answer = str(payload.get("answer") or "").strip()
            citation_ids = self._valid_labels(
                payload.get("citation_ids"),
                labels,
            )
            if not answer:
                raise JournalMemoryError("Model returned an empty answer")
            answer, citation_ids = self._enforce_citations(
                answer,
                citation_ids,
                labels,
            )
            return {
                "answer": answer,
                "citations": self._citations(citation_ids, labels),
                "query": clean,
                "mode": "cloud",
            }
        except (JournalMemoryError, CoachModelError):
            return self._extractive_answer(clean, labels)

    def summary(
        self,
        start_date: str,
        end_date: str,
        *,
        allow_cloud: bool = False,
    ) -> dict:
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except ValueError as exc:
            raise JournalMemoryError("Dates must use YYYY-MM-DD") from exc
        if end < start:
            raise JournalMemoryError("End date must not precede start date")
        entries = [
            entry
            for entry in self.store.list_entries()
            if start.isoformat()
            <= str(entry.get("local_date") or "")
            <= end.isoformat()
            and self._entry_text(entry).strip()
        ]
        if not entries:
            return {
                "summary": "这个时间段内没有随记。",
                "citations": [],
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
            }
        labels = {
            f"J{index}": entry
            for index, entry in enumerate(entries[:100], start=1)
        }
        if not allow_cloud or self.model is None:
            return self._extractive_summary(
                labels,
                start.isoformat(),
                end.isoformat(),
            )
        messages = [
            {
                "role": "system",
                "content": (
                    "Summarize only the supplied journal excerpts. Return JSON "
                    'only: {"summary":"...","citation_ids":["J1"]}. '
                    "Use [J1]-style citations in every substantive paragraph. "
                    "Mention recurring people, places, events, concerns, and "
                    "changes only when present in the excerpts. Do not diagnose "
                    "or invent. Reply in Simplified Chinese."
                ),
            },
            {
                "role": "user",
                "content": self._context(labels),
            },
        ]
        try:
            payload = self._generate(messages)
            text = str(payload.get("summary") or "").strip()
            if not text:
                raise JournalMemoryError("Model returned an empty summary")
            citation_ids = self._valid_labels(
                payload.get("citation_ids"),
                labels,
            )
            text, citation_ids = self._enforce_citations(
                text,
                citation_ids,
                labels,
            )
            return {
                "summary": text,
                "citations": self._citations(citation_ids, labels),
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "mode": "cloud",
            }
        except (JournalMemoryError, CoachModelError):
            return self._extractive_summary(
                labels,
                start.isoformat(),
                end.isoformat(),
            )

    def review(
        self,
        start_date: str,
        end_date: str,
        *,
        allow_cloud: bool = False,
    ) -> dict:
        summary = self.summary(
            start_date,
            end_date,
            allow_cloud=allow_cloud,
        )
        entries = [
            entry
            for entry in self.store.list_entries()
            if start_date
            <= str(entry.get("local_date") or "")
            <= end_date
            and self._entry_text(entry).strip()
        ]
        tag_counts: dict[str, int] = {}
        for entry in entries:
            for tag in entry.get("tags") or []:
                name = str(tag or "").strip()
                if name and name not in IGNORED_TAGS:
                    tag_counts[name] = tag_counts.get(name, 0) + 1
        top_tags = [
            {"name": name, "count": count}
            for name, count in sorted(
                tag_counts.items(),
                key=lambda pair: (-pair[1], pair[0]),
            )[:6]
        ]
        themes = self._review_themes(entries, top_tags)
        places = self._review_places(entries)
        return {
            **summary,
            "entry_count": len(entries),
            "active_days": len(
                {
                    str(entry.get("local_date") or "")
                    for entry in entries
                    if entry.get("local_date")
                }
            ),
            "top_tags": top_tags,
            "themes": themes,
            "theme_mode": "local",
            "places": places,
            "prompts": self._reflection_prompts(
                start_date,
                end_date,
                top_tags,
            ),
        }

    def _review_themes(
        self,
        entries: list[dict],
        top_tags: list[dict],
    ) -> list[dict]:
        themes = []
        for tag in top_tags:
            name = str(tag.get("name") or "").strip()
            if not name:
                continue
            tagged = [
                entry
                for entry in entries
                if name in (entry.get("tags") or [])
            ]
            if not tagged:
                continue
            citations = [
                {
                    "entry_id": entry["id"],
                    "local_date": entry["local_date"],
                    "excerpt": self._entry_text(entry)[:220],
                }
                for entry in tagged[:4]
            ]
            themes.append(
                {
                    "name": name,
                    "count": len(tagged),
                    "summary": (
                        f"{len(tagged)} 篇随记围绕「{name}」；"
                        f"最早出现于 {citations[0]['local_date']}。"
                    ),
                    "citations": citations,
                }
            )
        if themes:
            return themes[:6]
        index = self._local_entity_index(entries, [])
        for group_name in ("events", "places", "people"):
            for item in index[group_name]:
                citations = item.get("citations") or []
                if not citations:
                    continue
                themes.append(
                    {
                        "name": item["name"],
                        "count": int(item.get("count") or len(citations)),
                        "summary": (
                            f"随记中反复出现「{item['name']}」，"
                            "可作为回顾时首先查看的主题。"
                        ),
                        "citations": citations[:4],
                    }
                )
                if len(themes) >= 6:
                    return themes
        return themes

    @staticmethod
    def _review_places(entries: list[dict]) -> list[dict]:
        grouped: dict[str, dict] = {}
        for entry in entries:
            name = str(entry.get("place_name") or "").strip()
            if not name:
                continue
            group = grouped.setdefault(
                name,
                {
                    "name": name,
                    "country": str(
                        entry.get("place_country") or ""
                    ),
                    "region": str(entry.get("place_region") or ""),
                    "city": str(entry.get("place_city") or ""),
                    "latitude": entry.get("place_latitude"),
                    "longitude": entry.get("place_longitude"),
                    "entries": [],
                },
            )
            group["entries"].append(
                {
                    "id": entry["id"],
                    "local_date": entry["local_date"],
                    "excerpt": JournalMemoryService._entry_text(entry)[
                        :220
                    ],
                }
            )
        places = sorted(
            grouped.values(),
            key=lambda group: (
                -len(group["entries"]),
                group["name"],
            ),
        )
        for group in places:
            group["count"] = len(group["entries"])
        return places[:12]

    def entity_index(
        self,
        *,
        allow_cloud: bool = False,
    ) -> dict:
        entries = self.store.list_entries()
        topic_rows: dict[str, list[dict]] = {}
        for entry in entries:
            for tag in entry.get("tags") or []:
                name = str(tag or "").strip()
                if name:
                    topic_rows.setdefault(name, []).append(entry)
        topics = [
            {
                "name": name,
                "count": len(items),
                "citations": [
                    {
                        "entry_id": item["id"],
                        "local_date": item["local_date"],
                        "excerpt": self._entry_text(item)[:240],
                    }
                    for item in items[:12]
                ],
            }
            for name, items in sorted(
                topic_rows.items(),
                key=lambda pair: (-len(pair[1]), pair[0]),
            )
        ]
        if not allow_cloud or self.model is None:
            return self._local_entity_index(entries, topics)
        labels = {
            f"J{index}": entry
            for index, entry in enumerate(entries[:60], start=1)
        }
        if not labels:
            return self._local_entity_index(entries, topics)
        messages = [
            {
                "role": "system",
                "content": (
                    "Build an evidence-backed entity index from journal "
                    "excerpts. Return JSON only with keys people, places, "
                    "events. Each value is an array of objects: "
                    '{"name":"...","summary":"...","citation_ids":["J1"]}. '
                    "Use only supplied labels. Do not guess identities or infer "
                    "medical diagnoses. Keep names in their original language."
                ),
            },
            {
                "role": "user",
                "content": self._context(labels),
            },
        ]
        try:
            payload = self._generate(messages)
            return {
                "mode": "cloud",
                "people": self._entity_items(
                    payload.get("people"),
                    labels,
                ),
                "places": self._entity_items(
                    payload.get("places"),
                    labels,
                ),
                "events": self._entity_items(
                    payload.get("events"),
                    labels,
                ),
                "topics": topics,
            }
        except (CoachModelError, JournalMemoryError):
            return self._local_entity_index(entries, topics)

    def entry_insight(
        self,
        entry_id: str,
        *,
        allow_cloud: bool = False,
    ) -> dict:
        entry = self.store.get_entry(entry_id)
        if entry is None or entry.get("deleted_at"):
            raise JournalMemoryError("entry_not_found")
        if allow_cloud and self.model is not None:
            cloud = self._cloud_entry_insight(entry)
            if cloud is not None:
                return cloud
        return self._local_entry_insight(entry)

    def _local_entry_insight(self, entry: dict) -> dict:
        text = self._entry_text(entry)
        tags = [
            str(tag).strip()
            for tag in entry.get("tags") or []
            if str(tag).strip()
            and str(tag).strip() not in IGNORED_TAGS
        ]
        citation = {
            "label": "J1",
            "entry_id": entry["id"],
            "local_date": entry["local_date"],
            "excerpt": text[:360],
        }
        topics = [
            {
                "name": tag,
                "count": 1,
                "citations": [citation],
            }
            for tag in dict.fromkeys(tags)
        ]
        index = self._local_entity_index([entry], topics)
        summary = re.sub(r"\s+", " ", text).strip()[:360]
        first_sentence = re.split(r"[。！？!?\n]+", text, maxsplit=1)[0]
        title = first_sentence.strip()[:48] or summary[:48]
        return {
            "mode": "local",
            "entry_id": entry["id"],
            "title": title,
            "summary": summary,
            "people": index["people"],
            "places": index["places"],
            "events": index["events"],
            "topics": topics,
            "citations": [citation],
            "cloud_available": self.model is not None,
        }

    def _cloud_entry_insight(self, entry: dict) -> dict | None:
        text = self._entry_text(entry)
        if not text:
            return None
        labels = {"J1": entry}
        messages = [
            {
                "role": "system",
                "content": (
                    "Analyze exactly one private journal note. Return JSON only "
                    'with {"title":"...","summary":"...","people":[],'
                    '"places":[],"events":[],"topics":[],"citation_ids":["J1"]}. '
                    "Each people/place/event/topic item must be "
                    '{"name":"...","summary":"...","citation_ids":["J1"]}. '
                    "Use only facts present in the note. Do not infer diagnoses, "
                    "identities, relationships, dates, or motives. The summary "
                    "must cite [J1]. Reply in Simplified Chinese."
                ),
            },
            {
                "role": "user",
                "content": f"[J1] {entry['local_date']}\n{text[:1800]}",
            },
        ]
        try:
            payload = self._generate(messages)
        except (CoachModelError, JournalMemoryError):
            return None
        citation_ids = self._valid_labels(
            payload.get("citation_ids"),
            labels,
        )
        summary = str(payload.get("summary") or "").strip()
        title = str(payload.get("title") or "").strip()
        if not title or not summary:
            return None
        summary, citation_ids = self._enforce_citations(
            summary,
            citation_ids,
            labels,
        )
        return {
            "mode": "cloud",
            "entry_id": entry["id"],
            "title": title[:120],
            "summary": summary[:1000],
            "people": self._entity_items(payload.get("people"), labels),
            "places": self._entity_items(payload.get("places"), labels),
            "events": self._entity_items(payload.get("events"), labels),
            "topics": [
                item
                for item in self._entity_items(
                    payload.get("topics"),
                    labels,
                )
                if item.get("name") not in IGNORED_TAGS
            ],
            "citations": self._citations(citation_ids, labels),
            "cloud_available": True,
        }

    def _lexical_hits(
        self,
        query: str,
        entries: list[dict],
    ) -> list[MemoryHit]:
        normalized = query.casefold()
        tokens = self._tokens(normalized)
        hits = []
        for entry in entries:
            body = str(entry.get("body") or "")
            transcript = str(entry.get("transcript") or "")
            tags = " ".join(entry.get("tags") or [])
            files = " ".join(
                str(item.get("file_name") or "")
                for item in entry.get("attachments") or []
            )
            searchable = " ".join(
                (body, transcript, tags, files)
            ).casefold()
            score = 0.0
            if normalized in searchable:
                score += 12.0
            for token in tokens:
                score += min(6, searchable.count(token)) * (
                    3.0 if token in body.casefold() else 1.5
                )
            if score <= 0:
                continue
            hits.append(
                MemoryHit(
                    entry=entry,
                    score=score,
                    reason="关键词匹配",
                )
            )
        hits.sort(
            key=lambda hit: (
                hit.score,
                str(hit.entry.get("created_at_utc") or ""),
            ),
            reverse=True,
        )
        return hits

    def _candidate_pool(
        self,
        lexical: list[MemoryHit],
        entries: list[dict],
    ) -> list[MemoryHit]:
        seen = set()
        pool = []
        for hit in lexical:
            entry_id = str(hit.entry["id"])
            if entry_id in seen:
                continue
            seen.add(entry_id)
            pool.append(hit)
            if len(pool) >= MAX_CANDIDATES:
                return pool
        for entry in reversed(entries):
            entry_id = str(entry["id"])
            if entry_id in seen:
                continue
            seen.add(entry_id)
            pool.append(
                MemoryHit(
                    entry=entry,
                    score=0.1,
                    reason="语义候选",
                )
            )
            if len(pool) >= MAX_CANDIDATES:
                break
        return pool

    def _rerank(
        self,
        query: str,
        candidates: list[MemoryHit],
        model: Any | None,
    ) -> tuple[list[MemoryHit], bool]:
        if model is None or not candidates:
            return candidates, False
        labels = {
            f"J{index}": hit.entry
            for index, hit in enumerate(
                candidates,
                start=1,
            )
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "Rerank journal excerpts by semantic relevance to the "
                    "query. Return JSON only: "
                    '{"results":[{"id":"J1","score":0.9,"reason":"..."}]}. '
                    "Use only supplied ids. Prefer evidence about people, "
                    "places, events, decisions, symptoms, plans, and emotions "
                    "when relevant."
                ),
            },
            {
                "role": "user",
                "content": f"Query:\n{query}\n\nExcerpts:\n{self._context(labels)}",
            },
        ]
        try:
            payload = self._generate(messages)
            by_id = {
                item.entry["id"]: item
                for item in candidates
            }
            hits = []
            for row in payload.get("results") or []:
                if not isinstance(row, dict):
                    continue
                entry = labels.get(str(row.get("id") or ""))
                if entry is None:
                    continue
                hit = by_id.get(entry["id"])
                if hit is None:
                    continue
                hits.append(
                    MemoryHit(
                        entry=entry,
                        score=float(row.get("score") or 0),
                        reason=str(row.get("reason") or "语义相关")[:200],
                    )
                )
            if hits:
                return hits, True
        except (CoachModelError, TypeError, ValueError):
            pass
        return candidates, False

    def _generate(self, messages: list[dict]) -> dict:
        if self.model is None:
            raise JournalMemoryError("Memory model is unavailable")
        if hasattr(self.model, "generate"):
            payload = self.model.generate(messages)
        else:
            raise JournalMemoryError("Memory model does not support JSON")
        if not isinstance(payload, dict):
            raise JournalMemoryError("Memory model returned invalid data")
        return payload

    def _context(self, labels: dict[str, dict]) -> str:
        blocks = []
        for label, entry in labels.items():
            body = " ".join(
                value
                for value in (
                    str(entry.get("body") or ""),
                    str(entry.get("transcript") or ""),
                )
                if value
            )
            tags = " ".join(entry.get("tags") or [])
            blocks.append(
                (
                    f"[{label}] {entry.get('local_date')} "
                    f"{entry.get('created_at_utc')}\n"
                    f"tags: {tags or '-'}\n"
                    f"{body[:MAX_CONTEXT_CHARS]}"
                )
            )
        return "\n\n".join(blocks)

    def _extractive_answer(
        self,
        query: str,
        labels: dict[str, dict],
    ) -> dict:
        if not labels:
            return {
                "answer": "随记里没有找到可引用的相关内容。",
                "citations": [],
                "query": query,
            }
        lines = ["找到以下相关随记："]
        for label, entry in list(labels.items())[:3]:
            text = self._entry_text(entry)[:160]
            lines.append(f"- [{label}] {entry.get('local_date')}：{text}")
        citation_ids = list(labels)[:3]
        return {
            "answer": "\n".join(lines),
            "citations": self._citations(citation_ids, labels),
            "query": query,
            "mode": "local",
        }

    def _extractive_summary(
        self,
        labels: dict[str, dict],
        start_date: str,
        end_date: str,
    ) -> dict:
        lines = [f"{start_date} 至 {end_date} 的随记要点："]
        for label, entry in list(labels.items())[:12]:
            lines.append(
                f"- [{label}] {entry.get('local_date')}："
                f"{self._entry_text(entry)[:180]}"
            )
        return {
            "summary": "\n".join(lines),
            "citations": self._citations(
                list(labels)[:12],
                labels,
            ),
            "start_date": start_date,
            "end_date": end_date,
            "mode": "local",
        }

    @staticmethod
    def _reflection_prompts(
        start_date: str,
        end_date: str,
        top_tags: list[dict],
    ) -> list[str]:
        prompts = [
            "这段时间里，哪一刻最值得你慢下来记住？",
            "有没有一件反复出现的小事，正在悄悄影响你的选择？",
            "如果用三个词概括这段时间，你会选哪三个？",
            "这段时间里，你对谁或对自己多了一点理解？",
            "有什么话当时没有说出口，现在想怎样写下来？",
            "接下来一周，你最想主动照顾的一件事是什么？",
        ]
        selected = []
        if top_tags:
            tag = str(top_tags[0].get("name") or "").strip()
            if tag:
                selected.append(
                    f"“{tag}”在这段时间反复出现。它对你意味着什么？",
                )
        seed = sum(ord(char) for char in start_date + end_date)
        start = seed % len(prompts)
        for offset in range(len(prompts)):
            prompt = prompts[(start + offset) % len(prompts)]
            if prompt not in selected:
                selected.append(prompt)
            if len(selected) == 3:
                break
        return selected

    def _enforce_citations(
        self,
        answer: str,
        citation_ids: list[str],
        labels: dict[str, dict],
    ) -> tuple[str, list[str]]:
        markers = re.findall(r"\[(J\d+)]", answer)
        valid_markers = [
            marker
            for marker in markers
            if marker in labels
        ]
        if valid_markers:
            ids = list(dict.fromkeys(citation_ids + valid_markers))
            return answer, ids
        if not citation_ids:
            citation_ids = [next(iter(labels))]
        return (
            answer.rstrip() + "\n\n引用：" + " ".join(
                f"[{label}]" for label in citation_ids
            ),
            citation_ids,
        )

    @staticmethod
    def _valid_labels(
        value: Any,
        labels: dict[str, dict],
    ) -> list[str]:
        if not isinstance(value, list):
            return []
        return list(
            dict.fromkeys(
                str(item)
                for item in value
                if str(item) in labels
            )
        )

    @staticmethod
    def _tokens(query: str) -> list[str]:
        latin = re.findall(r"[a-z0-9_]{2,}", query)
        cjk_chars = re.findall(r"[\u3400-\u9fff]", query)
        cjk_bigrams = [
            "".join(cjk_chars[index : index + 2])
            for index in range(len(cjk_chars) - 1)
        ]
        return list(dict.fromkeys(latin + cjk_bigrams + cjk_chars))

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

    def _hit_payload(self, hit: MemoryHit) -> dict:
        entry = hit.entry
        return {
            "entry": entry,
            "score": hit.score,
            "reason": hit.reason,
            "excerpt": self._entry_text(entry)[:360],
        }

    def _citations(
        self,
        labels: list[str],
        entries: dict[str, dict],
    ) -> list[dict]:
        return [
            {
                "label": label,
                "entry_id": entries[label]["id"],
                "local_date": entries[label]["local_date"],
                "excerpt": self._entry_text(entries[label])[:360],
            }
            for label in labels
            if label in entries
        ]

    def _entity_items(
        self,
        value: Any,
        labels: dict[str, dict],
    ) -> list[dict]:
        if not isinstance(value, list):
            return []
        result = []
        for row in value[:100]:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "").strip()
            citation_ids = self._valid_labels(
                row.get("citation_ids"),
                labels,
            )
            if not name or not citation_ids:
                continue
            result.append(
                {
                    "name": name[:120],
                    "summary": str(row.get("summary") or "")[:400],
                    "citations": self._citations(
                        citation_ids,
                        labels,
                    ),
                }
            )
        return result

    def _local_entity_index(
        self,
        entries: list[dict],
        topics: list[dict],
    ) -> dict:
        people: dict[str, list[dict]] = {}
        places: dict[str, list[dict]] = {}
        events: dict[str, list[dict]] = {}
        roles = (
            "家人",
            "妈妈",
            "爸爸",
            "爷爷",
            "奶奶",
            "阿姨",
            "叔叔",
            "老师",
            "医生",
            "大夫",
            "主任",
            "护士",
        )
        event_words = (
            "复诊",
            "复查",
            "住院",
            "出院",
            "检查",
            "就医",
            "火葬",
            "告别",
            "祭奠",
            "生日",
            "旅行",
            "搬家",
            "面试",
        )
        place_pattern = re.compile(
            r"(?:去|到|在|从|回)"
            r"([\u3400-\u9fff]{0,12}"
            r"(?:医院|公园|小区|广场|中心|大学|学校|车站|机场|"
            r"街道|镇|区|市|省|火葬场|殡仪馆|教堂|寺|庙))"
        )
        for entry in entries:
            text = self._entry_text(entry)
            for role in roles:
                if role in text:
                    people.setdefault(role, []).append(entry)
            for match in place_pattern.finditer(text):
                places.setdefault(match.group(1), []).append(entry)
            for event in event_words:
                if event in text:
                    events.setdefault(event, []).append(entry)
        return {
            "mode": "local",
            "people": self._local_entities(people),
            "places": self._local_entities(places),
            "events": self._local_entities(events),
            "topics": topics,
        }

    def _local_entities(
        self,
        values: dict[str, list[dict]],
    ) -> list[dict]:
        return [
            {
                "name": name,
                "count": len(items),
                "summary": "",
                "citations": [
                    {
                        "label": "",
                        "entry_id": item["id"],
                        "local_date": item["local_date"],
                        "excerpt": self._entry_text(item)[:220],
                    }
                    for item in items[:12]
                ],
            }
            for name, items in sorted(
                values.items(),
                key=lambda pair: (-len(pair[1]), pair[0]),
            )
        ]
