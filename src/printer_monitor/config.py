from __future__ import annotations

import json
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "configs" / "config.json"

DEFAULT_CONFIG: dict[str, Any] = {
    "server": {
        "host": "127.0.0.1",
        "port": 8765,
    },
    "snmp": {
        "community": "public",
        "version": "2c",
        "timeout_seconds": 1.5,
        "retries": 1,
    },
    "collection": {
        "interval_minutes": 60,
        "low_level_warning": 30,
        "low_level_critical": 15,
        "scan_limit_per_network": 254,
        "scan_workers": 32,
    },
    "printers": {
        "auto_discover_local_networks": False,
        "floors": {
            "west-8": "10.90.8.0/24",
            "west-9": "10.90.9.0/24",
            "west-10": "10.90.10.0/24",
            "west-11": "10.90.11.0/24",
            "west-12": "10.90.12.0/24",
            "west-15": "10.90.15.0/24",
            "west-16": "10.90.16.0/24",
            "east-10": "10.100.10.0/24",
            "east-11": "10.100.11.0/24",
            "east-12": "10.100.12.0/24",
            "east-15": "10.100.15.0/24",
            "east-16": "10.100.16.0/24",
            "east-17": "10.100.17.0/24",
            "center-12-15": "10.80.12.0/24",
            "center-13-16": "10.80.13.0/24",
            "center-14-17": "10.80.14.0/24",
            "center-15-19": "10.80.15.0/24",
            "center-17-21": "10.80.17.0/24",
        },
        "manual_ips": [],
        "networks": [],
    },
    "database": {
        "path": "data/printer_monitor.sqlite3",
    },
    "http_fallback": {
        "enabled": True,
        "brother_toner_max_height": 50,
        "manual_levels": {},
    },
    "consumable_log": {
        "enabled": True,
        "times": ["09:00", "18:00"],
        "path": "data/consumable_logs",
    },
}


def load_config(path: Path | None = None) -> dict[str, Any]:
    config_path = path or DEFAULT_CONFIG_PATH
    if not config_path.exists():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")

    with config_path.open("r", encoding="utf-8") as fh:
        config = json.load(fh)

    config["_config_path"] = str(config_path)
    return config


def project_path(raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path
