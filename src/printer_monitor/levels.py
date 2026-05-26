from __future__ import annotations

from typing import Any


def level_status(percentage: float | None, config: dict[str, Any]) -> str:
    collection = config.get("collection", {})
    if percentage is None:
        return "unknown"
    if percentage < float(collection.get("low_level_critical", 15)):
        return "critical"
    if percentage < float(collection.get("low_level_warning", 30)):
        return "warning"
    return "ok"
