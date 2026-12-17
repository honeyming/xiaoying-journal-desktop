from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import os
import sys
import uuid

import websockets

class SeedTtsError(RuntimeError):
    pass


class DoubaoSeedTts:
    """Low-cost bidirectional Seed-TTS 2.0 client returning 24 kHz PCM."""

    url = "wss://openspeech.bytedance.com/api/v3/tts/bidirection"
    resource_id = "seed-tts-2.0"
    sample_rate = 24_000

    def __init__(self, api_key: str, speaker: str) -> None:
        self.api_key = str(api_key or "").strip()
        self.speaker = str(speaker or "").strip()

    @property
    def is_ready(self) -> bool:
        return bool(self.api_key and self.speaker)

    def synthesize(self, text: str) -> bytes:
        value = str(text or "").strip()
        if not value:
            raise SeedTtsError("Seed TTS text is empty")
        if not self.is_ready:
            raise SeedTtsError("Seed TTS is not configured")
        try:
            pcm = asyncio.run(self._synthesize(value))
        except SeedTtsError:
            raise
        except Exception as exc:
            raise SeedTtsError(f"Seed TTS failed: {exc}") from exc
        if not pcm:
            raise SeedTtsError("Seed TTS returned no audio")
        return pcm

    async def _synthesize(self, text: str) -> bytes:
        protocols = _protocols()
        headers = {
            "X-Api-Key": self.api_key,
            "X-Api-Resource-Id": self.resource_id,
            "X-Api-Request-Id": str(uuid.uuid4()),
            "X-Api-Connect-Id": str(uuid.uuid4()),
            "X-Control-Require-Usage-Tokens-Return": "*",
        }
        audio = bytearray()
        async with websockets.connect(
            self.url,
            additional_headers=headers,
            max_size=20 * 1024 * 1024,
            proxy=None,
            open_timeout=10,
        ) as websocket:
            await protocols.start_connection(websocket)
            await protocols.wait_for_event(
                websocket,
                protocols.MsgType.FullServerResponse,
                protocols.EventType.ConnectionStarted,
            )
            session_id = str(uuid.uuid4())
            base_request = {
                "user": {"uid": str(uuid.uuid4())},
                "namespace": "BidirectionalTTS",
                "req_params": {
                    "speaker": self.speaker,
                    "audio_params": {
                        "format": "pcm",
                        "sample_rate": self.sample_rate,
                    },
                },
            }
            start_request = {
                **base_request,
                "event": protocols.EventType.StartSession,
            }
            await protocols.start_session(
                websocket,
                _json_bytes(start_request),
                session_id,
            )
            await protocols.wait_for_event(
                websocket,
                protocols.MsgType.FullServerResponse,
                protocols.EventType.SessionStarted,
            )
            synthesis_request = {
                **base_request,
                "event": protocols.EventType.TaskRequest,
                "req_params": {
                    **base_request["req_params"],
                    "text": text,
                },
            }
            await protocols.task_request(
                websocket,
                _json_bytes(synthesis_request),
                session_id,
            )
            await protocols.finish_session(websocket, session_id)
            while True:
                message = await asyncio.wait_for(
                    protocols.receive_message(websocket),
                    timeout=30,
                )
                if message.type == protocols.MsgType.Error:
                    raise SeedTtsError(
                        f"Seed TTS server error {message.error_code}"
                    )
                if message.type == protocols.MsgType.AudioOnlyServer:
                    if message.payload:
                        audio.extend(message.payload)
                elif message.type == protocols.MsgType.FullServerResponse:
                    if message.event in {
                        protocols.EventType.TTSEnded,
                        protocols.EventType.SessionFinished,
                    }:
                        break
            await protocols.finish_connection(websocket)
            try:
                await protocols.wait_for_event(
                    websocket,
                    protocols.MsgType.FullServerResponse,
                    protocols.EventType.ConnectionFinished,
                )
            except Exception:
                pass
        return bytes(audio)


def _json_bytes(payload: dict) -> bytes:
    import json

    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


def _protocols():
    candidate = os.environ.get(
        "XIAOYING_DOUBAO_PROTOCOL_ROOT",
        "",
    ).strip()
    if not candidate:
        raise SeedTtsError(
            "Doubao Seed TTS requires a compatible protocol helper package."
        )
    root = Path(candidate)
    if not (root / "tools" / "doubao_protocols.py").is_file():
        raise SeedTtsError(
            "The configured Doubao protocol helper package is unavailable."
        )
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))

    import tools.doubao_protocols as protocols

    logging.getLogger("tools.doubao_protocols").setLevel(logging.WARNING)
    return protocols
