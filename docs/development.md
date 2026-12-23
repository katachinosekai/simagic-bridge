# Development and diagnostics

For installation and regular use, see the [setup guide](../COMMUNITY.md).

## Build and test from source

From the source checkout, run `sh build-gui.sh /path/to/empty-output-directory`
with a C compiler installed. Runtime files live in `app/`, and development
checks live in `tests/`.

```sh
QT_QPA_PLATFORM=offscreen PYTHONPATH=app python3 -m unittest discover -s tests -p 'check_*.py'
PYTHONPATH=app python3 tests/check_probe.py
```

## Installed Assetto Corsa launcher

1. For troubleshooting or a game launched separately, run
   `./app/assetto-corsa-ffb` from the extracted bundle in a terminal at the wheel.
2. Open Content Manager and select the **Assetto Corsa Virtual FFB** controls
   preset. Then start Assetto Corsa normally.
3. After leaving the race, press Ctrl+C in the bridge terminal. For normal
   physical steering, switch back to your regular controls preset.

The launcher defaults to DKMS-style effect encoding and game-controlled
firmware gain. Pass `--trial` for the temporary 20% firmware gain limit
used in the live trial, or use `--balanced` as the first option for the
previous bounded software mapping. The unrestricted mode has undergone
the small-pulse bench check only. Use `--timeout SECONDS` to override the
30-minute timeout. Logs go to
`~/.local/state/assetto-corsa-ffb/bridge.log` by default.

## Logging-only probe

The probe presents a virtual wheel to Proton, reads input from the SIMAGIC
Alpha Ultimate, and logs force-feedback effects. The physical device is
opened read-only and the probe sends no torque commands.

From a terminal, start the probe with:

```sh
python3 app/wheel_probe.py --grab 2>&1 |
  tee assetto-corsa-ffb.log
```

`--grab` directs the physical wheel's evdev input to the probe until it exits.
The virtual wheel remains available to other apps. Press Ctrl+C to stop, or
wait for the 10-minute timeout. The probe releases the physical wheel and
removes the virtual wheel when it exits.

1. In Content Manager, save your current controls as a preset.
2. Under **Settings → Assetto Corsa → Controls**, rebind only **Steering**.
   Turn the wheel to bind **Assetto Corsa FFB Probe Wheel**. Keep the pedal
   and shifter bindings.
3. Start a short offline Practice session. Look for
   `FF_UPLOAD effect=FF_CONSTANT` and `FF_PLAY effect=FF_CONSTANT`.
4. After the session, reload the saved controls preset and stop the probe.

The synthetic check uses the system SDL3 and evdev. Run it with:

```sh
PYTHONPATH=app python3 tests/check_probe.py
```

The optional `--physical` check reads the actual wheel and briefly grabs its
input while it sends synthetic force effects to the virtual wheel.

## Supervised motor tests

The bench mode uses the verified Alpha Ultimate report layout. Running
`--bench` sends a single low-output, 50 ms constant-force pulse immediately
after checking that the wheel is centered. Be at the wheel with the base
power switch within reach, and keep hands clear while the pulse runs.

```sh
PYTHONPATH=app python3 tests/check_motor.py
python3 app/wheel_probe.py --position
python3 app/wheel_probe.py --bench
```

The bench mode waits one second after starting the pulse before sending an
explicit stop. Confirm that the pulse ends on its own before trying live
output. If it doesn't end or the result is unclear, switch the base off and
pause the motor test. The terminal reports raw steering movement, when the
last movement occurred, and when it sent the explicit stop. Excessive travel
ends the bench test early. The bench test refuses to pulse when the encoder reads
outside 40–60% of its range. In `--position` mode, turn the unarmed wheel
until the reading approaches 50%, then press Ctrl+C before starting the
bench test.

For a supervised steering-only comparison, add `--steering-only` to the
live command. The single physical effect then has a 300-unit steering cap
and the bridge sends no damper effects to the base. The pulse stays 50 ms.

If the 150-unit pulse produced zero measured movement, the supervised
diagnostic retry is `--bench --bench-level 300`. It uses the same 50 ms
duration. The in-game output limit stays at 150 units per effect.

After confirming the bench result, the supervised game test uses:

```sh
python3 app/wheel_probe.py --live --grab --timeout 300 \
  --log-file live-practice.log
```

The `--live` flag enables motor output for the session. The bridge caps
steering at 240 and damping at 60 of the wheel's 10,000 command units.
It uses finite 50 ms pulses and sends only the newest effect parameters
at up to 125 updates per second per effect.
An explicit play request starts an uploaded effect. The bridge renews its
pulses while the game keeps the effect fresh, and logs watchdog stops
separately for steering and damping. On stale effects, exit, or Ctrl+C, it
sends explicit stop commands. USB disconnection
can prevent delivery of a stop command, so firmware pulse expiry must be
verified on the physical wheel before the game test.

The report format follows the
[SIMAGIC Linux driver](https://github.com/JacKeTUs/simagic-ff/blob/6fa8c4bc6e9ad09e3913630978f742785fdf6428/hid-simagic.c)
and the Alpha Ultimate's USB descriptor.

## Building a release bundle

Set `SIMAGIC_RELEASE_VERSION` to a three-part version and
`SIMAGIC_GITHUB_REPO` to the GitHub `OWNER/REPO` that owns the release.
The local build defaults to `0.2.11` with update checks unavailable until a
release repository is configured. Build and archive the output directory's
contents at the archive root:

```sh
SIMAGIC_RELEASE_VERSION=0.2.0 SIMAGIC_GITHUB_REPO=OWNER/REPO sh build-gui.sh dist
tar -C dist -czf simagic-bridge-linux-x86_64.tar.gz .
```

The updater expects a stable `v0.2.0` tag for that example and the GitHub
SHA-256 digest on the architecture-specific archive. The wheelbase settings
packet format is documented by [simagic-ff's settings implementation](https://github.com/JacKeTUs/simagic-ff/blob/6fa8c4bc6e9ad09e3913630978f742785fdf6428/hid-simagic-settings.c).

## Native-range gain trial

With the game closed and the wheel centered, use a pair of the same small
50 ms pulses to compare zero firmware gain with normal firmware gain:

```sh
python3 app/wheel_probe.py --bench --dkms-force --bench-level 300
```

The bench reports the encoder movement for each gain setting. It leaves
the saved SimPro profile alone. Once gain behavior is confirmed, try the
native-range effect encoding in offline Practice with a temporary 20%
firmware gain limit:

```sh
python3 app/wheel_probe.py --live --grab --dkms-force --trial --timeout 300
```

Keep the emergency switch within reach. The trial uses signed native-range
steering and damper packets. Firmware gain, rather than software scaling of
the packets, controls strength. Stop handling still uses finite 50 ms
pulses, stale-input STOP, and an explicit mute on shutdown. The bridge
resets firmware gain to its default only after the STOP reports succeed
and the last pulse has had time to expire.
