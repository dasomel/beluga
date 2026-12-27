#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"
UV_BIN="${UV_BIN:-uv}"
PINNED_UV_VERSION="0.9.11"
ACTUAL_UV_VERSION="$("$UV_BIN" --version | awk '{print $2}')"
if [[ "$ACTUAL_UV_VERSION" != "$PINNED_UV_VERSION" ]]; then
  echo "uv $PINNED_UV_VERSION is required (found $ACTUAL_UV_VERSION)" >&2
  exit 1
fi
LOCK_DIR="gitops/charts/beluga-data/files/pylock"
CUTOFF="$(python3 -c 'from datetime import date, timedelta; print(date.today() - timedelta(days=14))')"

"$UV_BIN" pip compile --exclude-newer "$CUTOFF" --python-version 3.14 --generate-hashes --universal \
  --constraint "$LOCK_DIR/airflow-constraints-3.14.constraints" --constraint "$LOCK_DIR/airflow-image.constraints" "$LOCK_DIR/airflow.in" -o "$LOCK_DIR/airflow.txt"
# D-DBT-20: no orjson (open advisories, no fixed release); trino falls back to json, and the install uses --no-deps.
"$UV_BIN" pip compile --exclude-newer "$CUTOFF" --python-version 3.10 --generate-hashes --universal --no-emit-package orjson \
  "$LOCK_DIR/superset.in" -o "$LOCK_DIR/superset.txt"
"$UV_BIN" pip compile --exclude-newer "$CUTOFF" --python-version 3.14 --generate-hashes --universal \
  "$LOCK_DIR/clickstream.in" -o "$LOCK_DIR/clickstream.txt"
"$UV_BIN" pip compile --exclude-newer "$CUTOFF" --python-version 3.14 --generate-hashes --universal \
  "$LOCK_DIR/shop.in" -o "$LOCK_DIR/shop.txt"
