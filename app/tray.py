from __future__ import annotations

import ctypes
from ctypes import wintypes
import json
import logging
import math
import os
from pathlib import Path
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser

from PIL import Image, ImageDraw

from app.main import (
    APP_NAME,
    create_app,
    default_data_root,
    load_or_create_token,
)


RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTO_START_NAME = "XiaoyingJournal"


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", wintypes.BYTE * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


def tray_icon_image(size: int = 64) -> Image.Image:
    scale = 4
    canvas = size * scale
    image = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    margin = int(canvas * 0.04)
    draw.ellipse(
        (margin, margin, canvas - margin, canvas - margin),
        fill=(246, 225, 232, 255),
        outline=(197, 127, 148, 255),
        width=max(2, canvas // 48),
    )
    center = canvas / 2
    petal_color = (213, 124, 151, 255)
    inner_color = (255, 246, 249, 255)
    for index in range(5):
        angle = -90 + index * 72
        radians = math.radians(angle)
        px = center + math.cos(radians) * canvas * 0.19
        py = center + math.sin(radians) * canvas * 0.19
        radius = canvas * 0.17
        draw.ellipse(
            (px - radius, py - radius, px + radius, py + radius),
            fill=petal_color,
        )
    for index in range(5):
        angle = -90 + index * 72
        radians = math.radians(angle)
        px = center + math.cos(radians) * canvas * 0.19
        py = center + math.sin(radians) * canvas * 0.19
        radius = canvas * 0.17
        draw.ellipse(
            (
                px - radius * 0.42,
                py - radius * 0.42,
                px + radius * 0.42,
                py + radius * 0.42,
            ),
            fill=inner_color,
        )
    core = canvas * 0.085
    draw.ellipse(
        (center - core, center - core, center + core, center + core),
        fill=(255, 246, 249, 255),
        outline=(213, 124, 151, 255),
        width=max(2, canvas // 56),
    )
    return image.resize((size, size), Image.Resampling.LANCZOS)


class ServiceController:
    def __init__(self, root: Path, settings: dict):
        self.root = root
        self.settings = settings
        self.port = int(
            settings.get("port")
            or os.environ.get("XIAOYING_JOURNAL_PORT")
            or 8788
        )
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.server = None
        self.thread: threading.Thread | None = None
        self.owns_server = False
        self.running = False
        self.last_error = ""

    def probe(self) -> bool:
        try:
            with urllib.request.urlopen(
                f"{self.base_url}/health",
                timeout=0.8,
            ) as response:
                payload = json.loads(response.read().decode("utf-8"))
                return payload.get("service") == "xiaoying-journal-sync"
        except Exception:
            return False

    def refresh(self) -> bool:
        self.running = self.probe()
        return self.running

    def start(self) -> bool:
        if self.probe():
            self.running = True
            return True
        if self.thread and self.thread.is_alive():
            return False
        import uvicorn

        bind = (
            "0.0.0.0"
            if self.settings.get("allow_network") is True
            else "127.0.0.1"
        )
        config = uvicorn.Config(
            create_app(),
            host=bind,
            port=self.port,
            log_config=None,
            access_log=False,
        )
        self.server = uvicorn.Server(config)
        self.last_error = ""

        def serve() -> None:
            try:
                self.server.run()
            except Exception as exc:
                self.last_error = str(exc)
                logging.exception("Desktop tray service stopped unexpectedly")

        self.thread = threading.Thread(
            target=serve,
            name="xiaoying-journal-service",
            daemon=True,
        )
        self.thread.start()
        self.owns_server = True
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if self.probe():
                self.running = True
                return True
            if not self.thread.is_alive():
                break
            time.sleep(0.15)
        self.last_error = self.last_error or "Service did not become ready."
        self.stop()
        raise RuntimeError(self.last_error)

    def stop(self) -> None:
        if self.server is not None:
            self.server.should_exit = True
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=6)
        self.server = None
        self.thread = None
        self.owns_server = False
        self.running = False


class DesktopTray:
    def __init__(self, root: Path):
        self.root = root
        self.settings_path = root / "desktop-tray.json"
        self.settings = self.load_settings()
        self.controller = ServiceController(root, self.settings)
        self.stop_event = threading.Event()
        self._kernel32 = None
        self._mutex = None
        self._hwnd = None
        self._tray_added = False
        self._large_icon = None
        self._small_icon = None
        self._wndproc_callback = None
        self._taskbar_created = 0

    def load_settings(self) -> dict:
        try:
            value = json.loads(self.settings_path.read_text(encoding="utf-8"))
            return value if isinstance(value, dict) else {}
        except Exception:
            return {}

    def save_settings(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        temporary = self.settings_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(self.settings, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        temporary.replace(self.settings_path)

    def acquire_single_instance(self) -> bool:
        if sys.platform != "win32":
            return True
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._mutex = self._kernel32.CreateMutexW(
            None,
            False,
            "Local\\XiaoyingJournalTray",
        )
        return ctypes.get_last_error() != 183

    def tk_root(self):
        import tkinter as tk

        root = tk.Tk()
        root.withdraw()
        try:
            root.attributes("-topmost", True)
        except Exception:
            pass
        return root

    def show_message(self, title: str, message: str, error: bool = False) -> None:
        from tkinter import messagebox

        root = self.tk_root()
        try:
            if error:
                messagebox.showerror(title, message, parent=root)
            else:
                messagebox.showinfo(title, message, parent=root)
        finally:
            root.destroy()

    def ask_public_url(self, current: str = "") -> str | None:
        from tkinter import simpledialog

        root = self.tk_root()
        try:
            value = simpledialog.askstring(
                "Phone address",
                "Enter this computer's Tailscale or LAN URL, for example\n"
                "http://100.x.x.x:8788",
                initialvalue=current,
                parent=root,
            )
        finally:
            root.destroy()
        if value is None:
            return None
        clean = value.strip().rstrip("/")
        if not (
            clean.startswith("http://")
            or clean.startswith("https://")
        ):
            self.show_message(
                APP_NAME,
                "The phone address must start with http:// or https://.",
                error=True,
            )
            return None
        self.settings["public_url"] = clean
        self.save_settings()
        return clean

    def ensure_running(self) -> bool:
        if self.controller.probe():
            self.controller.running = True
            return True
        try:
            self.controller.start()
            return True
        except Exception as exc:
            self.show_message(
                APP_NAME,
                f"The local service could not start:\n{exc}\n\n"
                f"Logs: {self.root / 'logs' / 'desktop.log'}",
                error=True,
            )
            return False

    def open_journal(self, _icon=None, _item=None) -> None:
        if self.ensure_running():
            webbrowser.open(
                f"http://127.0.0.1:{self.controller.port}/v1/journal/view"
            )

    def set_phone_address(self, _icon=None, _item=None) -> None:
        self.ask_public_url(str(self.settings.get("public_url") or ""))

    def pair_phone(self, _icon=None, _item=None) -> None:
        if not self.ensure_running():
            return
        if self.settings.get("allow_network") is not True:
            from tkinter import messagebox

            root = self.tk_root()
            try:
                allow = messagebox.askyesno(
                    APP_NAME,
                    "Phone access is currently limited to this computer.\n\n"
                    "Allow LAN/Tailscale connections and restart the local "
                    "service?\nOnly enable this on a trusted network or "
                    "Tailscale.",
                    parent=root,
                )
            finally:
                root.destroy()
            if not allow:
                return
            self.settings["allow_network"] = True
            self.save_settings()
            if self.controller.owns_server:
                self.controller.stop()
            if not self.ensure_running():
                return
        public_url = str(self.settings.get("public_url") or "").strip()
        if not public_url:
            public_url = self.ask_public_url("") or ""
        if not public_url:
            return
        try:
            token = load_or_create_token(self.root)
            body = {
                "ttl_seconds": 120,
                "server_url": public_url.rstrip("/"),
            }
            request = urllib.request.Request(
                (
                    f"http://127.0.0.1:{self.controller.port}"
                    "/v1/journal/admin/pairing-code"
                ),
                data=json.dumps(body).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {token}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=8) as response:
                result = json.loads(response.read().decode("utf-8"))
        except Exception as exc:
            self.show_message(
                APP_NAME,
                f"Could not create a pairing code:\n{exc}",
                error=True,
            )
            return
        uri = str(result.get("pairing_uri") or "")
        code = str(result.get("code") or "")
        expires = str(result.get("expires_at") or "")
        root = self.tk_root()
        try:
            root.clipboard_clear()
            root.clipboard_append(uri)
            root.update()
        finally:
            root.destroy()
        self.show_message(
            "Pair a Phone",
            f"Pairing code: {code}\n"
            f"Server: {result.get('server_url', public_url)}\n"
            f"Expires: {expires}\n\n"
            f"{uri}\n\n"
            "The pairing invite was copied to the clipboard. Paste it "
            "into Settings → Windows sync → Desktop pairing invite.",
        )

    def toggle_network(self, _icon=None, _item=None) -> None:
        self.settings["allow_network"] = not (
            self.settings.get("allow_network") is True
        )
        self.save_settings()
        if self.controller.owns_server:
            self.controller.stop()
        self.ensure_running()

    def restart_service(self, _icon=None, _item=None) -> None:
        if self.controller.running and not self.controller.owns_server:
            self.show_message(
                APP_NAME,
                "The service is running outside this tray. Stop that process "
                "first, then start it here.",
            )
            return
        self.controller.stop()
        self.ensure_running()

    def open_data_folder(self, _icon=None, _item=None) -> None:
        if sys.platform == "win32":
            os.startfile(self.root)
        else:
            webbrowser.open(self.root.as_uri())

    def auto_start_enabled(self) -> bool:
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            return False
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                RUN_KEY,
                0,
                winreg.KEY_READ,
            ) as key:
                value, _kind = winreg.QueryValueEx(key, AUTO_START_NAME)
                return Path(sys.executable).resolve().as_posix().lower() in (
                    str(value).replace("\\", "/").lower()
                )
        except OSError:
            return False

    def toggle_auto_start(self, _icon=None, _item=None) -> None:
        if sys.platform != "win32" or not getattr(sys, "frozen", False):
            return
        import winreg

        with winreg.CreateKey(
            winreg.HKEY_CURRENT_USER,
            RUN_KEY,
        ) as key:
            if self.auto_start_enabled():
                try:
                    winreg.DeleteValue(key, AUTO_START_NAME)
                except FileNotFoundError:
                    pass
            else:
                winreg.SetValueEx(
                    key,
                    AUTO_START_NAME,
                    0,
                    winreg.REG_SZ,
                    f'"{Path(sys.executable).resolve()}"',
                )

    def exit_app(self, *_args) -> None:
        self.stop_event.set()
        self.controller.stop()
        self._remove_tray_icon()
        if self._hwnd:
            self._user32.PostMessageW(self._hwnd, 0x0010, 0, 0)

    def monitor(self) -> None:
        while not self.stop_event.wait(3):
            self.controller.refresh()

    def start_service_and_monitor(self) -> None:
        try:
            if not self.controller.probe():
                self.controller.start()
            else:
                self.controller.running = True
        except Exception:
            logging.exception("Could not start desktop service")
        self.monitor()

    def _show_menu(self) -> None:
        user32 = self._user32
        menu = user32.CreatePopupMenu()
        if not menu:
            return
        try:
            status = (
                f"{APP_NAME} · "
                f"{'Running' if self.controller.running else 'Stopped'}"
            )
            user32.AppendMenuW(menu, 0x0002, 100, status)
            user32.AppendMenuW(menu, 0, 101, "Open Xiaoying Journal")
            user32.AppendMenuW(menu, 0, 102, "Pair a Phone")
            user32.AppendMenuW(menu, 0, 103, "Set Phone Address…")
            checked = 0x0008 if self.settings.get("allow_network") is True else 0
            user32.AppendMenuW(
                menu,
                checked,
                104,
                "Allow Phone Connections",
            )
            user32.AppendMenuW(menu, 0x0800, 0, None)
            user32.AppendMenuW(menu, 0, 105, "Restart Service")
            if sys.platform == "win32" and getattr(sys, "frozen", False):
                auto_checked = 0x0008 if self.auto_start_enabled() else 0
                user32.AppendMenuW(
                    menu,
                    auto_checked,
                    106,
                    "Start with Windows",
                )
            user32.AppendMenuW(menu, 0x0800, 0, None)
            user32.AppendMenuW(menu, 0, 107, "Open Data Folder")
            user32.AppendMenuW(menu, 0, 108, "Exit")
            point = wintypes.POINT()
            user32.GetCursorPos(ctypes.byref(point))
            user32.SetForegroundWindow(self._hwnd)
            command = user32.TrackPopupMenu(
                menu,
                0x0002 | 0x0020,
                point.x,
                point.y,
                0,
                self._hwnd,
                None,
            )
            user32.PostMessageW(self._hwnd, 0x0000, 0, 0)
            if command:
                user32.PostMessageW(self._hwnd, 0x0111, command, 0)
        finally:
            user32.DestroyMenu(menu)

    def _handle_command(self, command: int) -> None:
        actions = {
            101: self.open_journal,
            102: self.pair_phone,
            103: self.set_phone_address,
            104: self.toggle_network,
            105: self.restart_service,
            106: self.toggle_auto_start,
            107: self.open_data_folder,
            108: self.exit_app,
        }
        action = actions.get(command)
        if action is None:
            return
        try:
            action()
        except Exception:
            logging.exception("Tray command %s failed", command)

    def _wndproc(self, hwnd, message, wparam, lparam):
        try:
            if message == 0x8001:
                event = int(lparam) & 0xFFFF
                if event in {0x0202, 0x0203}:
                    self._handle_command(101)
                elif event in {0x0205, 0x007B}:
                    self._show_menu()
                return 0
            if message == 0x0111:
                self._handle_command(int(wparam) & 0xFFFF)
                return 0
            if self._taskbar_created and message == self._taskbar_created:
                self._add_tray_icon()
                return 0
            if message == 0x0010:
                self._remove_tray_icon()
                self._user32.DestroyWindow(hwnd)
                return 0
            if message == 0x0002:
                self._user32.PostQuitMessage(0)
                return 0
        except Exception:
            logging.exception("Tray window message failed")
        return self._user32.DefWindowProcW(
            hwnd,
            message,
            wparam,
            lparam,
        )

    def _load_tray_icons(self):
        shell32 = self._shell32
        large = wintypes.HICON()
        small = wintypes.HICON()
        count = shell32.ExtractIconExW(
            sys.executable,
            0,
            ctypes.byref(large),
            ctypes.byref(small),
            1,
        )
        if count:
            self._large_icon = large
            self._small_icon = small
            return large
        return self._user32.LoadIconW(None, ctypes.c_void_p(32512))

    def _add_tray_icon(self) -> None:
        icon = self._large_icon or self._load_tray_icons()
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = self._hwnd
        data.uID = 1
        data.uFlags = 0x0001 | 0x0002 | 0x0004
        data.uCallbackMessage = 0x8001
        data.hIcon = icon
        data.szTip = APP_NAME
        added = self._shell32.Shell_NotifyIconW(0, ctypes.byref(data))
        self._tray_added = bool(added)
        if not added:
            logging.warning("Could not add tray icon")

    def _remove_tray_icon(self) -> None:
        if not self._tray_added or not self._hwnd:
            return
        data = NOTIFYICONDATAW()
        data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        data.hWnd = self._hwnd
        data.uID = 1
        self._shell32.Shell_NotifyIconW(2, ctypes.byref(data))
        self._tray_added = False

    def run(self) -> None:
        if sys.platform != "win32":
            raise RuntimeError("The tray is supported on Windows only.")
        if not self.acquire_single_instance():
            return
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        self._user32 = user32
        self._shell32 = shell32
        user32.CreatePopupMenu.restype = ctypes.c_void_p
        user32.AppendMenuW.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            ctypes.c_size_t,
            wintypes.LPCWSTR,
        ]
        user32.TrackPopupMenu.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        user32.TrackPopupMenu.restype = wintypes.UINT
        user32.DestroyMenu.argtypes = [ctypes.c_void_p]
        user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
        user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        user32.PostMessageW.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        user32.CreateWindowExW.restype = ctypes.c_void_p
        user32.LoadIconW.restype = wintypes.HICON
        user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.DestroyIcon.argtypes = [wintypes.HICON]
        user32.DestroyWindow.argtypes = [ctypes.c_void_p]
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        shell32.ExtractIconExW.argtypes = [
            wintypes.LPCWSTR,
            ctypes.c_int,
            ctypes.POINTER(wintypes.HICON),
            ctypes.POINTER(wintypes.HICON),
            wintypes.UINT,
        ]
        shell32.ExtractIconExW.restype = wintypes.UINT
        shell32.Shell_NotifyIconW.argtypes = [
            wintypes.DWORD,
            ctypes.c_void_p,
        ]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        WNDPROC = ctypes.WINFUNCTYPE(
            ctypes.c_ssize_t,
            wintypes.HWND,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        )

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", wintypes.HWND),
                ("message", wintypes.UINT),
                ("wParam", wintypes.WPARAM),
                ("lParam", wintypes.LPARAM),
                ("time", wintypes.DWORD),
                ("pt", wintypes.POINT),
                ("lPrivate", wintypes.DWORD),
            ]

        user32.GetMessageW.argtypes = [
            ctypes.POINTER(MSG),
            ctypes.c_void_p,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t
        user32.DefWindowProcW.argtypes = [
            ctypes.c_void_p,
            wintypes.UINT,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
        user32.RegisterClassExW.restype = wintypes.ATOM
        hinstance = kernel32.GetModuleHandleW(None)
        class_name = "XiaoyingJournalTrayWindow"
        self._wndproc_callback = WNDPROC(self._wndproc)
        window_class = WNDCLASSEXW()
        window_class.cbSize = ctypes.sizeof(WNDCLASSEXW)
        window_class.lpfnWndProc = self._wndproc_callback
        window_class.hInstance = hinstance
        window_class.lpszClassName = class_name
        atom = user32.RegisterClassExW(ctypes.byref(window_class))
        register_error = ctypes.get_last_error()
        if not atom:
            if register_error != 1410:
                raise RuntimeError(
                    f"Could not register tray window class ({register_error})."
                )
        self._hwnd = user32.CreateWindowExW(
            0,
            class_name,
            APP_NAME,
            0,
            0,
            0,
            0,
            0,
            None,
            None,
            hinstance,
            None,
        )
        if not self._hwnd:
            create_error = ctypes.get_last_error()
            raise RuntimeError(
                f"Could not create the tray window ({create_error})."
            )
        self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
        self._load_tray_icons()
        self._add_tray_icon()
        threading.Thread(
            target=self.start_service_and_monitor,
            name="xiaoying-journal-service",
            daemon=True,
        ).start()
        message = MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))
        self._remove_tray_icon()
        if self._large_icon:
            user32.DestroyIcon(self._large_icon)
        if self._small_icon:
            user32.DestroyIcon(self._small_icon)


def configure_logging(root: Path) -> None:
    log_dir = root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "desktop.log"
    logging.basicConfig(
        filename=log_path,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if sys.stdout is None:
        sys.stdout = open(log_path, "a", encoding="utf-8", buffering=1)
    if sys.stderr is None:
        sys.stderr = open(log_path, "a", encoding="utf-8", buffering=1)


def main() -> None:
    root = default_data_root()
    configure_logging(root)
    if "--server" in sys.argv[1:]:
        from app.main import run as run_server

        run_server()
        return
    DesktopTray(root).run()


if __name__ == "__main__":
    main()
