from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import sqlite3
import uuid

from app.journal_route import route_coordinate_system


ENTRY_KINDS = {"text", "voice", "image", "file", "mixed"}
ENTRY_STATUSES = {
    "received",
    "transcribing",
    "ready",
    "written",
    "failed",
}


class JournalStore:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        return connection

    def _initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS journal_entries (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    id TEXT NOT NULL UNIQUE,
                    client_entry_id TEXT NOT NULL UNIQUE,
                    created_at_utc TEXT NOT NULL,
                    local_date TEXT NOT NULL,
                    source_device TEXT NOT NULL,
                    source_name TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    body TEXT NOT NULL,
                    transcript TEXT NOT NULL,
                    tags_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    markdown_revision TEXT NOT NULL DEFAULT '',
                    error TEXT NOT NULL DEFAULT '',
                    deleted_at TEXT NOT NULL DEFAULT '',
                    edited_at TEXT NOT NULL DEFAULT '',
                    place_name TEXT NOT NULL DEFAULT '',
                    place_country TEXT NOT NULL DEFAULT '',
                    place_region TEXT NOT NULL DEFAULT '',
                    place_city TEXT NOT NULL DEFAULT '',
                    place_address TEXT NOT NULL DEFAULT '',
                    place_latitude REAL,
                    place_longitude REAL,
                    place_source TEXT NOT NULL DEFAULT '',
                    route_id TEXT NOT NULL DEFAULT '',
                    is_private INTEGER NOT NULL DEFAULT 0,
                    is_favorite INTEGER NOT NULL DEFAULT 0,
                    is_pinned INTEGER NOT NULL DEFAULT 0,
                    is_archived INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS journal_attachments (
                    id TEXT PRIMARY KEY,
                    entry_id TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    byte_size INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    storage_path TEXT NOT NULL,
                    thumbnail_path TEXT NOT NULL,
                    width INTEGER,
                    height INTEGER,
                    duration_ms INTEGER,
                    extracted_text TEXT NOT NULL DEFAULT '',
                    extracted_source TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    error TEXT NOT NULL DEFAULT '',
                    FOREIGN KEY(entry_id) REFERENCES journal_entries(id)
                );
                CREATE INDEX IF NOT EXISTS journal_entries_date
                    ON journal_entries(local_date, created_at_utc);
                CREATE INDEX IF NOT EXISTS journal_entries_status
                    ON journal_entries(status, sequence);
                CREATE INDEX IF NOT EXISTS journal_attachments_entry
                    ON journal_attachments(entry_id);
                CREATE TABLE IF NOT EXISTS journal_routes (
                    id TEXT PRIMARY KEY,
                    entry_id TEXT NOT NULL UNIQUE,
                    source TEXT NOT NULL,
                    source_ref TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    point_count INTEGER NOT NULL,
                    distance_m REAL NOT NULL,
                    duration_s INTEGER NOT NULL,
                    bbox_lat_min REAL NOT NULL,
                    bbox_lat_max REAL NOT NULL,
                    bbox_lon_min REAL NOT NULL,
                    bbox_lon_max REAL NOT NULL,
                    points_json TEXT NOT NULL,
                    FOREIGN KEY(entry_id) REFERENCES journal_entries(id)
                );
                CREATE INDEX IF NOT EXISTS journal_routes_entry
                    ON journal_routes(entry_id);
                """
            )
            columns = {
                str(row["name"])
                for row in connection.execute(
                    "PRAGMA table_info(journal_entries)"
                ).fetchall()
            }
            if "deleted_at" not in columns:
                connection.execute(
                    """
                    ALTER TABLE journal_entries
                    ADD COLUMN deleted_at TEXT NOT NULL DEFAULT ''
                    """
                )
            if "edited_at" not in columns:
                connection.execute(
                    """
                    ALTER TABLE journal_entries
                    ADD COLUMN edited_at TEXT NOT NULL DEFAULT ''
                    """
                )
            for column in (
                "place_name",
                "place_country",
                "place_region",
                "place_city",
                "place_address",
                "place_source",
            ):
                if column not in columns:
                    connection.execute(
                        f"""
                        ALTER TABLE journal_entries
                        ADD COLUMN {column} TEXT NOT NULL DEFAULT ''
                        """
                    )
            for column in ("is_favorite", "is_pinned", "is_archived"):
                if column not in columns:
                    connection.execute(
                        f"""
                        ALTER TABLE journal_entries
                        ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0
                        """
                    )
            attachment_columns = {
                str(row["name"])
                for row in connection.execute(
                    "PRAGMA table_info(journal_attachments)"
                ).fetchall()
            }
            for column in ("extracted_text", "extracted_source"):
                if column not in attachment_columns:
                    connection.execute(
                        f"""
                        ALTER TABLE journal_attachments
                        ADD COLUMN {column} TEXT NOT NULL DEFAULT ''
                        """
                    )
            for column in ("place_latitude", "place_longitude"):
                if column not in columns:
                    connection.execute(
                        f"""
                        ALTER TABLE journal_entries
                        ADD COLUMN {column} REAL
                        """
                    )
            if "route_id" not in columns:
                connection.execute(
                    """
                    ALTER TABLE journal_entries
                    ADD COLUMN route_id TEXT NOT NULL DEFAULT ''
                    """
                )
            if "is_private" not in columns:
                connection.execute(
                    """
                    ALTER TABLE journal_entries
                    ADD COLUMN is_private INTEGER NOT NULL DEFAULT 0
                    """
                )
            connection.execute(
                """
                CREATE INDEX IF NOT EXISTS journal_entries_deleted
                ON journal_entries(deleted_at, sequence)
                """
            )

    def create_entry(
        self,
        *,
        client_entry_id: str,
        created_at: datetime,
        local_date: str,
        source_device: str,
        source_name: str,
        kind: str,
        body: str,
        transcript: str,
        tags: list[str],
        is_private: bool = False,
    ) -> dict:
        client_id = str(client_entry_id or "").strip()
        if not client_id:
            raise ValueError("client_entry_id is required")
        if kind not in ENTRY_KINDS:
            raise ValueError("invalid journal entry kind")
        entry_id = str(uuid.uuid4())
        timestamp = created_at.isoformat()
        normalized_tags = list(
            dict.fromkeys(
                tag.strip().lstrip("#")
                for tag in tags
                if str(tag).strip().lstrip("#")
            )
        )
        with self._connect() as connection:
            existing = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE client_entry_id=?
                """,
                (client_id,),
            ).fetchone()
            if existing is not None:
                return self._entry_from_row(connection, existing)
            connection.execute(
                """
                INSERT INTO journal_entries(
                    id, client_entry_id, created_at_utc, local_date,
                    source_device, source_name, kind, body, transcript,
                    tags_json, is_private, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'received', ?)
                """,
                (
                    entry_id,
                    client_id,
                    timestamp,
                    local_date,
                    source_device,
                    source_name,
                    kind,
                    body,
                    transcript,
                    json.dumps(normalized_tags, ensure_ascii=False),
                    int(is_private),
                    timestamp,
                ),
            )
            row = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            return self._entry_from_row(connection, row)

    def add_attachment(
        self,
        *,
        attachment_id: str,
        entry_id: str,
        file_name: str,
        mime_type: str,
        byte_size: int,
        sha256: str,
        storage_path: str,
        thumbnail_path: str,
        width: int | None,
        height: int | None,
        duration_ms: int | None,
        status: str = "ready",
    ) -> dict:
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO journal_attachments(
                    id, entry_id, file_name, mime_type, byte_size,
                    sha256, storage_path, thumbnail_path, width, height,
                    duration_ms, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attachment_id,
                    entry_id,
                    file_name,
                    mime_type,
                    int(byte_size),
                    sha256,
                    storage_path,
                    thumbnail_path,
                    width,
                    height,
                    duration_ms,
                    status,
                ),
            )
            row = connection.execute(
                "SELECT * FROM journal_attachments WHERE id=?",
                (attachment_id,),
            ).fetchone()
            return dict(row)

    def count_entries(self, local_date: str) -> int:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT COUNT(*) AS count
                FROM journal_entries
                WHERE local_date=?
                """,
                (local_date,),
            ).fetchone()
            return int(row["count"])

    def get_attachment(self, attachment_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM journal_attachments WHERE id=?",
                (attachment_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def set_attachment_text(
        self,
        entry_id: str,
        attachment_id: str,
        *,
        text: str,
        source: str,
    ) -> dict | None:
        clean_text = str(text or "").strip()[:200_000]
        clean_source = str(source or "").strip()[:40]
        with self._connect() as connection:
            updated = connection.execute(
                """
                UPDATE journal_attachments
                SET extracted_text=?, extracted_source=?
                WHERE id=? AND entry_id=?
                """,
                (
                    clean_text,
                    clean_source,
                    attachment_id,
                    entry_id,
                ),
            )
            if updated.rowcount < 1:
                return None
            row = connection.execute(
                "SELECT * FROM journal_attachments WHERE id=?",
                (attachment_id,),
            ).fetchone()
            return dict(row) if row is not None else None

    def delete_attachment(
        self,
        entry_id: str,
        attachment_id: str,
    ) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM journal_attachments
                WHERE id=? AND entry_id=?
                """,
                (attachment_id, entry_id),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "DELETE FROM journal_attachments WHERE id=?",
                (attachment_id,),
            )
            return dict(row)

    def get_entry(self, entry_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            return self._entry_from_row(connection, row)

    def get_entry_by_client_id(self, client_entry_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE client_entry_id=?
                """,
                (client_entry_id,),
            ).fetchone()
            if row is None:
                return None
            return self._entry_from_row(connection, row)

    def update_entry_content(
        self,
        entry_id: str,
        *,
        body: str,
        transcript: str,
        tags: list[str],
        edited_at: datetime,
        expected_revision: str,
    ) -> dict | None:
        normalized_tags = list(
            dict.fromkeys(
                tag.strip().lstrip("#")
                for tag in tags
                if str(tag).strip().lstrip("#")
            )
        )
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            if str(row["markdown_revision"] or "") != expected_revision:
                raise ValueError("entry_revision_conflict")
            connection.execute(
                """
                UPDATE journal_entries
                SET body=?, transcript=?, tags_json=?, edited_at=?
                WHERE id=? AND deleted_at='' AND markdown_revision=?
                """,
                (
                    body,
                    transcript,
                    json.dumps(normalized_tags, ensure_ascii=False),
                    edited_at.astimezone(timezone.utc).isoformat(),
                    entry_id,
                    expected_revision,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            return self._entry_from_row(connection, updated)

    def update_unwritten_body(
        self,
        entry_id: str,
        *,
        body: str,
    ) -> dict | None:
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE journal_entries
                SET body=?, transcript=CASE
                    WHEN kind='voice' THEN ?
                    ELSE transcript
                END
                WHERE id=? AND deleted_at='' AND status!='written'
                """,
                (body, body, entry_id),
            )
            row = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            return self._entry_from_row(connection, row) if row else None

    def set_entry_private(
        self,
        entry_id: str,
        *,
        is_private: bool,
        expected_revision: str,
    ) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            current_revision = str(row["markdown_revision"] or "")
            if expected_revision and expected_revision != current_revision:
                raise ValueError("entry_revision_conflict")
            connection.execute(
                """
                UPDATE journal_entries
                SET is_private=?
                WHERE id=? AND deleted_at=''
                """,
                (int(is_private), entry_id),
            )
            updated = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            return self._entry_from_row(connection, updated)

    def set_entry_flags(
        self,
        entry_id: str,
        *,
        is_favorite: bool,
        is_pinned: bool,
        is_archived: bool,
        expected_revision: str = "",
    ) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            current_revision = str(row["markdown_revision"] or "")
            if expected_revision and expected_revision != current_revision:
                raise ValueError("entry_revision_conflict")
            connection.execute(
                """
                UPDATE journal_entries
                SET is_favorite=?, is_pinned=?, is_archived=?
                WHERE id=? AND deleted_at=''
                """,
                (
                    int(is_favorite),
                    int(is_pinned),
                    int(is_archived),
                    entry_id,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            return self._entry_from_row(connection, updated)

    def update_entry_location(
        self,
        entry_id: str,
        *,
        place: dict,
    ) -> dict | None:
        latitude = place.get("place_latitude")
        longitude = place.get("place_longitude")
        latitude = float(latitude) if latitude is not None else None
        longitude = float(longitude) if longitude is not None else None
        if (latitude is None) != (longitude is None):
            raise ValueError("location coordinates must be supplied together")
        if latitude is not None and not -90 <= latitude <= 90:
            raise ValueError("invalid latitude")
        if longitude is not None and not -180 <= longitude <= 180:
            raise ValueError("invalid longitude")
        values = {
            name: str(place.get(name) or "").strip()[:240]
            for name in (
                "place_name",
                "place_country",
                "place_region",
                "place_city",
                "place_address",
                "place_source",
            )
        }
        if not values["place_name"]:
            raise ValueError("place_name is required")
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE journal_entries
                SET place_name=?, place_country=?, place_region=?,
                    place_city=?, place_address=?, place_latitude=?,
                    place_longitude=?, place_source=?
                WHERE id=? AND deleted_at=''
                """,
                (
                    values["place_name"],
                    values["place_country"],
                    values["place_region"],
                    values["place_city"],
                    values["place_address"],
                    latitude,
                    longitude,
                    values["place_source"],
                    entry_id,
                ),
            )
            updated = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            return self._entry_from_row(connection, updated)

    def clear_entry_location(self, entry_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                """
                UPDATE journal_entries
                SET place_name='', place_country='', place_region='',
                    place_city='', place_address='', place_latitude=NULL,
                    place_longitude=NULL, place_source=''
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            )
            updated = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            return self._entry_from_row(connection, updated)

    def replace_entry_route(
        self,
        entry_id: str,
        *,
        route: dict,
        source: str,
        source_ref: str = "",
    ) -> dict | None:
        points = route.get("points")
        if not isinstance(points, list) or len(points) < 2:
            raise ValueError("route must contain at least two points")
        with self._connect() as connection:
            entry_row = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            ).fetchone()
            if entry_row is None:
                return None
            existing = connection.execute(
                "SELECT id FROM journal_routes WHERE entry_id=?",
                (entry_id,),
            ).fetchone()
            route_id = (
                str(existing["id"])
                if existing is not None
                else str(uuid.uuid4())
            )
            created_at = datetime.now(timezone.utc).isoformat()
            connection.execute(
                """
                INSERT INTO journal_routes(
                    id, entry_id, source, source_ref, created_at,
                    point_count, distance_m, duration_s,
                    bbox_lat_min, bbox_lat_max,
                    bbox_lon_min, bbox_lon_max, points_json
                )
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(entry_id) DO UPDATE SET
                    source=excluded.source,
                    source_ref=excluded.source_ref,
                    created_at=excluded.created_at,
                    point_count=excluded.point_count,
                    distance_m=excluded.distance_m,
                    duration_s=excluded.duration_s,
                    bbox_lat_min=excluded.bbox_lat_min,
                    bbox_lat_max=excluded.bbox_lat_max,
                    bbox_lon_min=excluded.bbox_lon_min,
                    bbox_lon_max=excluded.bbox_lon_max,
                    points_json=excluded.points_json
                """,
                (
                    route_id,
                    entry_id,
                    str(source or "gpx"),
                    str(source_ref or "")[:240],
                    created_at,
                    int(route["point_count"]),
                    float(route["distance_m"]),
                    int(route["duration_s"]),
                    float(route["bbox_lat_min"]),
                    float(route["bbox_lat_max"]),
                    float(route["bbox_lon_min"]),
                    float(route["bbox_lon_max"]),
                    json.dumps(points, ensure_ascii=False),
                ),
            )
            connection.execute(
                """
                UPDATE journal_entries SET route_id=?
                WHERE id=? AND deleted_at=''
                """,
                (route_id, entry_id),
            )
            row = connection.execute(
                "SELECT * FROM journal_routes WHERE entry_id=?",
                (entry_id,),
            ).fetchone()
            return self._route_from_row(row)

    def get_entry_route(self, entry_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM journal_routes WHERE entry_id=?",
                (entry_id,),
            ).fetchone()
            return self._route_from_row(row) if row is not None else None

    def delete_entry_route(self, entry_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            connection.execute(
                "DELETE FROM journal_routes WHERE entry_id=?",
                (entry_id,),
            )
            connection.execute(
                """
                UPDATE journal_entries SET route_id=''
                WHERE id=? AND deleted_at=''
                """,
                (entry_id,),
            )
            updated = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            return self._entry_from_row(connection, updated)

    def list_entries(
        self,
        *,
        date: str | None = None,
        after_sequence: int = 0,
        query: str = "",
        limit: int | None = None,
        include_deleted: bool = False,
        include_private: bool = True,
    ) -> list[dict]:
        clauses = ["sequence > ?"]
        values: list[object] = [max(0, int(after_sequence))]
        if not include_deleted:
            clauses.append("deleted_at = ''")
        if not include_private:
            clauses.append("is_private = 0")
        if date:
            clauses.append("local_date = ?")
            values.append(date)
        search_text = str(query or "").strip()
        if search_text:
            clauses.append(
                """
                (
                    instr(lower(body), lower(?)) > 0
                    OR instr(lower(transcript), lower(?)) > 0
                    OR instr(lower(tags_json), lower(?)) > 0
                    OR instr(lower(place_name), lower(?)) > 0
                    OR instr(lower(place_address), lower(?)) > 0
                    OR EXISTS (
                        SELECT 1 FROM journal_attachments AS attachment
                        WHERE attachment.entry_id = journal_entries.id
                        AND (
                            instr(lower(attachment.file_name), lower(?)) > 0
                            OR instr(lower(attachment.mime_type), lower(?)) > 0
                            OR instr(lower(attachment.extracted_text), lower(?)) > 0
                        )
                    )
                )
                """
            )
            values.extend([search_text] * 8)
        sql = (
            """
            SELECT * FROM journal_entries
            WHERE """
            + " AND ".join(clauses)
        )
        if limit is not None:
            sql += """
            ORDER BY local_date DESC, created_at_utc DESC, sequence DESC
            LIMIT ?
            """
            values.append(max(1, int(limit)))
        else:
            sql += """
            ORDER BY local_date ASC, created_at_utc ASC, sequence ASC
            """
        with self._connect() as connection:
            rows = connection.execute(sql, values).fetchall()
            if limit is None:
                return [
                    self._entry_from_row(connection, row)
                    for row in rows
                ]
            return [
                self._entry_from_row(connection, row)
                for row in reversed(rows)
            ]

    def list_deleted_entries(
        self,
        *,
        include_private: bool = True,
    ) -> list[dict]:
        visibility = "" if include_private else " AND is_private = 0"
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM journal_entries
                WHERE deleted_at <> ''{visibility}
                ORDER BY deleted_at DESC, sequence DESC
                """
            ).fetchall()
            return [
                self._entry_from_row(connection, row)
                for row in rows
            ]

    def list_date_counts(
        self,
        *,
        include_private: bool = True,
    ) -> list[dict]:
        visibility = "" if include_private else " AND is_private = 0"
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                SELECT local_date, COUNT(*) AS count
                FROM journal_entries
                WHERE deleted_at = ''{visibility}
                GROUP BY local_date
                ORDER BY local_date DESC
                """
            ).fetchall()
            return [
                {
                    "date": str(row["local_date"]),
                    "count": int(row["count"]),
                }
                for row in rows
            ]

    def mark_status(
        self,
        entry_id: str,
        status: str,
        *,
        revision: str = "",
        error: str = "",
    ) -> None:
        if status not in ENTRY_STATUSES:
            raise ValueError("invalid journal entry status")
        with self._connect() as connection:
            connection.execute(
                """
                UPDATE journal_entries
                SET status=?, markdown_revision=?, error=?
                WHERE id=?
                """,
                (status, revision, error, entry_id),
            )

    def soft_delete_entry(
        self,
        entry_id: str,
        deleted_at: datetime,
    ) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            entry = self._entry_from_row(connection, row)
            if not entry.get("deleted_at"):
                connection.execute(
                    """
                    UPDATE journal_entries
                    SET deleted_at=?
                    WHERE id=?
                    """,
                    (deleted_at.isoformat(), entry_id),
                )
        return self.get_entry(entry_id)

    def restore_entry(self, entry_id: str) -> dict | None:
        with self._connect() as connection:
            updated = connection.execute(
                """
                UPDATE journal_entries
                SET deleted_at=''
                WHERE id=?
                """,
                (entry_id,),
            ).rowcount
            if not updated:
                return None
        return self.get_entry(entry_id)

    def permanently_delete_entry(self, entry_id: str) -> dict | None:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM journal_entries WHERE id=?",
                (entry_id,),
            ).fetchone()
            if row is None:
                return None
            entry = self._entry_from_row(connection, row)
            connection.execute(
                "DELETE FROM journal_attachments WHERE entry_id=?",
                (entry_id,),
            )
            connection.execute(
                "DELETE FROM journal_entries WHERE id=?",
                (entry_id,),
            )
            return entry

    def pending_writes(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                """
                SELECT * FROM journal_entries
                WHERE status='ready' AND deleted_at=''
                ORDER BY sequence
                """
            ).fetchall()
            return [self._entry_from_row(connection, row) for row in rows]

    @staticmethod
    def _route_from_row(row: sqlite3.Row) -> dict:
        route = dict(row)
        route["points"] = json.loads(route.pop("points_json") or "[]")
        route["coordinate_system"] = route_coordinate_system(
            str(route.get("source") or "")
        )
        return route

    def _entry_from_row(
        self,
        connection: sqlite3.Connection,
        row: sqlite3.Row,
    ) -> dict:
        entry = dict(row)
        entry["tags"] = json.loads(entry.pop("tags_json") or "[]")
        entry["is_private"] = bool(entry.get("is_private") or 0)
        entry["is_favorite"] = bool(entry.get("is_favorite") or 0)
        entry["is_pinned"] = bool(entry.get("is_pinned") or 0)
        entry["is_archived"] = bool(entry.get("is_archived") or 0)
        route_id = str(entry.get("route_id") or "")
        if route_id:
            route = connection.execute(
                """
                SELECT id, entry_id, source, source_ref, created_at,
                       point_count, distance_m, duration_s,
                       bbox_lat_min, bbox_lat_max,
                       bbox_lon_min, bbox_lon_max, points_json
                FROM journal_routes
                WHERE id=?
                """,
                (route_id,),
            ).fetchone()
            if route is not None:
                route_summary = dict(route)
                route_summary["coordinate_system"] = route_coordinate_system(
                    str(route_summary.get("source") or "")
                )
                points = json.loads(route_summary.pop("points_json") or "[]")
                step = max(1, (len(points) + 79) // 80)
                preview = [
                    {"lat": point["lat"], "lon": point["lon"]}
                    for point in points[::step]
                ]
                if points and preview[-1] != {
                    "lat": points[-1]["lat"],
                    "lon": points[-1]["lon"],
                }:
                    preview.append(
                        {
                            "lat": points[-1]["lat"],
                            "lon": points[-1]["lon"],
                        }
                    )
                route_summary["preview_points"] = preview
                entry["route"] = route_summary
            else:
                entry["route"] = None
        else:
            entry["route"] = None
        attachments = connection.execute(
            """
            SELECT * FROM journal_attachments
            WHERE entry_id=?
            ORDER BY rowid
            """,
            (entry["id"],),
        ).fetchall()
        entry["attachments"] = [dict(item) for item in attachments]
        return entry
