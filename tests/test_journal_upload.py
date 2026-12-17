import hashlib

import pytest

from app.journal_upload import JournalUploadError, JournalUploadStore


def test_duplicate_chunk_at_same_offset_is_idempotent(tmp_path):
    store = JournalUploadStore(tmp_path / "uploads")
    payload = b"abcdef"
    session = store.create(
        upload_key="entry-1:video",
        file_name="ride.mp4",
        mime_type="video/mp4",
        byte_size=len(payload),
        sha256=hashlib.sha256(payload).hexdigest(),
    )

    first = store.write_chunk(session.upload_id, 0, b"abc")
    duplicate = store.write_chunk(session.upload_id, 0, b"abc")

    assert first["write_offset"] == 3
    assert duplicate["write_offset"] == 3
    assert store.status(session.upload_id)["write_offset"] == 3


def test_interrupted_upload_resumes_after_store_reopens(tmp_path):
    root = tmp_path / "uploads"
    payload = b"abcdef"
    digest = hashlib.sha256(payload).hexdigest()
    first_store = JournalUploadStore(root)
    session = first_store.create(
        upload_key="entry-1:video",
        file_name="ride.mp4",
        mime_type="video/mp4",
        byte_size=len(payload),
        sha256=digest,
    )
    first_store.write_chunk(session.upload_id, 0, b"abc")

    reopened = JournalUploadStore(root)
    resumed = reopened.create(
        upload_key="entry-1:video",
        file_name="ride.mp4",
        mime_type="video/mp4",
        byte_size=len(payload),
        sha256=digest,
    )
    reopened.write_chunk(resumed.upload_id, 3, b"def")
    completed = reopened.finish(resumed.upload_id)

    assert resumed.upload_id == session.upload_id
    assert resumed.write_offset == 3
    assert completed["sha256"] == digest
    assert completed["path"].read_bytes() == payload


def test_finished_upload_rejects_hash_mismatch(tmp_path):
    store = JournalUploadStore(tmp_path / "uploads")
    session = store.create(
        upload_key="entry-1:video",
        file_name="ride.mp4",
        mime_type="video/mp4",
        byte_size=3,
        sha256=hashlib.sha256(b"abc").hexdigest(),
    )
    store.write_chunk(session.upload_id, 0, b"xyz")

    with pytest.raises(JournalUploadError) as raised:
        store.finish(session.upload_id)

    assert raised.value.code == "content_hash_mismatch"
