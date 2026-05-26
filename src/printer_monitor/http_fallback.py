from __future__ import annotations

import gzip
import re
import ssl
import urllib.error
import urllib.request
import zlib
from html import unescape
from typing import Iterable

from .levels import level_status
from .models import SupplyReading


STATUS_PATHS = (
    "/general/status.html",
    "/general/status.xml",
    "/etc/mnt_info.html",
)

HP_STATUS_PATHS = (
    "/",
    "/hp/device/this.LCDispatcher?nav=hp.Supplies",
    "/hp/device/DeviceStatus/Index",
    "/hp/device/InternalPages/Index?id=SuppliesStatus",
)

BROTHER_MODEL_PATHS = (
    "/home/status.html",
    "/general/status.html",
    "/",
)

HP_MODEL_PATHS = (
    "/DevMgmt/ProductConfigDyn.xml",
    "/",
    "/hp/device/this.LCDispatcher?nav=hp.Home",
    "/hp/device/DeviceStatus/Index",
)

MODEL_PATHS = (
    "/",
    "/home/status.html",
    "/general/status.html",
    "/hp/device/this.LCDispatcher?nav=hp.Home",
    "/hp/device/DeviceStatus/Index",
)

LAST_HTTP_FALLBACK_ERROR: dict[str, str] = {}

COLOR_NAMES = {
    "black": "black",
    "bk": "black",
    "k": "black",
    "cyan": "cyan",
    "c": "cyan",
    "magenta": "magenta",
    "m": "magenta",
    "yellow": "yellow",
    "y": "yellow",
}

MODEL_NOISE_PATTERNS = (
    r"\s*(?:Please\s+configure\s+the\s+password|请配置密码|請配置密碼)\s*[>＞]+.*$",
    r"\s*(?:Login|登录|登入)\s*$",
)


def fetch_printer_model_name(ip: str, brand: str = "", timeout: float = 4.0) -> str | None:
    paths = model_paths_for_brand(brand)
    for scheme in ("http", "https"):
        for path in paths:
            html, _error = fetch_text(f"{scheme}://{ip}{path}", timeout=timeout)
            if not html:
                continue
            model = parse_printer_model_name(html)
            if model:
                return model
    return None


def model_paths_for_brand(brand: str) -> tuple[str, ...]:
    brand_lower = (brand or "").lower()
    if "brother" in brand_lower:
        return BROTHER_MODEL_PATHS
    if brand_lower == "hp" or "hewlett" in brand_lower:
        return HP_MODEL_PATHS
    return MODEL_PATHS


def parse_printer_model_name(html: str) -> str | None:
    text = unescape(html)
    patterns = (
        r"<(?:\w+:)?MakeAndModel>\s*([\s\S]*?)\s*</(?:\w+:)?MakeAndModel>",
        r"<(?:\w+:)?MakeAndModelBase>\s*([\s\S]*?)\s*</(?:\w+:)?MakeAndModelBase>",
        r"<div\b[^>]*\bid=[\"']banner-section-title[\"'][^>]*>[\s\S]*?<h1\b[^>]*>([\s\S]*?)</h1>",
        r"<div\b[^>]*\bid=[\"']modelName[\"'][^>]*>([\s\S]*?)</div>",
        r"<h1\b[^>]*>([\s\S]*?)</h1>",
    )
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if not match:
            continue
        value = clean_html_text(match.group(1))
        if is_likely_model_name(value):
            return value
    return None


def clean_html_text(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text)
    return clean_model_name(text)


def clean_model_name(text: str) -> str:
    value = (text or "").strip()
    for pattern in MODEL_NOISE_PATTERNS:
        value = re.sub(pattern, "", value, flags=re.IGNORECASE).strip()
    return value


def is_likely_model_name(value: str) -> bool:
    if not value:
        return False
    lower = value.lower()
    blocked = ("embedded web server", "login", "status", "home", "printer", "support")
    if any(word in lower for word in blocked) and not re.search(r"\b(?:hp|laserjet|officejet|deskjet|dcp|mfc|hl)\b", lower):
        return False
    return bool(re.search(r"[A-Z]{1,}[A-Z0-9-]{2,}|\d{3,}", value, flags=re.IGNORECASE))


