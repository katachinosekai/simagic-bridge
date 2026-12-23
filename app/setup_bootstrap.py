"""Check desktop requirements and request consent before running system setup."""

import argparse
from contextlib import contextmanager
import fcntl
from html import escape
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

from setup_admin import DEVICE_PERMISSIONS_PACKAGE, DNF, RULES, RULES_DIRECTORY, supports_dnf, udevadm_command


TITLE = "Simagic Bridge Setup"
APP_DIR = Path(__file__).resolve().parent
PKEXEC = "/usr/bin/pkexec"
SYSTEM_PYTHON = "/usr/bin/python3"
SYSTEM_SETUP_HELPER = Path("/usr/local/libexec/simagic-bridge-setup.py")
RPM = Path("/usr/bin/rpm")
CURL = "/usr/bin/curl"
MAX_SETUP_SOURCE_BYTES = 64 * 1024
DEPENDENCY_NAMES = {"pyside6": "PySide6", "evdev": "python-evdev", "bubblewrap": "bubblewrap"}
PERMISSION_MESSAGES = {
    "wheel": (
        "Allow wheel access",
        "Add a udev rule giving the active local desktop session access to the "
        "input devices of supported physical SIMAGIC Alpha wheels. The rule also allows "
        "all local users to access those wheels' hidraw devices.",
        "Reconnect the wheel after setup to apply the rule.",
    ),
    "uinput": (
        "Allow virtual input access",
        "Add a udev rule giving the active local desktop session access to /dev/uinput. "
        "This lets applications in that session create virtual input devices.",
        "Restart the computer to apply the rule.",
    ),
}
AUTHORIZATION_TEXT = "System setup requires administrator approval."
DEVICE_RECONNECT = "Reconnect the wheel or restart to apply the new device permissions."


class DesktopDialogs:
    def __init__(self):
        self.backends = []
        self.qt_app = None
        self.graphical_session = bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
        if self.graphical_session:
            for name in ("zenity", "kdialog"):
                executable = shutil.which(name)
                if executable:
                    self.backends.append((name, executable))

    def _display(self, message, action=None):
        for name, executable in self.backends:
            if name == "zenity":
                args = ["--title", TITLE, "--no-markup", "--text", message]
                if action:
                    args += ["--question", "--ok-label", action, "--cancel-label", "Cancel", "--default-cancel"]
                else:
                    args += ["--info"]
            else:
                markup = "<p>" + escape(message).replace("\n", "<br>") + "</p>"
                args = ["--title", TITLE]
                if action:
                    args += ["--warningcontinuecancel", markup, "--continue-label", action, "--cancel-label", "Cancel"]
                else:
                    args += ["--msgbox", markup]
            try:
                result = subprocess.run([executable, *args], stdin=subprocess.DEVNULL, check=False)
            except OSError:
                continue
            if result.returncode in (0, 1):
                return result.returncode == 0
        if self.graphical_session:
            qt_result = self._display_qt(message, action)
            if qt_result is not None:
                return qt_result
        print(message, file=sys.stderr)
        if action:
            print("Start Simagic Bridge in a desktop session with Zenity, KDialog, or PySide6 to approve setup.",
                  file=sys.stderr)
        return False

    def _display_qt(self, message, action):
        try:
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication, QMessageBox
        except ImportError:
            return None
        self.qt_app = QApplication.instance() or QApplication([sys.argv[0]])
        box = QMessageBox()
        box.setWindowTitle(TITLE)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setText(message)
        if action is None:
            box.setIcon(QMessageBox.Icon.Information)
            box.setStandardButtons(QMessageBox.StandardButton.Ok)
            box.exec()
            return True
        box.setIcon(QMessageBox.Icon.Warning)
        approve = box.addButton(action, QMessageBox.ButtonRole.AcceptRole)
        cancel = box.addButton(QMessageBox.StandardButton.Cancel)
        box.setDefaultButton(cancel)
        box.setEscapeButton(cancel)
        box.exec()
        return box.clickedButton() is approve

    def confirm(self, message, action):
        return self._display(message, action)

    def inform(self, message):
        self._display(message)

    @contextmanager
    def progress(self, log_path):
        message = f"System setup is running.\n\nLog: {log_path}"
        process = None
        if self.backends:
            name, executable = self.backends[0]
            try:
                if name == "zenity":
                    process = subprocess.Popen(
                        [executable, "--title", TITLE, "--progress", "--pulsate", "--auto-close",
                         "--no-cancel", "--text", escape(message)],
                        stdin=subprocess.PIPE,
                    )
                    os.set_blocking(process.stdin.fileno(), False)
                else:
                    subprocess.Popen(
                        [executable, "--title", TITLE, "--passivepopup", escape(message), "5"],
                        stdin=subprocess.DEVNULL,
                    )
            except OSError:
                pass

        def update(line):
            if process is not None:
                try:
                    os.write(process.stdin.fileno(), line.encode("utf-8"))
                except OSError:
                    pass

        def show_line(line):
            plain_text = "".join(character for character in line if character.isprintable())
            update(f"# {escape(plain_text[:240])}\n")

        try:
            yield show_line
        finally:
            if process is not None:
                update("100\n")
                process.stdin.close()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.terminate()
                    try:
                        process.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        process.kill()


