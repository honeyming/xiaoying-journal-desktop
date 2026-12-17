from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from app.journal_devices import DeviceStore, PairingError
from app.main import create_app


def test_device_pairing_round_trip_and_revoke(tmp_path):
    clock_value = [1000.0]
    path = tmp_path / "devices.json"
    store = DeviceStore(path, clock=lambda: clock_value[0])

    pairing = store.create_pairing_code(120)
    assert len(pairing["code"]) == 9
    assert pairing["expires_in"] == 120

    claimed = store.claim_pairing_code(
        pairing["code"].lower().replace("-", ""),
        "  Test Phone  ",
    )
    token = claimed["token"]
    device_id = claimed["device"]["id"]
    assert claimed["device"]["name"] == "Test Phone"
    assert store.authenticate(token) is True
    assert token not in path.read_text(encoding="utf-8")

    with pytest.raises(PairingError):
        store.claim_pairing_code(pairing["code"], "Replay")

    reloaded = DeviceStore(path, clock=lambda: clock_value[0])
    assert reloaded.authenticate(token) is True
    public = reloaded.list_devices()[0]
    assert public["id"] == device_id
    assert public["active"] is True
    assert "token_hash" not in public

    assert reloaded.revoke(device_id) is True
    assert reloaded.revoke(device_id) is True
    assert reloaded.authenticate(token) is False
    assert DeviceStore(path).authenticate(token) is False


def test_pairing_code_expiry_and_ttl_bounds(tmp_path):
    clock_value = [2000.0]
    store = DeviceStore(tmp_path / "devices.json", clock=lambda: clock_value[0])

    assert store.create_pairing_code(1)["expires_in"] == 30
    assert store.create_pairing_code(9999)["expires_in"] == 600
    pairing = store.create_pairing_code(60)
    clock_value[0] += 61

    with pytest.raises(PairingError):
        store.claim_pairing_code(pairing["code"], "Late Phone")


def test_pairing_api_issues_device_token_but_keeps_admin_local(tmp_path):
    app = create_app(tmp_path, token="desktop-secret")
    local = TestClient(app, client=("127.0.0.1", 50000))
    remote = TestClient(app, client=("192.168.1.20", 50000))
    desktop_headers = {"Authorization": "Bearer desktop-secret"}

    assert local.post("/v1/journal/admin/pairing-code", json={}).status_code == 401
    assert remote.post(
        "/v1/journal/admin/pairing-code",
        headers=desktop_headers,
        json={},
    ).status_code == 404

    created = local.post(
        "/v1/journal/admin/pairing-code",
        headers=desktop_headers,
        json={
            "ttl_seconds": 120,
            "server_url": "https://journal.example.test",
        },
    )
    assert created.status_code == 200
    pairing = created.json()
    assert pairing["server_url"] == "https://journal.example.test"
    assert pairing["pairing_uri"].startswith("xiaoying://pair?")
    assert "code=" in pairing["pairing_uri"]

    claimed = remote.post(
        "/v1/journal/pair/claim",
        json={"code": pairing["code"], "device_name": "Test Phone"},
    )
    assert claimed.status_code == 200
    token = claimed.json()["token"]
    device_id = claimed.json()["device"]["id"]
    device_headers = {"Authorization": f"Bearer {token}"}

    capabilities = remote.get(
        "/v1/journal/capabilities",
        headers=device_headers,
    )
    assert capabilities.status_code == 200
    assert remote.post(
        "/v1/journal/pair/claim",
        json={"code": pairing["code"], "device_name": "Replay"},
    ).status_code == 401

    # Device credentials can use journal APIs, but cannot mint codes or revoke peers.
    assert local.post(
        "/v1/journal/admin/pairing-code",
        headers=device_headers,
        json={},
    ).status_code == 401
    assert local.get(
        "/v1/journal/admin/devices",
        headers=device_headers,
    ).status_code == 401

    devices = local.get(
        "/v1/journal/admin/devices",
        headers=desktop_headers,
    )
    assert devices.status_code == 200
    assert devices.json()["devices"][0]["id"] == device_id
    assert "token_hash" not in devices.text

    revoked = local.post(
        f"/v1/journal/admin/devices/{device_id}/revoke",
        headers=desktop_headers,
    )
    assert revoked.status_code == 200
    assert remote.get(
        "/v1/journal/capabilities",
        headers=device_headers,
    ).status_code == 401
