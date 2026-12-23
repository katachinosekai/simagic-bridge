"""Check kernel and SDL force-feedback discovery without starting a game."""

import ctypes
from contextlib import closing
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import time

from evdev import InputDevice, ecodes as e, ff


def check_sdl():
    sdl = ctypes.CDLL("libSDL3.so.0")

    def bind(name, result, *args):
        function = getattr(sdl, name)
        function.restype = result
        function.argtypes = args
        return function

    address = ctypes.c_void_p
    number = ctypes.c_uint32
    init = bind("SDL_Init", ctypes.c_bool, number)
    get_joysticks = bind("SDL_GetJoysticks", ctypes.POINTER(number), ctypes.POINTER(ctypes.c_int))
    name = bind("SDL_GetJoystickNameForID", ctypes.c_char_p, number)
    open_joystick = bind("SDL_OpenJoystick", address, number)
    open_haptic = bind("SDL_OpenHapticFromJoystick", address, address)
    features = bind("SDL_GetHapticFeatures", number, address)
    close_haptic = bind("SDL_CloseHaptic", None, address)
    close_joystick = bind("SDL_CloseJoystick", None, address)
    free = bind("SDL_free", None, address)
    error = bind("SDL_GetError", ctypes.c_char_p)
    assert init(0x200 | 0x1000), error()
    try:
        count = ctypes.c_int()
        devices = get_joysticks(ctypes.byref(count))
        try:
            ids = [devices[index] for index in range(count.value)
                   if b"Assetto Corsa FFB Probe Wheel" in (name(devices[index]) or b"")]
        finally:
            free(devices)
        assert len(ids) == 1, ("Expected one matching SDL joystick", ids)
        joystick = open_joystick(ids[0])
        assert joystick, error()
        try:
            haptic = open_haptic(joystick)
            assert haptic, error()
            try:
                assert features(haptic) & 1, "SDL does not expose SDL_HAPTIC_CONSTANT"
            finally:
                close_haptic(haptic)
        finally:
            close_joystick(joystick)
    finally:
        sdl.SDL_Quit()


def check_probe(physical):
    probe = Path(__file__).resolve().parents[1] / "app" / "wheel_probe.py"
    with tempfile.TemporaryFile(mode="w+t") as log:
        options = ["--grab"] if physical else ["--synthetic"]
        proc = subprocess.Popen([sys.executable, str(probe), "--timeout", "15", *options],
                                stderr=log)
        try:
            until = time.monotonic() + 5
            match = None
            while time.monotonic() < until:
                log.seek(0)
                match = re.search(r"READY .* device=(/dev/input/event\d+)", log.read())
                if match or proc.poll() is not None:
                    break
                time.sleep(0.05)
            assert match, "Virtual wheel was not created"
            path = match[1]
            subprocess.run(["udevadm", "settle", "--timeout=3"], check=True)
            properties = subprocess.check_output(
                ["udevadm", "info", "-q", "property", "-n", path], text=True
            )
            assert "ID_INPUT_JOYSTICK=1" in properties, properties
            check_sdl()
            with closing(InputDevice(path)) as device:
                assert e.FF_CONSTANT in device.capabilities()[e.EV_FF]
                effect = ff.Effect(e.FF_CONSTANT, -1, 0x4000, ff.Trigger(0, 0),
                                   ff.Replay(250, 0),
                                   ff.EffectType(ff_constant_effect=ff.Constant(2500, ff.Envelope())))
                effect_id = device.upload_effect(effect)
                device.write(e.EV_FF, effect_id, 1)
                device.write(e.EV_FF, effect_id, 0)
                device.erase_effect(effect_id)
            until = time.monotonic() + 3
            while time.monotonic() < until:
                log.seek(0)
                body = log.read()
                if "FF_ERASE effect=FF_CONSTANT" in body:
                    break
                time.sleep(0.05)
            for marker in ("FF_UPLOAD effect=FF_CONSTANT", "level=2500", "count=1",
                           "count=0", "FF_ERASE effect=FF_CONSTANT"):
                assert marker in body, body
        finally:
            if proc.poll() is None:
                proc.terminate()
            proc.wait(timeout=3)
            log.seek(0)
            print(log.read().strip())
        assert proc.returncode == 0
        assert not Path(path).exists(), f"{path} remained after shutdown"
        print("PASS: joystick detection, SDL constant force, upload/play/stop/erase, device cleanup")


if __name__ == "__main__":
    check_probe(physical="--physical" in sys.argv)
