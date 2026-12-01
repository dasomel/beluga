#!/bin/sh
# D-CDC-LIVE-1 (#6 follow-up): Kafka Connect liveness for the shop-cdc connector.
#
# Measured 2026-12-01: after a rolling broker restart the connector stayed UNASSIGNED while its task
# reported RUNNING but was stuck ("Offset reader closed while attempting to read offsets"); CDC
# stopped silently, a REST restart did not help and only a new Connect pod recovered it.
#
# Exit 0 (healthy) when:
#   - the connector is not registered yet (HTTP 404; the registration hook runs after start-up);
#   - the connector is RUNNING and no task is FAILED or UNASSIGNED;
#   - the connector is PAUSED or STOPPED (operator intent, never restarted by this probe).
# Exit 1 otherwise, including an unreachable REST API or any other HTTP status.
# The probe's failureThreshold turns this into "unhealthy for about 10 minutes", so a short
# rebalance never restarts the pod. During a long Kafka outage it restarts Connect about every
# 10 minutes under kubelet back-off; CDC cannot run then anyway, and the PostgreSQL slot keeps the
# WAL (bounded by max_slot_wal_keep_size), so a fresh worker resumes from committed offsets.
connector="${1:-shop-cdc}"
out=$(curl -s --max-time 5 -w '\n%{http_code}' "http://localhost:8083/connectors/${connector}/status") || exit 1
code=$(printf '%s\n' "$out" | tail -n 1)
# Connect answers compact JSON; strip whitespace anyway so the matching below does not depend on it.
body=$(printf '%s\n' "$out" | sed '$d' | tr -d ' \t\r\n')
case "$code" in
  404) exit 0 ;;
  200) ;;
  *) exit 1 ;;
esac
connector_state=$(printf '%s' "$body" | grep -o '"state":"[A-Z]*"' | head -n 1 | cut -d'"' -f4)
case "$connector_state" in
  PAUSED|STOPPED) exit 0 ;;
  RUNNING) ;;
  *) exit 1 ;;
esac
case "$body" in
  *'"state":"FAILED"'*|*'"state":"UNASSIGNED"'*) exit 1 ;;
esac
exit 0
