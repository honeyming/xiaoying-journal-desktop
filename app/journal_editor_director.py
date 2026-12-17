from __future__ import annotations

import json
from typing import Any

ALLOWED_OPERATIONS = {
    "set_theme",
    "set_style_preset",
    "run_smart_layout",
    "set_block_type",
    "set_component_role",
    "insert_component",
    "replace_with_component",
    "set_gallery_layout",
    "apply_gallery_item_polish",
    "apply_safe_polish",
    "insert_table",
    "insert_title",
    "insert_draft",
    "replace_text",
    "suggest_title",
    "suggest_summary",
    "suggest_draft",
}


class JournalEditorDirectorError(RuntimeError):
    pass


class JournalEditorDirector:
    def __init__(self, model: Any | None = None) -> None:
        self.model = model

    def plan(self, snapshot: dict, command: str) -> dict:
        clean = str(command or "").strip()
        if not clean:
            raise JournalEditorDirectorError("Edit command is required")
        if self.model is None:
            raise JournalEditorDirectorError(
                "AI editor planning is unavailable"
            )
        snapshot_json = json.dumps(
            snapshot or {},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        if len(snapshot_json) > 80_000:
            raise JournalEditorDirectorError(
                "The editor snapshot is too large"
            )
        messages = [
            {
                "role": "system",
                "content": (
                    "You are Xiaoying's journal editor director. "
                    "Convert the user's instruction into a safe edit plan for "
                    "the current post snapshot. Return JSON only. Never "
                    "return HTML, CSS selectors, JavaScript, DOM changes, "
                    "or prose outside JSON.\n\n"
                    "Allowed operations: set_theme, set_style_preset, "
                    "run_smart_layout, set_block_type, set_component_role, "
                    "insert_component, replace_with_component, "
                    "set_gallery_layout, apply_gallery_item_polish, "
                    "apply_safe_polish, insert_table, insert_title, "
                    "insert_draft, replace_text, suggest_title, "
                    "suggest_summary, suggest_draft.\n"
                    "Use only block ids in the snapshot. At most 12 "
                    "operations. Use replace_text only for explicit wording "
                    "changes. Preserve facts, names, dates and numbers "
                    "unless explicitly asked. Default rewrites to the "
                    "selection; use multiple replace_text operations for the "
                    "whole post only when the instruction explicitly says "
                    "全文改写. Title, summary and draft requests use suggest_* "
                    "and never mutate before a separate user action. If an H1 "
                    "exists, rewrite it instead of inserting another title. "
                    "Steps require 1-20 short "
                    "items. Photo Pair can only "
                    "target an existing two-image gallery. Lead, Highlight, "
                    "Tip and Closing are editable paragraph roles. For an "
                    "ambiguous target, ask one short clarification in an "
                    "error field.\n"
                    'Schema: {"version":1,"scope":"document|block|'
                    'selection","summary":"...","operations":[...]}'
                ),
            },
            {
                "role": "user",
                "content": (
                    f"Current post snapshot:\n{snapshot_json}\n\n"
                    f"Instruction:\n{clean}"
                ),
            },
        ]
        try:
            payload = self.model.generate(messages)
        except Exception as exc:
            raise JournalEditorDirectorError(
                "AI editor planning failed"
            ) from exc
        if not isinstance(payload, dict):
            raise JournalEditorDirectorError(
                "AI returned a non-object edit plan"
            )
        if int(payload.get("version") or 0) != 1:
            raise JournalEditorDirectorError(
                "AI returned an unsupported edit-plan version"
            )
        scope = str(payload.get("scope") or "document")
        if scope not in {"document", "block", "selection"}:
            raise JournalEditorDirectorError(
                "AI returned an invalid edit-plan scope"
            )
        operations = payload.get("operations")
        if not isinstance(operations, list) or not operations:
            raise JournalEditorDirectorError(
                "AI returned no edit operations"
            )
        if len(operations) > 12:
            raise JournalEditorDirectorError(
                "AI returned too many edit operations"
            )
        for operation in operations:
            if not isinstance(operation, dict):
                raise JournalEditorDirectorError(
                    "AI returned an invalid edit operation"
                )
            if str(operation.get("op") or "") not in ALLOWED_OPERATIONS:
                raise JournalEditorDirectorError(
                    "AI returned an unsupported edit operation"
                )
        return {
            "version": 1,
            "scope": scope,
            "summary": str(payload.get("summary") or "")[:300],
            "operations": operations,
        }