def check_requirements():
    from setup_requirements import check_requirements as check

    return check()


def package_names(missing):
    from setup_admin import package_names as names

    return names(missing)


def setup_log():
    state_home = Path(os.environ.get("XDG_STATE_HOME", ""))
    if not state_home.is_absolute():
        state_home = Path.home() / ".local" / "state"
    directory = state_home / "simagic-bridge"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    return tempfile.NamedTemporaryFile(mode="wb", dir=directory, prefix="setup-", suffix=".log", delete=False)


def trusted_setup_helper():
    # pkexec reopens this path after authentication. Every component must be
    # controlled by root so the requesting user cannot change what gets opened.
    try:
        for directory in reversed(SYSTEM_SETUP_HELPER.parents):
            info = directory.lstat()
            if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
                return False
        info = SYSTEM_SETUP_HELPER.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022
    except OSError:
        return False


def permissions_package_installed():
    if not supports_dnf():
        return False
    try:
        return subprocess.run([str(RPM), "-q", "--quiet", DEVICE_PERMISSIONS_PACKAGE],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL, timeout=3).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def permissions_release_url():
    from app_updater import UpdateError, read_build

    try:
        build = read_build(APP_DIR.parent)
    except (OSError, UpdateError):
        return None
    if not build.github_repo:
        return None
    return (f"https://github.com/{build.github_repo}/releases/download/v{build.version}/"
            f"{DEVICE_PERMISSIONS_PACKAGE}.noarch.rpm")


def permissions_package_source():
    if not supports_dnf():
        return None
    try:
        query = subprocess.run(
            [str(DNF), "--cacheonly", "--quiet", "repoquery", "--available",
             "--queryformat", "%{name}", DEVICE_PERMISSIONS_PACKAGE],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=3,
        )
        if query.returncode == 0 and DEVICE_PERMISSIONS_PACKAGE in query.stdout.splitlines():
            return DEVICE_PERMISSIONS_PACKAGE
    except (OSError, subprocess.TimeoutExpired):
        pass
    url = permissions_release_url()
    if url:
        try:
            probe = subprocess.run(
                [CURL, "--disable", "--head", "--fail", "--silent", "--location", "--max-redirs", "3",
                 "--proto", "=https", "--proto-redir", "=https", "--max-time", "3", url],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4,
            )
            if probe.returncode == 0:
                return url
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


def in_container():
    return bool(os.environ.get("container")) or any(Path(marker).exists() for marker in (
        "/.flatpak-info", "/.dockerenv", "/run/.containerenv", "/run/.toolboxenv", "/run/.distroboxenv",
    ))


def valid_permission_keys(keys):
    return (0 < len(keys) <= len(PERMISSION_MESSAGES)
            and all(isinstance(key, str) and key in PERMISSION_MESSAGES for key in keys)
            and len(set(keys)) == len(keys))


def permissions_source_snapshot():
    descriptor = os.open(APP_DIR / "setup_admin.py", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, "rb") as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise OSError("The bundled setup helper must be a regular file.")
        snapshot = source.read(MAX_SETUP_SOURCE_BYTES + 1)
    if not snapshot or len(snapshot) > MAX_SETUP_SOURCE_BYTES:
        raise OSError("The bundled setup helper is empty or too large.")
    return snapshot


