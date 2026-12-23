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
  Wheelbase settings were tested on firmware v195. Lighting was tested on
  a GTS Leather wheel with an enrolled profile.
- **Alpha and Alpha Mini** — The bridge enables full force feedback when
  the wheel's USB output layout matches.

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

## Explore the app

Select a screenshot to enlarge it. Use the arrow keys to move between images.

<table>
  <tr>
    <td align="center">
      <a href="https://katachinosekai.github.io/simagic-bridge/#bridge"><img src="docs/images/bridge-window.png" width="360" alt="Bridge tab with wheel detection and start and stop controls"><br>Bridge</a>
    </td>
    <td align="center">
      <a href="https://katachinosekai.github.io/simagic-bridge/#steam-launch-options"><img src="docs/images/steam-launch-options.png" width="360" alt="Steam launch command with helper and Proton options"><br>Steam launch options</a>
    </td>
  </tr>
  <tr>
    <td align="center">
      <a href="https://katachinosekai.github.io/simagic-bridge/#wheelbase-settings"><img src="docs/images/wheelbase-settings.png" width="360" alt="Wheelbase Settings tab with steering and force feedback controls"><br>Wheelbase Settings</a>
    </td>
    <td align="center">
      <a href="https://katachinosekai.github.io/simagic-bridge/#gts-lighting"><img src="docs/images/gts-lighting.png" width="360" alt="GTS Lighting tab with the wheel diagram, RPM sliders, and redline colors"><br>GTS Lighting</a>
    </td>
  </tr>
</table>

[Wheelbase settings](COMMUNITY.md#wheelbase-settings)
· [GTS lighting](COMMUNITY.md#gts-lighting)
· [Development and diagnostics](docs/development.md)

## System services and changes

The bridge runs under your account when you start it from the app or Steam.
Optional setup uses your existing package manager and device permission
rules. [How the bridge talks to the wheel and what setup changes](docs/how-it-works.md)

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
- [HID Center](https://github.com/mdias/hid-center) provided a reference for
  comparing Alpha Evo wheelbase settings and GTC lighting protocols.
- [moza-rev](https://github.com/francisdb/moza-rev) provided a reference for
  cross-checking the Assetto Corsa UDP telemetry packet layout.
- [Kunos Simulazioni's Assetto Corsa telemetry specification](https://docs.google.com/document/d/1KfkZiIluXZ6mMhLWfDX1qAGbvhGRC3ZUzjVIt5FQpp4/pub)
  documents the driver-assist flags used for the ABS and traction control LEDs.