def apply_http_fallback(ip: str, brand: str, supplies: list[SupplyReading], config: dict) -> list[SupplyReading]:
    LAST_HTTP_FALLBACK_ERROR.pop(ip, None)
    fallback_config = config.get("http_fallback", {})
    if fallback_config.get("enabled", True) is False:
        return supplies

    brand_lower = (brand or "").lower()
    if "brother" in brand_lower:
        return apply_brother_fallback(ip, supplies, config, fallback_config)
    if brand_lower == "hp" or "hewlett" in brand_lower:
        return apply_hp_fallback(ip, supplies, config, fallback_config)
    return supplies


def apply_brother_fallback(
    ip: str,
    supplies: list[SupplyReading],
    config: dict,
    fallback_config: dict,
) -> list[SupplyReading]:
    max_height = float(fallback_config.get("brother_toner_max_height", 50))
    levels = manual_brother_levels(ip, fallback_config, max_height) or fetch_brother_toner_levels(
        ip,
        timeout=float(config.get("snmp", {}).get("timeout_seconds", 1.5)),
        max_height=max_height,
    )
    if not levels:
        LAST_HTTP_FALLBACK_ERROR[ip] = "Brother HTTP fallback did not find tonerremain data"
        return supplies

    patched: list[SupplyReading] = []
    patched_colors: set[str] = set()
    for supply in supplies:
        color = supply_color(supply.name)
        if is_toner_supply(supply.name) and color in levels:
            percentage = levels[color]
            patched.append(
                SupplyReading(
                    key=supply.key,
                    name=supply.name,
                    capacity=supply.capacity,
                    current_level=supply.current_level,
                    percentage=percentage,
                    status=level_status(percentage, config),
                )
            )
            patched_colors.add(color)
        else:
            patched.append(supply)

    for color, percentage in levels.items():
        if color in patched_colors:
            continue
        patched.append(
            SupplyReading(
                key=f"http.brother.toner.{color}",
                name=f"{color.title()} Toner Cartridge",
                capacity=None,
                current_level=None,
                percentage=percentage,
                status=level_status(percentage, config),
            )
        )

    return patched


def apply_hp_fallback(
    ip: str,
    supplies: list[SupplyReading],
    config: dict,
    fallback_config: dict,
) -> list[SupplyReading]:
    timeout = float(config.get("snmp", {}).get("timeout_seconds", 1.5))
    attention_marker = fetch_hp_attention_marker(ip, timeout=timeout)
    zero_means_unknown = fallback_config.get("hp_zero_level_means_unknown", True) is not False
    if not attention_marker and not zero_means_unknown:
        return supplies

    patched: list[SupplyReading] = []
    for supply in supplies:
        should_mark_unknown = is_toner_supply(supply.name) and (
            attention_marker or is_hp_unknown_zero_level(supply)
        )
        if should_mark_unknown:
            patched.append(
                SupplyReading(
                    key=supply.key,
                    name=supply.name,
                    capacity=supply.capacity,
                    current_level=supply.current_level,
                    percentage=None,
                    status=level_status(None, config),
                )
            )
        else:
            patched.append(supply)
    return patched


def fetch_hp_attention_marker(ip: str, timeout: float = 1.5) -> bool:
    for scheme in ("http", "https"):
        for path in HP_STATUS_PATHS:
            html, _error = fetch_text(f"{scheme}://{ip}{path}", timeout=timeout)
            if html and parse_hp_attention_marker(html):
                return True
    return False


def parse_hp_attention_marker(html: str) -> bool:
    text = unescape(html)
    return bool(
        re.search(r"<td\b[^>]*>\s*!\s*</td>", text, flags=re.IGNORECASE)
        and re.search(r"height\s*:\s*11px|width\s*:\s*98%", text, flags=re.IGNORECASE)
    )


def is_hp_unknown_zero_level(supply: SupplyReading) -> bool:
    return (
        supply.percentage == 0
        and supply.capacity == 100
        and supply.current_level == 0
        and is_hp_cartridge_code(supply.name)
    )


