from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any

from .http_fallback import LAST_HTTP_FALLBACK_ERROR, apply_http_fallback, fetch_printer_model_name
from .levels import level_status
from .mibs import (
    OID_HR_DEVICE_STATUS,
    OID_HR_PRINTER_DETECTED_ERROR_STATE,
    OID_HR_PRINTER_STATUS,
    OID_PRT_ALERT_CODE,
    OID_PRT_ALERT_DESCRIPTION,
    OID_PRT_ALERT_SEVERITY,
    OID_SUPPLY_DESC,
    OID_SUPPLY_LEVEL,
    OID_SUPPLY_MAX,
    OID_SYS_DESCR,
    OID_SYS_NAME,
)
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
            warnings = [item for item in (reading.error_info, fallback_error) if item]
            if warnings:
                self.storage.save_warning(ip, "；".join(warnings))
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
        error_info = read_printer_errors(client)

        supplies = build_supply_readings(descs, capacities, levels, self.config)
        supplies = apply_http_fallback(ip, brand, supplies, self.config)
        return PrinterReading(
            ip=ip,
            hostname=hostname,
            description=description,
            brand=brand,
            model=model,
            supplies=supplies,
            error_info=error_info,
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


def read_printer_errors(client: SnmpClient) -> str:
    messages: list[str] = []
    messages.extend(read_host_resource_errors(client))
    messages.extend(read_printer_alerts(client))
    return "；".join(unique_messages(messages))[:500]


def read_host_resource_errors(client: SnmpClient) -> list[str]:
    messages: list[str] = []
    try:
        statuses = client.walk(OID_HR_DEVICE_STATUS, max_rows=32)
        printer_statuses = client.walk(OID_HR_PRINTER_STATUS, max_rows=32)
        error_states = client.walk(OID_HR_PRINTER_DETECTED_ERROR_STATE, max_rows=32)
    except Exception:  # noqa: BLE001 - 状态读取失败不能影响耗材采集
        return messages

    for status in statuses.values():
        text = hr_device_status_text(as_int(status))
        if text:
            messages.append(text)

    for status in printer_statuses.values():
        text = hr_printer_status_text(as_int(status))
        if text:
            messages.append(text)

    for state in error_states.values():
        messages.extend(hr_detected_error_state_text(state))

    return messages


def read_printer_alerts(client: SnmpClient) -> list[str]:
    try:
        severities = client.walk(OID_PRT_ALERT_SEVERITY, max_rows=64)
        codes = client.walk(OID_PRT_ALERT_CODE, max_rows=64)
        descriptions = client.walk(OID_PRT_ALERT_DESCRIPTION, max_rows=64)
    except Exception:  # noqa: BLE001
        return []

    messages: list[str] = []
    suffixes = sorted(
        {oid_suffix(oid, OID_PRT_ALERT_SEVERITY) for oid in severities}
        | {oid_suffix(oid, OID_PRT_ALERT_CODE) for oid in codes}
        | {oid_suffix(oid, OID_PRT_ALERT_DESCRIPTION) for oid in descriptions}
    )
    for suffix in suffixes:
        suffix_tuple = tuple(int(x) for x in suffix.split(".") if x)
        severity = as_int(severities.get(tuple(OID_PRT_ALERT_SEVERITY) + suffix_tuple))
        code = as_int(codes.get(tuple(OID_PRT_ALERT_CODE) + suffix_tuple))
        description = str(descriptions.get(tuple(OID_PRT_ALERT_DESCRIPTION) + suffix_tuple) or "").strip()
        if severity not in (3, 4) and not description:
            continue
        label = prt_alert_code_text(code)
        if description and description not in label:
            label = f"{label}：{description}" if label else description
        if label:
            messages.append(label)
    return messages


def unique_messages(messages: list[str]) -> list[str]:
    result: list[str] = []
    seen: set[str] = set()
    for message in messages:
        value = str(message).strip()
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def hr_device_status_text(value: int | None) -> str:
    return {
        3: "",
        4: "设备警告",
        5: "设备测试中",
        6: "设备不可用",
        7: "设备关闭",
    }.get(value, "")


def hr_printer_status_text(value: int | None) -> str:
    return {
        1: "",
        2: "",
        3: "",
        4: "打印机预热中",
        5: "打印机停止打印",
    }.get(value, "")


def hr_detected_error_state_text(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, bytes):
        raw = value
    else:
        text = str(value)
        try:
            raw = bytes.fromhex(text)
        except ValueError:
            raw = bytes(ord(ch) & 0xFF for ch in text)

    labels = [
        "缺纸",
        "无墨粉",
        "门打开",
        "卡纸",
        "离线",
        "需要维护",
        "输出托盘满",
        "输入托盘缺失",
        "输出托盘缺失",
        "打印机标记器异常",
    ]
    found: list[str] = []
    for index, label in enumerate(labels):
        byte_index = index // 8
        bit_index = 7 - (index % 8)
        if byte_index < len(raw) and raw[byte_index] & (1 << bit_index):
            found.append(label)
    return found


def prt_alert_code_text(value: int | None) -> str:
    return {
        3: "门打开",
        4: "门关闭",
        5: "加纸",
        6: "更换输入托盘",
        8: "纸张卡纸",
        9: "输入托盘缺失",
        10: "输出托盘满",
        11: "输出托盘缺失",
        12: "标记器耗材缺失",
        13: "标记器耗材低",
        14: "标记器耗材空",
        15: "标记器废粉盒满",
        16: "标记器废粉盒缺失",
        17: "感光鼓异常",
        18: "定影器异常",
        19: "输入错误",
        20: "输出错误",
        21: "标记器错误",
        22: "介质路径错误",
        23: "介质路径故障",
        24: "解释器内存增加",
        25: "解释器内存减少",
        26: "解释器资源添加",
        27: "解释器资源删除",
        28: "解释器资源可用",
    }.get(value, f"打印机告警 {value}" if value is not None else "")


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
