from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from .http_fallback import LAST_HTTP_FALLBACK_ERROR, apply_http_fallback, fetch_printer_model_name
from .levels import level_status
from .mibs import OID_SUPPLY_DESC, OID_SUPPLY_LEVEL, OID_SUPPLY_MAX, OID_SYS_DESCR, OID_SYS_NAME
from .models import PrinterReading, SupplyReading
from .snmp import SnmpClient
from .storage import Storage, now_iso


class PrinterCollector:
    def __init__(self, config: dict[str, Any], storage: Storage) -> None:
        self.config = config
        self.storage = storage

    def collect_all(self) -> dict[str, Any]:
        ips = self.storage.managed_ips()
        if not ips:
            ips = [str(ip).strip() for ip in self.config.get("printers", {}).get("manual_ips", []) if str(ip).strip()]
            for ip in ips:
                self.storage.add_printer(ip)
        return self.collect_ips(ips, scope="已添加设备")

    def collect_ips(self, ips: list[str], scope: str = "自定义") -> dict[str, Any]:
        summary: dict[str, Any] = {"total": len(ips), "ok": 0, "failed": 0, "items": []}

        workers = max(1, int(self.config.get("collection", {}).get("scan_workers", 32)))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(self.collect_one, ip): ip for ip in ips}
            for future in as_completed(futures):
                result = future.result()
                summary["items"].append(result)
                if result["ok"]:
                    summary["ok"] += 1
                else:
                    summary["failed"] += 1

        summary["items"].sort(key=lambda item: tuple(int(part) for part in item["ip"].split(".") if part.isdigit()))
        summary["scope"] = scope
        return summary

    def collect_one(self, ip: str) -> dict[str, Any]:
        collected_at = now_iso()
        try:
            reading = self._read_printer(ip)
            self.storage.save_success(reading, collected_at)
            fallback_error = LAST_HTTP_FALLBACK_ERROR.get(ip)
            if fallback_error:
                self.storage.save_warning(ip, fallback_error)
            return {"ip": ip, "ok": True, "supplies": len(reading.supplies)}
        except Exception as exc:  # noqa: BLE001 - 一台打印机失败不能影响其他设备
            self.storage.save_failure(ip, str(exc))
            return {"ip": ip, "ok": False, "error": str(exc)}

    def _read_printer(self, ip: str) -> PrinterReading:
        snmp_config = self.config.get("snmp", {})
        client = SnmpClient(
            ip,
            community=str(snmp_config.get("community", "public")),
            version=str(snmp_config.get("version", "2c")),
            timeout=float(snmp_config.get("timeout_seconds", 1.5)),
            retries=int(snmp_config.get("retries", 1)),
        )

        base = client.get_many([OID_SYS_DESCR, OID_SYS_NAME])
        description = str(base.get(OID_SYS_DESCR) or "")
        hostname = str(base.get(OID_SYS_NAME) or "")
        brand, model = detect_brand(description)
        http_model = fetch_printer_model_name(
            ip,
            brand=brand,
            timeout=float(self.config.get("http_fallback", {}).get("model_timeout_seconds", 4.0)),
        )
        if http_model and (is_generic_model(model) or brand in {"HP", "Brother"}):
            model = http_model
            if not brand:
                brand = detect_brand(http_model)[0]

        descs = client.walk(OID_SUPPLY_DESC)
        capacities = client.walk(OID_SUPPLY_MAX)
        levels = client.walk(OID_SUPPLY_LEVEL)

        supplies = build_supply_readings(descs, capacities, levels, self.config)
        supplies = apply_http_fallback(ip, brand, supplies, self.config)
        return PrinterReading(
            ip=ip,
            hostname=hostname,
            description=description,
            brand=brand,
            model=model,
            supplies=supplies,
        )


def build_supply_readings(
    descs: dict[tuple[int, ...], Any],
    capacities: dict[tuple[int, ...], Any],
    levels: dict[tuple[int, ...], Any],
    config: dict[str, Any],
) -> list[SupplyReading]:
    suffixes = sorted(
        {oid_suffix(oid, OID_SUPPLY_DESC) for oid in descs}
        | {oid_suffix(oid, OID_SUPPLY_MAX) for oid in capacities}
        | {oid_suffix(oid, OID_SUPPLY_LEVEL) for oid in levels}
    )

    readings: list[SupplyReading] = []
    for suffix in suffixes:
        suffix_tuple = tuple(int(x) for x in suffix.split(".") if x)
        desc_oid = tuple(OID_SUPPLY_DESC) + suffix_tuple
        max_oid = tuple(OID_SUPPLY_MAX) + suffix_tuple
        level_oid = tuple(OID_SUPPLY_LEVEL) + suffix_tuple

        name = str(descs.get(desc_oid) or f"耗材 {suffix}")
        capacity = as_int(capacities.get(max_oid))
        current_level = as_int(levels.get(level_oid))
        percentage = normalize_percentage(current_level, capacity)
        readings.append(
            SupplyReading(
                key=suffix,
                name=name,
                capacity=capacity,
                current_level=current_level,
                percentage=percentage,
                status=level_status(percentage, config),
            )
        )

    return readings


def oid_suffix(oid: tuple[int, ...], base: tuple[int, ...]) -> str:
    return ".".join(str(x) for x in oid[len(base) :])


def as_int(value: Any) -> int | None:
    return value if isinstance(value, int) else None


def normalize_percentage(level: int | None, capacity: int | None) -> float | None:
    if level is None or capacity is None:
        return None
    if level < 0 or capacity <= 0:
        return None
    if capacity == 100 and 0 <= level <= 100:
        return float(level)
    if level <= capacity:
        return round(level * 100.0 / capacity, 1)
    return None


def detect_brand(description: str) -> tuple[str, str]:
    text = (description or "").strip()
    lower = text.lower()
    brand_map = {
        "hewlett-packard": "HP",
        "hp": "HP",
        "canon": "Canon",
        "brother": "Brother",
        "epson": "Epson",
        "ricoh": "Ricoh",
        "xerox": "Xerox",
        "fuji": "Fuji",
        "kyocera": "Kyocera",
        "konica": "Konica",
        "sharp": "Sharp",
        "samsung": "Samsung",
        "lexmark": "Lexmark",
        "pantum": "Pantum",
        "奔图": "奔图",
    }

    brand = ""
    for needle, name in brand_map.items():
        if needle in lower or needle in text:
            brand = name
            break

    model = extract_model_from_description(text) or (text.splitlines()[0][:120] if text else "")
    return brand, model


def extract_model_from_description(description: str) -> str:
    text = (description or "").strip()
    if not text:
        return ""

    pid_match = re_search(r"\bPID\s*:\s*([^,\r\n]+)", text)
    if pid_match:
        return pid_match[:120]

    hp_match = re_search(r"\bHP\s+(?:Color\s+)?(?:LaserJet|OfficeJet|DeskJet|ENVY)[^,\r\n]+", text)
    if hp_match:
        return hp_match[:120]

    return ""


def is_generic_model(model: str) -> bool:
    lower = (model or "").lower()
    return (
        not lower
        or "ethernet multi-environment" in lower
        or ("nc-" in lower and "firmware" in lower)
    )


def re_search(pattern: str, text: str) -> str:
    match = re.search(pattern, text, flags=re.IGNORECASE)
    return match.group(1 if match.lastindex else 0).strip() if match else ""
