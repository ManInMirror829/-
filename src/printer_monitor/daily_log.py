from __future__ import annotations

import csv
import datetime as dt
import threading
import time
from pathlib import Path
from typing import Any

from .config import project_path
from .storage import Storage


DEFAULT_LOG_TIMES = ("09:00", "18:00")
DEFAULT_LOG_PATH = "data/consumable_logs"
EXCLUDED_SUPPLY_WORDS = (
    "drum",
    "drum unit",
    "imaging",
    "photoconductor",
    "硒鼓",
    "感光鼓",
    "鼓组件",
    "成像",
)


class DailyConsumableLogger:
    def __init__(self, config: dict[str, Any], storage: Storage) -> None:
        self.config = config
        self.storage = storage
        log_config = config.get("consumable_log", {})
        self.enabled = bool(log_config.get("enabled", True))
        self.times = tuple(str(item) for item in log_config.get("times", DEFAULT_LOG_TIMES))
        self.output_dir = project_path(str(log_config.get("path", DEFAULT_LOG_PATH)))
        self._last_run_keys: set[str] = set()

    def start(self) -> None:
        if not self.enabled:
            return
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self) -> None:
        while True:
            now = dt.datetime.now()
            current_time = now.strftime("%H:%M")
            run_key = f"{now.date().isoformat()} {current_time}"
            if current_time in self.times and run_key not in self._last_run_keys:
                self.write_snapshot(now)
                self._last_run_keys.add(run_key)
            self._clear_old_run_keys(now.date())
            time.sleep(30)

    def _clear_old_run_keys(self, today: dt.date) -> None:
        today_prefix = today.isoformat()
        self._last_run_keys = {key for key in self._last_run_keys if key.startswith(today_prefix)}

    def write_snapshot(self, timestamp: dt.datetime | None = None) -> Path:
        timestamp = timestamp or dt.datetime.now()
        rows = consumable_rows(self.storage.dashboard())
        self.output_dir.mkdir(parents=True, exist_ok=True)
        path = self.output_dir / f"耗材日志-{timestamp:%Y-%m-%d}.csv"
        write_header = not path.exists()

        with path.open("a", newline="", encoding="utf-8-sig") as fh:
            writer = csv.writer(fh)
            if write_header:
                writer.writerow(["记录时间", "IP", "型号", "耗材名称", "余量", "状态"])
            for row in rows:
                writer.writerow(
                    [
                        timestamp.strftime("%Y-%m-%d %H:%M:%S"),
                        row["ip"],
                        row["model"],
                        row["supply_name"],
                        row["percentage"],
                        row["status"],
                    ]
                )

        return path


def consumable_rows(printers: list[dict[str, Any]]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for printer in printers:
        model = str(printer.get("model") or printer.get("description") or "").strip()
        for supply in printer.get("supplies", []):
            name = str(supply.get("name") or "").strip()
            if not name or is_drum_supply(name):
                continue
            rows.append(
                {
                    "ip": str(printer.get("ip") or ""),
                    "model": model,
                    "supply_name": name,
                    "percentage": percentage_text(supply.get("percentage")),
                    "status": status_text(str(supply.get("status") or "unknown")),
                }
            )
    return rows


def is_drum_supply(name: str) -> bool:
    lower = name.lower()
    return any(word in lower or word in name for word in EXCLUDED_SUPPLY_WORDS)


def percentage_text(value: Any) -> str:
    if value is None:
        return "未知"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "未知"
    return f"{number:g}%"


def status_text(status: str) -> str:
    return {"ok": "正常", "warning": "偏低", "critical": "严重", "unknown": "未知"}.get(status, status)
