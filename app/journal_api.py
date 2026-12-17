from __future__ import annotations

import asyncio
import base64
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from typing import Callable, Literal

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, HTMLResponse
from starlette.background import BackgroundTask
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
)

from app.auth import token_is_valid
from app.auth import require_token
from app.journal_album import JournalAlbumError, JournalAlbumService
from app.journal_agent import (
    JournalAgentError,
    JournalAgentRequestError,
    JournalAgentStepService,
    JournalAgentUnavailable,
)
from app.journal_dashboard import render_journal_dashboard
from app.journal_events import JournalEventHub
from app.journal_image_ai import (
    JournalImageAiError,
    JournalImageAiService,
    JournalImageTask,
)
from app.journal_backup import (
    ENCRYPTED_BACKUP_MAGIC,
    JournalBackupArchive,
    JournalBackupCipher,
    JournalBackupError,
)
from app.journal_assistant import JournalActionAssistant, JournalAssistantError
from app.journal_counsel import CounselMessage, JournalCounselor
from app.journal_memory import JournalMemoryError, JournalMemoryService
from app.journal_review_tts import (
    JournalReviewTtsCache,
    JournalReviewTtsError,
)
from app.journal_service import JournalService
from app.journal_store import JournalStore
from app.journal_style_capture import JournalStyleCaptureService
from app.journal_upload import JournalUploadError, JournalUploadStore
from app.journal_editor_director import (
    JournalEditorDirector,
    JournalEditorDirectorError,
)
from app.zontes_client import (
    ZontesClient,
    ZontesClientError,
    ZontesRideNotFound,
)


MAX_ATTACHMENTS = 10
MAX_IMAGE_ATTACHMENT_BYTES = 25 * 1024 * 1024
MAX_FILE_ATTACHMENT_BYTES = 100 * 1024 * 1024
MAX_VIDEO_ATTACHMENT_BYTES = 500 * 1024 * 1024
MAX_AGGREGATE_ATTACHMENT_BYTES = 1024 * 1024 * 1024
MAX_MULTIPART_AGGREGATE_BYTES = 200 * 1024 * 1024
MAX_MULTIPART_ATTACHMENT_BYTES = 100 * 1024 * 1024
MAX_CHUNK_BYTES = 8 * 1024 * 1024
MAX_BACKUP_BYTES = 2 * 1024 * 1024 * 1024


class JournalEntryRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    client_entry_id: str = Field(min_length=1, max_length=200)
    source_device: str = Field(min_length=1, max_length=100)
    source_name: str = Field(min_length=1, max_length=200)
    kind: Literal["text", "voice", "image", "file", "mixed"]
    body: str = Field(default="", max_length=100_000)
    transcript: str = Field(default="", max_length=100_000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    created_at: datetime
    is_private: bool = False

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, values: list[str]) -> list[str]:
        normalized = []
        for value in values:
            tag = " ".join(str(value).strip().lstrip("#").split())
            if tag and tag not in normalized:
                normalized.append(tag[:40])
        return normalized


class JournalEncryptedBackupRequest(BaseModel):
    password: str = Field(default="", max_length=1024)

    @field_validator("password")
    @classmethod
    def validate_optional_password(cls, value: str) -> str:
        if value and len(value) < 8:
            raise ValueError("Backup password must be at least 8 characters")
        return value


class JournalEntryInsightRequest(BaseModel):
    entry_id: str = Field(min_length=1, max_length=200)
    cloud: bool = False


class JournalEntryLocationRequest(BaseModel):
    place_name: str = Field(min_length=1, max_length=240)
    country: str = Field(default="", max_length=240)
    region: str = Field(default="", max_length=240)
    city: str = Field(default="", max_length=240)
    address: str = Field(default="", max_length=240)
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    source: str = Field(default="", max_length=40)


class JournalRouteImportRequest(BaseModel):
    gpx_text: str = Field(default="", max_length=20 * 1024 * 1024)
    route_base64: str = Field(default="", max_length=28 * 1024 * 1024)
    file_name: str = Field(default="", max_length=240)
    source_ref: str = Field(default="", max_length=240)


class JournalZontesRouteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    usercode: str = Field(min_length=1, max_length=64)
    credential: SecretStr = Field(min_length=1, max_length=512)
    ride_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")


class JournalMoodWordsRequest(BaseModel):
    content: str = Field(max_length=2 * 1024 * 1024)


class JournalImageAiRequest(BaseModel):
    image_data_url: str = Field(min_length=1, max_length=16_000_000)
    task: JournalImageTask = "describe"
    prompt: str = Field(default="", max_length=4000)
    file_name: str = Field(default="", max_length=255)


class JournalMemoryAskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4_000)
    limit: int = Field(default=8, ge=1, le=12)
    cloud: bool = False


class JournalMemorySummaryRequest(BaseModel):
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    cloud: bool = False


class JournalStyleCaptureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=8, max_length=2_000)


class JournalEditorPlanRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot: dict = Field(default_factory=dict)
    command: str = Field(min_length=1, max_length=2_000)


class JournalEntryEditRequest(BaseModel):
    body: str = Field(default="", max_length=100_000)
    tags: list[str] = Field(default_factory=list, max_length=20)
    expected_revision: str = Field(default="", max_length=128)

    @field_validator("tags")
    @classmethod
    def normalize_tags(cls, values: list[str]) -> list[str]:
        normalized = []
        for value in values:
            tag = " ".join(str(value).strip().lstrip("#").split())
            if tag and tag not in normalized:
                normalized.append(tag[:40])
        return normalized


class JournalEntryFlagsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    favorite: bool
    pinned: bool
    archived: bool
    expected_revision: str = Field(default="", max_length=128)


class JournalAttachmentTextRequest(BaseModel):
    text: str = Field(default="", max_length=200_000)
    source: str = Field(default="", max_length=40)


class JournalEntryPrivacyRequest(BaseModel):
    is_private: bool
    expected_revision: str = Field(default="", max_length=128)


class JournalActionsRequest(BaseModel):
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    cloud: bool = False


class JournalCounselRequest(BaseModel):
    messages: list[CounselMessage] = Field(default_factory=list, max_length=30)
    cloud: bool = False


class JournalReviewSpeechRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1_000)


class JournalAlbumRequest(BaseModel):
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    title: str = Field(default="", max_length=80)
    entry_ids: list[str] = Field(default_factory=list, max_length=500)


class JournalAgentStepRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    messages: list[dict] = Field(min_length=1, max_length=40)
    max_tokens: int = Field(default=1_600, ge=128, le=4_000)


class JournalUploadInitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    upload_key: str = Field(min_length=1, max_length=500)
    file_name: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1, max_length=120)
    byte_size: int = Field(gt=0)
    sha256: str = Field(pattern=r"^[0-9a-fA-F]{64}$")


class JournalChunkedEntryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    metadata: JournalEntryRequest
    upload_ids: list[str] = Field(min_length=1, max_length=MAX_ATTACHMENTS)


class JournalAttachmentBindRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
    )

    upload_ids: list[str] = Field(
        min_length=1,
        max_length=MAX_ATTACHMENTS,
    )
    client_attachment_ids: list[str] = Field(
        default_factory=list,
        max_length=MAX_ATTACHMENTS,
    )


def create_journal_router(
    *,
    service: JournalService,
    store: JournalStore,
    lan_token: str,
    transcriber: Callable[[bytes], str] | None = None,
    image_ai: JournalImageAiService | None = None,
    memory_ai: JournalMemoryService | None = None,
    action_assistant: JournalActionAssistant | None = None,
    counselor: JournalCounselor | None = None,
    review_tts: JournalReviewTtsCache | None = None,
    album_service: JournalAlbumService | None = None,
    style_capture: JournalStyleCaptureService | None = None,
    editor_director: JournalEditorDirector | None = None,
    agent_step_service: JournalAgentStepService | None = None,
    events: JournalEventHub | None = None,
    zontes_client_factory: (
        Callable[[str, str], ZontesClient] | None
    ) = None,
) -> APIRouter:
    event_hub = events or JournalEventHub()
    router = APIRouter(prefix="/v1/journal")
    http_auth = [Depends(require_token)]
    create_zontes_client = zontes_client_factory or ZontesClient
    upload_store = (
        JournalUploadStore(service.media.root / ".upload-sessions")
        if service is not None and getattr(service, "media", None) is not None
        else None
    )

    def discard_upload(upload_id: str) -> None:
        if upload_store is None:
            return
        try:
            upload_store.discard(upload_id)
        except (JournalUploadError, OSError):
            pass

    def require_local(request: Request) -> None:
        host = request.client.host if request.client else ""
        if host not in {"127.0.0.1", "::1"}:
            raise HTTPException(status_code=404, detail="Not found")

    def publish_if_new(
        request: JournalEntryRequest,
        result: dict,
        was_written: bool,
    ) -> None:
        if result.get("status") != "written" or was_written:
            return
        event_hub.publish(
            {
                "type": "entry_written",
                "sequence": int(result["sequence"]),
                "entry": result,
            }
        )

    @router.get("/capabilities", dependencies=http_auth)
    def journal_capabilities() -> dict:
        return {
            "max_attachments": MAX_ATTACHMENTS,
            "max_image_bytes": MAX_IMAGE_ATTACHMENT_BYTES,
            "max_file_bytes": MAX_FILE_ATTACHMENT_BYTES,
            "max_video_bytes": MAX_VIDEO_ATTACHMENT_BYTES,
            "max_aggregate_bytes": MAX_AGGREGATE_ATTACHMENT_BYTES,
            "multipart_max_attachment_bytes": MAX_MULTIPART_ATTACHMENT_BYTES,
            "multipart_max_aggregate_bytes": MAX_MULTIPART_AGGREGATE_BYTES,
            "chunk_upload": True,
            "chunk_size_bytes": MAX_CHUNK_BYTES,
            "attachment_bind": True,
        }

    @router.post(
        "/entries",
        status_code=201,
        dependencies=http_auth,
    )
    def submit_entry(request: JournalEntryRequest) -> dict:
        existing = store.get_entry_by_client_id(
            request.client_entry_id
        )
        was_written = bool(
            existing and existing.get("status") == "written"
        )
        result = service.submit(
            client_entry_id=request.client_entry_id,
            source_device=request.source_device,
            source_name=request.source_name,
            kind=request.kind,
            body=request.body,
            transcript=request.transcript,
            tags=request.tags,
            is_private=request.is_private,
            created_at=request.created_at,
            attachments=[],
        )
        if result.get("status") == "failed":
            raise HTTPException(
                status_code=409,
                detail=result,
            )
        publish_if_new(request, result, was_written)
        return result

    @router.patch(
        "/entries/{entry_id}",
        dependencies=http_auth,
    )
    def edit_entry(
        entry_id: str,
        request: JournalEntryEditRequest,
    ) -> dict:
        try:
            updated = service.edit_entry(
                entry_id,
                body=request.body,
                tags=request.tags,
                expected_revision=request.expected_revision,
            )
        except ValueError as exc:
            detail = str(exc)
            status = (
                409
                if detail in {
                    "entry_revision_conflict",
                    "external_file_conflict",
                }
                else 422
            )
            raise HTTPException(status_code=status, detail=detail) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="Journal entry not found")
        event_hub.publish(
            {
                "type": "entry_updated",
                "entry": updated,
                "sequence": int(updated["sequence"]),
            }
        )
        return updated

    @router.patch(
        "/entries/{entry_id}/privacy",
        dependencies=http_auth,
    )
    def update_entry_privacy(
        entry_id: str,
        request: JournalEntryPrivacyRequest,
    ) -> dict:
        try:
            updated = service.update_entry_privacy(
                entry_id,
                is_private=request.is_private,
                expected_revision=request.expected_revision,
            )
        except ValueError as exc:
            detail = str(exc)
            status = (
                409
                if detail in {
                    "entry_revision_conflict",
                    "external_file_conflict",
                }
                else 422
            )
            raise HTTPException(status_code=status, detail=detail) from exc
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        event_hub.publish(
            {
                "type": "entry_updated",
                "entry": updated,
                "sequence": int(updated["sequence"]),
            }
        )
        return updated

    @router.post(
        "/entries/{entry_id}/location",
        dependencies=http_auth,
    )
    def update_entry_location(
        entry_id: str,
        request: JournalEntryLocationRequest,
    ) -> dict:
        try:
            updated = service.update_entry_location(
                entry_id,
                {
                    "place_name": request.place_name,
                    "place_country": request.country,
                    "place_region": request.region,
                    "place_city": request.city,
                    "place_address": request.address,
                    "place_latitude": request.latitude,
                    "place_longitude": request.longitude,
                    "place_source": request.source,
                },
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        event_hub.publish(
            {
                "type": "entry_updated",
                "entry": updated,
                "sequence": int(updated["sequence"]),
            }
        )
        return updated

    @router.patch(
        "/entries/{entry_id}/flags",
        dependencies=http_auth,
    )
    def update_entry_flags(
        entry_id: str,
        request: JournalEntryFlagsRequest,
    ) -> dict:
        try:
            updated = service.update_entry_flags(
                entry_id,
                is_favorite=request.favorite,
                is_pinned=request.pinned,
                is_archived=request.archived,
                expected_revision=request.expected_revision,
            )
        except ValueError as exc:
            status = (
                409
                if str(exc) in {
                    "entry_revision_conflict",
                    "external_file_conflict",
                }
                else 422
            )
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        event_hub.publish(
            {
                "type": "entry_updated",
                "entry": updated,
                "sequence": int(updated["sequence"]),
            }
        )
        return updated

    @router.delete(
        "/entries/{entry_id}/location",
        dependencies=http_auth,
    )
    def clear_entry_location(entry_id: str) -> dict:
        updated = service.clear_entry_location(entry_id)
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        event_hub.publish(
            {
                "type": "entry_updated",
                "entry": updated,
                "sequence": int(updated["sequence"]),
            }
        )
        return updated

    @router.post(
        "/entries/{entry_id}/route",
        status_code=201,
        dependencies=http_auth,
    )
    def import_entry_route(
        entry_id: str,
        request: JournalRouteImportRequest,
    ) -> dict:
        try:
            if request.route_base64:
                payload = base64.b64decode(
                    request.route_base64,
                    validate=True,
                )
            else:
                payload = request.gpx_text.encode("utf-8")
            if not payload:
                raise ValueError("Route file is empty")
            route = service.import_route(
                entry_id,
                payload,
                file_name=request.file_name,
                source_ref=request.source_ref,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if route is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        entry = store.get_entry(entry_id)
        if entry is not None:
            event_hub.publish(
                {
                    "type": "entry_updated",
                    "entry": entry,
                    "sequence": int(entry["sequence"]),
                }
            )
        return route

    @router.get(
        "/entries/{entry_id}/route",
        dependencies=http_auth,
    )
    def get_entry_route(entry_id: str) -> dict:
        route = service.get_entry_route(entry_id)
        if route is None:
            raise HTTPException(status_code=404, detail="Route not found")
        return route

    @router.post(
        "/entries/{entry_id}/route/zontes",
        status_code=201,
        dependencies=http_auth,
    )
    def import_entry_zontes_route(
        entry_id: str,
        request: JournalZontesRouteRequest,
    ) -> dict:
        if store.get_entry(entry_id) is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        try:
            with create_zontes_client(
                request.usercode,
                request.credential.get_secret_value(),
            ) as client:
                zontes_route = client.fetch_route(request.ride_date)
        except ZontesRideNotFound as exc:
            raise HTTPException(
                status_code=404,
                detail=str(exc),
            ) from exc
        except ZontesClientError as exc:
            raise HTTPException(
                status_code=502,
                detail=str(exc),
            ) from exc
        route = service.import_zontes_route(
            entry_id,
            zontes_route.route,
            ride_date=zontes_route.ride_date,
        )
        if route is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        entry = store.get_entry(entry_id)
        if entry is not None:
            event_hub.publish(
                {
                    "type": "entry_updated",
                    "entry": entry,
                    "sequence": int(entry["sequence"]),
                }
            )
        return route

    @router.delete(
        "/entries/{entry_id}/route",
        dependencies=http_auth,
    )
    def delete_entry_route(entry_id: str) -> dict:
        entry = service.delete_entry_route(entry_id)
        if entry is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        event_hub.publish(
            {
                "type": "entry_updated",
                "entry": entry,
                "sequence": int(entry["sequence"]),
            }
        )
        return {"deleted": True, "entry": entry}

    @router.get("/places", dependencies=http_auth)
    def journal_places(
        start_date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"),
        end_date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"),
    ) -> dict:
        if end_date < start_date:
            raise HTTPException(
                status_code=422,
                detail="End date must not precede start date",
            )
        grouped: dict[str, dict] = {}
        for entry in store.list_entries():
            local_date = str(entry.get("local_date") or "")
            name = str(entry.get("place_name") or "").strip()
            if (
                not name
                or local_date < start_date
                or local_date > end_date
            ):
                continue
            key = "|".join(
                (
                    name,
                    str(entry.get("place_city") or ""),
                    str(entry.get("place_latitude") or ""),
                    str(entry.get("place_longitude") or ""),
                )
            )
            group = grouped.setdefault(
                key,
                {
                    "name": name,
                    "country": str(
                        entry.get("place_country") or ""
                    ),
                    "region": str(entry.get("place_region") or ""),
                    "city": str(entry.get("place_city") or ""),
                    "address": str(entry.get("place_address") or ""),
                    "latitude": entry.get("place_latitude"),
                    "longitude": entry.get("place_longitude"),
                    "source": str(entry.get("place_source") or ""),
                    "entries": [],
                },
            )
            group["entries"].append(
                {
                    "id": entry["id"],
                    "local_date": local_date,
                    "body": str(entry.get("body") or ""),
                    "transcript": str(
                        entry.get("transcript") or ""
                    ),
                }
            )
        groups = sorted(
            grouped.values(),
            key=lambda group: (
                -len(group["entries"]),
                group["name"],
            ),
        )
        for group in groups:
            group["count"] = len(group["entries"])
        return {
            "start_date": start_date,
            "end_date": end_date,
            "group_count": len(groups),
            "groups": groups,
        }

    @router.post("/image-ai", dependencies=http_auth)
    def analyze_image(request: JournalImageAiRequest) -> dict:
        if image_ai is None:
            raise HTTPException(
                status_code=503,
                detail="Image AI is not configured",
            )
        try:
            return image_ai.analyze(
                image_data_url=request.image_data_url,
                task=request.task,
                prompt=request.prompt,
                file_name=request.file_name,
            )
        except JournalImageAiError as exc:
            raise HTTPException(
                status_code=503,
                detail=str(exc),
            ) from exc

    @router.post(
        "/entries/multipart",
        status_code=201,
        dependencies=http_auth,
    )
    def submit_multipart_entry(
        metadata: str = Form(...),
        files: list[UploadFile] = File(default=[]),
    ) -> dict:
        try:
            request = JournalEntryRequest.model_validate_json(metadata)
        except Exception as exc:
            raise HTTPException(
                status_code=422,
                detail="Invalid journal metadata",
            ) from exc
        if len(files) > MAX_ATTACHMENTS:
            raise HTTPException(
                status_code=413,
                detail="Too many attachments",
            )
        attachments = []
        aggregate_size = 0
        for upload in files:
            declared_size = int(getattr(upload, "size", 0) or 0)
            if declared_size > MAX_MULTIPART_ATTACHMENT_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="attachment_too_large",
                )
            payload = upload.file.read()
            aggregate_size += len(payload)
            if (
                aggregate_size > MAX_MULTIPART_AGGREGATE_BYTES or
                len(payload) > MAX_MULTIPART_ATTACHMENT_BYTES
            ):
                raise HTTPException(
                    status_code=413,
                    detail="Attachments are too large",
                )
            attachments.append(
                {
                    "file_name": upload.filename or "attachment",
                    "mime_type": (
                        upload.content_type
                        or "application/octet-stream"
                    ),
                    "payload": payload,
                }
            )
        existing = store.get_entry_by_client_id(
            request.client_entry_id
        )
        was_written = bool(
            existing and existing.get("status") == "written"
        )
        result = service.submit(
            client_entry_id=request.client_entry_id,
            source_device=request.source_device,
            source_name=request.source_name,
            kind=request.kind,
            body=request.body,
            transcript=request.transcript,
            tags=request.tags,
            created_at=request.created_at,
            attachments=attachments,
        )
        if result.get("status") == "failed":
            raise HTTPException(status_code=409, detail=result)
        publish_if_new(request, result, was_written)
        return result

    @router.post("/uploads", status_code=201, dependencies=http_auth)
    def create_upload(request: JournalUploadInitRequest) -> dict:
        mime = request.mime_type.casefold()
        if mime.startswith("image/"):
            limit = MAX_IMAGE_ATTACHMENT_BYTES
        elif mime.startswith("video/"):
            limit = MAX_VIDEO_ATTACHMENT_BYTES
        else:
            limit = MAX_FILE_ATTACHMENT_BYTES
        if request.byte_size > limit:
            raise HTTPException(
                status_code=413,
                detail="attachment_too_large",
            )
        try:
            session = upload_store.create(
                upload_key=request.upload_key,
                file_name=request.file_name,
                mime_type=request.mime_type,
                byte_size=request.byte_size,
                sha256=request.sha256,
            )
        except JournalUploadError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.code,
            ) from exc
        return upload_store.status(session.upload_id)

    @router.put("/uploads/{upload_id}/chunks", dependencies=http_auth)
    def write_upload_chunk(
        upload_id: str,
        payload: bytes = Body(...),
        offset: int = Query(ge=0),
    ) -> dict:
        if len(payload) > MAX_CHUNK_BYTES:
            raise HTTPException(
                status_code=413,
                detail="chunk_too_large",
            )
        if not payload:
            raise HTTPException(status_code=422, detail="empty_chunk")
        try:
            return upload_store.write_chunk(
                upload_id,
                offset,
                payload,
            )
        except JournalUploadError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.code,
            ) from exc

    @router.post("/uploads/{upload_id}/finish", dependencies=http_auth)
    def finish_upload(upload_id: str) -> dict:
        try:
            completed = upload_store.finish(upload_id)
        except JournalUploadError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.code,
            ) from exc
        completed.pop("path", None)
        completed["success"] = True
        return completed

    @router.post(
        "/entries/chunked",
        status_code=201,
        dependencies=http_auth,
    )
    def submit_chunked_entry(request: JournalChunkedEntryRequest) -> dict:
        staged = []
        aggregate_size = 0
        try:
            for upload_id in request.upload_ids:
                completed = upload_store.finish(upload_id)
                aggregate_size += int(completed["byte_size"])
                if aggregate_size > MAX_AGGREGATE_ATTACHMENT_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Attachments are too large",
                    )
                staged.append(completed)
        except JournalUploadError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.code,
            ) from exc
        entry_request = request.metadata
        existing = store.get_entry_by_client_id(
            entry_request.client_entry_id
        )
        was_written = bool(
            existing and existing.get("status") == "written"
        )
        result = service.submit(
            client_entry_id=entry_request.client_entry_id,
            source_device=entry_request.source_device,
            source_name=entry_request.source_name,
            kind=entry_request.kind,
            body=entry_request.body,
            transcript=entry_request.transcript,
            tags=entry_request.tags,
            is_private=entry_request.is_private,
            created_at=entry_request.created_at,
            attachments=[
                {
                    "file_name": item["file_name"],
                    "mime_type": item["mime_type"],
                    "sha256": item["sha256"],
                    "path": item["path"],
                }
                for item in staged
            ],
        )
        if result.get("status") == "failed":
            raise HTTPException(status_code=409, detail=result)
        for upload_id in request.upload_ids:
            discard_upload(upload_id)
        publish_if_new(entry_request, result, was_written)
        return result

    @router.post(
        "/entries/{entry_id}/attachments/bind",
        dependencies=http_auth,
    )
    def bind_entry_attachments(
        entry_id: str,
        request: JournalAttachmentBindRequest,
    ) -> dict:
        client_ids = (
            list(request.client_attachment_ids)
            if request.client_attachment_ids
            else ["" for _item in request.upload_ids]
        )
        if len(client_ids) != len(request.upload_ids):
            raise HTTPException(
                status_code=422,
                detail="invalid_attachment_aliases",
            )
        completed_by_id: dict[str, dict] = {}
        aggregate_size = 0
        staged = []
        try:
            for index, upload_id in enumerate(request.upload_ids):
                completed = completed_by_id.get(upload_id)
                if completed is None:
                    completed = upload_store.finish(upload_id)
                    aggregate_size += int(completed["byte_size"])
                    if aggregate_size > MAX_AGGREGATE_ATTACHMENT_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail="Attachments are too large",
                        )
                    completed_by_id[upload_id] = completed
                item = dict(completed)
                item["client_attachment_id"] = client_ids[index]
                staged.append(item)
        except JournalUploadError as exc:
            raise HTTPException(
                status_code=exc.status_code,
                detail=exc.code,
            ) from exc
        try:
            updated = service.bind_attachments(
                entry_id,
                attachments=staged,
                max_attachments=MAX_ATTACHMENTS,
                max_aggregate_bytes=MAX_AGGREGATE_ATTACHMENT_BYTES,
            )
        except ValueError as exc:
            detail = str(exc)
            status = (
                413
                if detail in {
                    "too_many_attachments",
                    "attachment_total_too_large",
                }
                else 409
                if detail in {
                    "entry_revision_conflict",
                    "entry_not_written",
                }
                else 422
            )
            raise HTTPException(status_code=status, detail=detail) from exc
        if updated is None:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        for upload_id in completed_by_id:
            discard_upload(upload_id)
        event_hub.publish(
            {
                "type": "entry_updated",
                "entry": updated,
                "sequence": int(updated["sequence"]),
            }
        )
        return updated

    @router.post("/transcribe", dependencies=http_auth)
    def transcribe_voice(audio: UploadFile = File(...)) -> dict:
        if transcriber is None:
            raise HTTPException(
                status_code=503,
                detail="Voice transcription is unavailable",
            )
        payload = audio.file.read()
        if not payload:
            raise HTTPException(status_code=422, detail="Empty audio")
        if len(payload) > 25 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="Audio is too large")
        try:
            text = str(transcriber(payload) or "").strip()
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Voice transcription failed",
            ) from exc
        if not text:
            raise HTTPException(
                status_code=422,
                detail="No speech was recognized",
            )
        return {"success": True, "text": text}

    @router.get("/mood-words", dependencies=http_auth)
    def get_mood_words() -> dict:
        path = service.markdown.root.parent / "心情词.md"
        exists = path.is_file()
        content = (
            path.read_text(encoding="utf-8")
            if exists
            else "# 自定义心情词\n\n"
        )
        return {
            "ok": True,
            "content": content,
            "path": str(path),
            "exists": exists,
        }

    @router.post("/mood-words", dependencies=http_auth)
    def save_mood_words(request: JournalMoodWordsRequest) -> dict:
        path = service.markdown.root.parent / "心情词.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        content = request.content.replace("\r\n", "\n")
        temporary = path.with_name(f".{path.name}.tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        return {
            "ok": True,
            "path": str(path),
            "updated_at": path.stat().st_mtime,
        }

    @router.get("/entries", dependencies=http_auth)
    def list_entries(
        date: str | None = Query(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
        after_sequence: int = Query(default=0, ge=0),
        q: str = Query(default="", max_length=200),
        include_private: bool = Query(default=True),
    ) -> dict:
        search_query = q if isinstance(q, str) else ""
        items = store.list_entries(
            date=date,
            after_sequence=after_sequence,
            query=search_query,
            limit=200 if search_query.strip() else None,
            include_private=include_private is not False,
        )
        return {
            "items": items,
            "next_sequence": max(
                (int(item["sequence"]) for item in items),
                default=after_sequence,
            ),
        }

    @router.get("/calendar", dependencies=http_auth)
    def journal_calendar() -> dict:
        dates = store.list_date_counts()
        routes = []
        for entry in store.list_entries():
            route = entry.get("route")
            if not isinstance(route, dict):
                continue
            routes.append(
                {
                    "entry_id": entry["id"],
                    "local_date": entry["local_date"],
                    "source": route.get("source") or "",
                    "source_ref": route.get("source_ref") or "",
                    "coordinate_system": route.get("coordinate_system")
                    or "",
                    "distance_m": route.get("distance_m") or 0,
                    "duration_s": route.get("duration_s") or 0,
                    "point_count": route.get("point_count") or 0,
                }
            )
        return {
            "dates": dates,
            "entry_count": sum(item["count"] for item in dates),
            "routes": routes,
        }

    @router.get("/health", dependencies=http_auth)
    def journal_storage_health() -> dict:
        return service.storage_health()

    @router.post("/style-capture", dependencies=http_auth)
    def capture_style(request: JournalStyleCaptureRequest) -> dict:
        if style_capture is None:
            raise HTTPException(
                status_code=503,
                detail="Style capture is unavailable",
            )
        try:
            return style_capture.capture(request.url)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(
                status_code=502,
                detail="Could not read this public article.",
            ) from exc

    @router.post("/editor/plan", dependencies=http_auth)
    def plan_editor_change(
        request: JournalEditorPlanRequest,
    ) -> dict:
        if editor_director is None:
            raise HTTPException(
                status_code=503,
                detail="AI editor planning is unavailable",
            )
        try:
            return editor_director.plan(
                request.snapshot,
                request.command,
            )
        except JournalEditorDirectorError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/agent/step", dependencies=http_auth)
    def agent_step(request: JournalAgentStepRequest) -> dict:
        if agent_step_service is None:
            raise HTTPException(
                status_code=503,
                detail="Ying agent is unavailable",
            )
        try:
            return agent_step_service.step(request.messages)
        except JournalAgentRequestError as exc:
            raise HTTPException(
                status_code=422,
                detail=str(exc),
            ) from exc
        except JournalAgentUnavailable as exc:
            raise HTTPException(
                status_code=503,
                detail=str(exc),
            ) from exc
        except JournalAgentError as exc:
            raise HTTPException(
                status_code=502,
                detail=str(exc),
            ) from exc

    @router.get("/memory/search", dependencies=http_auth)
    def memory_search(
        q: str = Query(min_length=1, max_length=500),
        limit: int = Query(default=20, ge=1, le=50),
        cloud: bool = Query(default=False),
    ) -> dict:
        if memory_ai is None:
            raise HTTPException(
                status_code=503,
                detail="Journal memory is unavailable",
            )
        try:
            return memory_ai.search(
                q,
                limit=limit,
                allow_cloud=cloud,
            )
        except JournalMemoryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/memory/ask", dependencies=http_auth)
    def memory_ask(request: JournalMemoryAskRequest) -> dict:
        if memory_ai is None:
            raise HTTPException(
                status_code=503,
                detail="Journal memory is unavailable",
            )
        try:
            return memory_ai.ask(
                request.question,
                limit=request.limit,
                allow_cloud=request.cloud,
            )
        except JournalMemoryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/memory/summary", dependencies=http_auth)
    def memory_summary(
        request: JournalMemorySummaryRequest,
    ) -> dict:
        if memory_ai is None:
            raise HTTPException(
                status_code=503,
                detail="Journal memory is unavailable",
            )
        try:
            return memory_ai.summary(
                request.start_date,
                request.end_date,
                allow_cloud=request.cloud,
            )
        except JournalMemoryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/memory/review", dependencies=http_auth)
    def memory_review(
        request: JournalMemorySummaryRequest,
    ) -> dict:
        if memory_ai is None:
            raise HTTPException(
                status_code=503,
                detail="Journal memory is unavailable",
            )
        try:
            return memory_ai.review(
                request.start_date,
                request.end_date,
                allow_cloud=request.cloud,
            )
        except JournalMemoryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/memory/entities", dependencies=http_auth)
    def memory_entities(
        cloud: bool = Query(default=False),
    ) -> dict:
        if memory_ai is None:
            raise HTTPException(
                status_code=503,
                detail="Journal memory is unavailable",
            )
        try:
            return memory_ai.entity_index(allow_cloud=cloud)
        except JournalMemoryError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/insights/entry", dependencies=http_auth)
    def entry_insight(request: JournalEntryInsightRequest) -> dict:
        if memory_ai is None or action_assistant is None:
            raise HTTPException(
                status_code=503,
                detail="Journal insight is unavailable",
            )
        try:
            result = memory_ai.entry_insight(
                request.entry_id,
                allow_cloud=request.cloud,
            )
            actions = action_assistant.extract_entry(
                request.entry_id,
                allow_cloud=request.cloud,
            )
        except (JournalMemoryError, JournalAssistantError) as exc:
            status = 404 if str(exc) == "entry_not_found" else 422
            raise HTTPException(status_code=status, detail=str(exc)) from exc
        result["actions"] = actions.get("items") or []
        result["action_mode"] = actions.get("mode") or "local"
        return result

    @router.post("/assistant/actions", dependencies=http_auth)
    def assistant_actions(
        request: JournalActionsRequest,
    ) -> dict:
        if action_assistant is None:
            raise HTTPException(
                status_code=503,
                detail="Journal action assistant is unavailable",
            )
        try:
            return action_assistant.extract(
                start_date=request.start_date,
                end_date=request.end_date,
                allow_cloud=request.cloud,
            )
        except JournalAssistantError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/assistant/counsel", dependencies=http_auth)
    def assistant_counsel(request: JournalCounselRequest) -> dict:
        if counselor is None:
            raise HTTPException(
                status_code=503,
                detail="Journal counselor is unavailable",
            )
        return counselor.respond(
            request.messages,
            allow_cloud=request.cloud,
        )

    @router.post("/review/tts", dependencies=http_auth)
    def review_speech(request: JournalReviewSpeechRequest) -> dict:
        if review_tts is None:
            raise HTTPException(
                status_code=503,
                detail="Review speech is unavailable",
            )
        try:
            audio_url = review_tts.get_or_create(request.text)
        except JournalReviewTtsError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {
            "audio_url": audio_url,
            "provider": "doubao",
        }

    @router.post("/albums", dependencies=http_auth, status_code=201)
    def create_album(request: JournalAlbumRequest) -> dict:
        if album_service is None:
            raise HTTPException(
                status_code=503,
                detail="Journal albums are unavailable",
            )
        try:
            result = album_service.create(
                request.start_date,
                request.end_date,
                request.title,
                request.entry_ids,
            )
        except JournalAlbumError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        file_name = str(result["file_name"])
        return {
            **result,
            "download_url": f"/v1/journal/albums/{file_name}",
        }

    @router.get("/lunar.js", include_in_schema=False)
    def journal_lunar_script():
        target = Path(__file__).resolve().with_name("static") / "lunar.js"
        if not target.is_file():
            raise HTTPException(status_code=404, detail="Lunar script not found")
        return FileResponse(
            target,
            media_type="text/javascript; charset=utf-8",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @router.get("/desktop-rules.js", include_in_schema=False)
    def journal_desktop_rules_script():
        target = (
            Path(__file__).resolve().with_name("static")
            / "journal_desktop_rules.js"
        )
        if not target.is_file():
            raise HTTPException(
                status_code=404,
                detail="Desktop rules script not found",
            )
        return FileResponse(
            target,
            media_type="text/javascript; charset=utf-8",
            headers={"Cache-Control": "public, max-age=86400"},
        )

    @router.get("/albums/{file_name}", dependencies=http_auth)
    def download_album(file_name: str):
        if album_service is None or not re.fullmatch(
            r"[a-z0-9._-]+\.html",
            file_name,
        ):
            raise HTTPException(status_code=404, detail="Album not found")
        target = (album_service.output_dir / file_name).resolve()
        output = album_service.output_dir.resolve()
        if output not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="Album not found")
        return FileResponse(
            target,
            media_type="text/html; charset=utf-8",
            filename=file_name,
        )

    @router.post("/albums/{file_name}/open", dependencies=http_auth)
    def open_album(file_name: str, request: Request) -> dict:
        require_local(request)
        if album_service is None or not re.fullmatch(
            r"[a-z0-9._-]+\.html",
            file_name,
        ):
            raise HTTPException(status_code=404, detail="Album not found")
        target = (album_service.output_dir / file_name).resolve()
        output = album_service.output_dir.resolve()
        if output not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="Album not found")
        try:
            if os.name != "nt":
                raise OSError("Album opening is supported on Windows only")
            os.startfile(str(target))
        except OSError as exc:
            raise HTTPException(
                status_code=409,
                detail="Album could not be opened",
            ) from exc
        return {"success": True, "path": str(target)}

    @router.get("/backup", dependencies=http_auth)
    def journal_backup():
        temporary = tempfile.NamedTemporaryFile(
            prefix="xiaoying-journal-",
            suffix=".zip",
            delete=False,
        )
        temporary.close()
        target = Path(temporary.name)
        result = JournalBackupArchive(
            service.markdown.root.parent
        ).create(target)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        return FileResponse(
            result["path"],
            media_type="application/zip",
            filename=f"xiaoying-journal-backup-{stamp}.zip",
            background=BackgroundTask(target.unlink, missing_ok=True),
        )

    @router.post("/backup/encrypted", dependencies=http_auth)
    def journal_encrypted_backup(
        request: JournalEncryptedBackupRequest,
    ):
        plain = tempfile.NamedTemporaryFile(
            prefix="xiaoying-journal-",
            suffix=".zip",
            delete=False,
        )
        plain.close()
        encrypted = tempfile.NamedTemporaryFile(
            prefix="xiaoying-journal-",
            suffix=".xyjb",
            delete=False,
        )
        encrypted.close()
        plain_path = Path(plain.name)
        encrypted_path = Path(encrypted.name)
        try:
            JournalBackupArchive(
                service.markdown.root.parent
            ).create(plain_path)
            result = JournalBackupCipher.encrypt(
                plain_path,
                encrypted_path,
                request.password or lan_token,
            )
        except Exception:
            plain_path.unlink(missing_ok=True)
            encrypted_path.unlink(missing_ok=True)
            raise
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")

        def cleanup_backup_files() -> None:
            plain_path.unlink(missing_ok=True)
            encrypted_path.unlink(missing_ok=True)

        return FileResponse(
            result["path"],
            media_type="application/octet-stream",
            filename=f"xiaoying-journal-backup-{stamp}.xyjb",
            background=BackgroundTask(cleanup_backup_files),
        )

    @router.post("/backup/verify", dependencies=http_auth)
    def journal_backup_verify(
        backup: UploadFile = File(...),
        password: str = Form(default="", max_length=1024),
    ) -> dict:
        temporary = tempfile.NamedTemporaryFile(
            prefix="xiaoying-verify-",
            suffix=".backup",
            delete=False,
        )
        target = Path(temporary.name)
        total = 0
        try:
            while chunk := backup.file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_BACKUP_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Backup archive is too large",
                    )
                temporary.write(chunk)
            temporary.close()
            try:
                return JournalBackupArchive(
                    service.markdown.root.parent
                ).verify(
                    target,
                    password=password or lan_token,
                )
            except JournalBackupError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=str(exc),
                ) from exc
        finally:
            temporary.close()
            target.unlink(missing_ok=True)

    @router.post("/backup/restore", dependencies=http_auth)
    def journal_backup_restore(
        backup: UploadFile = File(...),
        password: str = Form(default="", max_length=1024),
    ) -> dict:
        temporary = tempfile.NamedTemporaryFile(
            prefix="xiaoying-restore-",
            suffix=".zip",
            delete=False,
        )
        target = Path(temporary.name)
        total = 0
        try:
            while chunk := backup.file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_BACKUP_BYTES:
                    raise HTTPException(
                        status_code=413,
                        detail="Backup archive is too large",
                    )
                temporary.write(chunk)
            temporary.close()
            try:
                archive_path = target
                decrypted_path = None
                with target.open("rb") as input_file:
                    magic = input_file.read(len(ENCRYPTED_BACKUP_MAGIC))
                if magic == ENCRYPTED_BACKUP_MAGIC:
                    backup_password = password or lan_token
                    if not backup_password:
                        raise JournalBackupError("加密备份需要密码")
                    decrypted = tempfile.NamedTemporaryFile(
                        prefix="xiaoying-decrypted-",
                        suffix=".zip",
                        delete=False,
                    )
                    decrypted.close()
                    decrypted_path = Path(decrypted.name)
                    JournalBackupCipher.decrypt(
                        target,
                        decrypted_path,
                        backup_password,
                    )
                    archive_path = decrypted_path
                return JournalBackupArchive(
                    service.markdown.root.parent
                ).restore(archive_path, service)
            except JournalBackupError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=str(exc),
                ) from exc
            finally:
                if 'decrypted_path' in locals() and decrypted_path:
                    decrypted_path.unlink(missing_ok=True)
        finally:
            temporary.close()
            target.unlink(missing_ok=True)

    @router.delete(
        "/entries/{entry_id}",
        dependencies=http_auth,
    )
    def delete_entry(entry_id: str) -> dict:
        try:
            deleted = service.delete_entry(entry_id)
        except Exception as exc:
            raise HTTPException(
                status_code=409,
                detail="Journal entry could not be deleted",
            ) from exc
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail="Journal entry not found",
            )
        event_hub.publish(
            {
                "type": "entry_deleted",
                "entry_id": entry_id,
            }
        )
        return {"success": True, "entry_id": entry_id}

    @router.delete(
        "/entries/{entry_id}/attachments/{attachment_id}",
        dependencies=http_auth,
    )
    def delete_entry_attachment(
        entry_id: str,
        attachment_id: str,
    ) -> dict:
        try:
            entry = service.delete_attachment(entry_id, attachment_id)
        except Exception as exc:
            raise HTTPException(
                status_code=409,
                detail="Journal attachment could not be deleted",
            ) from exc
        if entry is None:
            raise HTTPException(
                status_code=404,
                detail="Journal attachment not found",
            )
        event_hub.publish(
            {
                "type": "entry_written",
                "sequence": int(entry["sequence"]),
                "entry": entry,
            }
        )
        return entry

    @router.put(
        "/entries/{entry_id}/attachments/{attachment_id}/text",
        dependencies=http_auth,
    )
    def update_attachment_text(
        entry_id: str,
        attachment_id: str,
        request: JournalAttachmentTextRequest,
    ) -> dict:
        attachment = store.set_attachment_text(
            entry_id,
            attachment_id,
            text=request.text,
            source=request.source,
        )
        if attachment is None:
            raise HTTPException(
                status_code=404,
                detail="Journal attachment not found",
            )
        entry = store.get_entry(entry_id)
        if entry is not None:
            event_hub.publish(
                {
                    "type": "entry_updated",
                    "entry": entry,
                    "sequence": int(entry["sequence"]),
                }
            )
        return attachment

    @router.get("/recycle", dependencies=http_auth)
    def list_recycle_bin(
        include_private: bool = Query(default=True),
    ) -> dict:
        items = store.list_deleted_entries(
            include_private=include_private is not False,
        )
        return {
            "items": items,
            "count": len(items),
        }

    @router.post(
        "/entries/{entry_id}/restore",
        dependencies=http_auth,
    )
    def restore_entry(entry_id: str) -> dict:
        try:
            restored = service.restore_entry(entry_id)
        except Exception as exc:
            raise HTTPException(
                status_code=409,
                detail="Journal entry could not be restored",
            ) from exc
        if restored is None:
            raise HTTPException(
                status_code=404,
                detail="Deleted journal entry not found",
            )
        event_hub.publish(
            {
                "type": "entry_written",
                "sequence": int(restored["sequence"]),
                "entry": restored,
            }
        )
        return restored

    @router.delete(
        "/recycle/{entry_id}",
        dependencies=http_auth,
    )
    def permanently_delete_entry(entry_id: str) -> dict:
        try:
            deleted = service.permanently_delete_entry(entry_id)
        except Exception as exc:
            raise HTTPException(
                status_code=409,
                detail="Journal entry could not be permanently deleted",
            ) from exc
        if not deleted:
            raise HTTPException(
                status_code=404,
                detail="Deleted journal entry not found",
            )
        return {"success": True, "entry_id": entry_id}

    @router.get(
        "/attachments/{attachment_id}",
        dependencies=http_auth,
    )
    def get_attachment(attachment_id: str):
        attachment = store.get_attachment(attachment_id)
        if attachment is None:
            raise HTTPException(status_code=404, detail="Attachment not found")
        target = (
            service.media.root / attachment["storage_path"]
        ).resolve()
        if service.media.root.resolve() not in target.parents:
            raise HTTPException(status_code=404, detail="Attachment not found")
        return FileResponse(
            target,
            media_type=attachment["mime_type"],
            filename=attachment["file_name"],
        )

    @router.post(
        "/attachments/{attachment_id}/transcribe",
        dependencies=http_auth,
    )
    def transcribe_attachment(attachment_id: str) -> dict:
        attachment = store.get_attachment(attachment_id)
        if attachment is None:
            raise HTTPException(status_code=404, detail="Attachment not found")
        if not str(attachment.get("mime_type") or "").startswith("audio/"):
            raise HTTPException(
                status_code=422,
                detail="Attachment is not audio",
            )
        if transcriber is None:
            raise HTTPException(
                status_code=503,
                detail="Voice transcription is unavailable",
            )
        target = (
            service.media.root / attachment["storage_path"]
        ).resolve()
        if (
            service.media.root.resolve() not in target.parents
            or not target.is_file()
        ):
            raise HTTPException(status_code=404, detail="Attachment not found")
        payload = target.read_bytes()
        if not payload:
            raise HTTPException(status_code=422, detail="Empty audio")
        try:
            text = str(transcriber(payload) or "").strip()
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Voice transcription failed",
            ) from exc
        if not text:
            raise HTTPException(
                status_code=422,
                detail="No speech was recognized",
            )
        return {"success": True, "text": text}

    @router.get(
        "/attachments/{attachment_id}/thumbnail",
        dependencies=http_auth,
    )
    def get_attachment_thumbnail(attachment_id: str):
        attachment = store.get_attachment(attachment_id)
        if attachment is None or not attachment.get("thumbnail_path"):
            raise HTTPException(status_code=404, detail="Thumbnail not found")
        target = (
            service.media.root / attachment["thumbnail_path"]
        ).resolve()
        if service.media.root.resolve() not in target.parents:
            raise HTTPException(status_code=404, detail="Thumbnail not found")
        return FileResponse(target, media_type="image/jpeg")

    @router.get(
        "/app-icon.png",
        include_in_schema=False,
    )
    def journal_app_icon():
        path = service.markdown.root.parent / "品牌" / "xiaoying-icon.png"
        if not path.is_file():
            raise HTTPException(status_code=404, detail="Icon not found")
        return FileResponse(path, media_type="image/png")

    @router.get(
        "/view",
        response_class=HTMLResponse,
        include_in_schema=False,
    )
    def journal_view(request: Request):
        require_local(request)
        return HTMLResponse(
            render_journal_dashboard(lan_token),
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate",
                "Pragma": "no-cache",
            },
        )

    @router.post(
        "/view/open-editor",
        include_in_schema=False,
    )
    def open_journal_editor(request: Request):
        require_local(request)
        vault_root = service.markdown.root.parent
        if sys.platform == "win32":
            command = ["explorer.exe", str(vault_root)]
        elif sys.platform == "darwin":
            command = ["open", str(vault_root)]
        else:
            command = ["xdg-open", str(vault_root)]
        flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        subprocess.Popen(
            command,
            cwd=str(vault_root),
            creationflags=flags,
        )
        return {"success": True}

    @router.websocket("/stream")
    async def stream_events(websocket: WebSocket) -> None:
        authorization = websocket.headers.get("authorization", "")
        candidate = authorization.removeprefix("Bearer ").strip()
        if (
            not authorization.startswith("Bearer ")
            or not candidate
            or not token_is_valid(websocket.app, candidate)
        ):
            await websocket.close(code=1008)
            return
        await websocket.accept()
        subscriber = event_hub.subscribe(asyncio.get_running_loop())
        try:
            while True:
                try:
                    event = await asyncio.wait_for(
                        subscriber.get(),
                        timeout=20,
                    )
                    await websocket.send_json(event)
                except TimeoutError:
                    await websocket.send_json({"type": "ping"})
        except (WebSocketDisconnect, OSError, RuntimeError):
            pass
        finally:
            event_hub.unsubscribe(subscriber)

    return router
