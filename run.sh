#!/bin/bash
# Wrapper: runs pronote.py with the venv next to this script.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
exec "$DIR/venv/bin/python" "$DIR/pronote.py" "$@"
