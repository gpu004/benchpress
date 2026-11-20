#!/bin/sh
# Model-check every TLA+ spec. A guarded config must pass; its unguarded twin must
# fail the named invariant, which proves the invariant still detects the original bug.
#   models/check.sh /path/to/tla2tools.jar
set -eu
jar=$1
cd "$(dirname "$0")/cleanup-restart"
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

java -XX:+UseParallelGC -cp "$jar" tlc2.TLC -workers auto -metadir "$scratch/fixed" \
  -config CleanupRestart.cfg CleanupRestart

if java -XX:+UseParallelGC -cp "$jar" tlc2.TLC -workers auto -metadir "$scratch/broken" \
  -config WithoutStartupGuard.cfg CleanupRestart >"$scratch/broken.log" 2>&1; then
  cat "$scratch/broken.log"
  echo "WithoutStartupGuard passed; the invariant no longer detects the missing guard" >&2
  exit 1
fi
if ! grep -q "Invariant RecordedFailureBlocksLaunch is violated" "$scratch/broken.log"; then
  cat "$scratch/broken.log"
  echo "WithoutStartupGuard failed for a reason other than RecordedFailureBlocksLaunch" >&2
  exit 1
fi
echo "WithoutStartupGuard fails RecordedFailureBlocksLaunch, as required"
