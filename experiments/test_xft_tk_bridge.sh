#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 3 ]; then
    echo "usage: $0 XORG_CONFIG PYTHON_WITH_TK DEMO.py" >&2
    exit 2
fi

XORG_CONFIG="$1"
PYTHON="$2"
DEMO="$3"
DISPLAY_ID="${TEST_DISPLAY:-:77}"
RUN_DIR="${TEST_RUN_DIR:-/tmp/msys-xft-tk-bridge-test}"
SCREENSHOT="${TEST_SCREENSHOT:-$RUN_DIR/xft-tk-bridge.png}"
XORG_PID=""

cleanup()
{
    if [ -n "$XORG_PID" ]; then
        kill "$XORG_PID" 2>/dev/null || true
        wait "$XORG_PID" 2>/dev/null || true
    fi
}
trap cleanup EXIT INT TERM

mkdir -p "$RUN_DIR"
rm -f "$RUN_DIR/Xorg.log" "$RUN_DIR/stdout.log" "$SCREENSHOT"
Xorg "$DISPLAY_ID" -noreset -nolisten tcp -novtswitch -sharevts \
    -config "$XORG_CONFIG" -logfile "$RUN_DIR/Xorg.log" -fp built-ins \
    >"$RUN_DIR/stdout.log" 2>&1 &
XORG_PID="$!"
for _ in $(seq 1 50); do
    if DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null 2>&1; then
        break
    fi
    sleep 0.1
done
DISPLAY="$DISPLAY_ID" xdpyinfo >/dev/null
awk '/^VmRSS:/ { print "Xorg RSS before prototype:", $2, $3 }' "/proc/$XORG_PID/status"
demo_args=(--display "$DISPLAY_ID" --screenshot "$SCREENSHOT" --hold 0.1)
if [ "${TEST_BACKEND:-ctypes}" = "helper" ]; then
    test -x "${TEST_HELPER:-}"
    demo_args+=(--backend helper --helper "$TEST_HELPER")
fi
"$PYTHON" "$DEMO" "${demo_args[@]}"
test -s "$SCREENSHOT"
file "$SCREENSHOT"
