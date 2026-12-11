#!/bin/bash
# Rebuilds install_sdo.sh (the one-file installer) from the source in this repository.
# The installer is header.sh followed by a base64-encoded tar of the source.
#   bash installer/build.sh            -> writes install_sdo.sh in the repository root
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT=${1:-$ROOT/install_sdo.sh}
find "$ROOT/sdo" -name __pycache__ -prune -exec rm -rf {} +
cp "$ROOT/installer/header.sh" "$OUT"
tar -C "$ROOT" -cz --owner=0 --group=0 README.md LICENSE bin sdo extension | base64 -w 76 >> "$OUT"
chmod +x "$OUT"
echo "built $OUT ($(wc -c < "$OUT") bytes)"
