"""Build the permissions-only Fedora/Nobara package from the bridge rules."""

import argparse
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
from setup_admin import DEVICE_PERMISSIONS_PACKAGE, RULES


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output_directory", type=Path)
    args = parser.parse_args()
    output = args.output_directory.resolve()
    output.mkdir(parents=True, exist_ok=True)
    spec = ROOT / "packaging" / f"{DEVICE_PERMISSIONS_PACKAGE}.spec"

    with tempfile.TemporaryDirectory(prefix=".permission-rpm-", dir=output) as scratch:
        top = Path(scratch)
        sources = top / "SOURCES"
        sources.mkdir()
        for name, contents in RULES.values():
            (sources / name).write_text(contents, encoding="ascii")
        subprocess.run(["rpmbuild", "-bb", "--define", f"_topdir {top}",
                        "--define", f"_tmppath {top}", str(spec)], check=True)
        package, = (top / "RPMS" / "noarch").glob(f"{DEVICE_PERMISSIONS_PACKAGE}-*.rpm")
        destination = output / f"{DEVICE_PERMISSIONS_PACKAGE}.noarch.rpm"
        shutil.copyfile(package, destination)
        print(destination)


if __name__ == "__main__":
    main()
