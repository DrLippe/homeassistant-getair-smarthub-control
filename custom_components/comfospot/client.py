"""Blocking Flake client and high-level ComfoSpot API.

The low-level :class:`FlakeClient` reimplements the reliable connection/transport
layer (dynamic tokens + ACKs), so a fresh connection works without replaying any
captured bytes. The high-level :class:`ComfoSpot` wraps connection management,
zone discovery, state reads and write commands behind a single lock so it can be
driven from Home Assistant via ``async_add_executor_job``.
"""
from __future__ import annotations

import logging
import socket
import struct
import threading
import time

from .const import (
    CONTROL_PORT,
    DEFAULT_STAGE,
    DISCOVERY_PORT,
    MAX_STAGE,
    MIN_STAGE,
    MODE_DIRECTION_MASK,
    MODE_PRESET_MASK,
    PID_HUMIDITY,
    PID_ZONE_NUMBER,
    PID_ZONE_RUN_HOURS,
    PID_FILTER_CHANGE_HOURS,
    PID_TARGET_HUMIDITY,
    PID_USE_VOC,
    PID_SILENT_AUTOMATIC,
    PID_TIME_PROFILE,
    PID_DEADLINE,
    PID_LOCAL_HUMIDITY,
    PID_LOCAL_PRESSURE,
    PID_LOCAL_TEMPERATURE,
    PID_LOCAL_AIR_QUALITY,
    PID_LOCAL_IAQ_ACCURACY,
    PID_ZONE_COUNT,
    PID_MODE_LOCK,
    PID_NOTIFICATION,
    PID_MODE,
    PID_MODE_UNTIL,
    PID_NAME,
    PID_OBJ_ADDR,
    PID_OBJ_UUID,
    PID_SPEED,
    PID_SYS_AIR_QUALITY,
    PID_SYS_FIRMWARE,
    PID_SYS_IAQ_ACCURACY,
    PID_SYS_PRESSURE,
    PID_SYS_RUN_HOURS,
    PID_TARGET_TEMP,
    PID_TEMPERATURE,
    PRESET_AUTOMATIC,
    PRESET_BOOST,
    PRESET_MODES,
    PRESET_NIGHT,
    PRESET_NORMAL,
    ZONE_UUID_BASE,
    ZONE_UUID_LAST_RANGE,
)
from .flake import decode_message, encode_message, make_payload, parse_payload

_LOGGER = logging.getLogger(__name__)


class ComfoSpotError(Exception):
    """Raised when the ComfoSpot cannot be reached or returns an error."""


