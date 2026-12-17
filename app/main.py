from __future__ import annotations

import os
import secrets
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.responses import RedirectResponse

from app.journal_album import JournalAlbumService
from app.journal_api import create_journal_router
from app.journal_devices import DeviceStore
from app.journal_markdown import JournalMarkdownWriter
from app.journal_media import JournalMediaStore
from app.journal_pairing import create_pairing_router
from app.journal_service import JournalService
from app.journal_store import JournalStore
from app.journal_style_capture import JournalStyleCaptureService

APP_NAME = "Xiaoying Journal"
VERSION = "0.1.0"


def default_data_root() -> Path:
    configured = os.environ.get("XIAOYING_JOURNAL_DATA", "").strip()
    if configured:
        return Path(configured).expanduser().resolve()
    local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
    if local_app_data:
        return Path(local_app_data) / "XiaoyingJournal"
    return Path.home() / ".xiaoying-journal"


def load_or_create_token(root: Path) -> str:
    configured = os.environ.get("XIAOYING_JOURNAL_TOKEN", "").strip()
    if configured:
        return configured
    token_file = root / "token.txt"
    if token_file.is_file():
        existing = token_file.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    root.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    token_file.write_text(token + "\n", encoding="utf-8")
    try:
        token_file.chmod(0o600)
    except OSError:
        pass
    return token


def create_app(
    data_root: Path | str | None = None,
    token: str | None = None,
) -> FastAPI:
    root = Path(data_root).expanduser().resolve() if data_root else default_data_root()
    root.mkdir(parents=True, exist_ok=True)
    journal_root = root / "journal"
    token_value = token or load_or_create_token(root)

    store = JournalStore(journal_root / "索引" / "sync.sqlite3")
    media = JournalMediaStore(journal_root)
    markdown = JournalMarkdownWriter(journal_root / "日记")
    service = JournalService(
        store=store,
        media=media,
        markdown=markdown,
    )
    service.recover_pending()

    app = FastAPI(
        title="Xiaoying Journal Sync",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = SimpleNamespace(
        lan_token=token_value,
        journal_root=journal_root,
        media_root=root / "media",
    )
    app.state.journal_store = store
    app.state.journal_service = service
    device_store = DeviceStore(root / "devices.json")
    app.state.device_store = device_store
    app.include_router(
        create_journal_router(
            service=service,
            store=store,
            lan_token=token_value,
            album_service=JournalAlbumService(
                store,
                journal_root,
                journal_root / "纪念册",
            ),
            style_capture=JournalStyleCaptureService(),
        )
    )
    app.include_router(create_pairing_router(device_store))

    @app.get("/health")
    def health() -> dict:
        return {
            "ok": True,
            "service": "xiaoying-journal-sync",
            "version": VERSION,
        }

    @app.get("/", include_in_schema=False)
    def root_redirect() -> RedirectResponse:
        return RedirectResponse("/v1/journal/view", status_code=307)

    return app


def run() -> None:
    import uvicorn

    host = os.environ.get("XIAOYING_JOURNAL_BIND", "127.0.0.1").strip()
    port = int(os.environ.get("XIAOYING_JOURNAL_PORT", "8788"))
    uvicorn.run(create_app(), host=host, port=port)


if __name__ == "__main__":
    run()
