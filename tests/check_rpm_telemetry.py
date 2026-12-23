"""Check the Assetto Corsa telemetry wire layout and local UDP transport."""

import os
from pathlib import Path
import socket
import struct
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from unittest.mock import patch

import rpm_telemetry as telemetry


def ac_handshake(car, pad="%"):
    return car.ljust(50, pad).encode("utf-16-le") + bytes(308)


def ac_frame(rpm, flags=bytes(6)):
    packet = bytearray(328)
    packet[0] = ord("a")
    struct.pack_into("<I", packet, 4, len(packet))
    packet[20:26] = flags
    struct.pack_into("<f", packet, 68, rpm)
    return bytes(packet)


class TelemetryPacketTest(unittest.TestCase):
    def test_ac_handshake_padding_and_safe_car_id(self):
        self.assertEqual(telemetry._ac_car_id(ac_handshake("example_car")), "example_car")
        self.assertEqual(telemetry._ac_car_id(ac_handshake("example_car", "\0")), "example_car")
        for packet in (ac_handshake("../foo"), ac_handshake(""), ac_handshake("foo/bar"),
                       ac_handshake("example_car")[:-1], b"\x00\xd8" + bytes(406)):
            self.assertIsNone(telemetry._ac_car_id(packet))

    def test_ac_stream_checks_size_identifier_and_rpm(self):
        self.assertEqual(telemetry._ac_rpm(ac_frame(6748.7)), 6749)
        self.assertEqual(telemetry._ac_rpm(ac_frame(0)), 0)
        broken_size = bytearray(ac_frame(4000))
        struct.pack_into("<I", broken_size, 4, 324)
        for packet in (ac_frame(float("nan")), ac_frame(float("inf")), ac_frame(-1),
                       ac_frame(30001), ac_frame(4000)[:-1], ac_frame(4000) + b"\0",
                       b"b" + ac_frame(4000)[1:], broken_size):
            self.assertIsNone(telemetry._ac_rpm(packet))


class AssettoCorsaLimiterTest(unittest.TestCase):
    def test_car_data_reader_requires_a_regular_file(self):
        with TemporaryDirectory() as directory:
            with self.assertRaisesRegex(OSError, "not a regular file"):
                with telemetry._open_car_data(Path(directory)):
                    self.fail("A directory was accepted as engine data")

    def test_unpacked_engine_data_limiter(self):
        with TemporaryDirectory() as directory:
            cars = Path(directory)
            engine = cars / "example_car" / "data" / "engine.ini"
            engine.parent.mkdir(parents=True)
            engine.write_text("[ENGINE_DATA]\nLIMITER=7900.0;comment\n", encoding="utf-8-sig")
            self.assertEqual(telemetry._ac_redline(cars, "example_car"), 7900)
            engine.write_text("[OTHER]\nLIMITER=8200\n[ENGINE_DATA]\nLIMITER=nan\n")
            self.assertIsNone(telemetry._ac_redline(cars, "example_car"))
            self.assertIsNone(telemetry._ac_redline(cars, "other_car"))


