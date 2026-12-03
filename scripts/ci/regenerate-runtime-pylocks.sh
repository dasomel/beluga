#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
UV_BIN="${UV_BIN:-uv}"
LOCK_DIR="gitops/charts/beluga-data/files/pylock"
CUTOFF="$(python3 -c 'from datetime import date, timedelta; print(date.today() - timedelta(days=14))')"

"$UV_BIN" pip compile --exclude-newer "$CUTOFF" --python-version 3.11 --generate-hashes --universal \
  --constraint "$LOCK_DIR/airflow-constraints-3.11.constraints" --constraint "$LOCK_DIR/airflow-image.constraints" "$LOCK_DIR/airflow.in" -o "$LOCK_DIR/airflow.txt"
"$UV_BIN" pip compile --exclude-newer "$CUTOFF" --python-version 3.10 --generate-hashes --universal \
  "$LOCK_DIR/superset.in" -o "$LOCK_DIR/superset.txt"
"$UV_BIN" pip compile --exclude-newer "$CUTOFF" --python-version 3.12 --generate-hashes --universal \
  "$LOCK_DIR/clickstream.in" -o "$LOCK_DIR/clickstream.txt"
"$UV_BIN" pip compile --exclude-newer "$CUTOFF" --python-version 3.12 --generate-hashes --universal \
  "$LOCK_DIR/shop.in" -o "$LOCK_DIR/shop.txt"
