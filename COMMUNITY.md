# SIMAGIC Alpha community test

This Linux x86-64 build detects original SIMAGIC Alpha, Alpha Mini, and
Alpha Ultimate wheelbases in normal USB mode. Normal force feedback has been
verified on the Alpha Ultimate. The bridge enables full force feedback on
Alpha-series wheelbases when their complete HID output layout matches.

## Set up requirements

Open **Simagic Bridge** from a bundle you trust. It checks the Python GUI
and input libraries, Bubblewrap, and device access before opening.
On Fedora and Nobara, **Install requirements** lists the missing packages
and asks for approval before requesting system authentication. The package
manager downloads them from the distribution's configured repositories
and writes its output to a setup log. On other distributions, install
missing runtime dependencies using your distribution's package instructions.

### Allow device access

If device access is missing, Bridge shows which udev rules it needs before
asking for administrator approval. On Fedora and Nobara, it can install the
signed permissions RPM when available. DNF verifies the signature using
the system's trusted keys and installs the rules in `/usr/lib/udev/rules.d/`.

On other desktops with udev and Polkit, **Set up device access** can put the
needed rules in `/etc/udev/rules.d/`. This includes Debian, Ubuntu, Linux
Mint, Arch, CachyOS, Manjaro, and openSUSE. On Bazzite, open the Bridge on
the host desktop so it can configure the host's udev. The local installer
keeps any existing custom rules. The wheel rule enables supported Alpha
devices, and the virtual input rule gives the active desktop session access
to `/dev/uinput`.

Reconnect the wheel or restart as instructed. Open Simagic Bridge again
to recheck access. The bridge and Steam wrapper run under your own account.
To remove the RPM-installed rules, run
`sudo dnf remove simagic-bridge-device-permissions`, then reconnect the
wheel and restart to refresh device permissions. For local rules, remove the
Bridge files installed under `/etc/udev/rules.d/`, reload udev, and follow
the same reconnect or restart steps.

### Manual device access setup

Use the setup helper when the desktop approval prompt is unavailable.

An administrator can copy `app/setup_admin.py` from a verified copy of the
release kept in an administrator-controlled directory. Run the following
from that directory as root to install the helper separately from the app.

```sh
install -d -o root -g root -m 0755 /usr/local/libexec
install -o root -g root -m 0644 app/setup_admin.py /usr/local/libexec/simagic-bridge-setup.py
```

The helper and its parent directories must be root-owned paths with write
access limited to root. App updates leave the installed helper in place.
An administrator can also apply either rule directly with
`/usr/bin/python3 -I -S /usr/local/libexec/simagic-bridge-setup.py permissions wheel`
or by selecting `uinput` in place of `wheel`. Follow the output to apply the
new permissions.

## Share your wheelbase info

1. Extract the bundle and open **Simagic Bridge**. Keep the `app/` folder
   beside the executable.
2. The app checks the wheelbase when it opens and after you connect or
   reconnect it. It reads the model, USB layout, and device access without
   opening motor output.
   You can also run it manually with **Check wheel**.
