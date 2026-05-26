from __future__ import annotations

import ipaddress
import socket
import subprocess
from typing import Any


def configured_ips(config: dict[str, Any]) -> list[str]:
    printers = config.get("printers", {})
    collection = config.get("collection", {})

    ips: list[str] = []
    for raw_ip in printers.get("manual_ips", []):
        ip = str(raw_ip).strip()
        if ip:
            ips.append(ip)

    limit = int(collection.get("scan_limit_per_network", 254))
    for raw_network in printers.get("floors", {}).values():
        ips.extend(expand_network(str(raw_network).strip(), limit))

    for raw_network in printers.get("networks", []):
        ips.extend(expand_network(str(raw_network).strip(), limit))

    if printers.get("auto_discover_local_networks", False):
        for network in local_networks():
            ips.extend(expand_network(str(network), limit))

    return sorted(set(ips), key=_ip_sort_key)


def floor_ips(config: dict[str, Any], floor: str) -> list[str]:
    printers = config.get("printers", {})
    collection = config.get("collection", {})
    floors = printers.get("floors", {})
    network = floors.get(str(floor))
    if not network:
        return []

    limit = int(collection.get("scan_limit_per_network", 254))
    return sorted(set(expand_network(str(network), limit)), key=_ip_sort_key)


def floor_options(config: dict[str, Any]) -> list[dict[str, Any]]:
    floors = config.get("printers", {}).get("floors", {})
    options = []
    for floor, network in floors.items():
        options.append({"floor": str(floor), "label": f"{floor} 楼", "network": str(network)})
    return sorted(options, key=lambda item: int(item["floor"]) if item["floor"].isdigit() else item["floor"])


def expand_network(raw_network: str, limit: int) -> list[str]:
    try:
        network = ipaddress.ip_network(raw_network, strict=False)
    except ValueError:
        return []

    ips: list[str] = []
    for index, ip in enumerate(network.hosts()):
        if index >= limit:
            break
        ips.append(str(ip))
    return ips


def local_networks() -> list[ipaddress.IPv4Network]:
    networks: set[ipaddress.IPv4Network] = set()
    for ip in local_ipv4_addresses():
        if ip.startswith("127.") or ip.startswith("169.254."):
            continue
        try:
            networks.add(ipaddress.ip_network(f"{ip}/24", strict=False))
        except ValueError:
            continue

    return sorted(networks, key=lambda item: tuple(int(part) for part in str(item.network_address).split(".")))


def local_ipv4_addresses() -> set[str]:
    ips: set[str] = set()

    try:
        hostname = socket.gethostname()
        for item in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ips.add(item[4][0])
    except OSError:
        pass

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            ips.add(sock.getsockname()[0])
    except OSError:
        pass

    ips.update(ipconfig_ipv4_addresses())
    return ips


def ipconfig_ipv4_addresses() -> set[str]:
    try:
        result = subprocess.run(
            ["ipconfig"],
            capture_output=True,
            text=True,
            encoding="gbk",
            errors="ignore",
            check=False,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired):
        return set()

    ips: set[str] = set()
    for line in result.stdout.splitlines():
        if "IPv4" not in line:
            continue
        _, _, value = line.partition(":")
        ip = value.strip().split("(")[0].strip()
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            continue
        ips.add(ip)
    return ips


def _ip_sort_key(ip: str) -> tuple[int, ...] | tuple[str]:
    try:
        return tuple(int(part) for part in ip.split("."))
    except ValueError:
        return (ip,)
