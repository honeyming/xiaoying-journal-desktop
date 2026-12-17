from __future__ import annotations

import os
from urllib.parse import quote

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.auth import admin_token_is_valid
from app.journal_devices import DeviceStore, PairingError


class PairClaimRequest(BaseModel):
    code: str = Field(min_length=8, max_length=24)
    device_name: str = Field(default="Phone", max_length=80)


class PairingCodeRequest(BaseModel):
    ttl_seconds: int = Field(default=120, ge=30, le=600)
    server_url: str | None = Field(default=None, max_length=500)


def require_local(request: Request) -> None:
    host = request.client.host if request.client else ""
    if host not in {"127.0.0.1", "::1"}:
        raise HTTPException(status_code=404, detail="Not found")


def require_admin(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    require_local(request)
    candidate = (
        authorization.removeprefix("Bearer ").strip()
        if authorization and authorization.startswith("Bearer ")
        else ""
    )
    if not admin_token_is_valid(request.app, candidate):
        raise HTTPException(status_code=401, detail="Invalid desktop token")


def create_pairing_router(device_store: DeviceStore) -> APIRouter:
    router = APIRouter(prefix="/v1/journal")

    @router.post("/pair/claim")
    def pair_claim(request: PairClaimRequest) -> dict:
        try:
            return device_store.claim_pairing_code(
                request.code,
                request.device_name,
            )
        except PairingError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc

    @router.post(
        "/admin/pairing-code",
        dependencies=[Depends(require_admin)],
    )
    def create_pairing_code(
        request: Request,
        body: PairingCodeRequest,
    ) -> dict:
        code_info = device_store.create_pairing_code(body.ttl_seconds)
        server_url = (
            (body.server_url or "").strip()
            or os.environ.get("XIAOYING_JOURNAL_PUBLIC_URL", "").strip()
            or str(request.base_url).rstrip("/")
        ).rstrip("/")
        if not (
            server_url.startswith("http://")
            or server_url.startswith("https://")
        ):
            raise HTTPException(
                status_code=422,
                detail="Server URL must use http or https.",
            )
        pairing_uri = (
            "xiaoying://pair?url="
            + quote(server_url, safe="")
            + "&code="
            + quote(code_info["code"], safe="")
        )
        return {
            **code_info,
            "server_url": server_url,
            "pairing_uri": pairing_uri,
        }

    @router.get(
        "/admin/devices",
        dependencies=[Depends(require_admin)],
    )
    def list_devices(request: Request) -> dict:
        return {"devices": device_store.list_devices()}

    @router.post(
        "/admin/devices/{device_id}/revoke",
        dependencies=[Depends(require_admin)],
    )
    def revoke_device(device_id: str, request: Request) -> dict:
        if not device_store.revoke(device_id):
            raise HTTPException(status_code=404, detail="Device not found.")
        return {"ok": True, "device_id": device_id}

    return router
