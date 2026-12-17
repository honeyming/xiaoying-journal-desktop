import secrets

from fastapi import Header, HTTPException, Request


def token_is_valid(app, candidate: str) -> bool:
    clean = str(candidate or "").strip()
    if not clean:
        return False
    expected = str(
        getattr(getattr(app.state, "settings", None), "lan_token", "") or ""
    )
    if expected and secrets.compare_digest(clean, expected):
        return True
    device_store = getattr(app.state, "device_store", None)
    if device_store is not None:
        try:
            return bool(device_store.authenticate(clean))
        except Exception:
            return False
    return False


def admin_token_is_valid(app, candidate: str) -> bool:
    clean = str(candidate or "").strip()
    if not clean:
        return False
    expected = str(
        getattr(getattr(app.state, "settings", None), "lan_token", "") or ""
    )
    return bool(expected and secrets.compare_digest(clean, expected))


def require_token(
    request: Request,
    authorization: str | None = Header(default=None),
) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Missing bearer token")
    candidate = authorization.removeprefix("Bearer ").strip()
    if not token_is_valid(request.app, candidate):
        raise HTTPException(status_code=401, detail="Invalid bearer token")
