from __future__ import annotations

import random
import socket
from collections.abc import Sequence
from typing import Any


class SnmpError(Exception):
    """Raised when an SNMP request fails or returns malformed data."""


def _ber_len(data: bytes) -> bytes:
    if len(data) < 128:
        return bytes([len(data)])
    raw = len(data).to_bytes((len(data).bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(raw)]) + raw


def _tlv(tag: int, payload: bytes) -> bytes:
    return bytes([tag]) + _ber_len(payload) + payload


def _int_bytes(value: int) -> bytes:
    if value == 0:
        return b"\x00"
    length = max(1, (value.bit_length() + 8) // 8)
    raw = value.to_bytes(length, "big", signed=True)
    while len(raw) > 1:
        if raw[0] == 0x00 and raw[1] < 0x80:
            raw = raw[1:]
        elif raw[0] == 0xFF and raw[1] >= 0x80:
            raw = raw[1:]
        else:
            break
    return raw


def ber_integer(value: int) -> bytes:
    return _tlv(0x02, _int_bytes(value))


def ber_octet(value: str) -> bytes:
    return _tlv(0x04, value.encode("utf-8", errors="replace"))


def ber_null() -> bytes:
    return _tlv(0x05, b"")


def ber_oid(oid: Sequence[int]) -> bytes:
    if len(oid) < 2:
        raise ValueError("OID 至少需要两段")

    encoded = bytearray([oid[0] * 40 + oid[1]])
    for item in oid[2:]:
        parts = [item & 0x7F]
        item >>= 7
        while item:
            parts.append(0x80 | (item & 0x7F))
            item >>= 7
        encoded.extend(reversed(parts))
    return _tlv(0x06, bytes(encoded))


def ber_sequence(payload: bytes, tag: int = 0x30) -> bytes:
    return _tlv(tag, payload)


def read_tlv(data: bytes, pos: int = 0) -> tuple[int, bytes, int]:
    if pos >= len(data):
        raise SnmpError("BER 数据不完整")

    tag = data[pos]
    pos += 1
    if pos >= len(data):
        raise SnmpError("BER 长度不完整")

    first_len = data[pos]
    pos += 1
    if first_len & 0x80:
        count = first_len & 0x7F
        if count == 0 or pos + count > len(data):
            raise SnmpError("BER 长度非法")
        length = int.from_bytes(data[pos : pos + count], "big")
        pos += count
    else:
        length = first_len

    end = pos + length
    if end > len(data):
        raise SnmpError("BER 内容不完整")
    return tag, data[pos:end], end


def decode_integer(payload: bytes) -> int:
    if not payload:
        return 0
    return int.from_bytes(payload, "big", signed=True)


def decode_oid(payload: bytes) -> tuple[int, ...]:
    if not payload:
        return tuple()

    first = payload[0]
    oid = [first // 40, first % 40]
    value = 0
    for byte in payload[1:]:
        value = (value << 7) | (byte & 0x7F)
        if not byte & 0x80:
            oid.append(value)
            value = 0
    return tuple(oid)


def decode_value(tag: int, payload: bytes) -> Any:
    if tag == 0x02:
        return decode_integer(payload)
    if tag == 0x04:
        return payload.decode("utf-8", errors="replace").strip()
    if tag == 0x05:
        return None
    if tag == 0x06:
        return ".".join(str(x) for x in decode_oid(payload))
    if tag in (0x41, 0x42, 0x43, 0x46, 0x47):
        return int.from_bytes(payload, "big", signed=False)
    if tag in (0x80, 0x81, 0x82):
        return None
    return payload.hex()


class SnmpClient:
    def __init__(
        self,
        host: str,
        community: str = "public",
        version: str = "2c",
        timeout: float = 1.5,
        retries: int = 1,
    ) -> None:
        self.host = host
        self.community = community
        self.version = 1 if str(version).lower() in ("2", "2c") else 0
        self.timeout = timeout
        self.retries = retries

    def get_many(self, oids: Sequence[Sequence[int]]) -> dict[tuple[int, ...], Any]:
        return dict(self._request(0xA0, oids))

    def get_next(self, oid: Sequence[int]) -> tuple[tuple[int, ...], Any] | None:
        result = self._request(0xA1, [oid])
        return result[0] if result else None

    def walk(self, base_oid: Sequence[int], max_rows: int = 128) -> dict[tuple[int, ...], Any]:
        base = tuple(base_oid)
        current = base
        values: dict[tuple[int, ...], Any] = {}
        seen: set[tuple[int, ...]] = set()

        for _ in range(max_rows):
            item = self.get_next(current)
            if not item:
                break
            oid, value = item
            if oid[: len(base)] != base or oid in seen:
                break
            seen.add(oid)
            values[oid] = value
            current = oid

        return values

    def _request(self, pdu_tag: int, oids: Sequence[Sequence[int]]) -> list[tuple[tuple[int, ...], Any]]:
        request_id = random.randint(1, 2_000_000_000)
        varbinds = b"".join(ber_sequence(ber_oid(oid) + ber_null()) for oid in oids)
        pdu = ber_sequence(
            ber_integer(request_id) + ber_integer(0) + ber_integer(0) + ber_sequence(varbinds),
            pdu_tag,
        )
        packet = ber_sequence(ber_integer(self.version) + ber_octet(self.community) + pdu)

        last_error: Exception | None = None
        for _ in range(max(1, self.retries + 1)):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                    sock.settimeout(self.timeout)
                    sock.sendto(packet, (self.host, 161))
                    data, _ = sock.recvfrom(65535)
                    return self._parse_response(data, request_id)
            except Exception as exc:  # noqa: BLE001
                last_error = exc

        raise SnmpError(str(last_error) if last_error else "SNMP 请求失败")

    def _parse_response(self, data: bytes, request_id: int) -> list[tuple[tuple[int, ...], Any]]:
        tag, payload, end = read_tlv(data)
        if tag != 0x30 or end != len(data):
            raise SnmpError("不是合法 SNMP 响应")

        pos = 0
        _, _, pos = read_tlv(payload, pos)
        _, _, pos = read_tlv(payload, pos)
        pdu_tag, pdu, _ = read_tlv(payload, pos)
        if pdu_tag != 0xA2:
            raise SnmpError("SNMP 响应 PDU 类型错误")

        pdu_pos = 0
        _, rid_raw, pdu_pos = read_tlv(pdu, pdu_pos)
        if decode_integer(rid_raw) != request_id:
            raise SnmpError("SNMP 响应 ID 不匹配")

        _, error_raw, pdu_pos = read_tlv(pdu, pdu_pos)
        error_status = decode_integer(error_raw)
        _, _, pdu_pos = read_tlv(pdu, pdu_pos)
        if error_status:
            raise SnmpError(f"SNMP 错误状态 {error_status}")

        list_tag, vb_list, _ = read_tlv(pdu, pdu_pos)
        if list_tag != 0x30:
            raise SnmpError("SNMP varbind 列表错误")

        results: list[tuple[tuple[int, ...], Any]] = []
        vb_pos = 0
        while vb_pos < len(vb_list):
            vb_tag, vb_payload, vb_pos = read_tlv(vb_list, vb_pos)
            if vb_tag != 0x30:
                continue

            item_pos = 0
            oid_tag, oid_payload, item_pos = read_tlv(vb_payload, item_pos)
            if oid_tag != 0x06:
                continue
            value_tag, value_payload, _ = read_tlv(vb_payload, item_pos)
            results.append((decode_oid(oid_payload), decode_value(value_tag, value_payload)))

        return results
