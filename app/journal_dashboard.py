from __future__ import annotations

import json
from pathlib import Path


JOURNAL_DASHBOARD_PATH = Path(__file__).with_name("journal_web.html")


def render_journal_dashboard(token: str) -> str:
    serialized = json.dumps(token).replace("<", "\\u003c")
    template = JOURNAL_DASHBOARD_PATH.read_text(encoding="utf-8")
    return template.replace("__TOKEN__", serialized)
