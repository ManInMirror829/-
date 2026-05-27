from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SupplyReading:
    key: str
    name: str
    capacity: int | None
    current_level: int | None
    percentage: float | None
    status: str


@dataclass(frozen=True)
class PrinterReading:
    ip: str
    hostname: str
    description: str
    brand: str
    model: str
    supplies: list[SupplyReading]
    error_info: str = ""
