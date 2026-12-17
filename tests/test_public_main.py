from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app


def test_public_service_starts_and_requires_token(tmp_path: Path):
    app = create_app(tmp_path, token="test-token")
    client = TestClient(app, client=("127.0.0.1", 50000))

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["service"] == "xiaoying-journal-sync"

    unauthorized = client.get("/v1/journal/capabilities")
    assert unauthorized.status_code == 401

    authorized = client.get(
        "/v1/journal/capabilities",
        headers={"Authorization": "Bearer test-token"},
    )
    assert authorized.status_code == 200
    assert authorized.json()["chunk_upload"] is True
    assert authorized.json()["multipart_max_attachment_bytes"] == 100 * 1024 * 1024
    assert authorized.json()["multipart_max_aggregate_bytes"] == 200 * 1024 * 1024

    view = client.get(
        "/v1/journal/view",
        headers={"Authorization": "Bearer test-token"},
    )
    assert view.status_code == 200
    assert "小樱随记" in view.text
    assert '"test-token"' in view.text
    rules = client.get("/v1/journal/desktop-rules.js")
    assert rules.status_code == 200
    assert "javascript" in rules.headers["content-type"]
    assert "effectiveCapabilities" in rules.text
    assert "validateDraftFiles" in rules.text

    remote = TestClient(app, client=("192.168.1.20", 50000))
    assert remote.get("/v1/journal/view").status_code == 404
