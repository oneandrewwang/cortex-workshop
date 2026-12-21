#!/bin/sh
# Pass hook JSON straight through stdin. No session paths or command substitution.
set -eu
[ "$#" = 4 ] || { [ "$#" = 6 ] && [ "$4" = antigravity ]; } || exit 1
case "$1" in /*) ;; *) exit 1 ;; esac
CDPATH='' cd "$(dirname "$0")/.."
exec .venv/bin/python -m cortex.host_hook "$@"
