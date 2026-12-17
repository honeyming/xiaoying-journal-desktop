from io import BytesIO
from pathlib import Path
import subprocess
import wave

from PIL import Image

from app.journal_media import JournalMediaStore


def test_image_is_saved_and_thumbnail_created(tmp_path):
    image = BytesIO()
    Image.new("RGB", (800, 600), "white").save(image, "JPEG")
    store = JournalMediaStore(tmp_path, image_limit=25 * 1024 * 1024)

    result = store.save(
        entry_id="entry-1",
        local_date="2026-11-21",
        original_name="手机照片.jpg",
        payload=image.getvalue(),
        claimed_mime="image/jpeg",
    )

    assert result["success"] is True
    assert result["file_name"] == "手机照片.jpg"
    assert result["mime_type"] == "image/jpeg"
    assert (tmp_path / result["storage_path"]).is_file()
    assert (tmp_path / result["thumbnail_path"]).is_file()
    assert result["width"] == 800
    assert result["height"] == 600


def test_fake_image_is_rejected(tmp_path):
    store = JournalMediaStore(tmp_path, image_limit=1024)

    result = store.save(
        entry_id="entry-1",
        local_date="2026-11-21",
        original_name="fake.jpg",
        payload=b"not-an-image",
        claimed_mime="image/jpeg",
    )

    assert result["success"] is False
    assert result["error"] == "invalid_image"


def test_oversized_attachment_is_rejected(tmp_path):
    store = JournalMediaStore(tmp_path, file_limit=3)

    result = store.save(
        entry_id="entry-1",
        local_date="2026-11-21",
        original_name="notes.txt",
        payload=b"four",
        claimed_mime="text/plain",
    )

    assert result["success"] is False
    assert result["error"] == "attachment_too_large"


def test_wav_voice_is_saved_with_duration(tmp_path):
    audio = BytesIO()
    with wave.open(audio, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(b"\x00\x00" * 19_200)
    store = JournalMediaStore(tmp_path)

    result = store.save(
        entry_id="entry-voice",
        local_date="2026-11-22",
        original_name="语音.wav",
        payload=audio.getvalue(),
        claimed_mime="audio/wav",
    )

    assert result["success"] is True
    assert result["mime_type"] == "audio/wav"
    assert result["duration_ms"] == 1_200


def test_video_is_saved_with_metadata_and_poster(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.journal_media.shutil.which",
        lambda name: name,
    )
    ffprobe_args = []

    def fake_run(args, **kwargs):
        if args[0] == "ffprobe":
            ffprobe_args.extend(args)
            return subprocess.CompletedProcess(
                args,
                0,
                stdout=(
                    '{"streams":[{"width":1280,"height":720}],'
                    '"format":{"duration":"2.5"}}'
                ),
            )
        Path(args[-1]).write_bytes(b"poster")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr("app.journal_media.subprocess.run", fake_run)
    store = JournalMediaStore(tmp_path)

    result = store.save(
        entry_id="entry-video",
        local_date="2026-11-26",
        original_name="ride.mp4",
        payload=b"video-bytes",
        claimed_mime="video/mp4",
    )

    assert result["success"] is True
    assert result["duration_ms"] == 2_500
    assert result["width"] == 1_280
    assert result["height"] == 720
    assert (tmp_path / result["thumbnail_path"]).is_file()
    assert ["-select_streams", "v:0"] == ffprobe_args[
        ffprobe_args.index("-select_streams") :
        ffprobe_args.index("-select_streams") + 2
    ]
