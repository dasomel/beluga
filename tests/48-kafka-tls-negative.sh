#!/usr/bin/env bash
# LIVE: Kafka TLS/authentication fails closed (#6 acceptance: anonymous access rejected, invalid credentials and
# untrusted certificates fail closed, plaintext listener gone).
# Runs scripts/common/kafka_tls_negative.py inside the clickstream-gen pod (the pure-Python client from its pod-start lock;
# never a broker JVM CLI, docs/mistakes-log.md 2026-12-07). The script first proves the generator's own SCRAM-over-TLS
# credentials work (control), then requires each of these to be rejected: a plaintext client on the TLS port, TLS
# without SASL (anonymous), a wrong SCRAM password, an unknown SCRAM user, the system trust roots instead of the
# cluster CA, and the retired plaintext port 9092. A failing control or a negative that connects fails the run.
# Read-only: it lists topics and writes nothing. Skips (exit 0 with a reason) when the TLS listener is off
# (strimzi.scramTlsListener.enabled=false, the insecure dev profile), because there is nothing to verify then.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=../scripts/common/logging.sh
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

NS="streaming"
log_info "[TEST 48] Kafka TLS and authentication fail closed..."

if ! kubectl -n "${NS}" get kafka beluga-kafka -o jsonpath='{.spec.kafka.listeners[*].name}' | tr ' ' '\n' | grep -qx tls; then
  log_warn "SKIP: no TLS listener on beluga-kafka (insecure dev profile); nothing to verify."
  exit 0
fi
PLAIN="$(kubectl -n "${NS}" get kafka beluga-kafka -o jsonpath='{.spec.kafka.listeners[?(@.name=="plain")].port}')"
if [[ -n "${PLAIN}" ]]; then
  log_error "the Kafka CR still declares a plain listener on ${PLAIN}; shipped profiles must not (D-KTLS-5c)."
  exit 1
fi
log_success "Kafka CR declares the TLS listener and no plain listener."

OUT="$(kubectl -n "${NS}" exec -i deploy/clickstream-gen -c producer -- python - \
  < "${SCRIPT_DIR}/../scripts/common/kafka_tls_negative.py" 2>/dev/null)" && rc=0 || rc=$?
printf '%s\n' "${OUT}" | while IFS= read -r line; do
  case "${line}" in
    OK:*) log_success "${line#OK: }" ;;
    FAIL:*) log_error "${line#FAIL: }" ;;
  esac
done
if [[ "${rc}" -ne 0 ]]; then
  log_error "Kafka TLS negative checks failed (rc=${rc})."
  exit 1
fi
if [[ "$(printf '%s\n' "${OUT}" | grep -c '^OK:')" -lt 7 ]]; then
  log_error "expected 7 OK lines (1 control + 6 negatives), got: ${OUT}"
  exit 1
fi
log_success "[TEST 48] anonymous, wrong-credential, untrusted-CA and plaintext Kafka access are all rejected; the control works."
