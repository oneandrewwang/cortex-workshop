#!/bin/sh
# A portable launcher for local MCP clients that lack a working-directory field.
set -eu
case "${1:-}" in
  /*) database=$1 ;;
  *) echo 'Expected an absolute database path' >&2; exit 2 ;;
esac
shift
CDPATH='' cd "$(dirname "$0")/.."
exec .venv/bin/python -m cortex --db "$database" serve "$@"
