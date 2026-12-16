#!/usr/bin/env bash
# Drive the real `benchpress.py run` and `report` against a local fake provider.
#   drive-run.sh [--mode standard|burst|resume] [--fault POINT]   (--help lists the points)
set -euo pipefail

ROOT="${BENCHPRESS_VERIFY_ROOT:-$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)}"
cd "$ROOT"

exec uv run --locked python -m fakecloud.drive "$@"