@contextmanager
def setup_input(snapshot):
    if snapshot is None:
        yield subprocess.DEVNULL
        return
    # Stage the complete snapshot before pkexec starts authenticating. The file
    # has no pathname and the seals prevent changes while the prompt is open.
    descriptor = os.memfd_create("simagic-bridge-setup", os.MFD_CLOEXEC | os.MFD_ALLOW_SEALING)
    with os.fdopen(descriptor, "w+b") as source:
        source.write(snapshot)
        source.flush()
        source.seek(0)
        fcntl.fcntl(descriptor, fcntl.F_ADD_SEALS,
                    fcntl.F_SEAL_WRITE | fcntl.F_SEAL_GROW | fcntl.F_SEAL_SHRINK | fcntl.F_SEAL_SEAL)
        yield source


def run_setup(action, keys, dialogs, *, snapshot=None):
    with setup_log() as log:
        log_path = log.name
        if action == "packages":
            names = package_names(keys)
            if not names:
                log.write(b"The selected packages cannot be installed with the system package manager.\n")
                return 127, log_path
            setup_command = [str(DNF), "--assumeyes", "install", *names]
        elif action == "permissions-rpm":
            if (len(keys) != 1 or not isinstance(keys[0], str) or not supports_dnf()
                    or keys[0] not in (DEVICE_PERMISSIONS_PACKAGE, permissions_release_url())):
                log.write(b"The selected device permissions package is unavailable.\n")
                return 127, log_path
            setup_command = [str(DNF), "--setopt=localpkg_gpgcheck=1", "--setopt=gpgcheck=1",
                             "--setopt=*.gpgcheck=1", "--assumeyes", "install", keys[0]]
        elif action == "permissions" and valid_permission_keys(keys):
            if snapshot is None and not trusted_setup_helper():
                log.write(b"The system-installed setup helper is missing or has unsafe ownership or permissions.\n")
                return 127, log_path
            script = "-" if snapshot is not None else str(SYSTEM_SETUP_HELPER)
            setup_command = [SYSTEM_PYTHON, "-I", "-S", script, action, *keys]
        else:
            log.write(b"Invalid system setup action or selection.\n")
            return 127, log_path
        command = [PKEXEC, "--disable-internal-agent", *setup_command]
        with dialogs.progress(log_path) as update:
            try:
                with (
                    setup_input(snapshot) as source,
                    subprocess.Popen(command, cwd="/", stdin=source, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT) as process,
                ):
                    for chunk in iter(lambda: process.stdout.readline(4096), b""):
                        log.write(chunk)
                        log.flush()
                        update(chunk.decode("utf-8", errors="replace"))
                    return process.wait(), log_path
            except OSError as error:
                log.write(f"{error}\n".encode("utf-8", errors="replace"))
                return 127, log_path


def request_setup(dialogs, action, keys, message, label, success):
    keys = tuple(keys)
    options = {}
    program = DNF if action in ("packages", "permissions-rpm") else SYSTEM_PYTHON
    if not os.access(PKEXEC, os.X_OK):
        dialogs.inform(f"{message}\n\nPolkit (pkexec) is unavailable. See the README for manual setup.")
        return False
    if not os.access(program, os.X_OK):
        dialogs.inform(f"{message}\n\n{program} is unavailable. See the README for manual setup.")
        return False
    if action == "permissions":
        if not valid_permission_keys(keys):
            dialogs.inform("Invalid device permissions selection. See the README for manual setup.")
            return False
        if udevadm_command() is None:
            dialogs.inform(f"{message}\n\nudevadm is unavailable. See the README for manual device setup.")
            return False
        if not trusted_setup_helper():
            try:
                options["snapshot"] = permissions_source_snapshot()
            except OSError as error:
                dialogs.inform(f"Could not read the bundled setup helper. See the README for manual setup.\n\n{error}")
                return False
        files = "\n".join(str(RULES_DIRECTORY / RULES[key][0]) for key in keys)
        message = (f"{message}\n\nThis action installs the following rules and reloads udev rules.\n"
                   f"{files}\n\nPolkit may identify the setup helper as {SYSTEM_PYTHON}.")
    if not dialogs.confirm(f"{message}\n\n{AUTHORIZATION_TEXT}", label):
        return False

    while True:
        try:
            result, log_path = run_setup(action, keys, dialogs, **options)
        except OSError as error:
            dialogs.inform(f"Could not open the setup log. No system setup was started.\n\n{error}")
            return False
        if result == 0:
            dialogs.inform(f"{success}\n\nLog: {log_path}")
            return True
        if result in (126, 127):
            dialogs.inform(
                "Administrator authorization was canceled, denied, or unavailable. "
                f"See the README for manual setup.\n\nLog: {log_path}"
            )
            return False
        if not dialogs.confirm(
            f"System setup failed (exit status {result}).\n\nLog: {log_path}\n\n"
            "Retrying requires administrator approval.",
            "Retry setup",
        ):
            return False


