import wave

import pytest

from app.journal_review_tts import (
    JournalReviewTtsCache,
    JournalReviewTtsError,
)


class FakeTts:
    def __init__(self):
        self.calls = 0

    def synthesize(self, _text):
        self.calls += 1
        return b"\x00\x00" * 2_400


def test_review_tts_caches_generated_audio(tmp_path):
    tts = FakeTts()
    cache = JournalReviewTtsCache(
        tmp_path,
        "test-key",
        "zh_female_vv_uranus_bigtts",
        tts=tts,
    )

    first = cache.get_or_create("本月你记录了三篇随记。")
    second = cache.get_or_create("本月你记录了三篇随记。")

    assert first == second
    assert tts.calls == 1
    target = tmp_path / first.rsplit("/", 1)[-1]
    with wave.open(str(target), "rb") as handle:
        assert handle.getframerate() == 24_000
        assert handle.getnchannels() == 1
        assert handle.getnframes() == 2_400


def test_review_tts_rejects_oversized_text(tmp_path):
    cache = JournalReviewTtsCache(
        tmp_path,
        "test-key",
        "voice",
        tts=FakeTts(),
        max_chars=5,
    )

    with pytest.raises(JournalReviewTtsError, match="too long"):
        cache.get_or_create("123456")
