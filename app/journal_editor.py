from __future__ import annotations

import re


def resolve_attachment_tokens(
    body: str,
    *,
    client_entry_id: str,
    attachments: list[dict],
    attachment_aliases: dict[str, str] | None = None,
) -> str:
    if not body or not client_entry_id:
        return body
    pattern = re.compile(
        rf"attachment:(local-{re.escape(client_entry_id)}-(\d+))"
    )
    aliases = attachment_aliases or {}

    def replace(match: re.Match[str]) -> str:
        client_attachment_id = match.group(1)
        alias = str(aliases.get(client_attachment_id) or "").strip()
        if alias:
            return f"attachment:{alias}"
        index = int(match.group(2))
        if index < 0 or index >= len(attachments):
            return match.group(0)
        attachment_id = str(attachments[index].get("id") or "").strip()
        if not attachment_id:
            return match.group(0)
        return f"attachment:{attachment_id}"

    return pattern.sub(replace, body)
