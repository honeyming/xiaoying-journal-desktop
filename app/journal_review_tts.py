from __future__ import annotations

import hashlib
from pathlib import Path
import wave

from app.seed_tts import DoubaoSeedTts


class JournalReviewTtsError(RuntimeError):
    pass


class JournalReviewTtsCache:
    def __init__(
        self,
        directory: Path,
        api_key: str,
        speaker: str,
        *,
        tts=None,
        max_chars: int = 1_000,
        max_files: int = 120,
    ) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.speaker = str(speaker or "").strip()
        self.max_chars = max(1, int(max_chars))
        self.max_files = max(1, int(max_files))
        self.tts = tts or DoubaoSeedTts(api_key, self.speaker)

    def get_or_create(self, text: str) -> str:
        value = " ".join(str(text or "").split())
        if not value:
            raise JournalReviewTtsError("Review speech text is empty")
        if len(value) > self.max_chars:
            raise JournalReviewTtsError("Review speech text is too long")
        digest = hashlib.sha256(
            f"doubao|{self.speaker}|{value}".encode("utf-8")
        ).hexdigest()
        target = self.directory / f"{digest}.wav"
        if not target.is_file() or target.stat().st_size <= 44:
            try:
                pcm = self.tts.synthesize(value)
            except Exception as exc:
                raise JournalReviewTtsError(
                    f"Doubao review speech failed: {type(exc).__name__}"
                ) from exc
            if not pcm:
                raise JournalReviewTtsError(
                    "Doubao review speech returned no audio"
                )
            temporary = target.with_suffix(".tmp")
            with wave.open(str(temporary), "wb") as handle:
                handle.setnchannels(1)
                handle.setsampwidth(2)
                handle.setframerate(24_000)
                handle.writeframes(pcm)
            temporary.replace(target)
        self._trim()
        return f"/media/journal-review-tts/{target.name}"

    def _trim(self) -> None:
        files = sorted(
            (
                item
                for item in self.directory.glob("*.wav")
                if item.is_file()
            ),
            key=lambda item: item.stat().st_mtime,
            reverse=True,
        )
        for item in files[self.max_files :]:
            item.unlink(missing_ok=True)
