#!/usr/bin/env bash
# D-ES-LR-3 (#408): ephemeral-storage admission defaults for the infrastructure namespaces that
# the install scripts own (argocd, metallb-system, cert-manager, cnpg-system). The charts cover
# only their own nine namespaces (D-ES-LR-1), so these are applied by the script that installs
# each component, before its pods are created: a LimitRange only defaults containers at admission.
# ArgoCD does not track these objects. kube-system (Cilium and the k3s add-ons) is left out on
# purpose; docs/ephemeral-storage-bounds.md gives the reason.
# Cost: no self-heal, and an existing cluster needs scripts/gitops/apply-infra-limitranges.sh
# plus a pod restart. Escape hatch: `kubectl -n <ns> delete limitrange ephemeral-storage-defaults`
# (running pods keep what they were admitted with).
#
# Requires logging.sh to be sourced first.

# "<namespace> <default request> <default limit>". Sized from kubelet /stats/summary on the
# Vagrant lab (2026-11-30, single observations, not peaks): the largest argocd pods were 278Mi
# (repo-server) and 226Mi (dex), so its containers get 2Gi; the largest pod elsewhere was
# MetalLB frr-k8s at 120Mi against 5 x 1Gi.
BELUGA_INFRA_LIMITRANGES=(
  "argocd 32Mi 2Gi"
  "metallb-system 32Mi 1Gi"
  "cert-manager 32Mi 1Gi"
  "cnpg-system 32Mi 1Gi"
)

# ensure_infra_namespace <namespace>
# Idempotent: an existing namespace is left untouched (#125 T-010: no bare re-apply over chart
# labels), and an upstream manifest or `helm --create-namespace` that declares the
# same namespace later still applies. Never fails the caller: if it cannot create the namespace,
# the component's own install creates it and only the admission default is missed.
ensure_infra_namespace() {
  local ns="$1"
  kubectl get namespace "${ns}" >/dev/null 2>&1 \
    || kubectl create namespace "${ns}" --dry-run=client -o yaml | kubectl apply -f - \
    || log_warn "Could not ensure namespace ${ns}; its install creates it, without the ephemeral-storage default"
}

# apply_infra_limitrange <namespace>
# Applies the namespace's entry from BELUGA_INFRA_LIMITRANGES. Never fails the caller: without
# the LimitRange the component installs exactly as before, only without the admission default.
apply_infra_limitrange() {
  local ns="$1" entry request="" limit=""
  for entry in "${BELUGA_INFRA_LIMITRANGES[@]}"; do
    if [[ "${entry%% *}" == "${ns}" ]]; then
      read -r _ request limit <<<"${entry}"
    fi
  done
  if [[ -z "${limit}" ]]; then
    log_warn "No infrastructure LimitRange is defined for namespace ${ns}; skipping"
    return 0
  fi
  log_info "Applying ephemeral-storage defaults (${request}/${limit}) to namespace ${ns}..."
  kubectl apply -f - <<EOF || log_warn "LimitRange apply failed for ${ns}; its pods stay without an ephemeral-storage default"
apiVersion: v1
kind: LimitRange
metadata:
  name: ephemeral-storage-defaults
  namespace: ${ns}
  labels:
    app.kubernetes.io/managed-by: beluga-bootstrap
spec:
  limits:
    - type: Container
      default:
        ephemeral-storage: ${limit}
      defaultRequest:
        ephemeral-storage: ${request}
EOF
}
