from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import hmac
import json
from pathlib import Path
import secrets
import threading
import time
from typing import Callable


class PairingError(ValueError):
    pass


PAIRING_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


def _hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


class DeviceStore:
    def __init__(
        self,
        path: Path | str,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.clock = clock
        self._lock = threading.RLock()
        self._devices: dict[str, dict] = {}
        self._codes: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if not self.path.is_file():
            return
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        devices = payload.get("devices")
        codes = payload.get("pairing_codes")
        if isinstance(devices, dict):
            self._devices = {
                str(key): dict(value)
                for key, value in devices.items()
                if isinstance(value, dict)
            }
        if isinstance(codes, dict):
            self._codes = {
                str(key): dict(value)
                for key, value in codes.items()
                if isinstance(value, dict)
            }

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "version": 1,
                    "devices": self._devices,
                    "pairing_codes": self._codes,
                },
                ensure_ascii=False,
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.path)

    def _prune_codes(self, now: float) -> None:
        expired = [
            key
            for key, value in self._codes.items()
            if float(value.get("expires_at") or 0) <= now
        ]
        for key in expired:
            self._codes.pop(key, None)

    @staticmethod
    def _normalize_code(value: str) -> str:
        return "".join(
            character
            for character in str(value or "").upper()
            if character.isalnum()
        )

    def create_pairing_code(self, ttl_seconds: int = 120) -> dict:
        ttl = max(30, min(600, int(ttl_seconds)))
        now = float(self.clock())
        raw = "".join(secrets.choice(PAIRING_ALPHABET) for _ in range(8))
        code = f"{raw[:4]}-{raw[4:]}"
        with self._lock:
            self._prune_codes(now)
            self._codes[_hash_secret(self._normalize_code(code))] = {
                "expires_at": now + ttl,
                "created_at": _iso(now),
            }
            self._save()
        return {
            "code": code,
            "expires_in": ttl,
            "expires_at": _iso(now + ttl),
        }

    def claim_pairing_code(self, code: str, device_name: str) -> dict:
        now = float(self.clock())
        code_hash = _hash_secret(self._normalize_code(code))
        with self._lock:
            self._prune_codes(now)
            record = self._codes.pop(code_hash, None)
            if record is None:
                raise PairingError("Pairing code is invalid or expired.")
            if float(record.get("expires_at") or 0) <= now:
                self._save()
                raise PairingError("Pairing code is invalid or expired.")
            token = secrets.token_urlsafe(32)
            device_id = "device-" + secrets.token_hex(6)
            name = str(device_name or "").strip()[:80] or "Phone"
            self._devices[device_id] = {
                "id": device_id,
                "name": name,
                "token_hash": _hash_secret(token),
                "created_at": _iso(now),
                "last_seen_at": _iso(now),
                "last_seen_epoch": now,
                "revoked_at": None,
            }
            self._save()
            return {
                "token": token,
                "device": self._public_device(self._devices[device_id]),
            }

    def authenticate(self, token: str) -> bool:
        candidate = str(token or "").strip()
        if not candidate:
            return False
        candidate_hash = _hash_secret(candidate)
        now = float(self.clock())
        matched_id = ""
        should_save = False
        with self._lock:
            for device_id, record in self._devices.items():
                if record.get("revoked_at"):
                    continue
                stored = str(record.get("token_hash") or "")
                if stored and hmac.compare_digest(stored, candidate_hash):
                    matched_id = device_id
                    previous = float(record.get("last_seen_epoch") or 0)
                    record["last_seen_epoch"] = now
                    record["last_seen_at"] = _iso(now)
                    if now - previous >= 30:
                        should_save = True
                    break
            if should_save:
                self._save()
        return bool(matched_id)

    def list_devices(self) -> list[dict]:
        with self._lock:
            items = [
                self._public_device(record)
                for record in self._devices.values()
            ]
        return sorted(
            items,
            key=lambda item: (
                item["revoked_at"] is not None,
                item["created_at"],
            ),
        )

    def revoke(self, device_id: str) -> bool:
        now = _iso(float(self.clock()))
        with self._lock:
            record = self._devices.get(str(device_id or ""))
            if record is None:
                return False
            if not record.get("revoked_at"):
                record["revoked_at"] = now
                record.pop("token_hash", None)
                self._save()
            return True

    @staticmethod
    def _public_device(record: dict) -> dict:
        return {
            "id": str(record.get("id") or ""),
            "name": str(record.get("name") or ""),
            "created_at": str(record.get("created_at") or ""),
            "last_seen_at": str(record.get("last_seen_at") or ""),
            "revoked_at": record.get("revoked_at"),
            "active": not bool(record.get("revoked_at")),
        }
