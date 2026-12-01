#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd -P)"
cd "$ROOT"
exec python3 -I -B "$ROOT/.auto_dev/verify.py" "$@"