def discover(timeout: float = 2.0) -> tuple[str, int] | None:
    """Discover the gateway (ip, port) via a UDP broadcast, or return None."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(timeout)
    try:
        s.sendto(b"", ("255.255.255.255", DISCOVERY_PORT))
        data, addr = s.recvfrom(255)
        port = int("".join(str(b) for b in data)) if data else CONTROL_PORT
        return addr[0], port
    except OSError:
        return None
    finally:
        s.close()


class FlakeClient:
    """Low-level Flake connection: hello, query, subscribe, read and write."""

    def __init__(self, ip: str, port: int = CONTROL_PORT) -> None:
        self.ip = ip
        self.port = port
        self.sock: socket.socket | None = None
        self.token = 0
        self.my_addr = 0xFFFF
        self.rx = bytearray()
        self.running = False
        self.reader: threading.Thread | None = None
        self.replies: dict[int, dict] = {}
        self.reply_events: dict[int, threading.Event] = {}
        self.state: dict[tuple[int, int], tuple[int, bytes]] = {}
        self.lock = threading.Lock()

    # -- token counter (matches Connection: 1..MAX wraps to MIN) --
    def next_token(self) -> int:
        with self.lock:
            t = self.token
            if t == -1:
                t = 1
            elif t == 0x7FFF:
                t = -0x8000
            else:
                t = t + 1
            self.token = t
            return t & 0xFFFF

    def connect(self) -> None:
        self.sock = socket.create_connection((self.ip, self.port), timeout=5)
        self.sock.settimeout(0.5)
        self.running = True
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    def close(self) -> None:
        self.running = False
        try:
            if self.sock:
                self.sock.close()
        except OSError:
            pass

    def is_alive(self) -> bool:
        return bool(self.running and self.reader and self.reader.is_alive())

    def _send(self, code, dst, payload=None, result=None, token=None, src=None) -> int:
        if token is None:
            token = self.next_token()
        if src is None:
            src = self.my_addr
        msg = encode_message(code, token, src, dst, result=result, payload=payload)
        self.sock.sendall(msg)
        return token

    def _read_loop(self) -> None:
        while self.running:
            try:
                chunk = self.sock.recv(65536)
                if not chunk:
                    break
                self.rx += chunk
                self._drain()
            except socket.timeout:
                continue
            except OSError:
                break

    def _drain(self) -> None:
        off = 0
        while off < len(self.rx):
            msg, nxt = decode_message(self.rx, off)
            if msg is None:
                break
            off = nxt
            self._handle(msg)
        del self.rx[:off]

    def _handle(self, msg) -> None:
        has_result = msg["raw"][0] & 0x80
        if msg["has_payload"]:
            for (oaddr, pt, pid, val) in self._walk(msg["payload"], msg["src"]):
                self.state[(oaddr, pid)] = (pt, val)
        if has_result:
            self.replies[msg["token"]] = msg
            ev = self.reply_events.get(msg["token"])
            if ev:
                ev.set()
        else:
            # GW request/notify -> ACK (same token, swap src/dst, result=0)
            try:
                self._send(msg["code"], msg["src"], payload=None, result=0,
                           token=msg["token"], src=msg["dst"])
            except OSError:
                pass

    def _walk(self, payload, oaddr, depth=0):
        """Yield properties, recursively decoding length-prefixed bins."""
        if depth > 6:
            return

        for (pt, pid, _mk, val) in parse_payload(payload):
            if pt != 12 or pid != 0x000D:
                yield (oaddr, pt, pid, val)
                continue

            offset = 0
            while offset + 2 <= len(val):
                nested_length = int.from_bytes(
                    val[offset : offset + 2], "little"
                )
                offset += 2
                end = offset + nested_length

                if nested_length <= 0 or end > len(val):
                    _LOGGER.warning(
                        "Invalid nested object length %s at offset %s",
                        nested_length,
                        offset,
                    )
                    break

                yield from self._walk(val[offset:end], oaddr, depth + 1)
                offset = end

    def request(self, code, dst, payload=None, wait=2.0):
        token = self.next_token()
        ev = threading.Event()
        self.reply_events[token] = ev
        self._send(code, dst, payload=payload, token=token)
        ev.wait(wait)
        return self.replies.get(token)

    # -- high level --
    def hello(self) -> int:
        self.my_addr = 0xFFFF
        reply = self.request(1, 0x0000, payload=None)
        if reply and reply["has_payload"]:
            for (_pt, pid, _mk, val) in parse_payload(reply["payload"]):
                if pid == PID_OBJ_ADDR:
                    self.my_addr = int.from_bytes(val, "little")
        return self.my_addr

    def _extract_object_addresses(
        self,
        payload: bytes,
        depth: int = 0,
    ) -> list[int]:
        """Extract all object addresses from a UUID query response."""
        if depth > 6:
            return []

        addresses: list[int] = []

        for pt, pid, _marker, value in parse_payload(payload):
            if pid == PID_OBJ_ADDR and pt in (1, 2, 3, 4, 5, 6):
                addresses.append(int.from_bytes(value, "little"))
                continue

            if pt == 12 and pid == 0x000D:
                offset = 0

                # The bin contains one or more:
                # <uint16 payload_length><property_payload>
                while offset + 2 <= len(value):
                    nested_length = int.from_bytes(
                        value[offset : offset + 2],
                        "little",
                    )
                    offset += 2

                    if nested_length <= 0:
                        break

                    end = offset + nested_length
                    if end > len(value):
                        _LOGGER.warning(
                            "Invalid nested object length %s at offset %s",
                            nested_length,
                            offset,
                        )
                        break

                    addresses.extend(
                        self._extract_object_addresses(
                            value[offset:end],
                            depth + 1,
                        )
                    )
                    offset = end

        return addresses

    def query_uuid(self, uuid_bytes: bytes) -> list[int]:
        """Return all object addresses matching the UUID."""
        payload = make_payload([(8, PID_OBJ_UUID, 0x00, uuid_bytes)])
        reply = self.request(4, 0x0000, payload=payload)

        if not reply or not reply["has_payload"]:
            return []

        return sorted(
            set(self._extract_object_addresses(reply["payload"]))
        )

    def subscribe(self, obj_addr: int):
        return self.request(8, obj_addr, payload=None)

    def set_properties(self, obj_addr, props):
        payload = make_payload([(pt, pid, 0x20, val) for (pt, pid, val) in props])
        return self.request(7, obj_addr, payload=payload)

    def set_property(self, obj_addr, ptype, pid, value_bytes):
        return self.set_properties(obj_addr, [(ptype, pid, value_bytes)])


def _f32(state, key):
    v = state.get(key)
    if v and len(v[1]) == 4:
        return struct.unpack("<f", v[1])[0]
    return None


def _u8(state, key):
    v = state.get(key)
    if v and v[1]:
        return v[1][0]
    return None


def _u32(state, key):
    v = state.get(key)
    if v and len(v[1]) >= 4:
        return struct.unpack("<I", v[1][:4])[0]
    return None


def _first_value(*values):
    return next((value for value in values if value is not None), None)


def _str_val(state, key):
    v = state.get(key)
    if v and v[1]:
        try:
            return v[1].decode("utf-8").strip("\x00").strip() or None
        except UnicodeDecodeError:
            return None
    return None


class ComfoSpot:
    """High-level, thread-safe ComfoSpot system facade."""

    def __init__(self, host: str, port: int = CONTROL_PORT) -> None:
        self.host = host
        self.port = port
        self._client: FlakeClient | None = None
        self._lock = threading.Lock()
        self.zones: dict[int, str] = {}      # addr -> name
        self.sys_addrs: list[int] = []       # non-zone (system) object addresses
        self._last_active_stages: dict[str, float] = {}
        self._last_directions: dict[str, int] = {}

    # -- connection management --
    def _zone_name(self, addr: int) -> str:
        v = self._client.state.get((addr, PID_NAME)) if self._client else None
        try:
            if v:
                name = v[1].decode("utf-8").strip("\x00").strip()
                if name:
                    return name
        except (UnicodeDecodeError, AttributeError):
            pass
        return f"Zone {addr}"

    def _connect(self) -> None:
        if self._client:
            try:
                self._client.close()
            except OSError:
                pass
        client = FlakeClient(self.host, self.port)
        client.connect()
        client.hello()
        all_objs: dict[int, bytes] = {}
        for last in ZONE_UUID_LAST_RANGE:
            uuid_bytes = ZONE_UUID_BASE + bytes([last])
            addresses = client.query_uuid(uuid_bytes)

            for addr in addresses:
                if not addr or addr in all_objs:
                    continue

                client.subscribe(addr)
                all_objs[addr] = uuid_bytes

        time.sleep(0.8)  # allow the gateway to push the initial snapshot
        self._client = client

        state_addrs = { addr for addr, _pid in client.state }

        zone_addrs = {
            addr
            for addr in state_addrs
            if (addr, PID_SPEED) in client.state
            and (addr, PID_MODE) in client.state
        }

        # Real controllable zones expose BOTH speed and mode.
        self.zones = {
            addr: self._zone_name(addr)
            for addr in sorted(zone_addrs)
        }

        self._validate_zone_names()

        # System objects (e.g. CO2 / device count) must be kept subscribed too,
        # otherwise the gateway stops pushing their values and they go stale.
        self.sys_addrs = sorted(
            (set(all_objs) | state_addrs) - zone_addrs
        )

        if not self.zones:
            raise ComfoSpotError("No controllable zones found")

    def _validate_zone_names(self) -> None:
        """Reject ambiguous or missing names instead of routing unsafe writes."""
        seen: set[str] = set()
        for addr, name in self.zones.items():
            if not name or name == f"Zone {addr}":
                raise ComfoSpotError(f"Zone {addr} has no configured name")
            key = name.strip().casefold()
            if key in seen:
                raise ComfoSpotError(f"Duplicate ventilation zone name: {name}")
            seen.add(key)

    def _resolve_zone(self, name: str) -> int:
        """Resolve the current protocol address at the moment of writing."""
        for addr, current_name in self.zones.items():
            if current_name.strip().casefold() == name.strip().casefold():
                return addr
        raise ComfoSpotError(f"Ventilation zone not found: {name}")

    def _ensure(self) -> None:
        if self._client and self._client.is_alive():
            return
        self._connect()

    # -- public API (call from executor) --
    def test_connection(self) -> dict[int, str]:
        """Connect once and return the discovered zones (addr -> name)."""
        with self._lock:
            self._connect()
            return dict(self.zones)

    def update(self) -> dict:
        """Keep the connection alive and return a fresh state snapshot."""
        with self._lock:
            self._ensure()
            client = self._client
            # Keepalive: re-subscribe to zones and system objects.
            for addr in list(self.zones) + self.sys_addrs:
                try:
                    client.subscribe(addr)
                except OSError:
                    pass
            self.zones = {addr: self._zone_name(addr) for addr in self.zones}
            self._validate_zone_names()
            return self._snapshot()

    def _snapshot(self) -> dict:
        client = self._client
        st = client.state
        zones = {}
        for addr, name in self.zones.items():
            speed = _f32(st, (addr, PID_SPEED))
            mode = _u8(st, (addr, PID_MODE))
            if speed is not None and speed > 0:
                self._last_active_stages[name.strip().casefold()] = speed
            if mode is not None and (mode & MODE_PRESET_MASK) != PRESET_MODES[PRESET_NIGHT]:
                self._last_directions[name.strip().casefold()] = mode & MODE_DIRECTION_MASK
            zones[name.strip().casefold()] = {
                "address": addr,
                "name": name,
                "speed": speed,
                "mode": mode,
                "target_temp": _f32(st, (addr, PID_TARGET_TEMP)),
                "humidity": _first_value(_f32(st, (addr, PID_LOCAL_HUMIDITY)), _f32(st, (addr, PID_HUMIDITY))),
                "temperature": _first_value(_f32(st, (addr, PID_LOCAL_TEMPERATURE)), _f32(st, (addr, PID_TEMPERATURE))),
                "zone_number": _u8(st, (addr, PID_ZONE_NUMBER)),
                "run_hours": _u32(st, (addr, PID_ZONE_RUN_HOURS)),
                "filter_change_hours": _u32(st, (addr, PID_FILTER_CHANGE_HOURS)),
                "target_humidity": _u8(st, (addr, PID_TARGET_HUMIDITY)),
                "use_voc": _u8(st, (addr, PID_USE_VOC)),
                "silent_automatic": _u8(st, (addr, PID_SILENT_AUTOMATIC)),
                "time_profile": _u8(st, (addr, PID_TIME_PROFILE)),
                "deadline": _u32(st, (addr, PID_DEADLINE)),
                "air_quality": _first_value(_f32(st, (addr, PID_LOCAL_AIR_QUALITY)), _f32(st, (addr, PID_SYS_AIR_QUALITY))),
                "iaq_accuracy": _first_value(_u8(st, (addr, PID_LOCAL_IAQ_ACCURACY)), _u8(st, (addr, PID_SYS_IAQ_ACCURACY))),
            }
        system: dict = {
            "pressure": None,
            "air_quality": None,
            "iaq_accuracy": None,
            "run_hours": None,
            "firmware": None,
            "zone_count": None,
            "mode_lock": None,
            "notification": None,
        }
        for addr in self.sys_addrs:
            for key, pid, decoder in (
                ("zone_count", PID_ZONE_COUNT, _u8),
                ("mode_lock", PID_MODE_LOCK, _u8),
                ("notification", PID_NOTIFICATION, _str_val),
            ):
                if system[key] is None:
                    system[key] = decoder(st, (addr, pid))
            if system["pressure"] is None:
                system["pressure"] = _first_value(_f32(st, (addr, PID_LOCAL_PRESSURE)), _f32(st, (addr, PID_SYS_PRESSURE)))
            if system["air_quality"] is None:
                system["air_quality"] = _first_value(_f32(st, (addr, PID_LOCAL_AIR_QUALITY)), _f32(st, (addr, PID_SYS_AIR_QUALITY)))
            if system["iaq_accuracy"] is None:
                system["iaq_accuracy"] = _first_value(_u8(st, (addr, PID_LOCAL_IAQ_ACCURACY)), _u8(st, (addr, PID_SYS_IAQ_ACCURACY)))
            if system["run_hours"] is None:
                system["run_hours"] = _first_value(_u32(st, (addr, PID_ZONE_RUN_HOURS)), _u32(st, (addr, PID_SYS_RUN_HOURS)))
            if system["firmware"] is None:
                system["firmware"] = _str_val(st, (addr, PID_SYS_FIRMWARE))
        return {"zones": zones, "system": system}

    def last_active_stage(self, addr: str) -> float:
        """Return the zone speed remembered before a timed night-mode stop."""
        return self._last_active_stages.get(addr, DEFAULT_STAGE)

    def set_stage(self, name: str, stage: float) -> None:
        """Set a continuous fan speed and return the zone to normal operation."""
        stage = float(stage)
        if stage <= 0:
            raise ComfoSpotError("Use night mode to switch a ventilation zone off")
        stage = max(MIN_STAGE, min(MAX_STAGE, stage))
        with self._lock:
            self._ensure()
            self.zones = {addr: self._zone_name(addr) for addr in self.zones}
            self._validate_zone_names()
            addr = self._resolve_zone(name)
            client = self._client
            mv = client.state.get((addr, PID_MODE))
            cur_mode = mv[1][0] if mv else 0
            direction = self._last_directions.get(
                name, cur_mode & MODE_DIRECTION_MASK
            )
            properties = []
            if cur_mode & MODE_PRESET_MASK:
                properties.append((10, PID_MODE_UNTIL, struct.pack("<I", 0)))
            properties.extend(
                [
                    (6, PID_MODE, bytes([direction])),
                    (9, PID_SPEED, struct.pack("<f", stage)),
                ]
            )
            reply = client.set_properties(addr, properties)
            if reply is None:
                raise ComfoSpotError("No reply from gateway when setting stage")
            self._last_active_stages[name] = stage
            self._last_directions[name] = direction

    def set_operating_state(
        self, name: str, direction: int, stage: float | None = None
    ) -> None:
        """Atomically select airflow direction and an optional exact fan stage.

        Integration-managed party and travel profiles require direction and
        speed to change together. Native modes also need to leave any active
        manufacturer preset and restore the previous stage when selected while
        the zone is stopped in night mode.
        """
        direction &= MODE_DIRECTION_MASK
        if direction not in (0x00, 0x01, 0x02):
            raise ComfoSpotError(f"Unsupported ventilation direction: {direction}")

        if stage is not None:
            stage = float(stage)
            if stage <= 0:
                raise ComfoSpotError("Operating modes require a positive fan stage")
            stage = max(MIN_STAGE, min(MAX_STAGE, stage))

        with self._lock:
            self._ensure()
            self.zones = {addr: self._zone_name(addr) for addr in self.zones}
            self._validate_zone_names()
            addr = self._resolve_zone(name)
            client = self._client
            current_mode = _u8(client.state, (addr, PID_MODE)) or 0
            current_stage = _f32(client.state, (addr, PID_SPEED))
            properties = []

            if current_mode & MODE_PRESET_MASK:
                properties.append((10, PID_MODE_UNTIL, struct.pack("<I", 0)))

            properties.append((6, PID_MODE, bytes([direction])))

            target_stage = stage
            if target_stage is None and (
                current_stage is None or current_stage <= 0
            ):
                target_stage = self._last_active_stages.get(name, DEFAULT_STAGE)

            if target_stage is not None:
                properties.append(
                    (9, PID_SPEED, struct.pack("<f", target_stage))
                )

            reply = client.set_properties(addr, properties)
            if reply is None:
                raise ComfoSpotError(
                    "No reply from gateway when setting ventilation operating mode"
                )

            self._last_directions[name] = direction
            if target_stage is not None:
                self._last_active_stages[name] = target_stage

    def set_preset(
        self, name: str, preset: str, duration_minutes: int | None = None
    ) -> None:
        """Apply a manufacturer preset using the observed vendor-app payloads."""
        if preset not in PRESET_MODES:
            raise ComfoSpotError(f"Unsupported ventilation preset: {preset}")
        if preset in (PRESET_NIGHT, PRESET_BOOST) and (
            duration_minutes is None or duration_minutes <= 0
        ):
            raise ComfoSpotError("Timed presets require a positive duration")

        with self._lock:
            self._ensure()
            self.zones = {addr: self._zone_name(addr) for addr in self.zones}
            self._validate_zone_names()
            addr = self._resolve_zone(name)
            client = self._client
            state = client.state
            current_mode = _u8(state, (addr, PID_MODE)) or 0
            current_speed = _f32(state, (addr, PID_SPEED))
            if current_speed is not None and current_speed > 0:
                self._last_active_stages[name] = current_speed
            if (current_mode & MODE_PRESET_MASK) != PRESET_MODES[PRESET_NIGHT]:
                self._last_directions[name] = current_mode & MODE_DIRECTION_MASK

            properties = []
            if preset in (PRESET_NIGHT, PRESET_BOOST):
                expires_at = int(time.time()) + duration_minutes * 60
                properties.append(
                    (10, PID_MODE_UNTIL, struct.pack("<I", expires_at))
                )
            elif current_mode & MODE_PRESET_MASK:
                properties.append((10, PID_MODE_UNTIL, struct.pack("<I", 0)))

            if preset == PRESET_NORMAL:
                mode_value = self._last_directions.get(
                    name, current_mode & MODE_DIRECTION_MASK
                )
            else:
                mode_value = PRESET_MODES[preset]
            properties.append((6, PID_MODE, bytes([mode_value])))

            if preset == PRESET_NIGHT:
                properties.append((9, PID_SPEED, struct.pack("<f", 0.0)))
            elif preset in (PRESET_NORMAL, PRESET_AUTOMATIC):
                speed = current_speed if current_speed and current_speed > 0 else (
                    self._last_active_stages.get(name, DEFAULT_STAGE)
                )
                properties.append((9, PID_SPEED, struct.pack("<f", speed)))

            reply = client.set_properties(addr, properties)
            if reply is None:
                raise ComfoSpotError(
                    f"No reply from gateway when setting {preset} preset"
                )

    def set_mode(self, name: str, mode: int) -> None:
        """Change airflow direction without discarding the manufacturer preset."""
        with self._lock:
            self._ensure()
            self.zones = {addr: self._zone_name(addr) for addr in self.zones}
            self._validate_zone_names()
            addr = self._resolve_zone(name)
            current_mode = _u8(self._client.state, (addr, PID_MODE)) or 0
            direction = mode & MODE_DIRECTION_MASK
            mode_value = (current_mode & MODE_PRESET_MASK) | direction
            reply = self._client.set_property(addr, 6, PID_MODE, bytes([mode_value]))
            if reply is None:
                raise ComfoSpotError("No reply from gateway when setting mode")
            self._last_directions[name] = direction

    def set_target_temp(self, name: str, temp: float) -> None:
        with self._lock:
            self._ensure()
            self.zones = {addr: self._zone_name(addr) for addr in self.zones}
            self._validate_zone_names()
            addr = self._resolve_zone(name)
            reply = self._client.set_property(
                addr, 9, PID_TARGET_TEMP, struct.pack("<f", float(temp))
            )
            if reply is None:
                raise ComfoSpotError("No reply from gateway when setting target temp")

    def reset_filters(self) -> None:
        """Confirm a system-wide filter replacement, as in the Android app."""
        with self._lock:
            self._ensure()
            client = self._client
            self.zones = {addr: self._zone_name(addr) for addr in self.zones}
            self._validate_zone_names()
            writes = []
            for addr in self.zones:
                client.subscribe(addr)
                hours = client.state.get((addr, PID_ZONE_RUN_HOURS))
                previous = client.state.get((addr, PID_FILTER_CHANGE_HOURS))
                if not hours or not previous or hours[0] != previous[0] or len(hours[1]) != len(previous[1]) or hours[0] != 4 or len(hours[1]) != 4:
                    raise ComfoSpotError("Filter counters unavailable or unsupported")
                writes.append((addr, hours[0], hours[1]))
            if not writes:
                raise ComfoSpotError("No filter counters found")
            for addr, ptype, value in writes:
                reply = client.set_property(addr, ptype, PID_FILTER_CHANGE_HOURS, value)
                if not reply or reply.get("result") != 0:
                    raise ComfoSpotError(f"Filter reset failed at {addr}; earlier zones may have been reset")

    def close(self) -> None:
        with self._lock:
            if self._client:
                self._client.close()
                self._client = None


# Continuous device speed <-> Home Assistant percentage helpers.
def stage_to_percentage(stage: float) -> int:
    stage = float(stage)
    if stage <= 0:
        return 0
    stage = max(MIN_STAGE, min(MAX_STAGE, stage))
    return round(stage / MAX_STAGE * 100)


def percentage_to_stage(pct: int) -> float:
    if pct <= 0:
        return 0.0
    stage = pct / 100 * MAX_STAGE
    return max(MIN_STAGE, min(MAX_STAGE, stage))
