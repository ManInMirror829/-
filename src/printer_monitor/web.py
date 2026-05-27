from __future__ import annotations

import json
import os
import socket
import tempfile
import threading
import time
import traceback
import urllib.parse
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .collector import PrinterCollector
from .discovery import configured_ips, floor_ips, floor_options
from .storage import Storage, now_iso


STATIC_DIR = Path(__file__).resolve().parent / "static"
DRIVER_SHARE_DIR = Path(r"\\10.90.9.186\打印机驱动")
DRIVER_PACKAGE_NAMES = {
    "TOSHIBA e-STUDIO5015AC",
    "DCP-7180DN.EXE",
    "FUJI XEROX DocuCentre SC2022.exe",
    "FUJIFILM Apeos C2450 S.exe",
    "HL-2560DN.EXE",
    "KONICA MINOLTA 205i",
    "HP Color Laser MFP 179fnw.exe",
    "HP Color LaserJet M254dw.exe",
    "HP Color LaserJet MFP M180n.exe",
    "HP Color LaserJet Pro MFP M479fdw.exe",
    "HP LaserJet Pro 4004dn.exe",
    "HP LaserJet Pro M305dn.exe",
    "HP LaserJet Pro M404dn.exe",
    "MFC-J3940DW.EXE",
}
DRIVER_PACKAGE_LOOKUP = {name.lower(): name for name in DRIVER_PACKAGE_NAMES}


class CollectorState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.running = False
        self.result: dict[str, Any] | None = None
        self.error: str | None = None
        self.time: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "running": self.running,
            "result": self.result,
            "error": self.error,
            "time": self.time,
        }


class MonitorApp:
    def __init__(self, config: dict[str, Any], storage: Storage) -> None:
        self.config = config
        self.storage = storage
        self.collector_state = CollectorState()

    def collect_background(self, floor: str | None = None) -> None:
        if not self.collector_state.lock.acquire(blocking=False):
            return

        self.collector_state.running = True
        self.collector_state.error = None
        self.collector_state.time = now_iso()
        try:
            collector = PrinterCollector(self.config, self.storage)
            self.collector_state.result = collector.collect_all()
        except Exception:  # noqa: BLE001
            self.collector_state.error = traceback.format_exc()
        finally:
            self.collector_state.running = False
            self.collector_state.lock.release()

    def scan_floor_background(self, floor: str) -> None:
        if not self.collector_state.lock.acquire(blocking=False):
            return

        self.collector_state.running = True
        self.collector_state.error = None
        self.collector_state.time = now_iso()
        try:
            collector = PrinterCollector(self.config, self.storage)
            scan_ips = floor_ips(self.config, floor)
            label = next((item["label"] for item in floor_options(self.config) if item["floor"] == floor), floor)
            self.collector_state.result = collector.collect_ips(scan_ips, scope=f"{label} 扫描")
        except Exception:  # noqa: BLE001
            self.collector_state.error = traceback.format_exc()
        finally:
            self.collector_state.running = False
            self.collector_state.lock.release()

    def start_scheduler(self) -> None:
        minutes = float(self.config.get("collection", {}).get("interval_minutes", 60))
        if minutes <= 0:
            return

        def loop() -> None:
            time.sleep(3)
            while True:
                if self.storage.managed_ips():
                    self.collect_background()
                time.sleep(max(60, minutes * 60))

        threading.Thread(target=loop, daemon=True).start()


class MonitorServer(ThreadingHTTPServer):
    def __init__(self, server_address: tuple[str, int], app: MonitorApp) -> None:
        super().__init__(server_address, RequestHandler)
        self.app = app


