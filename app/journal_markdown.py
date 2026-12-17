from __future__ import annotations

import hashlib
import os
from pathlib import Path
import threading


START = "<!-- xiaoying:auto:start -->"
END = "<!-- xiaoying:auto:end -->"
MAX_ATTEMPTS = 3


class JournalMarkdownWriter:
    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def append(
        self,
        *,
        entry_id: str,
        local_date: str,
        display_time: str,
        source_name: str,
        body: str,
        tags: list[str],
        attachments: list[dict],
        is_private: bool = False,
        is_favorite: bool = False,
        is_pinned: bool = False,
        is_archived: bool = False,
    ) -> dict:
        with self._lock:
            path = self.root / f"{local_date}.md"
            marker = f"<!-- xiaoying:entry:{entry_id} -->"
            for _attempt in range(MAX_ATTEMPTS):
                content = (
                    path.read_text(encoding="utf-8")
                    if path.is_file()
                    else self.initial_document(local_date)
                )
                if marker in content:
                    return {
                        "success": True,
                        "already_written": True,
                        "revision": self._digest(content),
                    }
                if START not in content or END not in content:
                    return {
                        "success": False,
                        "error": "managed_block_missing",
                    }
                original_digest = self._digest(content)
                block = self.render_block(
                    marker=marker,
                    display_time=display_time,
                    source_name=source_name,
                    body=body,
                    tags=tags,
                    attachments=attachments,
                    is_private=is_private,
                    is_favorite=is_favorite,
                    is_pinned=is_pinned,
                    is_archived=is_archived,
                )
                before, rest = content.split(END, 1)
                updated = (
                    before.rstrip()
                    + "\n\n"
                    + block
                    + END
                    + rest
                )
                self._atomic_write(path, updated)
                if (
                    not path.is_file()
                    or self._digest(
                        path.read_text(encoding="utf-8")
                    )
                    == self._digest(updated)
                ):
                    return {
                        "success": True,
                        "already_written": False,
                        "revision": self._digest(updated),
                        "original_revision": original_digest,
                    }
            return {
                "success": False,
                "error": "external_file_conflict",
            }

    def remove(
        self,
        *,
        entry_id: str,
        local_date: str,
    ) -> dict:
        with self._lock:
            path = self.root / f"{local_date}.md"
            if not path.is_file():
                return {
                    "success": True,
                    "removed": False,
                    "revision": "",
                }
            marker = f"<!-- xiaoying:entry:{entry_id} -->"
            content = path.read_text(encoding="utf-8")
            start = content.find(marker)
            if start < 0:
                return {
                    "success": True,
                    "removed": False,
                    "revision": self._digest(content),
                }
            managed_end = content.find(END, start)
            next_entry = content.find("<!-- xiaoying:entry:", start + len(marker))
            candidates = [
                value
                for value in (managed_end, next_entry)
                if value >= 0
            ]
            if not candidates:
                return {
                    "success": False,
                    "error": "managed_block_missing",
                }
            end = min(candidates)
            updated = (
                content[:start].rstrip()
                + "\n\n"
                + content[end:].lstrip("\n")
            )
            self._atomic_write(path, updated)
            return {
                "success": True,
                "removed": True,
                "revision": self._digest(updated),
            }

    def replace(
        self,
        *,
        entry_id: str,
        local_date: str,
        display_time: str,
        source_name: str,
        body: str,
        tags: list[str],
        attachments: list[dict],
        is_private: bool = False,
        is_favorite: bool = False,
        is_pinned: bool = False,
        is_archived: bool = False,
        expected_revision: str = "",
        expected_block: str = "",
    ) -> dict:
        with self._lock:
            path = self.root / f"{local_date}.md"
            if not path.is_file():
                return {
                    "success": False,
                    "error": "journal_file_missing",
                }
            marker = f"<!-- xiaoying:entry:{entry_id} -->"
            content = path.read_text(encoding="utf-8")
            revision_matches = (
                not expected_revision or
                self._digest(content) == expected_revision
            )
            if not revision_matches and not expected_block:
                return {
                    "success": False,
                    "error": "external_file_conflict",
                }
            start = content.find(marker)
            if start < 0:
                return {
                    "success": False,
                    "error": "managed_block_missing",
                }
            managed_end = content.find(END, start)
            next_entry = content.find(
                "<!-- xiaoying:entry:",
                start + len(marker),
            )
            candidates = [
                value
                for value in (managed_end, next_entry)
                if value >= 0
            ]
            if not candidates:
                return {
                    "success": False,
                    "error": "managed_block_missing",
                }
            end = min(candidates)
            if not revision_matches:
                current_block = content[start:end]
                if current_block.rstrip() != expected_block.rstrip():
                    return {
                        "success": False,
                        "error": "external_file_conflict",
                    }
            block = self.render_block(
                marker=marker,
                display_time=display_time,
                source_name=source_name,
                body=body,
                tags=tags,
                attachments=attachments,
                is_private=is_private,
                is_favorite=is_favorite,
                is_pinned=is_pinned,
                is_archived=is_archived,
            )
            updated = content[:start] + block + content[end:]
            self._atomic_write(path, updated)
            return {
                "success": True,
                "revision": self._digest(updated),
            }

    def render_block(
        self,
        *,
        marker: str,
        display_time: str,
        source_name: str,
        body: str,
        tags: list[str],
        attachments: list[dict],
        is_private: bool = False,
        is_favorite: bool = False,
        is_pinned: bool = False,
        is_archived: bool = False,
    ) -> str:
        lines = [
            marker,
            f"<!-- xiaoying:private:{'true' if is_private else 'false'} -->",
            f"<!-- xiaoying:favorite:{'true' if is_favorite else 'false'} -->",
            f"<!-- xiaoying:pinned:{'true' if is_pinned else 'false'} -->",
            f"<!-- xiaoying:archived:{'true' if is_archived else 'false'} -->",
            f"### {display_time} · {source_name}",
            "",
        ]
        normalized_body = str(body or "").strip()
        if normalized_body:
            lines.append(normalized_body)
        normalized_tags = list(
            dict.fromkeys(
                tag.strip().lstrip("#")
                for tag in tags
                if str(tag).strip().lstrip("#")
            )
        )
        if normalized_tags:
            lines.append(" ".join(f"#{tag}" for tag in normalized_tags))
        if normalized_body or normalized_tags:
            lines.append("")
        for attachment in attachments:
            file_name = str(attachment.get("file_name") or "附件")
            mime_type = str(attachment.get("mime_type") or "")
            storage_path = str(attachment.get("storage_path") or "")
            if not storage_path:
                continue
            link = self._relative_link(storage_path)
            if mime_type.startswith("image/"):
                lines.append(f"![{file_name}]({link})")
            elif mime_type.startswith("audio/"):
                lines.append(f"[语音]({link})")
            else:
                lines.append(f"[{file_name}]({link})")
            lines.append("")
        return "\n".join(lines).rstrip() + "\n\n"

    def initial_document(self, local_date: str) -> str:
        return (
            f"# {local_date}\n\n"
            f"{START}\n"
            f"{END}\n\n"
            "## 自由记录\n\n"
        )

    def _relative_link(self, storage_path: str) -> str:
        target = (self.root.parent / storage_path).resolve()
        relative = os.path.relpath(target, self.root.resolve())
        return relative.replace("\\", "/")

    @staticmethod
    def _digest(content: str) -> str:
        return hashlib.sha256(content.encode("utf-8")).hexdigest()

    @staticmethod
    def _atomic_write(path: Path, content: str) -> None:
        temporary = path.with_name(f".{path.name}.tmp")
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
