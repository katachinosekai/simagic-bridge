# How Simagic Bridge works

The bridge sits between your physical SIMAGIC wheel and the racing game.
Think of it as a translator for steering, buttons, and force feedback.

1. **You steer or press a button.** Linux sends the wheel's input events
   to the bridge through its standard input interface, called `evdev`.
2. **The game sees a steering wheel.** The bridge uses `/dev/uinput` to
   create a virtual wheel and forwards your inputs to it. The game reads
   that wheel like an ordinary controller.
3. **The game sends force feedback back.** The bridge receives the game's
   effects through the virtual wheel and sends matching commands to the
   physical wheelbase using Linux's raw USB HID interface, `hidraw`.

**Userspace** means the bridge runs as an ordinary program under your
account. It uses input interfaces that Linux already provides. That lets
it run on kernels that restrict locally built drivers, including Nobara's
EAC kernel.

## Wheelbase settings and lighting

The app reads settings over the wheelbase's USB connection. If you confirm
an edit, it saves a local backup, sends the settings change, and reads the
wheelbase again to check the result. Wheelbase settings were tested on the Alpha Ultimate
with firmware v195. Lighting was tested on an enrolled GTS Leather profile.

## System services and changes

**When you run the app.** The bridge runs as a regular process in your
desktop session. Steam can start it in the background and stops the bridge
it started when the game closes. Steam can also use a bridge you already
started from the app. The default Steam launch command uses Bubblewrap to
hide the physical wheel from that game's view so the game sees the virtual
wheel.

**When you install it for your account.** The optional installer stores the
app under `~/.local/share/assetto-corsa-ffb/` and creates the
`simagic-ffb-gui` and `simagic-ffb-run` launchers in `~/.local/bin/`.
Presets and enrollment data are stored in your user configuration directory.
Logs are kept in your user state directory, normally `~/.local/state/`.

**When you approve package setup.** On Fedora and Nobara, the app can ask
your system's existing polkit authentication service to authorize DNF to
install missing packages. These are `python3-pyside6`, `python3-evdev`,
and `bubblewrap`.

**When you approve device access.** On Linux desktops with udev and Polkit,
the app shows which rules it needs before requesting administrator approval.
It can install them under `/etc/udev/rules.d/` and ask the existing udev
service to reload them. The rules enable access to matching Alpha wheel
devices and let the active desktop session use `/dev/uinput`. Fedora and
Nobara can also use a trusted signed permissions RPM when one is available.
Follow the prompt to reconnect the wheel or restart if needed.

[Setup and device permissions](../COMMUNITY.md#set-up-requirements)