class TelemetrySocketTest(unittest.TestCase):
    def setUp(self):
        self.server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.addCleanup(self.server.close)
        self.server.bind(("127.0.0.1", 0))
        self.server.settimeout(0.5)
        self.port = self.server.getsockname()[1]
        self.stop = Event()

    def expect_ac_operation(self, number):
        data, client = self.server.recvfrom(4096)
        self.assertEqual(struct.unpack("<iii", data), (1, 1, number))
        return client

    def test_ac_handshake_sample_reconnect_and_close(self):
        with TemporaryDirectory() as install, patch.dict(os.environ, {"STEAM_COMPAT_INSTALL_PATH": install}):
            engine = Path(install) / "content" / "cars" / "known_car" / "data" / "engine.ini"
            engine.parent.mkdir(parents=True)
            engine.write_text("[ENGINE_DATA]\nLIMITER=9000\n")
            with patch.object(telemetry, "_AC_STREAM_TIMEOUT", 0.2):
                stream = telemetry.rpm_samples("ac", self.stop, max_rpm=8000, port=self.port)
                self.addCleanup(stream.close)
                self.assertIsNone(next(stream))
                client = self.expect_ac_operation(0)
                self.server.sendto(ac_handshake("unknown_car"), client)
                self.server.sendto(ac_frame(7200), client)
                self.assertEqual(next(stream), (7200, 8000))
                self.assertEqual(self.expect_ac_operation(1), client)
                for _ in range(3):
                    self.assertIsNone(next(stream))
                self.assertEqual(self.expect_ac_operation(3), client)
                client = self.expect_ac_operation(0)
                self.server.sendto(ac_handshake("known_car"), client)
                self.server.sendto(ac_frame(7900), client)
                self.assertEqual(next(stream), (7900, 9000))
                self.assertEqual(self.expect_ac_operation(1), client)
                self.stop.set()
                self.assertEqual(list(stream), [])
                self.assertEqual(self.expect_ac_operation(3), client)

    def test_ac_manual_limit_does_not_carry_into_another_car(self):
        with TemporaryDirectory() as install, patch.dict(os.environ, {"STEAM_COMPAT_INSTALL_PATH": install}):
            with patch.object(telemetry, "_AC_STREAM_TIMEOUT", 0.2):
                stream = telemetry.rpm_samples("ac", self.stop.is_set, max_rpm=8000, port=self.port)
                self.addCleanup(stream.close)
                self.assertIsNone(next(stream))
                client = self.expect_ac_operation(0)
                self.server.sendto(ac_handshake("first_car"), client)
                self.server.sendto(ac_frame(7200), client)
                self.assertEqual(next(stream), (7200, 8000))
                self.expect_ac_operation(1)
                for _ in range(3):
                    self.assertIsNone(next(stream))
                self.expect_ac_operation(3)
                client = self.expect_ac_operation(0)
                self.server.sendto(ac_handshake("second_car"), client)
                self.server.sendto(ac_frame(7800), client)
                self.assertIsNone(next(stream))
                self.expect_ac_operation(1)
                stream.close()
                self.assertEqual(self.expect_ac_operation(3), client)

    def test_ac_button_samples_without_redline(self):
        with TemporaryDirectory() as install, patch.dict(os.environ, {"STEAM_COMPAT_INSTALL_PATH": install}):
            stream = telemetry.rpm_samples("ac", self.stop, port=self.port, include_buttons=True)
            self.addCleanup(stream.close)
            self.assertIsNone(next(stream))
            client = self.expect_ac_operation(0)
            self.server.sendto(ac_handshake("unknown_car"), client)
            # ABS and TC enabled, plus pit and engine limiter signals.
            inactive_flags = bytes((1, 0, 0, 1, 1, 1))
            self.server.sendto(ac_frame(5000, inactive_flags), client)
            self.assertEqual(next(stream), (5000, None, frozenset()))
            self.assertEqual(self.expect_ac_operation(1), client)

            for flags, labels in (
                (bytes((1, 1, 0, 1, 0, 0)), ("ABS",)),
                (bytes((1, 0, 1, 1, 0, 0)), ("Traction Control",)),
                (bytes((1, 1, 1, 1, 0, 0)), ("ABS", "Traction Control")),
                (bytes((1, 2, 255, 1, 0, 0)), ()),
                (inactive_flags, ()),
            ):
                with self.subTest(flags=flags):
                    self.server.sendto(ac_frame(5000, flags), client)
                    self.assertEqual(next(stream), (5000, None, frozenset(labels)))

            self.server.sendto(ac_frame(5000)[:-1], client)
            self.assertIsNone(next(stream))
            stream.close()
            self.assertEqual(self.expect_ac_operation(3), client)


if __name__ == "__main__":
    unittest.main()
