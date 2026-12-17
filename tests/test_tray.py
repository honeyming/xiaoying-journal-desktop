from pathlib import Path
import socket

from app.tray import DesktopTray, ServiceController, tray_icon_image


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_tray_icon_is_generated_without_external_assets():
    image = tray_icon_image(64)
    assert image.size == (64, 64)
    assert image.mode == "RGBA"
    assert image.getbbox() is not None


def test_tray_settings_round_trip(tmp_path: Path):
    tray = DesktopTray(tmp_path)
    tray.settings["public_url"] = "http://100.64.0.1:8788"
    tray.settings["allow_network"] = True
    tray.save_settings()

    reloaded = DesktopTray(tmp_path)
    assert reloaded.settings["public_url"] == "http://100.64.0.1:8788"
    assert reloaded.settings["allow_network"] is True


def test_embedded_service_starts_and_stops(tmp_path: Path, monkeypatch):
    port = free_port()
    monkeypatch.setenv("XIAOYING_JOURNAL_DATA", str(tmp_path))
    monkeypatch.setenv("XIAOYING_JOURNAL_TOKEN", "tray-test-token")
    controller = ServiceController(
        tmp_path,
        {"port": port, "allow_network": False},
    )

    assert controller.start() is True
    assert controller.probe() is True
    controller.stop()
    assert controller.probe() is False
