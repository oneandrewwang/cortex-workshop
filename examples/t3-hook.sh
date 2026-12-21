#!/bin/sh
# Trigger a scoped read of completed turns. Ignore the provider event body.
set -eu
[ "$#" = 6 ] || exit 1
CDPATH='' cd "$(dirname "$0")/.."
exec .venv/bin/python -m cortex.t3 "$@"
