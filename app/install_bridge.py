"""Set up the user-level launchers for a trusted, extracted Bridge bundle."""

import argparse
import os
from pathlib import Path
import re
import shutil
import tempfile

from app_updater import ELF_MACHINES, STABLE_LINKS, UpdateError, Updater, check_launcher, reserve_update


def legacy_pointer(updater, bin_dir):
    targets = [(bin_dir / name).readlink() if (bin_dir / name).is_symlink() else None
               for name in STABLE_LINKS]
    if all(target is None for target in targets):
        return None
    previous = targets[0]
    if previous is None:
        raise UpdateError("An existing Simagic Bridge launcher uses a different installation.")
    previous = previous.parent
    if (previous.parent != updater.versions or not re.fullmatch(r"[a-f0-9]{7,40}", previous.name)
            or previous.is_symlink() or not previous.is_dir()
            or targets != [previous / path for path in STABLE_LINKS.values()]
            or not all(target.is_file() for target in targets)):
        raise UpdateError("An existing Simagic Bridge launcher uses a different installation.")
    return Path("versions") / previous.name


def install_bundle(updater):
    if updater.architecture not in ELF_MACHINES:
        raise UpdateError("This Linux architecture has no supported Simagic Bridge package.")
    check_launcher(updater.directory, updater.architecture)
    if not all((updater.directory / path).is_file() for path in STABLE_LINKS.values()):
        raise UpdateError("The extracted bundle is missing a launcher.")
    bin_dir = updater.home / ".local/bin"
    destination = updater.versions / updater.build.version
    with reserve_update():
        if updater.root.is_symlink() or updater.versions.is_symlink():
            raise UpdateError("The managed installation folders cannot be symbolic links.")
        if os.path.lexists(updater.current) or os.path.lexists(destination):
            raise UpdateError("A managed installation already exists. Open it from ~/.local/bin/simagic-ffb-gui.")
        for name in STABLE_LINKS:
            link = bin_dir / name
            if os.path.lexists(link) and not link.is_symlink():
                raise UpdateError(f"An existing launcher already uses {link}.")
        previous = legacy_pointer(updater, bin_dir)
        updater.versions.mkdir(parents=True, exist_ok=True)
        bin_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".install-", dir=updater.versions) as directory, \
                tempfile.TemporaryDirectory(prefix=".simagic-links-", dir=bin_dir) as links:
            temporary = Path(directory)
            pending = Path(links)
            bundle = temporary / "payload"
            shutil.copytree(updater.directory, bundle, ignore=shutil.ignore_patterns("__pycache__"))
            pointer = temporary / "current"
            pointer.symlink_to(Path("versions") / updater.build.version)
            for name, path in STABLE_LINKS.items():
                (pending / name).symlink_to(updater.current / path)
                if previous:
                    (pending / f"{name}.previous").symlink_to(updater.root / previous / path)

            replaced = []
            installed = False
            try:
                bundle.rename(destination)
                installed = True
                if previous:
                    updater.current.symlink_to(previous)
                for name in STABLE_LINKS:
                    (pending / name).replace(bin_dir / name)
                    replaced.append(name)
                pointer.replace(updater.current)
            except OSError:
                for name in reversed(replaced):
                    if previous:
                        (pending / f"{name}.previous").replace(bin_dir / name)
                    else:
                        (bin_dir / name).unlink()
                if previous and updater.current.is_symlink() and updater.current.readlink() == previous:
                    updater.current.unlink()
                if installed:
                    shutil.rmtree(destination)
                raise


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    try:
        updater = Updater(Path(__file__).resolve().parent.parent)
        install_bundle(updater)
    except (OSError, UpdateError) as error:
        raise SystemExit(f"Simagic Bridge: {error}") from error
    print(f"Installed Simagic Bridge {updater.build.version}. Open ~/.local/bin/simagic-ffb-gui.")


if __name__ == "__main__":
    main()
