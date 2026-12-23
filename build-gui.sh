#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
    printf '%s\n' 'Usage: sh build-gui.sh OUTPUT_DIRECTORY' >&2
    exit 2
fi

source_dir=$(dirname -- "$(readlink -f -- "$0")")
output_dir=$1
runtime_dir="$output_dir/app"
mkdir -p -- "$runtime_dir"

"${CC:-cc}" -std=c11 -O2 -Wall -Wextra -Werror \
    "$source_dir/gui_launcher.c" -o "$output_dir/Simagic Bridge"
for program in assetto-corsa-ffb simagic-ffb-run; do
    install -m 755 -- "$source_dir/app/$program" "$runtime_dir/$program"
done
for resource in simagic_ffb_gui.py wheel_probe.py motor.py alpha_profile.py local_gain.py bridge_state.py wheel_visibility.py; do
    install -m 644 -- "$source_dir/app/$resource" "$runtime_dir/$resource"
done
for resource in setup_bootstrap.py setup_requirements.py setup_admin.py \
    wheelbase_settings.py wheelbase_widget.py wheelbase_presets.py wheelbase_backups.py \
    gts_lighting.py gts_lighting_widget.py \
    gts_rpm.py gts_rpm_matrix.py rpm_telemetry.py \
    app_updater.py update_widget.py install_bridge.py setting_help.py gts_wheel_map.py; do
    install -m 644 -- "$source_dir/app/$resource" "$runtime_dir/$resource"
done
PYTHONPATH="$source_dir/app" python3 -B - "$runtime_dir/release.json" "${SIMAGIC_RELEASE_VERSION:-0.2.11}" "${SIMAGIC_GITHUB_REPO:-}" <<'PY'
from dataclasses import asdict
import json
from pathlib import Path
import sys

from app_updater import UpdateError, release_build

path, version, repo = sys.argv[1:]
try:
    build = release_build(version, repo)
except UpdateError as error:
    raise SystemExit(str(error)) from error
Path(path).write_text(json.dumps(asdict(build)) + "\n", encoding="utf-8")
PY
install -m 644 -- "$source_dir/COMMUNITY.md" "$output_dir/README.md"
install -m 755 -- "$source_dir/install.sh" "$output_dir/install.sh"