3. Use **Copy compatibility report** and paste the result into a
   [GitHub issue](https://github.com/katachinosekai/simagic-bridge/issues/new).
   The report includes the model, USB revision, and descriptor hash, which
   helps document compatibility for other wheel owners.

## Alpha and Alpha Mini compatibility

1. Leave **Force mapping** on **Full force feedback** to use the game's
   gain setting. Choose **20% firmware gain limit (test)** to try a lower gain limit.
2. Copy the generated option into the game's **Properties → Launch Options**
   and start an offline session. Steam hides the physical wheel from the
   game by default and starts the bridge in the background. It can also reuse a
   bridge you started in the window if its force mapping matches the command.
3. Check steering, buttons, force feedback, and that the force stops when
   the session ends. Report your model, USB revision, game, and what you felt.

The bridge checks the wheel's output layout before enabling force feedback.
You can copy the compatibility report if the check finds a mismatch.
If you already use a saved Steam command with a legacy force option, copy a
fresh command from the GUI to switch to the new default.

## Steam launch options

Use **Run from the GUI** to start or stop the bridge from the window.
**Steam launch options** generates a command that starts the bridge in
the background when Steam launches the game. **Steam Helpers** adds
MangoHud, GameMode, or OBS Game Capture to the generated command. Under
**Proton Options**, you can enable a Proton log, use the WineD3D OpenGL
fallback, disable Fsync or NTSync, or disable Xalia's gamepad navigation for
Windows launchers and dialogs.

Proton options start unchecked. Copy the resulting command into the game's
Steam launch options to apply the selected settings to that game.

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

## Wheelbase settings

The app reads the verified Alpha Ultimate's firmware version and device
settings over USB after detecting it at startup. Click **Refresh** in
**Wheelbase Settings** to read them again with the game and bridge stopped.
Edit the values, click **Apply changes**, and review the confirmation. The
app reads the device again after applying the changes. The base's FFB
strength and the game's gain are separate settings.

The app saves a local backup of the wheelbase's current settings before it
writes any changes. Use **Restore from backup** to select a backup for the
matching model, USB revision, report layout, and firmware. Review and
confirm the changes. The restore also creates a fresh backup.

On the verified Alpha Ultimate firmware, you can tune steering range and
end stops, Max Torque, Smoothness, Feedback Frequency, and individual
mechanical and game effects. Max Torque is stored as a percentage and
shows its nominal equivalent in N·m. Use **Save as…** to save the displayed values on this PC.
**Load** stages a preset for review before **Apply changes** writes it to
the wheelbase. Power-cycle persistence of device settings has yet to be
tested. Writes are verified on Alpha Ultimate v195 with USB revision 0210.
Other firmware versions can use the editor when the same USB layout and
revision pass the settings checks. The app marks those versions as unverified
and shows the notice again before applying changes. The firmware link opens
SIMAGIC's download center.

## GTS lighting

On a locally enrolled GTS profile, open **GTS Lighting** with SimPro and
the bridge stopped. The app reads the current profile when you open the tab.
Use the brightness slider or enter a percentage. Select a button in the
diagram or dropdown to change its color and effect. Button effect playback
depends on the telemetry sender.

Each RPM stage has a threshold slider and percentage field. Keep the
existing stage order and ties. When the live RPM palette matches the
enrolled SimPro captures, the editor also shows each LED's normal and
redline color, plus the redline toggle and threshold. Set the redline at
or above the highest normal stage. If the report layout is compatible but
the saved palette differs, the button and brightness controls remain available.

The app saves the complete current lighting report in
`~/.config/assetto-corsa-ffb/gts-lighting-backups/` before a write and reads
the report back afterward. If the layout cannot be verified, restore a
known preset in SimPro, close SimPro, and select **Read lighting** again.

### GTS RPM lights

For an enrolled GTS Leather profile on the verified Alpha Ultimate,
choose **Assetto Corsa** under **GTS RPM lights**, then copy the
generated command into the game's Steam launch options.
Keep SimPro closed during the game. The bridge uses the RPM thresholds
already set on the GTS and clears its rev bar when telemetry stops.
Assetto Corsa also triggers the saved ABS and Traction Control button
effects while either system is actively intervening. Pit Limiter, DRS,
and Flag are assignments you can save for other telemetry senders.

Assetto Corsa sends current RPM after a driving session loads. The bridge
reads the redline from `data/engine.ini` when the selected car provides that
plain-text file. For cars shipped with packed data, enter the car's redline
when generating the launch option.

The GTS lighting commands were verified against SimPro captures. RPM
support is experimental.

## Bridge updates

Open **Updates** and click **Check for updates**. When a compatible GitHub
release is available, choose **Update** and confirm. The managed install
keeps your previous build and uses the new build the next time you open
Simagic Bridge. Existing Steam launch options keep the same launcher path.

Update checks are available in builds configured with a GitHub release
repository. Extracted copies can run directly from their folder. To set up
the managed install, run `./install.sh` from a trusted, extracted bundle
and open `~/.local/bin/simagic-ffb-gui`. Installation uses your account.

## Runtime requirements

- Linux x86-64 with system Python 3. The app needs PySide6 and Python evdev.
- Bubblewrap at `/usr/bin/bwrap` for the game's device mask.
- Guided device access uses a desktop Polkit authentication agent with a
  Zenity, KDialog, or PySide6 confirmation prompt. Fedora and Nobara can also
  install missing packages through DNF. On other distributions, use your
  system's package manager for runtime dependencies.
- Permission to read the wheel's input device and access `/dev/uinput`.
  Physical force feedback also needs access to the associated hidraw device.
