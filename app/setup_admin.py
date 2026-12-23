"""Apply an explicitly selected Simagic Bridge setup action with system authorization."""

from collections.abc import Iterable
import os
from pathlib import Path
import platform
import stat
import subprocess
import sys
from tempfile import NamedTemporaryFile


DNF = Path("/usr/bin/dnf")
DEVICE_PERMISSIONS_PACKAGE = "simagic-bridge-device-permissions"
UDEVADM = Path("/usr/bin/udevadm")
_UDEVADM_FALLBACKS = (Path("/usr/sbin/udevadm"), Path("/bin/udevadm"), Path("/sbin/udevadm"))
RULES_DIRECTORY = Path("/etc/udev/rules.d")
PACKAGES = {"pyside6": "python3-pyside6", "evdev": "python3-evdev", "bubblewrap": "bubblewrap"}

# Match the supported USB product strings at the same USB ancestor as the IDs.
# These rules sort before systemd's 73-seat-late.rules, which applies the ACLs.
_PRODUCTS = "|".join(
    prefix + model
    for prefix in ("", "Simagic ", "Simagic Simagic ")
    for model in ("Alpha", "Alpha Mini", "Alpha Ultimate")
)
_WHEEL = f'ATTRS{{idVendor}}=="0483", ATTRS{{idProduct}}=="0522", ATTRS{{product}}==i"{_PRODUCTS}"'
RULES = {
    "wheel": (
        "72-simagic-bridge-alpha.rules",
        "# Simagic Bridge: original Alpha-series input and force feedback\n"
        f'SUBSYSTEM=="input", KERNEL=="event[0-9]*", {_WHEEL}, TAG+="uaccess"\n'
        f'SUBSYSTEM=="hidraw", KERNEL=="hidraw[0-9]*", {_WHEEL}, MODE="0666", TAG+="uaccess"\n',
    ),
    "uinput": (
        "72-simagic-bridge-uinput.rules",
        "# Simagic Bridge: virtual input devices for the active local session\n"
        'SUBSYSTEM=="misc", KERNEL=="uinput", TAG+="uaccess"\n',
    ),
}


def supports_dnf() -> bool:
    try:
        distro = platform.freedesktop_os_release().get("ID")
    except OSError:
        return False
    return distro in ("fedora", "nobara") and DNF.is_file() and os.access(DNF, os.X_OK)


def package_names(missing: Iterable[str]) -> tuple[str, ...] | None:
    """Return the exact requested package names where system installation is supported."""
    keys = tuple(missing)
    if len(set(keys)) != len(keys) or any(key not in PACKAGES for key in keys):
        return None
    if not keys:
        return ()
    if not supports_dnf():
        return None
    return tuple(PACKAGES[key] for key in keys)


def udevadm_command() -> Path | None:
    for program in (UDEVADM, *_UDEVADM_FALLBACKS):
        if program.is_file() and os.access(program, os.X_OK):
            return program
    return None


def _run(program: Path, *arguments: str):
    subprocess.run(
        [str(program), *arguments], check=True, cwd="/", stdin=subprocess.DEVNULL,
        env={"HOME": "/root", "PATH": "/usr/sbin:/usr/bin", "LANG": "C.UTF-8"},
    )


def _rule_exists(path: Path, content: bytes) -> bool:
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return False
    with os.fdopen(descriptor, "rb") as rule:
        info = os.fstat(rule.fileno())
        if (stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o022 and rule.read(len(content) + 1) == content):
            return True
    raise FileExistsError(f"A different rule already exists at {path}. Ask your administrator to review it.")


def _write_rule(path: Path, content: bytes):
    # Publish the complete file atomically without replacing any existing rule.
    with NamedTemporaryFile(dir=path.parent, prefix=".simagic-bridge-") as pending:
        pending.write(content)
        pending.flush()
        os.fchmod(pending.fileno(), 0o644)
        os.fsync(pending.fileno())
        try:
            os.link(pending.name, path)
        except FileExistsError:
            if not _rule_exists(path, content):
                raise


def _verify_rule_directory(directory: Path):
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise PermissionError(f"{directory} is not an administrator-controlled directory.")


def _prepare_rule_directory():
    config = RULES_DIRECTORY.parent
    _verify_rule_directory(config.parent)
    for directory in (config, RULES_DIRECTORY):
        directory.mkdir(mode=0o755, exist_ok=True)
        _verify_rule_directory(directory)


def _grant_permissions(keys):
    udevadm = udevadm_command()
    if udevadm is None:
        raise OSError("This system does not have the udevadm required to reload device rules.")
    _prepare_rule_directory()
    rules = [(RULES_DIRECTORY / RULES[key][0], RULES[key][1].encode("ascii")) for key in keys]
    new_rules = [(path, content) for path, content in rules if not _rule_exists(path, content)]
    for path, content in new_rules:
        _write_rule(path, content)
    _run(udevadm, "control", "--reload-rules")
    if "wheel" in keys:
        print("Reconnect the SIMAGIC wheel to apply its new permissions.")
    if "uinput" in keys:
        print("Reboot to apply the new /dev/uinput permissions.")


def main(argv=None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    action, *keys = arguments or [""]
    allowed = {"packages": PACKAGES, "permissions": RULES}.get(action, {})
    if not keys or len(set(keys)) != len(keys) or any(key not in allowed for key in keys):
        print("Expected packages [pyside6 evdev bubblewrap] or permissions [wheel uinput]. "
              "Select one or more keys for one action.", file=sys.stderr)
        return 2
    if os.geteuid() != 0:
        print("System authorization is required for this setup action.", file=sys.stderr)
        return 1
    try:
        if action == "packages":
            names = package_names(keys)
            if names is None:
                raise OSError("Automatic package installation requires Fedora or Nobara with DNF.")
            _run(DNF, "--assumeyes", "install", *names)
        else:
            _grant_permissions(keys)
    except (OSError, subprocess.CalledProcessError) as error:
        print(f"Setup action failed. {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
