#!/bin/sh
# GFXBench uses XCB for events while rendering to VK_EXT_headless_surface.
# Install xvfb and xauth, then run tests/aztec/display.sh COMMAND [ARGS...].
set -eu
if [ "$#" -lt 1 ]; then
    echo "usage: $0 COMMAND [ARGS...]" >&2
    exit 2
fi
exec xvfb-run --auto-servernum --server-args="-screen 0 160x90x24 -nolisten tcp -noreset" "$@"
