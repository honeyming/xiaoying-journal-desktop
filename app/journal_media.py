from __future__ import annotations

from io import BytesIO
import hashlib
import json
import mimetypes
import os
from pathlib import Path
import shutil
import subprocess
import uuid
import wave

from PIL import Image, ImageOps, UnidentifiedImageError


IMAGE_FORMATS = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "GIF": (".gif", "image/gif"),
    "WEBP": (".webp", "image/webp"),
}
MAX_IMAGE_PIXELS = 80_000_000
THUMBNAIL_EDGE = 480


class JournalMediaStore:
    def __init__(
        self,
        root: Path | str,
        *,
        image_limit: int = 25 * 1024 * 1024,
        file_limit: int = 100 * 1024 * 1024,
        video_limit: int = 500 * 1024 * 1024,
    ) -> None:
        self.root = Path(root)
        self.image_limit = int(image_limit)
        self.file_limit = int(file_limit)
        self.video_limit = int(video_limit)

    def save(
        self,
        *,
        entry_id: str,
        local_date: str,
        original_name: str,
        payload: bytes,
        claimed_mime: str,
    ) -> dict:
        if not payload:
            return {"success": False, "error": "empty_attachment"}
        name = Path(str(original_name or "attachment")).name.strip()
        if not name:
            name = "attachment"
        is_image = str(claimed_mime or "").casefold().startswith("image/")
        limit = self._limit_for(claimed_mime)
        if len(payload) > limit:
            return {
                "success": False,
                "error": "attachment_too_large",
            }

        month = str(local_date or "")[:7]
        if len(month) != 7:
            return {"success": False, "error": "invalid_local_date"}
        attachment_relative = Path("附件") / month
        thumbnail_relative = Path("缩略图") / month
        attachment_dir = self.root / attachment_relative
        thumbnail_dir = self.root / thumbnail_relative
        attachment_dir.mkdir(parents=True, exist_ok=True)
        thumbnail_dir.mkdir(parents=True, exist_ok=True)

        identifier = uuid.uuid4().hex
        width = None
        height = None
        duration_ms = None
        thumbnail_path = ""
        if is_image:
            decoded = self._read_image(payload)
            if decoded is None:
                return {"success": False, "error": "invalid_image"}
            image, detected_mime, suffix = decoded
            width, height = image.size
            storage_name = f"{identifier}{suffix}"
            thumbnail_name = f"{identifier}.jpg"
            thumbnail_target = thumbnail_dir / thumbnail_name
            self._write_thumbnail(image, thumbnail_target)
            thumbnail_path = (
                thumbnail_relative / thumbnail_name
            ).as_posix()
            mime_type = detected_mime
        else:
            suffix = Path(name).suffix.casefold()
            storage_name = f"{identifier}{suffix}"
            mime_type = (
                str(claimed_mime or "").strip()
                or mimetypes.guess_type(name)[0]
                or "application/octet-stream"
            )
            if mime_type.casefold() == "audio/wav" or suffix == ".wav":
                duration_ms = self._wav_duration_ms(payload)

        storage_target = attachment_dir / storage_name
        self._atomic_write(storage_target, payload)
        if mime_type.casefold().startswith("video/"):
            duration_ms, width, height, thumbnail_path = (
                self._video_details(
                    storage_target,
                    thumbnail_dir / f"{identifier}.jpg",
                    thumbnail_relative / f"{identifier}.jpg",
                )
            )
        return {
            "success": True,
            "id": identifier,
            "file_name": name,
            "mime_type": mime_type,
            "byte_size": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "storage_path": (
                attachment_relative / storage_name
            ).as_posix(),
            "thumbnail_path": thumbnail_path,
            "width": width,
            "height": height,
            "duration_ms": duration_ms,
            "entry_id": entry_id,
        }

    def save_from_path(
        self,
        *,
        entry_id: str,
        local_date: str,
        original_name: str,
        source_path: Path | str,
        claimed_mime: str,
        expected_sha256: str = "",
    ) -> dict:
        source = Path(source_path)
        if not source.is_file():
            return {"success": False, "error": "upload_missing"}
        byte_size = source.stat().st_size
        if byte_size <= 0:
            return {"success": False, "error": "empty_attachment"}
        if byte_size > self._limit_for(claimed_mime):
            return {"success": False, "error": "attachment_too_large"}
        actual_sha256 = self._file_sha256(source)
        if (
            expected_sha256
            and actual_sha256 != str(expected_sha256).strip().lower()
        ):
            return {"success": False, "error": "content_hash_mismatch"}

        is_image = str(claimed_mime or "").casefold().startswith("image/")
        if is_image:
            return self.save(
                entry_id=entry_id,
                local_date=local_date,
                original_name=original_name,
                payload=source.read_bytes(),
                claimed_mime=claimed_mime,
            )

        month = str(local_date or "")[:7]
        if len(month) != 7:
            return {"success": False, "error": "invalid_local_date"}
        name = Path(str(original_name or "attachment")).name.strip()
        if not name:
            name = "attachment"
        attachment_relative = Path("附件") / month
        thumbnail_relative = Path("缩略图") / month
        attachment_dir = self.root / attachment_relative
        thumbnail_dir = self.root / thumbnail_relative
        attachment_dir.mkdir(parents=True, exist_ok=True)
        thumbnail_dir.mkdir(parents=True, exist_ok=True)

        identifier = uuid.uuid4().hex
        suffix = Path(name).suffix.casefold()
        storage_name = f"{identifier}{suffix}"
        storage_target = attachment_dir / storage_name
        self._atomic_copy(source, storage_target)
        mime_type = (
            str(claimed_mime or "").strip()
            or mimetypes.guess_type(name)[0]
            or "application/octet-stream"
        )
        duration_ms = None
        width = None
        height = None
        thumbnail_path = ""
        if mime_type.casefold() == "audio/wav" or suffix == ".wav":
            duration_ms = self._wav_file_duration_ms(storage_target)
        if mime_type.casefold().startswith("video/"):
            duration_ms, width, height, thumbnail_path = (
                self._video_details(
                    storage_target,
                    thumbnail_dir / f"{identifier}.jpg",
                    thumbnail_relative / f"{identifier}.jpg",
                )
            )
        return {
            "success": True,
            "id": identifier,
            "file_name": name,
            "mime_type": mime_type,
            "byte_size": byte_size,
            "sha256": actual_sha256,
            "storage_path": (
                attachment_relative / storage_name
            ).as_posix(),
            "thumbnail_path": thumbnail_path,
            "width": width,
            "height": height,
            "duration_ms": duration_ms,
            "entry_id": entry_id,
        }

    def _limit_for(self, claimed_mime: str) -> int:
        mime = str(claimed_mime or "").casefold()
        if mime.startswith("image/"):
            return self.image_limit
        if mime.startswith("video/"):
            return self.video_limit
        return self.file_limit

    def _video_details(
        self,
        video_path: Path,
        thumbnail_target: Path,
        thumbnail_relative: Path,
    ) -> tuple[int | None, int | None, int | None, str]:
        ffprobe = shutil.which("ffprobe")
        ffmpeg = shutil.which("ffmpeg")
        duration_ms: int | None = None
        width: int | None = None
        height: int | None = None
        thumbnail_path = ""
        if ffprobe:
            try:
                completed = subprocess.run(
                    [
                        ffprobe,
                        "-v",
                        "error",
                        "-select_streams",
                        "v:0",
                        "-show_entries",
                        "format=duration:stream=width,height",
                        "-of",
                        "json",
                        str(video_path),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                payload = json.loads(completed.stdout or "{}")
                streams = payload.get("streams") or []
                stream = streams[0] if streams else {}
                width = int(stream.get("width") or 0) or None
                height = int(stream.get("height") or 0) or None
                duration = float((payload.get("format") or {}).get("duration") or 0)
                duration_ms = round(duration * 1000) or None
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
        if ffmpeg:
            try:
                completed = subprocess.run(
                    [
                        ffmpeg,
                        "-v",
                        "error",
                        "-ss",
                        "0.3",
                        "-i",
                        str(video_path),
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale=720:-2",
                        "-q:v",
                        "3",
                        "-y",
                        str(thumbnail_target),
                    ],
                    capture_output=True,
                    timeout=30,
                    check=False,
                )
                if completed.returncode == 0 and thumbnail_target.is_file():
                    thumbnail_path = thumbnail_relative.as_posix()
            except (OSError, subprocess.TimeoutExpired):
                thumbnail_target.unlink(missing_ok=True)
        return duration_ms, width, height, thumbnail_path

    @staticmethod
    def _wav_duration_ms(payload: bytes) -> int | None:
        try:
            with wave.open(BytesIO(payload), "rb") as audio:
                frame_rate = audio.getframerate()
                if frame_rate <= 0:
                    return None
                return round(audio.getnframes() * 1_000 / frame_rate)
        except (EOFError, OSError, wave.Error):
            return None

    @staticmethod
    def _wav_file_duration_ms(path: Path) -> int | None:
        try:
            with wave.open(str(path), "rb") as audio:
                frame_rate = audio.getframerate()
                if frame_rate <= 0:
                    return None
                return round(audio.getnframes() * 1_000 / frame_rate)
        except (EOFError, OSError, wave.Error):
            return None

    @staticmethod
    def _read_image(payload: bytes) -> tuple[Image.Image, str, str] | None:
        try:
            with Image.open(BytesIO(payload)) as probe:
                image_format = str(probe.format or "").upper()
                if image_format not in IMAGE_FORMATS:
                    return None
                if probe.width * probe.height > MAX_IMAGE_PIXELS:
                    return None
                probe.verify()
            image = ImageOps.exif_transpose(
                Image.open(BytesIO(payload))
            )
            suffix, mime_type = IMAGE_FORMATS[image_format]
            return image.copy(), mime_type, suffix
        except (
            Image.DecompressionBombError,
            UnidentifiedImageError,
            OSError,
            ValueError,
        ):
            return None

    @staticmethod
    def _write_thumbnail(image: Image.Image, target: Path) -> None:
        thumbnail = image.copy()
        thumbnail.thumbnail(
            (THUMBNAIL_EDGE, THUMBNAIL_EDGE),
            Image.Resampling.LANCZOS,
        )
        if thumbnail.mode not in {"RGB", "L"}:
            background = Image.new("RGB", thumbnail.size, "white")
            if "A" in thumbnail.getbands():
                background.paste(thumbnail, mask=thumbnail.getchannel("A"))
            else:
                background.paste(thumbnail.convert("RGB"))
            thumbnail = background
        thumbnail.convert("RGB").save(
            target,
            format="JPEG",
            quality=82,
            optimize=True,
        )

    @staticmethod
    def _atomic_write(target: Path, payload: bytes) -> None:
        temporary = target.with_name(f".{target.name}.tmp")
        with temporary.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, target)

    @staticmethod
    def _atomic_copy(source: Path, target: Path) -> None:
        temporary = target.with_name(f".{target.name}.tmp")
        with source.open("rb") as input_handle:
            with temporary.open("wb") as output_handle:
                shutil.copyfileobj(
                    input_handle,
                    output_handle,
                    length=1024 * 1024,
                )
                output_handle.flush()
                os.fsync(output_handle.fileno())
        os.replace(temporary, target)

    @staticmethod
    def _file_sha256(path: Path) -> str:
        digest = hashlib.sha256()
        with path.open("rb") as handle:
            while chunk := handle.read(1024 * 1024):
                digest.update(chunk)
        return digest.hexdigest()
