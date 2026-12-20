#!/usr/bin/env bash
# #738: wait for a fresh pod's Cilium security identity before probing NetworkPolicy behaviour from it.
#
# Why: a pod is Ready before Cilium has necessarily given its endpoint the pod's real security identity. Until then
# the endpoint carries the reserved `init` identity (numeric id 5), which no allow selects, so default-deny drops its
# first packets. Measured live: `cilium-dbg monitor --type drop` showed `drop (Policy denied) ... identity
# init->31339: <probe>:35098 -> <coredns>:53 udp` for a just-Ready probe pod in storage; musl's resolver retried
# after 2.5s and succeeded. The netpol tests (tests/16, 39-47) classify a timed-out name as "dropped" only after a
# lookup under 1s, and assert "connected" right after creating the probe, so this race made them fail
# intermittently (`failed:rc=28,connects=0,lookup=2.503`). The cure is to wait for the identity, not to relax the
# assertion.
#
# Each netpol test's probe() calls wait_cilium_endpoint_ready after its own readiness wait
# (tests/test_cilium_endpoint_wait.py checks that every probe() does).
#
# Non-Cilium clusters: these tests assert Cilium-enforced policy (several also check CiliumNetworkPolicy objects),
# so a cluster without the CiliumEndpoint CRD fails closed at once with a clear message; it is never skipped.
#
# Bash 3.2 compatible (the netpol tests run on a macOS host). Requires logging.sh to be sourced first.

# The reserved identity of an endpoint whose labels Cilium has not resolved yet.
CILIUM_INIT_IDENTITY_ID=5

# wait_cilium_endpoint_ready <namespace> <pod> [timeout-seconds]
# Polls the pod's CiliumEndpoint (cilium.io/v2, same name and namespace as the pod) every
# BELUGA_CEP_POLL_INTERVAL seconds (default 1) until, at the same read:
#   its Pod ownerReference uid equals the pod's current .metadata.uid (probe() deletes and recreates same-named pods;
#   a stale CiliumEndpoint of the old pod has the same labels, so the same identity and state ready),
#   .status.state is "ready" (the endpoint's policy has been regenerated and loaded),
#   .status.identity.id is a number other than 5 (reserved init), and
#   .status.identity.labels has no reserved:init label and carries k8s:io.kubernetes.pod.namespace=<namespace>
#   (the identity was derived from the pod's own labels).
# Returns 0 then, silently. A missing pod or CiliumEndpoint (not created yet) is waited for. Returns 1 after the
# timeout (default BELUGA_CEP_TIMEOUT_SECONDS, else 60) naming the pod and the last observed pod uid, CiliumEndpoint
# owner uid, state, id and error; returns 2 at once when the API server has no CiliumEndpoint resource (not a Cilium
# cluster).
wait_cilium_endpoint_ready() {
  local ns="$1" pod="$2" timeout="${3:-${BELUGA_CEP_TIMEOUT_SECONDS:-60}}"
  local interval="${BELUGA_CEP_POLL_INTERVAL:-1}"
  local deadline=$((SECONDS + timeout))
  local out pod_uid owner state id labels last_state="none" last_id="none" last_err=""
  local last_pod_uid="none" last_owner="none"
  while :; do
    if ! pod_uid="$(kubectl --request-timeout=10s -n "${ns}" get pod "${pod}" -o jsonpath='{.metadata.uid}' 2>&1)"; then
      last_err="${pod_uid}"
      pod_uid=""
    elif out="$(kubectl --request-timeout=10s -n "${ns}" get ciliumendpoints.cilium.io "${pod}" \
        -o jsonpath='{.metadata.ownerReferences[?(@.kind=="Pod")].uid}{"|"}{.status.state}{"|"}{.status.identity.id}{"|"}{.status.identity.labels}' 2>&1)"; then
      last_err=""
      last_pod_uid="${pod_uid:-none}"
      owner="${out%%|*}"
      out="${out#*|}"
      state="${out%%|*}"
      out="${out#*|}"
      id="${out%%|*}"
      labels="${out#*|}"
      last_owner="${owner:-none}"
      last_state="${state:-none}"
      last_id="${id:-none}"
      if [[ -n "${pod_uid}" && "${owner}" == "${pod_uid}" \
          && "${state}" == ready && "${id}" =~ ^[0-9]+$ && "${id}" -ne "${CILIUM_INIT_IDENTITY_ID}" \
          && "${labels}" != *"reserved:init"* \
          && "${labels}" == *"k8s:io.kubernetes.pod.namespace=${ns}\""* ]]; then
        return 0
      fi
    else
      last_pod_uid="${pod_uid:-none}"
      case "${out}" in
        *"doesn't have a resource type"*|*"no matches for kind"*)
          log_error "CiliumEndpoint resource not found (${out}): these NetworkPolicy tests need Cilium; cannot confirm the security identity of ${ns}/${pod}."
          return 2
          ;;
      esac
      last_err="${out}"
    fi
    if (( SECONDS >= deadline )); then
      log_error "CiliumEndpoint ${ns}/${pod} not ready with a security identity after ${timeout}s (pod uid=${last_pod_uid}, CiliumEndpoint owner uid=${last_owner}, last state=${last_state}, identity id=${last_id}${last_err:+, last error: ${last_err}}; id ${CILIUM_INIT_IDENTITY_ID} is reserved:init, whose packets every default-deny drops)."
      log_error "triage: kubectl -n ${ns} get ciliumendpoint ${pod} -o yaml"
      return 1
    fi
    sleep "${interval}"
  done
}
