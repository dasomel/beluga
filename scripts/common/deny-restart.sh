#!/usr/bin/env bash
# D-NP-RESTART-1 (#737): restart the workloads whose pods started before their namespace's default-deny-all.
#
# Why: the bootstrap installs ArgoCD and cert-manager first; their default-deny-all NetworkPolicies arrive later
# with the beluga-platform apply. Pods that started earlier never ran their start-up connections (API watches,
# leader election, the webhook's CA Secret read, redis secret-init, dex) under the deny, so a missing allow stays
# hidden until the next restart, and tests/43 and tests/44 fail by design while any such pod runs.
#
# This file is the single source of the ordered workload lists. It is sourced by
# scripts/gitops/01-argocd-bootstrap.sh and scripts/gitops/restart-predating-deny.sh (which restart) and by
# tests/43-cert-manager-netpol.sh and tests/44-argocd-netpol.sh (which check that every pod started after the
# deny), so the scripted restart and the live checks cannot drift. The bootstrap also installs the two streaming
# operators first (tests/42, deny from the beluga-data chart). The order is the runbooks' manual order
# (docs/runbooks/cert-manager-network-policy.md, docs/runbooks/argocd-network-policy.md):
#   cert-manager: controller and cainjector first, the webhook LAST (cert-manager object writes fail while the
#     webhook has no Ready replica, so it goes when everything else already runs under the deny);
#   argocd: non-critical first, the GitOps path (redis, repo-server, application-controller) last, so a missing
#     start-up flow shows up while ArgoCD can still sync the fix;
#   streaming: only the operators, which restart no Kafka broker and no Flink job (docs/runbooks/streaming-network-policy.md).
#     The other pods of the namespace come from the chart after its deny; they are restarted by hand if needed.
#
# Bash 3.2 compatible (tests/43-44 run on a macOS host): indexed arrays only, no namerefs, no mapfile.
# Requires logging.sh to be sourced first (only restart_predating_deny logs).

DENY_RESTART_ORDER_CERT_MANAGER=(deployment/cert-manager deployment/cert-manager-cainjector
  deployment/cert-manager-webhook)
DENY_RESTART_ORDER_ARGOCD=(deployment/argocd-dex-server deployment/argocd-notifications-controller
  deployment/argocd-applicationset-controller deployment/argocd-server deployment/argocd-redis
  deployment/argocd-repo-server statefulset/argocd-application-controller)
DENY_RESTART_ORDER_STREAMING=(deployment/strimzi-cluster-operator deployment/flink-kubernetes-operator)

# deny_restart_order <namespace>: prints the namespace's workloads (kind/name), one per line, in restart order;
# returns 1 for a namespace without a list.
deny_restart_order() {
  case "$1" in
    cert-manager) printf '%s\n' "${DENY_RESTART_ORDER_CERT_MANAGER[@]}" ;;
    argocd) printf '%s\n' "${DENY_RESTART_ORDER_ARGOCD[@]}" ;;
    streaming) printf '%s\n' "${DENY_RESTART_ORDER_STREAMING[@]}" ;;
    *) return 1 ;;
  esac
}

# _deny_predating_pods <namespace> <selector> <deny-creationTimestamp>: prints the Running pods of the selector
# whose startTime is earlier than the deny, space-separated (empty when none); non-zero if kubectl fails.
# A pod that is terminating still reports phase Running, and tests/43-44 count it, so it counts here too.
_deny_predating_pods() {
  local ns="$1" selector="$2" deny="$3" listing name started out=""
  listing="$(kubectl --request-timeout=10s -n "${ns}" get pods -l "${selector}" --field-selector=status.phase=Running \
    -o jsonpath='{range .items[*]}{.metadata.name}{" "}{.status.startTime}{"\n"}{end}')" || return 1
  while read -r name started; do
    [[ -n "${name}" ]] || continue
    # RFC 3339 UTC timestamps of the same form compare lexically (as in tests/43-44).
    if [[ "${started}" < "${deny}" ]]; then out="${out:+${out} }${name}"; fi
  done <<< "${listing}"
  printf '%s' "${out}"
}

