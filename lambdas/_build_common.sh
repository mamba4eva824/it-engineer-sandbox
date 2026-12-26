#!/usr/bin/env bash
# Shared deterministic Lambda zip builder.
#
# Sourced by lambdas/<name>/build.sh after setting:
#   HERE=<lambda directory>
#   EXTRA_FILES=( "src_path:dest_rel_path" ... )   # optional
#
# Uses Python's zipfile module with sorted paths and fixed timestamps/modes so
# rebuilding identical inputs produces byte-for-byte identical SHA256 hashes.
set -euo pipefail

build_lambda_zip() {
    local here="$1"
    shift
    local build="$here/build"
    local pkg="$build/pkg"
    local zip_path="$build/handler.zip"

    rm -rf "$build"
    mkdir -p "$pkg"

    local build_py="${BUILD_PY:-}"
    if [[ -z "$build_py" ]]; then
        if [[ -x "/Library/Frameworks/Python.framework/Versions/3.12/bin/python3" ]]; then
            build_py="/Library/Frameworks/Python.framework/Versions/3.12/bin/python3"
        elif command -v python3.12 >/dev/null 2>&1; then
            build_py="$(command -v python3.12)"
        elif command -v python3 >/dev/null 2>&1; then
            build_py="$(command -v python3)"
        else
            echo "ERROR: no python3 found on PATH. Set BUILD_PY=/path/to/python3." >&2
            exit 1
        fi
    fi
    if [[ ! -x "$build_py" ]]; then
        echo "ERROR: BUILD_PY=$build_py is not executable." >&2
        exit 1
    fi

    "$build_py" -m pip install --quiet \
        --target "$pkg" \
        --platform manylinux2014_x86_64 \
        --implementation cp \
        --python-version 3.12 \
        --only-binary=:all: \
        -r "$here/requirements.txt"

    cp "$here/handler.py" "$pkg/handler.py"

    local mapping src dst
    for mapping in "$@"; do
        src="${mapping%%:*}"
        dst="${mapping#*:}"
        mkdir -p "$(dirname "$pkg/$dst")"
        cp "$src" "$pkg/$dst"
    done

    # Remove __pycache__ or .pyc noise before zipping.
    find "$pkg" -type d -name "__pycache__" -prune -exec rm -rf {} +
    find "$pkg" -type f -name "*.pyc" -delete

    "$build_py" - "$pkg" "$zip_path" <<'PY'
import os
import sys
import zipfile
from pathlib import Path

pkg = Path(sys.argv[1])
zip_path = Path(sys.argv[2])
FIXED_DT = (2020, 1, 1, 0, 0, 0)

with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
    for path in sorted(pkg.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(pkg).as_posix()
        info = zipfile.ZipInfo(filename=rel, date_time=FIXED_DT)
        mode = 0o755 if os.access(path, os.X_OK) else 0o644
        info.external_attr = (mode << 16)
        info.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(info, path.read_bytes())
PY

    echo "Built $zip_path ($(du -h "$zip_path" | cut -f1))"
}