def manual_brother_levels(ip: str, fallback_config: dict, max_height: float) -> dict[str, float]:
    manual = fallback_config.get("manual_levels", {}).get(ip)
    if not isinstance(manual, dict) or max_height <= 0:
        return {}

    levels: dict[str, float] = {}
    for raw_color, raw_height in manual.items():
        color = COLOR_NAMES.get(str(raw_color).lower())
        if not color:
            continue
        try:
            height = float(raw_height)
        except (TypeError, ValueError):
            continue
        levels[color] = round(max(0.0, min(100.0, height * 100.0 / max_height)), 1)
    return levels


def is_toner_supply(name: str) -> bool:
    lower = (name or "").lower()
    toner_words = ("toner", "cartridge", "ink", "black", "cyan", "magenta", "yellow")
    excluded_words = ("drum", "unit", "absorber", "waste", "maintenance")
    if any(word in lower for word in excluded_words):
        return False
    return any(word in lower for word in toner_words) or is_hp_cartridge_code(name)


def is_hp_cartridge_code(name: str) -> bool:
    return bool(re.search(r"\b[A-Z]{1,3}\d{2,5}[A-Z]\b", name or "", flags=re.IGNORECASE))


def supply_color(name: str) -> str | None:
    lower = (name or "").lower()
    if "black" in lower or re.search(r"\bbk\b|\bk\b", lower):
        return "black"
    if "cyan" in lower or re.search(r"\bc\b", lower):
        return "cyan"
    if "magenta" in lower or re.search(r"\bm\b", lower):
        return "magenta"
    if "yellow" in lower or re.search(r"\by\b", lower):
        return "yellow"
    if "toner" in lower or "cartridge" in lower:
        return "black"
    return None


def fetch_brother_toner_levels(ip: str, timeout: float = 1.5, max_height: float = 50) -> dict[str, float]:
    errors: list[str] = []
    for scheme in ("http", "https"):
        for path in STATUS_PATHS:
            url = f"{scheme}://{ip}{path}"
            html, error = fetch_text(url, timeout=timeout)
            if not html:
                if error:
                    errors.append(f"{url}: {error}")
                continue
            levels = parse_brother_toner_levels(html, max_height=max_height)
            if levels:
                return levels
            errors.append(f"{url}: no tonerremain data")
    LAST_HTTP_FALLBACK_ERROR[ip] = "; ".join(errors[-4:]) if errors else "no Brother status page response"
    return {}


def fetch_brother_toner_level(ip: str, timeout: float = 1.5, max_height: float = 50) -> float | None:
    levels = fetch_brother_toner_levels(ip, timeout=timeout, max_height=max_height)
    return levels.get("black") or next(iter(levels.values()), None)


def fetch_text(url: str, timeout: float) -> tuple[str | None, str | None]:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/125.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "Connection": "close",
        },
    )
    try:
        context = ssl._create_unverified_context() if url.lower().startswith("https://") else None
        with urllib.request.urlopen(request, timeout=timeout, context=context) as response:
            raw = response.read(256_000)
            encoding_header = str(response.headers.get("Content-Encoding", "")).lower()
    except Exception as exc:  # noqa: BLE001 - expose concise device HTTP reason in UI
        return None, str(exc)

    try:
        if "gzip" in encoding_header or raw.startswith(b"\x1f\x8b"):
            raw = gzip.decompress(raw)
        elif "deflate" in encoding_header:
            raw = zlib.decompress(raw)
    except Exception as exc:  # noqa: BLE001 - keep HTTP failure visible in UI
        return None, f"decompress failed: {exc}"

    for encoding in ("utf-8", "gb18030", "shift_jis", "latin1"):
        try:
            return raw.decode(encoding), None
        except UnicodeDecodeError:
            continue
    return raw.decode("latin1", errors="ignore"), None


def parse_brother_toner_level(html: str, max_height: float = 50) -> float | None:
    levels = parse_brother_toner_levels(html, max_height=max_height)
    return levels.get("black") or next(iter(levels.values()), None)