# restart_predating_deny <namespace>
# 1. Waits up to DENY_WAIT_SECONDS (default 120) for networkpolicy/default-deny-all and reads its creationTimestamp.
# 2. For each workload in deny_restart_order, one at a time: waits for its current rollout, and only if a Running
#    pod started before the deny, `rollout restart`, `rollout status` (DENY_ROLLOUT_TIMEOUT_SECONDS, default 180)
#    and a wait until no pre-deny pod is left (a replaced pod can still be terminating after the rollout).
# Idempotent: a second run finds no pre-deny pod and restarts nothing.
# Settle: Cilium computes and loads a new policy into the datapath asynchronously after the object is created
# (usually well under a few seconds). A pod restarted inside that window would pass the timestamp check while its
# start-up flows ran unenforced, so before the first restart it waits DENY_SETTLE_SECONDS (default 10) once.
# A bounded sleep is the only signal available: the NetworkPolicy object carries no "enforced" status.
# Returns 0 when every listed workload runs only post-deny pods, 1 on a timeout or kubectl failure (logged with
# the workload and an inspect command), 2 for a namespace without a list.
restart_predating_deny() {
  local ns="$1"
  local deny_wait="${DENY_WAIT_SECONDS:-120}" rollout_timeout="${DENY_ROLLOUT_TIMEOUT_SECONDS:-180}"
  local settle="${DENY_SETTLE_SECONDS:-10}" interval="${DENY_POLL_INTERVAL:-5}"
  local listing deny="" out deadline workload selector predating settled=0 restarted=0
  local -a order=()
  if ! listing="$(deny_restart_order "${ns}")"; then
    log_error "restart_predating_deny: no restart order for namespace '${ns}' (known: cert-manager, argocd, streaming)."
    return 2
  fi
  while IFS= read -r workload; do order+=("${workload}"); done <<< "${listing}"

  log_info "Waiting up to ${deny_wait}s for networkpolicy/default-deny-all in ${ns}..."
  deadline=$((SECONDS + deny_wait))
  while :; do
    if out="$(kubectl --request-timeout=10s -n "${ns}" get networkpolicy default-deny-all \
        -o jsonpath='{.metadata.creationTimestamp}' 2>/dev/null)" && [[ -n "${out}" ]]; then
      deny="${out}"
      break
    fi
    if (( SECONDS >= deadline )); then
      log_error "networkpolicy/default-deny-all did not appear in ${ns} within ${deny_wait}s; no workload restarted."
      log_error "  inspect: kubectl -n ${ns} get networkpolicy ; the beluga-platform (streaming: beluga-data) apply or sync that renders it"
      return 1
    fi
    sleep "${interval}"
  done
  log_info "${ns}/default-deny-all created ${deny}; restart order: ${order[*]}"

  for workload in "${order[@]}"; do
    if ! kubectl -n "${ns}" rollout status "${workload}" --timeout="${rollout_timeout}s" >/dev/null; then
      log_error "${ns}/${workload} is not rolled out within ${rollout_timeout}s; stopping before any further restart."
      log_error "  inspect: kubectl -n ${ns} describe ${workload} ; kubectl -n ${ns} get pods"
      return 1
    fi
    # The selector as k=v pairs; go-template ranges over map keys sorted, so the result is stable.
    # shellcheck disable=SC2016  # $k/$v are go-template variables, expanded by kubectl
    if ! selector="$(kubectl --request-timeout=10s -n "${ns}" get "${workload}" \
        -o go-template='{{range $k, $v := .spec.selector.matchLabels}}{{$k}}={{$v}},{{end}}')" \
        || [[ -z "${selector}" ]]; then
      log_error "${ns}/${workload}: cannot read .spec.selector.matchLabels."
      return 1
    fi
    selector="${selector%,}"
    if ! predating="$(_deny_predating_pods "${ns}" "${selector}" "${deny}")"; then
      log_error "${ns}/${workload}: cannot list pods (-l ${selector})."
      return 1
    fi
    if [[ -z "${predating}" ]]; then
      log_success "${ns}/${workload}: every Running pod started after default-deny-all; not restarted."
      continue
    fi
    if (( settled == 0 )) && (( settle > 0 )); then
      log_info "Letting Cilium load the new policies (${settle}s) before the first restart..."
      sleep "${settle}"
    fi
    settled=1
    log_info "Restarting ${ns}/${workload}: ${predating} started before default-deny-all (${deny})."
    if ! kubectl -n "${ns}" rollout restart "${workload}"; then
      log_error "${ns}/${workload}: rollout restart failed."
      return 1
    fi
    if ! kubectl -n "${ns}" rollout status "${workload}" --timeout="${rollout_timeout}s"; then
      log_error "${ns}/${workload} did not become ready under the deny within ${rollout_timeout}s: a start-up flow may be"
      log_error "  missing an allow. Later workloads were not restarted. See the runbook's 'Diagnosing a dropped flow';"
      log_error "  inspect: kubectl -n ${ns} describe ${workload} ; kubectl -n ${ns} get pods"
      return 1
    fi
    deadline=$((SECONDS + rollout_timeout))
    while :; do
      if ! predating="$(_deny_predating_pods "${ns}" "${selector}" "${deny}")"; then
        log_error "${ns}/${workload}: cannot list pods (-l ${selector})."
        return 1
      fi
      [[ -n "${predating}" ]] || break
      if (( SECONDS >= deadline )); then
        log_error "${ns}/${workload}: ${predating} still running ${rollout_timeout}s after the rollout."
        return 1
      fi
      sleep "${interval}"
    done
    restarted=$((restarted + 1))
    log_success "${ns}/${workload} restarted; its pods now start under the deny."
  done
  log_success "${ns}: ${restarted} workload(s) restarted; every listed workload runs pods started after default-deny-all."
}
