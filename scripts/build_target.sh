#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
CC="${CC:-gcc}"
OUTPUT="${OUTPUT:-$ROOT/files/bin/msys-xft-render-batch}"

mkdir -p "$(dirname -- "$OUTPUT")"
"$CC" -std=c11 -Wall -Wextra -Werror -Os -s \
    -o "$OUTPUT" "$ROOT/src/msys_xft_render_batch.c" -lX11 -ldl
chmod 0755 "$OUTPUT"
file "$OUTPUT"