def dependency_summary(status):
    return ", ".join(DEPENDENCY_NAMES.get(key, key) for key in status.missing)


def setup_device_access(permissions, dialogs):
    if not valid_permission_keys(permissions):
        dialogs.inform("Invalid device permissions selection. See the README for manual setup.")
        return
    if in_container():
        dialogs.inform("Set up device permissions from the Linux host desktop. "
                       "See the README for manual device setup.")
        return
    if permissions_package_installed():
        dialogs.inform(f"The device permissions package is already installed. {DEVICE_RECONNECT}")
        return
    source = permissions_package_source()
    if source:
        message = ("Install the signed Simagic Bridge device permissions package. "
                   "It adds two udev rules for the active local desktop session.\n\n"
                   + "\n\n".join(info[1] for info in PERMISSION_MESSAGES.values()))
        request_setup(dialogs, "permissions-rpm", (source,), message,
                      "Install device permissions", DEVICE_RECONNECT)
        return
    message = "\n\n".join(PERMISSION_MESSAGES[key][1] for key in permissions)
    request_setup(dialogs, "permissions", permissions, message, "Set up device access", DEVICE_RECONNECT)


def prepare_desktop(status, dialogs):
    if status.missing:
        packages = package_names(status.missing)
        if not packages:
            dialogs.inform(
                f"Missing requirements: {dependency_summary(status)}.\n\n"
                "Automatic package installation is unavailable on this Linux distribution. "
                "See the README for manual setup."
            )
            return False
        if not request_setup(
            dialogs, "packages", status.missing,
            f"Missing requirements: {dependency_summary(status)}.\n\n"
            f"Use the system package manager to install: {', '.join(packages)}. "
            "The package manager may also install dependencies.",
            "Install requirements", "System package installation finished.",
        ):
            return False
        status = check_requirements()
        if status.missing:
            dialogs.inform(
                f"Requirements still missing: {dependency_summary(status)}.\n\n"
                "See the setup log and README before starting Simagic Bridge again."
            )
            return False

    if status.permissions:
        setup_device_access(status.permissions, dialogs)
        status = check_requirements()
    pending = [PERMISSION_MESSAGES[key][0].lower().removeprefix("allow ") for key in status.permissions]
    messages = list(status.notices)
    if pending:
        messages.append(f"Still unavailable: {', '.join(pending)}.")
        messages.append("You can open Simagic Bridge to configure it. Follow the README to enable the affected devices.")
    if messages:
        dialogs.inform("\n\n".join(messages))
    return True


def launch_gui(args):
    os.execv(sys.executable, [sys.executable, str(APP_DIR / "simagic_ffb_gui.py"), *args])


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    status = check_requirements()
    if args == ["--check-setup"]:
        for key in status.missing:
            print(f"missing: {key}")
        for key in status.permissions:
            print(f"permissions: {key}")
        for notice in status.notices:
            print(f"notice: {notice}")
        if status.missing or status.permissions:
            return 1
        print("ready")
        return 0
    if "-h" in args or "--help" in args:
        if "pyside6" not in status.missing:
            return launch_gui(args)
        parser = argparse.ArgumentParser(description="Configure and monitor the local SIMAGIC force-feedback bridge.")
        parser.add_argument("--probe", metavar="ABSOLUTE_PATH")
        parser.add_argument("--runner", metavar="ABSOLUTE_PATH")
        parser.add_argument("--check-setup", action="store_true", help="print setup status without changing the system")
        parser.print_help()
        return 0
    if not prepare_desktop(status, DesktopDialogs()):
        return 1
    return launch_gui(args)


if __name__ == "__main__":
    sys.exit(main())
