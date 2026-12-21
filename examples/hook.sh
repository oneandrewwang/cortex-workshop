#!/bin/sh
# Pass hook JSON straight through stdin. No session paths or command substitution.
set -eu
[ "$#" = 4 ] || exit 1
case "$1" in /*) ;; *) exit 1 ;; esac
CDPATH='' cd "$(dirname "$0")/.."
exec .venv/bin/python -m cortex --db "$1" hook --project "$2" --source "$3" --adapter "$4"
