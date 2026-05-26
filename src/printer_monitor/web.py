from __future__ import annotations

import json
import socket
import threading
import time
import traceback
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .collector import PrinterCollector
from .discovery import configured_ips, floor_ips, floor_options
from .storage import Storage, now_iso


STATIC_DIR = Path(__file__).resolve().parent / "static"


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
            self.collector_state.result = collector.collect_ips(scan_ips, scope=f"{floor} 楼扫描")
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
