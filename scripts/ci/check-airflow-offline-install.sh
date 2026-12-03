#!/usr/bin/env bash
# D-NP-ORCH-2 (#125): prove the Airflow lock installs offline in the pinned Airflow image.
#
# The Airflow start command runs `pip install --no-index ... -r /pylock/airflow.txt` and the orchestration
# default-deny has no package-index allow, so every lock entry must already be in the image. This runs the
# same install in the pinned image (airflow.image in the beluga-data chart values) with no network, as the
# image's airflow user (50000), and fails if pip needs anything the image does not carry.
#
# Why docker and not a static manifest: the repo has no image-content manifest to diff against (the
# airflow-image.constraints file only pins the three Airflow distributions), and the authority on "already
# satisfied" is pip itself inside the image. Cost: one image pull (~1 GB) per run. Escape hatch:
# AIRFLOW_IMAGE overrides the image (e.g. to test a bump before the values change).
#
# Usage: bash scripts/ci/check-airflow-offline-install.sh   (needs docker; not part of `make validate`)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
VALUES="$ROOT/gitops/charts/beluga-data/values.yaml"
LOCK="$ROOT/gitops/charts/beluga-data/files/pylock/airflow.txt"

if [ -z "${AIRFLOW_IMAGE:-}" ]; then
  AIRFLOW_IMAGE="$(awk '/^airflow:/{f=1; next} f && /^[^[:space:]#]/{exit} f && /^  image:/{gsub(/"/, "", $2); print $2; exit}' "$VALUES")"
fi
case "$AIRFLOW_IMAGE" in
  apache/airflow:*@sha256:*) ;;
  *) echo "FAIL: airflow.image is not a digest-pinned apache/airflow image: '${AIRFLOW_IMAGE}'" >&2; exit 1 ;;
esac
[ -f "$LOCK" ] || { echo "FAIL: lock not found: $LOCK" >&2; exit 1; }
command -v docker >/dev/null || { echo "FAIL: docker is required" >&2; exit 1; }

echo "Image: $AIRFLOW_IMAGE"
docker pull --quiet "$AIRFLOW_IMAGE" >/dev/null

# Same installer invocation and identity as the airflow container in 07-airflow.yaml (runAsUser/runAsGroup
# 50000, read-only root filesystem).
out="$(docker run --rm --network none --user 50000:50000 --read-only --tmpfs /tmp \
  --cap-drop ALL --security-opt no-new-privileges \
  -v "$LOCK:/pylock/airflow.txt:ro" --entrypoint bash "$AIRFLOW_IMAGE" \
  -c 'pip install --no-index --no-cache-dir --require-hashes -r /pylock/airflow.txt' 2>&1)" || {
  printf '%s\n' "$out" >&2
  echo "FAIL: the Airflow lock does not install offline in the pinned image" >&2
  exit 1
}
if printf '%s\n' "$out" | grep -qE '^(Collecting|Installing collected packages|Successfully installed) '; then
  printf '%s\n' "$out" >&2
  echo "FAIL: pip installed packages instead of finding them already in the image" >&2
  exit 1
fi
satisfied="$(printf '%s\n' "$out" | grep -c '^Requirement already satisfied' || true)"
skipped="$(printf '%s\n' "$out" | grep -c '^Ignoring ' || true)"
echo "PASS: Airflow lock installs offline in the pinned image ($satisfied already satisfied, $skipped marker-skipped)"