def parse_brother_toner_levels(html: str, max_height: float = 50) -> dict[str, float]:
    text = unescape(html)
    levels = parse_tonerremain_images(text, max_height=max_height)
    if levels:
        return levels

    single = parse_near_toner_label(text, max_height=max_height)
    if single is not None:
        return {"black": single}

    single = parse_bar_dimensions(text)
    if single is not None:
        return {"black": single}

    single = parse_percent_text(text)
    if single is not None:
        return {"black": single}

    return {}


def parse_tonerremain_images(html: str, max_height: float = 50) -> dict[str, float]:
    tags = re.findall(r"<img\b[^>]*\bclass=[\"'][^\"']*\btonerremain\b[^\"']*[\"'][^>]*>", html, flags=re.IGNORECASE)
    if not tags:
        return {}

    parsed: list[tuple[str | None, float]] = []
    for tag in tags:
        height = tag_number(tag, "height")
        if height is None or max_height <= 0:
            continue
        color = color_from_tag(tag)
        percentage = round(max(0.0, min(100.0, height * 100.0 / max_height)), 1)
        parsed.append((color, percentage))

    if not parsed:
        return {}

    labels = labels_after_toner_table(html)
    result: dict[str, float] = {}
    for index, (color, percentage) in enumerate(parsed):
        resolved = color
        if resolved is None and index < len(labels):
            resolved = COLOR_NAMES.get(labels[index].lower())
        if resolved is None and len(parsed) == 1:
            resolved = "black"
        if resolved:
            result[resolved] = percentage
    return result


def color_from_tag(tag: str) -> str | None:
    lower = tag.lower()
    for token, color in COLOR_NAMES.items():
        if re.search(rf"\b{re.escape(token)}\b", lower) or f"{token}.gif" in lower:
            return color
    return None


def tag_number(tag: str, name: str) -> float | None:
    match = re.search(rf"\b{name}=[\"']?(\d+(?:\.\d+)?)", tag, flags=re.IGNORECASE)
    return float(match.group(1)) if match else None


def labels_after_toner_table(html: str) -> list[str]:
    table_match = re.search(r"<table\b[^>]*id=[\"']inkLevel[\"'][\s\S]*?</table>", html, flags=re.IGNORECASE)
    fragment = table_match.group(0) if table_match else html
    labels = re.findall(r"<th[^>]*>\s*(M|C|Y|BK|K)\s*</th>", fragment, flags=re.IGNORECASE)
    return [label.upper() for label in labels if label]


def parse_near_toner_label(html: str, max_height: float = 50) -> float | None:
    lower = html.lower()
    positions = [pos for pos in (lower.find("toner"), lower.find("ink"), lower.find("bk")) if pos >= 0]
    if not positions:
        return None
    start = max(0, min(positions) - 1200)
    end = min(len(html), min(positions) + 2400)
    fragment = html[start:end]
    levels = parse_tonerremain_images(fragment, max_height=max_height)
    return levels.get("black") or next(iter(levels.values()), None)


def parse_bar_dimensions(html: str) -> float | None:
    heights = numeric_css_values(html, ("height",))
    widths = numeric_css_values(html, ("width",))
    pairs = likely_bar_pairs(heights) + likely_bar_pairs(widths)
    if not pairs:
        return None
    best = max(pairs, key=lambda item: item[0] / item[1])
    return round(best[0] * 100.0 / best[1], 1)


def numeric_css_values(html: str, names: Iterable[str]) -> list[float]:
    values: list[float] = []
    for name in names:
        pattern = rf"{name}\s*[:=]\s*[\"']?\s*(\d+(?:\.\d+)?)\s*(?:px|%)?"
        values.extend(float(match) for match in re.findall(pattern, html, flags=re.IGNORECASE))
    return values


def likely_bar_pairs(values: list[float]) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    ordered = [value for value in values if 3 <= value <= 200]
    for outer in ordered:
        for inner in ordered:
            if inner <= outer and outer >= 20 and inner >= 3 and inner != outer:
                ratio = inner / outer
                if 0.03 <= ratio <= 1:
                    pairs.append((inner, outer))
    return pairs


def parse_percent_text(html: str) -> float | None:
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*%", html)
    values = [float(item) for item in matches if 0 <= float(item) <= 100]
    return values[0] if values else None
