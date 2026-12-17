from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sqlite3

from app.journal_editor import resolve_attachment_tokens
from app.journal_markdown import JournalMarkdownWriter
from app.journal_media import JournalMediaStore
from app.journal_route import ParsedRoute, parse_route_file
from app.journal_store import JournalStore


SHANGHAI = timezone(timedelta(hours=8))
MAX_TEXT_CHARS = 100_000


class JournalService:
    def __init__(
        self,
        *,
        store: JournalStore,
        media: JournalMediaStore,
        markdown: JournalMarkdownWriter,
    ) -> None:
        self.store = store
        self.media = media
        self.markdown = markdown

    def submit(
        self,
        *,
        client_entry_id: str,
        source_device: str,
        source_name: str,
        kind: str,
        body: str,
        transcript: str,
        tags: list[str],
        is_private: bool = False,
        created_at: datetime,
        attachments: list[dict],
    ) -> dict:
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=timezone.utc)
        local_time = created_at.astimezone(SHANGHAI)
        local_date = local_time.date().isoformat()
        clean_body = str(body or "")[:MAX_TEXT_CHARS]
        clean_transcript = str(transcript or "")[:MAX_TEXT_CHARS]
        if not clean_body.strip():
            clean_body = clean_transcript

        entry = self.store.create_entry(
            client_entry_id=client_entry_id,
            created_at=created_at.astimezone(timezone.utc),
            local_date=local_date,
            source_device=source_device,
            source_name=source_name,
            kind=kind,
            body=clean_body,
            transcript=clean_transcript,
            tags=tags,
            is_private=is_private,
        )
        if entry["status"] == "written":
            return entry

        existing_attachments = {
            (
                item.get("sha256"),
                item.get("mime_type"),
                item.get("file_name"),
            ): str(item.get("id") or "")
            for item in entry.get("attachments") or []
        }
        attachment_ids: list[str] = []
        try:
            for attachment in attachments:
                file_name = str(attachment.get("file_name") or "attachment")
                mime_type = str(
                    attachment.get("mime_type")
                    or "application/octet-stream"
                )
                source_path = attachment.get("path")
                payload = attachment.get("payload") or b""
                digest = (
                    self._file_sha256(Path(source_path))
                    if source_path
                    else hashlib.sha256(payload).hexdigest()
                )
                key = (digest, mime_type, file_name)
                if key in existing_attachments:
                    attachment_ids.append(existing_attachments[key])
                    continue
                if source_path:
                    saved = self.media.save_from_path(
                        entry_id=entry["id"],
                        local_date=local_date,
                        original_name=file_name,
                        source_path=source_path,
                        claimed_mime=mime_type,
                        expected_sha256=str(
                            attachment.get("sha256") or digest
                        ),
                    )
                else:
                    saved = self.media.save(
                        entry_id=entry["id"],
                        local_date=local_date,
                        original_name=file_name,
                        payload=payload,
                        claimed_mime=mime_type,
                    )
                if not saved.get("success"):
                    raise ValueError(
                        str(saved.get("error") or "attachment_failed")
                    )
                self.store.add_attachment(
                    attachment_id=saved["id"],
                    entry_id=entry["id"],
                    file_name=saved["file_name"],
                    mime_type=saved["mime_type"],
                    byte_size=saved["byte_size"],
                    sha256=saved["sha256"],
                    storage_path=saved["storage_path"],
                    thumbnail_path=saved["thumbnail_path"],
                    width=saved.get("width"),
                    height=saved.get("height"),
                    duration_ms=saved.get("duration_ms"),
                )
                existing_attachments[key] = str(saved["id"])
                attachment_ids.append(str(saved["id"]))

            resolved_body = resolve_attachment_tokens(
                clean_body,
                client_entry_id=client_entry_id,
                attachments=[
                    {"id": attachment_id}
                    for attachment_id in attachment_ids
                ],
            )
            if resolved_body != clean_body:
                self.store.update_unwritten_body(
                    entry["id"],
                    body=resolved_body,
                )

            self.store.mark_status(entry["id"], "ready")
            entry = self.store.get_entry(entry["id"]) or entry
            return self._write_entry(entry)
        except Exception as exc:
            self.store.mark_status(
                entry["id"],
                "failed",
                error=f"{type(exc).__name__}: {str(exc)[:300]}",
            )
            failed = self.store.get_entry(entry["id"]) or entry
            failed["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            return failed

    def bind_attachments(
        self,
        entry_id: str,
        *,
        attachments: list[dict],
        max_attachments: int | None = None,
        max_aggregate_bytes: int | None = None,
    ) -> dict | None:
        entry = self.store.get_entry(entry_id)
        if entry is None:
            entry = self.store.get_entry_by_client_id(entry_id)
        if entry is None or entry.get("deleted_at"):
            return None
        if entry.get("status") != "written":
            raise ValueError("entry_not_written")

        prepared: list[dict] = []
        for attachment in attachments:
            file_name = str(
                attachment.get("file_name") or "attachment"
            )
            mime_type = str(
                attachment.get("mime_type")
                or "application/octet-stream"
            )
            source_path = attachment.get("path")
            if source_path:
                source = Path(source_path)
                if not source.is_file():
                    raise ValueError("attachment_failed:upload_missing")
                byte_size = source.stat().st_size
                digest = self._file_sha256(source)
            else:
                payload = attachment.get("payload") or b""
                byte_size = len(payload)
                digest = hashlib.sha256(payload).hexdigest()
            expected_sha256 = str(
                attachment.get("sha256") or ""
            ).strip().lower()
            if expected_sha256 and expected_sha256 != digest:
                raise ValueError(
                    "attachment_failed:content_hash_mismatch"
                )
            if byte_size <= 0:
                raise ValueError("attachment_failed:empty_attachment")
            prepared.append(
                {
                    "file_name": file_name,
                    "mime_type": mime_type,
                    "path": source_path,
                    "payload": attachment.get("payload") or b"",
                    "byte_size": byte_size,
                    "sha256": digest,
                    "client_attachment_id": str(
                        attachment.get("client_attachment_id") or ""
                    ).strip(),
                }
            )

        existing_attachments = list(entry.get("attachments") or [])
        existing_by_hash = {
            str(item.get("sha256") or "").lower(): str(
                item.get("id") or ""
            )
            for item in existing_attachments
        }
        unique_new: dict[str, dict] = {}
        for item in prepared:
            digest = item["sha256"]
            if digest not in existing_by_hash and digest not in unique_new:
                unique_new[digest] = item
        if (
            max_attachments is not None and
            len(existing_attachments) + len(unique_new) > max_attachments
        ):
            raise ValueError("too_many_attachments")
        aggregate_bytes = sum(
            int(item.get("byte_size") or 0)
            for item in existing_attachments
        ) + sum(
            int(item.get("byte_size") or 0)
            for item in unique_new.values()
        )
        if (
            max_aggregate_bytes is not None and
            aggregate_bytes > max_aggregate_bytes
        ):
            raise ValueError("attachment_total_too_large")

        aliases: dict[str, str] = {}
        added_attachments: list[dict] = []
        added = False
        try:
            for attachment in prepared:
                digest = attachment["sha256"]
                if digest in existing_by_hash:
                    attachment_id = existing_by_hash[digest]
                    if attachment["client_attachment_id"]:
                        aliases[attachment["client_attachment_id"]] = (
                            attachment_id
                        )
                    continue
                if attachment["path"]:
                    saved = self.media.save_from_path(
                        entry_id=entry["id"],
                        local_date=entry["local_date"],
                        original_name=attachment["file_name"],
                        source_path=attachment["path"],
                        claimed_mime=attachment["mime_type"],
                        expected_sha256=attachment["sha256"],
                    )
                else:
                    saved = self.media.save(
                        entry_id=entry["id"],
                        local_date=entry["local_date"],
                        original_name=attachment["file_name"],
                        payload=attachment["payload"],
                        claimed_mime=attachment["mime_type"],
                    )
                if not saved.get("success"):
                    raise ValueError(
                        "attachment_failed:" +
                        str(saved.get("error") or "attachment_failed")
                    )
                added_attachments.append(saved)
                stored = self.store.add_attachment(
                    attachment_id=saved["id"],
                    entry_id=entry["id"],
                    file_name=saved["file_name"],
                    mime_type=saved["mime_type"],
                    byte_size=saved["byte_size"],
                    sha256=saved["sha256"],
                    storage_path=saved["storage_path"],
                    thumbnail_path=saved["thumbnail_path"],
                    width=saved.get("width"),
                    height=saved.get("height"),
                    duration_ms=saved.get("duration_ms"),
                )
                attachment_id = str(stored["id"])
                existing_by_hash[digest] = attachment_id
                if attachment["client_attachment_id"]:
                    aliases[attachment["client_attachment_id"]] = (
                        attachment_id
                    )
                added = True
        except Exception:
            self._remove_added_attachments(
                entry["id"],
                added_attachments,
            )
            raise

        current = self.store.get_entry(entry["id"]) or entry
        all_attachments = list(current.get("attachments") or [])
        resolved_body = resolve_attachment_tokens(
            entry["body"],
            client_entry_id=entry["client_entry_id"],
            attachments=all_attachments,
            attachment_aliases=aliases,
        )
        if not added and resolved_body == entry["body"]:
            return current

        current_revision = str(entry.get("markdown_revision") or "")
        created_at = datetime.fromisoformat(entry["created_at_utc"])
        local_time = created_at.astimezone(SHANGHAI)
        expected_block = self.markdown.render_block(
            marker=f"<!-- xiaoying:entry:{entry['id']} -->",
            display_time=local_time.strftime("%H:%M"),
            source_name=entry["source_name"],
            body=entry["body"],
            tags=entry.get("tags") or [],
            attachments=entry.get("attachments") or [],
            is_private=bool(entry.get("is_private", False)),
            is_favorite=bool(entry.get("is_favorite", False)),
            is_pinned=bool(entry.get("is_pinned", False)),
            is_archived=bool(entry.get("is_archived", False)),
        )
        try:
            result = self.markdown.replace(
                entry_id=entry["id"],
                local_date=entry["local_date"],
                display_time=local_time.strftime("%H:%M"),
                source_name=entry["source_name"],
                body=resolved_body,
                tags=entry.get("tags") or [],
                attachments=all_attachments,
                is_private=bool(entry.get("is_private", False)),
                is_favorite=bool(entry.get("is_favorite", False)),
                is_pinned=bool(entry.get("is_pinned", False)),
                is_archived=bool(entry.get("is_archived", False)),
                expected_revision=current_revision,
                expected_block=expected_block,
            )
        except Exception:
            self._remove_added_attachments(
                entry["id"],
                added_attachments,
            )
            raise
        if not result.get("success"):
            self._remove_added_attachments(
                entry["id"],
                added_attachments,
            )
            error = str(result.get("error") or "markdown_update_failed")
            if error == "external_file_conflict":
                error = "entry_revision_conflict"
            raise ValueError(error)
        if resolved_body != entry["body"]:
            updated = self.store.update_entry_content(
                entry["id"],
                body=resolved_body,
                transcript=(
                    resolved_body
                    if (
                        entry["kind"] == "voice" or
                        entry["body"] == entry["transcript"]
                    )
                    else entry["transcript"]
                ),
                tags=entry.get("tags") or [],
                edited_at=datetime.now(timezone.utc),
                expected_revision=current_revision,
            )
            if updated is None:
                return None
        self.store.mark_status(
            entry["id"],
            "written",
            revision=str(result.get("revision") or ""),
        )
        return self.store.get_entry(entry["id"])

    def _remove_added_attachments(
        self,
        entry_id: str,
        attachments: list[dict],
    ) -> None:
        root = self.media.root.resolve()
        for attachment in reversed(attachments):
            attachment_id = str(attachment.get("id") or "")
            if not attachment_id:
                continue
            try:
                self.store.delete_attachment(
                    entry_id,
                    attachment_id,
                )
            except Exception:
                pass
            for key in ("storage_path", "thumbnail_path"):
                relative = str(attachment.get(key) or "")
                if not relative:
                    continue
                target = (root / relative).resolve()
                if root in target.parents:
                    target.unlink(missing_ok=True)

    @staticmethod
    def _file_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()

    def recover_pending(self) -> int:
        recovered = 0
        for entry in self.store.pending_writes():
            try:
                self._write_entry(entry)
                recovered += 1
            except Exception as exc:
                self.store.mark_status(
                    entry["id"],
                    "failed",
                    error=f"{type(exc).__name__}: {str(exc)[:300]}",
                )
        return recovered

    def storage_health(self) -> dict:
        entries = self.store.list_entries(include_private=True)
        issues: list[dict] = []
        attachment_count = 0
        missing_file_count = 0
        size_mismatch_count = 0
        missing_thumbnail_count = 0
        content_hash_mismatch_count = 0
        orphan_file_count = 0
        duplicate_group_count = 0
        total_attachment_bytes = 0
        referenced_paths: set[str] = set()
        hash_groups: dict[str, list[str]] = {}
        root = self.media.root.resolve()
        for entry in entries:
            for attachment in entry.get("attachments") or []:
                attachment_count += 1
                attachment_id = str(attachment.get("id") or "")
                storage_path = str(attachment.get("storage_path") or "")
                referenced_paths.add(storage_path.replace("\\", "/"))
                storage_target = (root / storage_path).resolve()
                storage_exists = (
                    root in storage_target.parents
                    and storage_target.is_file()
                    and storage_target.stat().st_size > 0
                )
                if not storage_exists:
                    missing_file_count += 1
                    issues.append(
                        {
                            "attachment_id": attachment_id,
                            "file_name": attachment.get("file_name") or "",
                            "kind": "missing_file",
                            "path": storage_path,
                        }
                    )
                elif (
                    int(attachment.get("byte_size") or 0) > 0
                    and storage_target.stat().st_size
                    != int(attachment.get("byte_size") or 0)
                ):
                    size_mismatch_count += 1
                    issues.append(
                        {
                            "attachment_id": attachment_id,
                            "file_name": attachment.get("file_name") or "",
                            "kind": "size_mismatch",
                            "path": storage_path,
                        }
                    )
                else:
                    total_attachment_bytes += storage_target.stat().st_size
                    expected_sha = str(attachment.get("sha256") or "")
                    if expected_sha:
                        actual_sha = hashlib.sha256(
                            storage_target.read_bytes()
                        ).hexdigest()
                        if actual_sha != expected_sha:
                            content_hash_mismatch_count += 1
                            issues.append(
                                {
                                    "attachment_id": attachment_id,
                                    "file_name": (
                                        attachment.get("file_name") or ""
                                    ),
                                    "kind": "content_hash_mismatch",
                                    "path": storage_path,
                                }
                            )
                        hash_groups.setdefault(
                            expected_sha,
                            [],
                        ).append(attachment_id)
                thumbnail_path = str(attachment.get("thumbnail_path") or "")
                if thumbnail_path:
                    referenced_paths.add(
                        thumbnail_path.replace("\\", "/")
                    )
                    thumbnail_target = (root / thumbnail_path).resolve()
                    if not (
                        root in thumbnail_target.parents
                        and thumbnail_target.is_file()
                        and thumbnail_target.stat().st_size > 0
                    ):
                        missing_thumbnail_count += 1
                        issues.append(
                            {
                                "attachment_id": attachment_id,
                                "file_name": attachment.get("file_name") or "",
                                "kind": "missing_thumbnail",
                                "path": thumbnail_path,
                            }
                        )
        for folder_name in ("附件", "缩略图"):
            folder = root / folder_name
            if not folder.is_dir():
                continue
            for file in folder.rglob("*"):
                if not file.is_file():
                    continue
                relative = file.relative_to(root).as_posix()
                if relative in referenced_paths:
                    continue
                orphan_file_count += 1
                issues.append(
                    {
                        "kind": "orphan_file",
                        "path": relative,
                        "bytes": file.stat().st_size,
                    }
                )
        for attachment_ids in hash_groups.values():
            if len(attachment_ids) < 2:
                continue
            duplicate_group_count += 1
            issues.append(
                {
                    "kind": "duplicate_media",
                    "attachment_ids": attachment_ids,
                }
            )
        database_integrity = "ok"
        try:
            with sqlite3.connect(self.store.path, timeout=10) as connection:
                row = connection.execute(
                    "PRAGMA quick_check"
                ).fetchone()
            if not row or row[0] != "ok":
                database_integrity = "failed"
                issues.append(
                    {
                        "kind": "database_integrity",
                        "detail": str(row[0] if row else "no result"),
                    }
                )
        except sqlite3.DatabaseError as exc:
            database_integrity = "failed"
            issues.append(
                {
                    "kind": "database_integrity",
                    "detail": str(exc),
                }
            )
        return {
            "status": "ok" if not issues else "warning",
            "entry_count": len(entries),
            "attachment_count": attachment_count,
            "missing_file_count": missing_file_count,
            "size_mismatch_count": size_mismatch_count,
            "missing_thumbnail_count": missing_thumbnail_count,
            "content_hash_mismatch_count": content_hash_mismatch_count,
            "orphan_file_count": orphan_file_count,
            "duplicate_group_count": duplicate_group_count,
            "total_attachment_bytes": total_attachment_bytes,
            "database_integrity": database_integrity,
            "issues": issues[:100],
            "checked_at": datetime.now(timezone.utc).isoformat(),
        }

    def delete_entry(self, entry_id: str) -> bool:
        entry = self.store.get_entry(entry_id)
        if entry is None:
            return False
        result = self.markdown.remove(
            entry_id=entry_id,
            local_date=entry["local_date"],
        )
        if not result.get("success"):
            raise ValueError(
                str(result.get("error") or "markdown_remove_failed")
            )
        deleted = self.store.soft_delete_entry(
            entry_id,
            datetime.now(timezone.utc),
        )
        return deleted is not None

    def delete_attachment(
        self,
        entry_id: str,
        attachment_id: str,
    ) -> dict | None:
        entry = self.store.get_entry(entry_id)
        if entry is None or entry.get("deleted_at"):
            return None
        attachment = self.store.get_attachment(attachment_id)
        if (
            attachment is None or
            str(attachment.get("entry_id") or "") != entry_id
        ):
            return None
        remaining = [
            item
            for item in entry.get("attachments") or []
            if str(item.get("id") or "") != attachment_id
        ]
        current_revision = str(entry.get("markdown_revision") or "")
        created_at = datetime.fromisoformat(entry["created_at_utc"])
        local_time = created_at.astimezone(SHANGHAI)
        result = self.markdown.replace(
            entry_id=entry_id,
            local_date=entry["local_date"],
            display_time=local_time.strftime("%H:%M"),
            source_name=entry["source_name"],
            body=entry["body"],
            tags=entry.get("tags") or [],
            attachments=remaining,
            is_private=bool(entry.get("is_private", False)),
            is_favorite=bool(entry.get("is_favorite", False)),
            is_pinned=bool(entry.get("is_pinned", False)),
            is_archived=bool(entry.get("is_archived", False)),
            expected_revision=current_revision,
        )
        if not result.get("success"):
            raise ValueError(
                str(result.get("error") or "markdown_update_failed")
            )
        deleted = self.store.delete_attachment(entry_id, attachment_id)
        if deleted is None:
            return None
        for key in ("storage_path", "thumbnail_path"):
            relative = str(deleted.get(key) or "")
            if not relative:
                continue
            target = (self.media.root / relative).resolve()
            if self.media.root.resolve() in target.parents:
                target.unlink(missing_ok=True)
        self.store.mark_status(
            entry_id,
            "written",
            revision=str(result.get("revision") or ""),
        )
        return self.store.get_entry(entry_id)

    def edit_entry(
        self,
        entry_id: str,
        *,
        body: str,
        tags: list[str],
        expected_revision: str,
    ) -> dict | None:
        entry = self.store.get_entry(entry_id)
        if entry is None or entry.get("deleted_at"):
            return None
        current_revision = str(entry.get("markdown_revision") or "")
        if expected_revision and expected_revision != current_revision:
            raise ValueError("entry_revision_conflict")
        clean_body = str(body or "").strip()[:MAX_TEXT_CHARS]
        if not clean_body and not entry.get("attachments"):
            raise ValueError("entry_body_required")
        clean_transcript = (
            clean_body
            if entry["kind"] == "voice" or entry["body"] == entry["transcript"]
            else entry["transcript"]
        )
        created_at = datetime.fromisoformat(entry["created_at_utc"])
        local_time = created_at.astimezone(SHANGHAI)
        result = self.markdown.replace(
            entry_id=entry_id,
            local_date=entry["local_date"],
            display_time=local_time.strftime("%H:%M"),
            source_name=entry["source_name"],
            body=clean_body,
            tags=tags,
            attachments=entry.get("attachments") or [],
            is_private=bool(entry.get("is_private", False)),
            is_favorite=bool(entry.get("is_favorite", False)),
            is_pinned=bool(entry.get("is_pinned", False)),
            is_archived=bool(entry.get("is_archived", False)),
            expected_revision=current_revision,
        )
        if not result.get("success"):
            error = str(result.get("error") or "markdown_update_failed")
            if error == "external_file_conflict":
                error = "entry_revision_conflict"
            raise ValueError(error)
        updated = self.store.update_entry_content(
            entry_id,
            body=clean_body,
            transcript=clean_transcript,
            tags=tags,
            edited_at=datetime.now(timezone.utc),
            expected_revision=current_revision,
        )
        if updated is None:
            return None
        self.store.mark_status(
            entry_id,
            "written",
            revision=str(result.get("revision") or ""),
        )
        return self.store.get_entry(entry_id)

    def update_entry_privacy(
        self,
        entry_id: str,
        *,
        is_private: bool,
        expected_revision: str,
    ) -> dict | None:
        entry = self.store.get_entry(entry_id)
        if entry is None or entry.get("deleted_at"):
            return None
        current_revision = str(entry.get("markdown_revision") or "")
        if expected_revision and expected_revision != current_revision:
            raise ValueError("entry_revision_conflict")
        created_at = datetime.fromisoformat(entry["created_at_utc"])
        local_time = created_at.astimezone(SHANGHAI)
        result = self.markdown.replace(
            entry_id=entry_id,
            local_date=entry["local_date"],
            display_time=local_time.strftime("%H:%M"),
            source_name=entry["source_name"],
            body=entry["body"],
            tags=entry.get("tags") or [],
            attachments=entry.get("attachments") or [],
            is_private=is_private,
            is_favorite=bool(entry.get("is_favorite", False)),
            is_pinned=bool(entry.get("is_pinned", False)),
            is_archived=bool(entry.get("is_archived", False)),
            expected_revision=current_revision,
        )
        if not result.get("success"):
            error = str(result.get("error") or "markdown_update_failed")
            if error == "external_file_conflict":
                error = "entry_revision_conflict"
            raise ValueError(error)
        updated = self.store.set_entry_private(
            entry_id,
            is_private=is_private,
            expected_revision=current_revision,
        )
        if updated is None:
            return None
        self.store.mark_status(
            entry_id,
            "written",
            revision=str(result.get("revision") or ""),
        )
        return self.store.get_entry(entry_id)

    def update_entry_flags(
        self,
        entry_id: str,
        *,
        is_favorite: bool,
        is_pinned: bool,
        is_archived: bool,
        expected_revision: str,
    ) -> dict | None:
        entry = self.store.get_entry(entry_id)
        if entry is None or entry.get("deleted_at"):
            return None
        current_revision = str(entry.get("markdown_revision") or "")
        if expected_revision and expected_revision != current_revision:
            raise ValueError("entry_revision_conflict")
        created_at = datetime.fromisoformat(entry["created_at_utc"])
        local_time = created_at.astimezone(SHANGHAI)
        result = self.markdown.replace(
            entry_id=entry_id,
            local_date=entry["local_date"],
            display_time=local_time.strftime("%H:%M"),
            source_name=entry["source_name"],
            body=entry["body"],
            tags=entry.get("tags") or [],
            attachments=entry.get("attachments") or [],
            is_private=bool(entry.get("is_private", False)),
            is_favorite=is_favorite,
            is_pinned=is_pinned,
            is_archived=is_archived,
            expected_revision=current_revision,
        )
        if not result.get("success"):
            error = str(result.get("error") or "markdown_update_failed")
            if error == "external_file_conflict":
                error = "entry_revision_conflict"
            raise ValueError(error)
        updated = self.store.set_entry_flags(
            entry_id,
            is_favorite=is_favorite,
            is_pinned=is_pinned,
            is_archived=is_archived,
            expected_revision=current_revision,
        )
        if updated is None:
            return None
        self.store.mark_status(
            entry_id,
            "written",
            revision=str(result.get("revision") or ""),
        )
        return self.store.get_entry(entry_id)

    def restore_entry(self, entry_id: str) -> dict | None:
        entry = self.store.restore_entry(entry_id)
        if entry is None:
            return None
        self.store.mark_status(entry_id, "ready")
        return self._write_entry(
            self.store.get_entry(entry_id) or entry
        )

    def permanently_delete_entry(self, entry_id: str) -> bool:
        deleted = self.store.permanently_delete_entry(entry_id)
        if deleted is None:
            return False
        for attachment in deleted.get("attachments") or []:
            for key in ("storage_path", "thumbnail_path"):
                relative = str(attachment.get(key) or "")
                if not relative:
                    continue
                target = (self.media.root / relative).resolve()
                if self.media.root.resolve() in target.parents:
                    target.unlink(missing_ok=True)
        return True

    def update_entry_location(
        self,
        entry_id: str,
        place: dict,
    ) -> dict | None:
        return self.store.update_entry_location(
            entry_id,
            place=place,
        )

    def clear_entry_location(self, entry_id: str) -> dict | None:
        return self.store.clear_entry_location(entry_id)

    def import_gpx_route(
        self,
        entry_id: str,
        payload: bytes,
        *,
        source_ref: str = "",
    ) -> dict | None:
        return self.import_route(
            entry_id,
            payload,
            file_name="route.gpx",
            source_ref=source_ref,
        )

    def import_route(
        self,
        entry_id: str,
        payload: bytes,
        *,
        file_name: str = "",
        source_ref: str = "",
    ) -> dict | None:
        route, source = parse_route_file(payload, file_name)
        return self.store.replace_entry_route(
            entry_id,
            route=asdict(route),
            source=source,
            source_ref=source_ref,
        )

    def import_zontes_route(
        self,
        entry_id: str,
        route: ParsedRoute,
        *,
        ride_date: str,
    ) -> dict | None:
        return self.store.replace_entry_route(
            entry_id,
            route=asdict(route),
            source="zontes",
            source_ref=ride_date,
        )

    def get_entry_route(self, entry_id: str) -> dict | None:
        return self.store.get_entry_route(entry_id)

    def delete_entry_route(self, entry_id: str) -> dict | None:
        return self.store.delete_entry_route(entry_id)

    def _write_entry(self, entry: dict) -> dict:
        created_at = datetime.fromisoformat(entry["created_at_utc"])
        local_time = created_at.astimezone(SHANGHAI)
        result = self.markdown.append(
            entry_id=entry["id"],
            local_date=entry["local_date"],
            display_time=local_time.strftime("%H:%M"),
            source_name=entry["source_name"],
            body=entry["body"] or entry["transcript"],
            tags=entry.get("tags") or [],
            attachments=entry.get("attachments") or [],
            is_private=bool(entry.get("is_private", False)),
            is_favorite=bool(entry.get("is_favorite", False)),
            is_pinned=bool(entry.get("is_pinned", False)),
            is_archived=bool(entry.get("is_archived", False)),
        )
        if not result.get("success"):
            raise ValueError(
                str(result.get("error") or "markdown_write_failed")
            )
        self.store.mark_status(
            entry["id"],
            "written",
            revision=str(result.get("revision") or ""),
        )
        return self.store.get_entry(entry["id"]) or entry
