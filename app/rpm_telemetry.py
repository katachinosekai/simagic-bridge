"""Loopback UDP RPM and driver assist telemetry for Assetto Corsa."""

import configparser
from contextlib import contextmanager, suppress
import os
from pathlib import Path
import re
import socket
import stat
import struct
import time


AC_PORT = 9996
MAX_RPM = 30000
_POLL_INTERVAL = 0.1
_AC_RETRY_INTERVAL = 1.0
_AC_STREAM_TIMEOUT = 1.0
_AC_HANDSHAKE, _AC_SUBSCRIBE, _AC_DISMISS = (
    struct.pack("<iii", 1, 1, operation) for operation in (0, 1, 3)
)
_CAR_ID = re.compile(r"[A-Za-z0-9_-]{1,50}")
_MAX_ENGINE_INI = 128 * 1024
_UINT32 = struct.Struct("<I")

# Kunos RTCarInfo defines in-action flags separately from enabled flags.
# https://docs.google.com/document/d/1KfkZiIluXZ6mMhLWfDX1qAGbvhGRC3ZUzjVIt5FQpp4/pub
_AC_BUTTON_FLAGS = ((21, "ABS"), (22, "Traction Control"))


# Packet layouts cross-checked against the moza-rev implementation:
# https://github.com/francisdb/moza-rev/tree/6a3cf66c734dde29126e6d9b296adeab4479d005/src
def _ac_car_id(packet):
    if len(packet) != 408:
        return None
    try:
        # The first of four 50-character UTF-16LE fields. AC can pad with %.
        car = packet[:100].decode("utf-16-le").split("\0", 1)[0].split("%", 1)[0]
    except UnicodeError:
        return None
    return car if _CAR_ID.fullmatch(car) else None


def _ac_rpm(packet):
    if len(packet) != 328 or packet[:1] != b"a" or _UINT32.unpack_from(packet, 4)[0] != len(packet):
        return None
    rpm = struct.unpack_from("<f", packet, 68)[0]
    return round(rpm) if 0 <= rpm <= MAX_RPM else None


@contextmanager
def _open_car_data(path):
    # The file can change between the lookup and open when a mod is updated.
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Car data is not a regular file")
        with os.fdopen(fd, "rb", closefd=False) as stream:
            yield stream
    finally:
        os.close(fd)


def _engine_limiter(data):
    ini = configparser.ConfigParser(interpolation=None, inline_comment_prefixes=(";", "#"), strict=False)
    try:
        ini.read_string(data.decode("utf-8-sig", errors="surrogateescape"))
        value = ini["ENGINE_DATA"]["LIMITER"].split(";", 1)[0].split("#", 1)[0]
        limiter = float(value)
    except (configparser.Error, KeyError, ValueError):
        return None
    return round(limiter) if 1 <= limiter <= MAX_RPM else None


def _ac_redline(cars, car):
    engine = cars / car / "data" / "engine.ini"
    try:
        with _open_car_data(engine) as stream:
            data = stream.read(_MAX_ENGINE_INI + 1)
    except OSError:
        return None
    return _engine_limiter(data) if data and len(data) <= _MAX_ENGINE_INI else None


def _receive(client):
    try:
        return client.recv(4096)
    except (TimeoutError, ConnectionRefusedError):
        return b""


def _ac_samples(stop, port, max_rpm, include_buttons):
    install = os.environ.get("STEAM_COMPAT_INSTALL_PATH")
    cars = (Path(install) if install else Path.cwd()) / "content" / "cars"
    manual_car = None
    while not stop():
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.settimeout(_POLL_INTERVAL)
            client.connect(("127.0.0.1", port))
            client.send(_AC_HANDSHAKE)
            deadline = time.monotonic() + _AC_RETRY_INTERVAL
            car = None
            while not stop() and time.monotonic() < deadline:
                car = _ac_car_id(_receive(client))
                if car:
                    break
                yield None
            if not car or stop():
                continue

            redline = _ac_redline(cars, car)
            if redline is None and max_rpm is not None:
                if manual_car is None:
                    manual_car = car
                if car == manual_car:
                    redline = max_rpm
            try:
                try:
                    client.send(_AC_SUBSCRIBE)
                except ConnectionRefusedError:
                    yield None
                    continue
                deadline = time.monotonic() + _AC_STREAM_TIMEOUT
                while not stop() and time.monotonic() < deadline:
                    packet = _receive(client)
                    rpm = _ac_rpm(packet)
                    if rpm is not None:
                        deadline = time.monotonic() + _AC_STREAM_TIMEOUT
                    if stop():
                        break
                    if rpm is None:
                        yield None
                    elif include_buttons:
                        buttons = frozenset(label for offset, label in _AC_BUTTON_FLAGS if packet[offset] == 1)
                        yield rpm, redline, buttons
                    else:
                        yield (rpm, redline) if redline is not None else None
            finally:
                with suppress(OSError):
                    client.send(_AC_DISMISS)


def rpm_samples(source, stop, *, max_rpm=None, port=None, include_buttons=False):
    """Yield (current RPM, redline RPM) or None while no usable data arrives.

    With include_buttons, yield (current RPM, redline RPM or None, active
    button labels as a frozenset) for every valid telemetry frame.
    Stop accepts a callable or an Event. Close the iterator to release the
    socket immediately when the consumer stops before requesting another sample.
    """
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        raise ValueError("Telemetry UDP port must be an integer from 1 to 65535")
    if max_rpm is not None:
        if source != "ac":
            raise ValueError("A manual RPM limit is only supported for Assetto Corsa")
        if type(max_rpm) is not int or not 1 <= max_rpm <= MAX_RPM:
            raise ValueError(f"Manual RPM limit must be an integer from 1 to {MAX_RPM}")
    stopped = stop.is_set if hasattr(stop, "is_set") else stop
    if source == "ac":
        yield from _ac_samples(stopped, port or AC_PORT, max_rpm, include_buttons)
    else:
        raise ValueError(f"Unsupported RPM telemetry source: {source}")
