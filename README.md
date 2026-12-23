# Simagic Bridge

## Simagic Bridge window

Open **Simagic Bridge** from the extracted Linux bundle or the installed
application directory. Keep the executable beside the bundled `app/` folder.
It uses Python 3 with PySide6 and evdev. Steam launches with the physical
wheel hidden also use Bubblewrap. Normal force feedback is verified on the
original Alpha Ultimate with the tested HID descriptor.

See the [setup guide](COMMUNITY.md#set-up-requirements) for automatic package
installation on Fedora and Nobara and manual setup on other distributions.

Use **Start Bridge** to run the wheel outside Steam and follow the live log.
**Stop Bridge** closes the bridge started by the window. For a Steam game,
choose the wheel and game options, copy the generated command, and paste it
into **Properties → Launch Options**. Steam reuses a ready bridge started
by the window. Otherwise, Steam runs its own bridge for the game without
opening the window.

From the source checkout, run `sh build-gui.sh /path/to/empty-output-directory`
with a C compiler installed. Runtime files live in `app/`, and development
checks live in `tests/`.

```sh
QT_QPA_PLATFORM=offscreen PYTHONPATH=app python3 -m unittest discover -s tests -p 'check_*.py'
PYTHONPATH=app python3 tests/check_probe.py
```

## Acknowledgments

- [linux-hori](https://github.com/alphanu1/linux-hori) demonstrated a Linux
  userspace force-feedback bridge for a HORI wheel and informed this
  project's architecture.
- [simagic-ff](https://github.com/JacKeTUs/simagic-ff) documents the SIMAGIC
  HID force-feedback commands and wheelbase settings used as references
  during development.
- [moza-rev](https://github.com/francisdb/moza-rev) provided a reference for
  cross-checking the Assetto Corsa UDP telemetry packet layout.
- [Kunos Simulazioni's Assetto Corsa telemetry specification](https://docs.google.com/document/d/1KfkZiIluXZ6mMhLWfDX1qAGbvhGRC3ZUzjVIt5FQpp4/pub)
  documents the driver-assist flags used for the ABS and traction control LEDs.

Build the bridge with a C compiler and Python 3. The runtime uses
[PySide6](https://doc.qt.io/qtforpython-6/), [python-evdev](https://python-evdev.readthedocs.io/),
and [Bubblewrap](https://github.com/containers/bubblewrap) for Steam launches
that hide the physical wheel. Install these through your distribution.

### Alpha community test

Connect one original SIMAGIC Alpha, Alpha Mini, or Alpha Ultimate in normal
USB mode and open **Check wheel** in the GUI. The check reads identification
and descriptor data. **Copy compatibility report** gives you a report with the
model, USB revision, and descriptor hash you can share.

If the check offers **Alpha Compatibility Force Test**, select it under
**Force mapping**, copy the command, and use it in Steam while testing in a
game. It hides the physical wheel for that game and can start the bridge in
the background or reuse a trial bridge started in the GUI. The trial limits force and
damping in software and keeps the wheelbase's current gain. The game can
lower the trial output through its gain setting. A matching HID layout makes
a model eligible for this trial; a live wheel test establishes whether its
force feedback works. **Use game-controlled gain** switches an eligible
unverified model and descriptor from bounded trial to normal game-controlled
gain on the next bridge start. GUI and Steam share the setting. Replace an
older `--alpha-trial` Steam option with the newly generated `--alpha-local`
option to use it.

The bridge needs permission to read the wheel's evdev device and use
`/dev/uinput`. Physical force feedback also requires access to the wheel's
hidraw device. The compatibility report can run without opening motor output.

## Steam Launch Options

In the game's **Properties → Launch Options**, enter:

```text
"$HOME/.local/bin/simagic-ffb-run" -- %command%
```

If you already use launch helpers, put them after `--` and keep a single
`%command%`:

```text
MANGOHUD=1 "$HOME/.local/bin/simagic-ffb-run" -- gamemoderun obs-gamecapture %command%
```

The wrapper waits for the virtual wheel before running the game. By default,
it gives the virtual wheel the Alpha Ultimate's input device name and model
identifiers and uses Bubblewrap to mask the physical wheel's device nodes
for the game launch. Select your original Alpha Ultimate controls preset in
Content Manager. The bridge handles constant-force steering and
damping.

If a GUI or terminal bridge is already ready, Steam can reuse it and leave it
running. Use the controls preset for that bridge's identity. An explicit
force mapping, such as the 20% trial, requires a matching running bridge.
If Steam reports a mismatch, stop the local bridge before retrying.

Steam owns the lifetime of bridges it starts. The default log at
`~/.local/state/assetto-corsa-ffb/steam.log` also reports bridge loss during
a game. Relaunch the game to restore the virtual controller after a loss.

### GTS RPM lights

The launch option generator can enable the rev bar for a locally enrolled
GTS Leather on the verified Alpha Ultimate. Select **Assetto Corsa** under
**GTS RPM lights** and copy the resulting launch option. The wrapper takes
`--gts-rpm ac` before the command separator. See the car redline instructions
in the [GTS lighting setup](COMMUNITY.md#gts-rpm-lights).

The telemetry reader supplies current RPM. The GTS output uses the active
wheel profile's RPM thresholds and a redline read from plain-text car data
or entered in the launch options.

### Wheel identity options

Add one of these options before `--`:

- `--native-identity` selects the default behavior explicitly.
- `--hide-physical` uses the legacy virtual wheel identity when starting a
  bridge and masks the physical wheel for the game.
- `--virtual-identity` uses the legacy virtual wheel identity when starting a
  bridge and leaves the physical wheel visible.

For the legacy identity, select **Assetto Corsa Virtual FFB** in Content Manager
or **Assetto Corsa FFB Probe Wheel** in another game's controls.
Restart the game wrapper after reconnecting the wheel.

## Installed Assetto Corsa launcher

1. For troubleshooting or a game launched separately, run
   `~/.local/bin/simagic-ffb` in a terminal at the wheel.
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
  tee ~/.cache/tasks/ta93506/out/assetto-corsa-ffb.log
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

The bench mode uses the Alpha Ultimate report layout on this PC. Running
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
  --log-file ~/.cache/tasks/t969575/out/live-practice.log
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
