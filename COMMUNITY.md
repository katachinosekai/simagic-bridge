# Simagic Bridge community guide

This guide covers [Simagic Bridge 0.2.19](https://github.com/katachinosekai/simagic-bridge/releases/tag/v0.2.19)
for Linux x86-64. The bridge detects original SIMAGIC Alpha, Alpha Mini, and
Alpha Ultimate wheelbases in normal USB mode. Force feedback was verified
on the Alpha Ultimate. A matching USB output layout is required for full
force feedback.

## Set up requirements

Connect your wheelbase, extract the Linux archive, and open **Simagic Bridge**.
Keep the `app/` folder beside the executable. You can run the extracted
app directly. For stable launcher paths and in-app installation of future
updates, run `./install.sh` from the extracted folder, then open
`~/.local/bin/simagic-ffb-gui`.

On launch, Bridge checks for PySide6, Python evdev, Bubblewrap, and device
access. On Fedora and Nobara, **Install requirements** lists the missing
packages and asks for administrator approval to install them through DNF.
On other distributions, install missing runtime dependencies using your
distribution's package manager. Bridge shows the path to its setup log
after an installation attempt.

### Allow device access

**Bridge automatically installs missing udev rules after administrator
approval.** It checks wheel access and virtual input access separately.
**Set up device access** lists the rules you need before requesting
authorization through Polkit. If both are missing, it installs both.

- `72-simagic-bridge-alpha.rules` grants the active desktop session access
  to the input devices of matching Alpha wheelbases and gives local users
  read/write access to their `hidraw` devices.
- `72-simagic-bridge-uinput.rules` lets the active desktop session use
  `/dev/uinput` to create virtual input devices.

The portable installer puts the rules in `/etc/udev/rules.d/`, preserves
existing custom rules, and reloads udev. It works on Linux desktops with
udev and Polkit, including Debian, Ubuntu, Linux Mint, Arch, CachyOS,
Manjaro, and openSUSE. On Bazzite, run Bridge on the host desktop so it can
configure the host's udev. When a trusted signed permissions RPM is
available on Fedora or Nobara, **Install device permissions** installs
both rules under `/usr/lib/udev/rules.d/` through DNF.

Reconnect the wheel after installing its rule. Restart the computer if the
`/dev/uinput` rule was added. Reopen Bridge to recheck access. The app and
Steam wrapper run under your account.

To remove locally installed rules, remove the Bridge files named above
from `/etc/udev/rules.d/` and reload udev. To remove the RPM-installed rules,
use `sudo dnf remove simagic-bridge-device-permissions`. Reconnect the wheel
or restart to refresh permissions.

### Manual device access setup

Use the setup helper if the desktop approval prompt is unavailable.
An administrator can copy `app/setup_admin.py` from the verified release
into an administrator-controlled directory. Run these commands there as root.

~~~sh
install -d -o root -g root -m 0755 /usr/local/libexec
install -o root -g root -m 0644 app/setup_admin.py /usr/local/libexec/simagic-bridge-setup.py
/usr/bin/python3 -I -S /usr/local/libexec/simagic-bridge-setup.py permissions wheel uinput
~~~

Pass only `wheel` or `uinput` if you need one rule. App updates leave this
helper in place. Follow the output to apply the permissions.

## Share your wheelbase info

1. Open **Simagic Bridge** with the wheelbase connected. Bridge checks the
   model, USB layout, and device access at startup and when you reconnect.
   **Check wheel** repeats the check without sending motor commands.
2. Use **Copy compatibility report** and paste the result into a
   [GitHub issue](https://github.com/katachinosekai/simagic-bridge/issues/new).
   The report includes the model, USB revision, and descriptor hash.

## Alpha and Alpha Mini compatibility

1. Leave **Force mapping** on **Full force feedback** to use game-controlled
   gain on a matching USB layout. Use **20% firmware gain limit (test)** to
   try a lower wheelbase gain limit.
2. Copy the generated command into the game's **Properties → Launch Options**
   and start an offline session.
3. Check steering, buttons, force feedback, and whether force feedback stops
   when the session ends. Report your model, USB revision, and game.

Bridge checks the wheel's output layout before enabling force feedback.
If you have an older Steam command with a legacy force option, copy a new
one from the app to use the current defaults.

## Steam launch options

**Run from the GUI** starts and stops the bridge in the app.
**Steam launch options** generates a command that runs the bridge in the
background when Steam launches the game. Click **Copy** and paste it into
the game's **Properties → Launch Options**. Bridge uses the wrapper from
the extracted folder or the stable launcher from a managed install.

**Steam Helpers** can add MangoHud, GameMode, and OBS Game Capture. Install
the helpers you choose on your system. **Proton Options** are unchecked by
default. They can enable a Proton log, select the WineD3D OpenGL fallback,
disable Fsync or NTSync, or disable Xalia's controller navigation in
Windows dialogs.

For a managed install, the default Steam command looks like this.

~~~text
"$HOME/.local/bin/simagic-ffb-run" -- %command%
~~~

Put launch helper commands after `--` and keep a single `%command%`.

~~~text
MANGOHUD=1 "$HOME/.local/bin/simagic-ffb-run" -- gamemoderun obs-gamecapture %command%
~~~

The wrapper waits for the virtual wheel before starting the game. Under
**Native wheel identity**, it gives the virtual wheel the selected Alpha
base's input name and model IDs. Bubblewrap hides the physical wheel's
device nodes from the game. In Content Manager, start with the controls
preset for your actual Alpha model.

Steam can reuse an eligible bridge already running from the GUI or terminal.
Use a controls preset that matches the identity presented by that bridge.
If your Steam command specifies a force mapping, the running bridge must
match it to be reused. If Steam reports a mismatch, stop the running bridge
before retrying.

Steam stops bridges it starts when the game closes. The default
`~/.local/state/assetto-corsa-ffb/steam.log` also reports bridge loss during
play. If the bridge is lost or the wheel disconnects, relaunch the game to
reconnect the virtual controller.

### Wheel identity options

Add one option before `--`.

| Option | Virtual wheel identity | Physical wheel in Steam |
| --- | --- | --- |
| `--native-identity` (default) | Selected Alpha wheelbase | Hidden |
| `--hide-physical` | Legacy virtual identity | Hidden |
| `--virtual-identity` | Legacy virtual identity | Visible |

For the legacy identity, select **Assetto Corsa Virtual FFB** in Content
Manager or **Assetto Corsa FFB Probe Wheel** in another game's controls.

## Wheelbase settings

**Wheelbase Settings** is for Alpha Ultimate. With the game and bridge
stopped, use **Refresh** to read the device. Edit the desired values, choose
**Apply changes**, and review the confirmation. Bridge backs up the old
settings before writing and reads the base again to verify the changes.

Writes were verified on firmware v195 with USB revision 0210. Compatible
firmware can expose the same editor with an **Unverified firmware** notice.
Other layouts may show only basic settings with editing disabled. The
firmware link opens SIMAGIC's download center.

Supported adjustments include steering range and end stops, Max Torque,
Smoothness, Feedback Frequency, and individual force effects. Center the
wheel before changing steering angles. Max Torque is stored as a
percentage. Its value in N·m is a nominal estimate. Wheelbase force
feedback strength and game gain are separate settings. Persistence after
power cycling has yet to be verified.

**Save as…** keeps a local preset. **Load** stages its values for review
before you apply them. **Restore from backup…** stages a backup that
matches the wheelbase and firmware. Confirming the restore also backs up
the current settings.

## GTS lighting

**GTS Lighting** was tested on a GTS Leather connected to an Alpha
Ultimate on firmware v195 (USB revision 0210). It requires an existing
local GTS enrollment. If Bridge says the enrollment is missing, use
SimPro for lighting.

1. Close SimPro and stop the game and bridge. Open **GTS Lighting** to read
   the profile automatically. Use **Refresh** to read it again.
2. Adjust brightness with the slider or percentage field. Select a button
   on the diagram or in the dropdown to change its color and effect.
3. Use the RPM sliders or percentage fields to set each threshold. Keep
   the existing order and ties. When Bridge recognizes the enrolled RPM
   palette, you can edit the normal and redline colors and set the redline
   at or above the highest normal threshold.
4. Select **Apply lighting** and review the confirmation. Bridge backs up
   the current report and checks the full report after writing.

The available controls depend on the live profile. Some older enrollments
expose only the upper-right button (B4). If the layout is compatible but
the RPM palette differs, button lighting and brightness remain available
while the RPM controls are disabled. If the layout cannot be verified,
restore a known preset in SimPro, close SimPro, and read it again.

Raw lighting backups are stored in
`~/.config/assetto-corsa-ffb/gts-lighting-backups/` by default. The
**Restore from backup…** button in Wheelbase Settings restores wheelbase
settings. Use SimPro to reapply a saved lighting preset.

### GTS RPM lights

For live RPM lighting, the current GTS profile must match the local
enrollment. An editable preset in the Lighting tab can still fail that
stricter check. Choose **Assetto Corsa** in **GTS RPM lights**, then copy
the generated command into Steam's launch options. Keep SimPro closed.

Bridge uses the GTS's saved thresholds and clears the rev bar when
telemetry stops. In Assetto Corsa, it also triggers saved ABS and Traction
Control button effects while those systems are intervening. Pit Limiter,
DRS, and Flag can be saved for other compatible telemetry senders.

Bridge reads the car's redline from a plain-text `data/engine.ini` when
available. If the car uses packed data and the rev bar stays off, enter the
car's redline in **Fallback redline** before you copy the Steam command.
That fallback applies to the first car in the session that needs it.
Without a known redline, ABS and Traction Control effects can still work.
Live RPM lighting is experimental.

## Bridge updates

Open **Updates** and select **Check for updates**. With a managed install,
choose **Update** when a release is available and confirm. Bridge keeps the
previous build and uses the new one the next time you restart the app.
Existing managed Steam commands keep the same launcher path.

GitHub release builds can check for updates from the extracted folder.
To install updates from inside the app, first run `./install.sh` and use the
managed launcher under `~/.local/bin/`. The installer runs under your account.

## Runtime requirements

- Linux x86-64 with system Python 3, PySide6, and Python evdev.
- Bubblewrap at `/usr/bin/bwrap` for Steam device masking.
- Access to the wheel's input and `hidraw` device nodes and to `/dev/uinput`.
- For guided device setup, use a desktop with udev and a Polkit
  authentication agent. Bridge can show its setup prompt with Zenity,
  KDialog, or PySide6.
