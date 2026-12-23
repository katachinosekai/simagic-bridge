# Simagic Bridge

Simagic Bridge lets you use a SIMAGIC Alpha wheelbase with force feedback in
Linux racing games. It reads steering and button inputs from the physical
wheel, presents them to the game as a virtual wheel, and sends the game's
force-feedback commands back to the wheelbase.

The bridge uses Linux's built-in input interfaces from userspace. This
provides a workaround on kernels that restrict locally built drivers,
including [Nobara's Easy Anti-Cheat (EAC) kernel](https://wiki.nobaraproject.org/en/secureboot#the-eac-kernel).

**[Download for Linux x86-64](https://github.com/katachinosekai/simagic-bridge/releases/latest/download/simagic-bridge-linux-x86_64.tar.gz)**
· [Setup guide](COMMUNITY.md)
· [Release notes](https://github.com/katachinosekai/simagic-bridge/releases/latest)

## Wheel support

- **Alpha Ultimate** — Force feedback verified on the tested USB layout.
  The app also supports wheelbase settings and lighting for an enrolled GTS
  Leather profile.
- **Alpha and Alpha Mini** — The bridge enables
  [full force feedback](COMMUNITY.md#alpha-and-alpha-mini-compatibility) when the wheel's
  USB output layout matches.

## Games tested

- **Assetto Corsa** — Steering force feedback and damping tested in a live
  Practice session on Nobara's EAC kernel.
- **DiRT Rally 2.0** — Steam launch and steering force feedback verified
  during a driven stage.

## Quick start

1. Connect your wheel, extract the download, and open **Simagic Bridge**.
   Keep the `app/` folder beside it.
2. Follow the [setup prompts](COMMUNITY.md#set-up-requirements) and click
   **Check wheel**. With udev and Polkit, Bridge can set up device access
   after you approve. Fedora and Nobara can also install missing runtime
   packages from their system repositories.
3. Choose your options, click **Copy**, and paste the command into the
   game's **Properties → Launch Options** in Steam.

## Screenshots

![Bridge tab with wheel compatibility, start and stop controls, and an example log](docs/images/bridge-window.png)

*Bridge tab with a sample Alpha Ultimate session.*

![Steam Helpers and Proton Options with GameMode and logging selected](docs/images/steam-launch-options.png)

*Steam launch options with GameMode and Proton logging selected.*

[Wheelbase settings](COMMUNITY.md#wheelbase-settings)
· [GTS lighting](COMMUNITY.md#gts-lighting)
· [Development and diagnostics](docs/development.md)

## AI contribution

**ChatGPT and Codex (OpenAI)** helped write and debug the code, develop
automated tests, and draft the documentation. I directed the project and
tested the bridge on a real SIMAGIC wheel.

## Why I built this

> Sorry, I was desperate to drift. I wanted to keep EAC enabled and stay on
> the same kernel, so naturally I built an entire force-feedback bridge.
>
> Maybe `simagic-ff` gets signed for the EAC kernel and I get to retire this
> thing. Maybe I stop updating it first. Or maybe I ask AI to rewrite it in C,
> because apparently “What language are we using?” is a question I ask
> *after* shipping v0.2.11.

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