class RequestHandler(BaseHTTPRequestHandler):
    server_version = "PrinterInkMonitor/0.1"

    @property
    def app(self) -> MonitorApp:
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, fmt: str, *args: Any) -> None:
        print("[%s] %s" % (now_iso(), fmt % args))

    def handle(self) -> None:
        try:
            super().handle()
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError, socket.timeout):
            pass

    def do_GET(self) -> None:  # noqa: N802
        path = urllib.parse.urlparse(self.path).path

        if path == "/":
            self._file_response(STATIC_DIR / "index.html", "text/html; charset=utf-8")
            return
        if path == "/assets/app.css":
            self._file_response(STATIC_DIR / "app.css", "text/css; charset=utf-8")
            return
        if path == "/assets/app.js":
            self._file_response(STATIC_DIR / "app.js", "application/javascript; charset=utf-8")
            return
        if path.startswith("/drivers/"):
            requested = urllib.parse.unquote(path.removeprefix("/drivers/"))
            self._driver_response(requested)
            return
        if path == "/api/printers":
            self._json_response(
                {
                    "printers": self.app.storage.dashboard(),
                    "last_collect": self.app.collector_state.as_dict(),
                }
            )
            return
        if path == "/api/config":
            self._json_response(
                {
                    "config": self.app.config,
                    "configured_ips": configured_ips(self.app.config),
                    "floors": floor_options(self.app.config),
                }
            )
            return

        self.send_error(404, "Not found")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/collect":
            if not self.app.collector_state.running:
                threading.Thread(target=self.app.collect_background, daemon=True).start()
            self._json_response({"ok": True, "running": True})
            return
        if path == "/api/scan-floor":
            query = urllib.parse.parse_qs(parsed.query)
            floor = (query.get("floor") or [""])[0]
            if not floor:
                self._json_response({"ok": False, "error": "missing floor"}, code=400)
                return
            if not self.app.collector_state.running:
                threading.Thread(target=self.app.scan_floor_background, args=(floor,), daemon=True).start()
            self._json_response({"ok": True, "running": True})
            return
        if path == "/api/add-printer":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8") if length else "{}"
                payload = json.loads(body)
                ip = str(payload.get("ip", "")).strip()
                if not ip:
                    self._json_response({"ok": False, "error": "missing ip"}, code=400)
                    return
                self.app.storage.add_printer(ip)
                result = PrinterCollector(self.app.config, self.app.storage).collect_one(ip)
                self._json_response({"ok": True, "result": result})
                return
            except Exception as exc:  # noqa: BLE001
                self._json_response({"ok": False, "error": str(exc)}, code=500)
                return
        if path == "/api/note":
            try:
                length = int(self.headers.get("Content-Length", "0"))
                body = self.rfile.read(length).decode("utf-8") if length else "{}"
                payload = json.loads(body)
                ip = str(payload.get("ip", "")).strip()
                note = str(payload.get("note", "")).strip()
                if not ip:
                    self._json_response({"ok": False, "error": "missing ip"}, code=400)
                    return
                self.app.storage.save_note(ip, note)
                self._json_response({"ok": True})
                return
            except Exception as exc:  # noqa: BLE001
                self._json_response({"ok": False, "error": str(exc)}, code=500)
                return
        self.send_error(404, "Not found")

    def _json_response(self, payload: Any, code: int = 200) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _file_response(self, path: Path, content_type: str) -> None:
        raw = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _driver_response(self, requested: str) -> None:
        requested = requested.strip().replace("\\", "/")
        if not requested or "/" in requested or requested in {".", ".."}:
            self.send_error(400, "Invalid driver package")
            return

        package_name = DRIVER_PACKAGE_LOOKUP.get(requested.lower())
        if not package_name:
            self.send_error(404, "Driver package not configured")
            return

        package_path = DRIVER_SHARE_DIR / package_name
        if not package_path.exists():
            self.send_error(404, f"Driver package not found: {package_name}")
            return

        if package_path.is_dir():
            zip_path = self._zip_driver_dir(package_path)
            self._stream_download(zip_path, f"{package_name}.zip", "application/zip", cleanup=True)
            return

        self._stream_download(package_path, package_name, "application/octet-stream")

    def _zip_driver_dir(self, source_dir: Path) -> Path:
        fd, zip_name = tempfile.mkstemp(prefix="printer-driver-", suffix=".zip")
        os.close(fd)
        zip_path = Path(zip_name)
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for child in source_dir.rglob("*"):
                if child.is_file():
                    archive.write(child, Path(source_dir.name) / child.relative_to(source_dir))
        return zip_path

    def _stream_download(self, path: Path, download_name: str, content_type: str, cleanup: bool = False) -> None:
        encoded_name = urllib.parse.quote(download_name)
        fallback_name = download_name.encode("ascii", "ignore").decode("ascii") or "driver"
        fallback_name = fallback_name.replace('"', "")
        try:
            size = path.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Disposition", f'attachment; filename="{fallback_name}"; filename*=UTF-8\'\'{encoded_name}')
            self.send_header("Content-Length", str(size))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            with path.open("rb") as file:
                while True:
                    chunk = file.read(1024 * 1024)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        finally:
            if cleanup:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
