#!/usr/bin/env bash
# Beluga ArgoCD & Local GitOps Bootstrap Script
# D11: APISIX 게이트웨이 기반 인그레스 — NodePort 패치 제거

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/logging.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/env.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/verified-fetch.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/wait.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/limitrange.sh"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/barman-cloud-plugin.sh"

# D-PROF-1: select the same versioned shape as ArgoCD before any cluster access.
# Cost: mixed flags have no supported shape and fail closed; escape hatch: add a
# matching values file + overlay before supporting another flag combination.
# BELUGA_APP_OF_APPS remains authoritative; Kakao's own root includes the full values file.
DATA_PROFILE_VALUES=(-f "${BELUGA_ROOT}/gitops/values/sso.yaml")
DEFAULT_APP_OF_APPS="${BELUGA_ROOT}/gitops/apps/app-of-apps.yaml"
case "${ENABLE_OPENMETADATA:-false}:${TRINO_WORKER_ENABLED:-false}" in
  false:false) ;;
  true:true)
    DATA_PROFILE_VALUES+=(-f "${BELUGA_ROOT}/gitops/values/profile-full.yaml")
    DEFAULT_APP_OF_APPS="${BELUGA_ROOT}/gitops/profiles/full"
    ;;
  *)
    log_error "No GitOps profile for ENABLE_OPENMETADATA=${ENABLE_OPENMETADATA:-false}, TRINO_WORKER_ENABLED=${TRINO_WORKER_ENABLED:-false}; both must be false or both true."
    exit 1
    ;;
esac
APP_OF_APPS="${BELUGA_APP_OF_APPS:-${DEFAULT_APP_OF_APPS}}"
# D-SHOP-15: the lab beluga-data Application (and the full overlay inheriting it) loads
# shop-generator-lab.yaml, so the bootstrap pre-render mirrors it. A custom root (Kakao)
# brings its own Application without that file. Cost: keep in step with gitops/apps;
# escape hatch: tests/26 compares this render with the Application render.
if [[ -z "${BELUGA_APP_OF_APPS:-}" ]]; then
  DATA_PROFILE_VALUES+=(-f "${BELUGA_ROOT}/gitops/values/shop-generator-lab.yaml")
fi

get_cred() {
  kubectl -n platform-system get secret beluga-credentials -o jsonpath="{.data.$1}" | base64 -d
}

# 기존 secret에 새 키가 없으면 추가 (업그레이드 경로 멱등성) — stdin 패치로 argv에 비밀번호 미노출
ensure_cred() {
  if [[ -z "$(kubectl -n platform-system get secret beluga-credentials -o jsonpath="{.data.$1}" 2>/dev/null)" ]]; then
    printf '{"stringData":{"%s":"%s"}}' "$1" "$(openssl rand -hex 16)" | \
      kubectl -n platform-system patch secret beluga-credentials --type merge --patch-file /dev/stdin
  fi
}

sync_sso_and_argocd_oidc() {
  log_info "Configuring Beluga SSO secrets and ArgoCD OIDC integration..."
  if ! kubectl get secret beluga-credentials -n platform-system >/dev/null 2>&1; then
    log_error "Secret 'beluga-credentials' in namespace 'platform-system' not found. Cannot configure SSO/OIDC without platform credentials."
    exit 1
  fi
  local base_domain="${BASE_DOMAIN:-local.beluga.internal}"
  local realm="beluga"

  # #125 T-010: create only when missing. This runs after the chart apply (and alone with
  # --argocd-oidc-only). Precaution, not a measured defect: the charts sync server-side, so a bare
  # client-side re-apply is not expected to strip their labels, but a no-op GET is simpler to
  # reason about than field ownership. Cost: one extra GET per namespace.
  for ns in argocd iam platform-system cert-manager; do
    kubectl get namespace "${ns}" >/dev/null 2>&1 \
      || kubectl create namespace "${ns}" --dry-run=client -o yaml | kubectl apply -f -
  done

  # Ensure SSO secrets exist in beluga-credentials (never regenerating existing)
  ensure_cred apisix-oidc-client-secret
  ensure_cred apisix-oidc-session-secret
  ensure_cred client-secret-argocd

  local apisix_client_secret apisix_session_secret argocd_client_secret
  apisix_client_secret="$(get_cred apisix-oidc-client-secret)"
  apisix_session_secret="$(get_cred apisix-oidc-session-secret)"
  argocd_client_secret="$(get_cred client-secret-argocd)"

  # 1. Create-if-missing apisix-oidc-credential in platform-system
  cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: apisix-oidc-credential
  namespace: platform-system
type: Opaque
stringData:
  client-secret: "${apisix_client_secret}"
  session-secret: "${apisix_session_secret}"
EOF

  # 2. Create-if-missing keycloak-apisix-client-secret in iam
  cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: keycloak-apisix-client-secret
  namespace: iam
type: Opaque
stringData:
  apisix-gateway: "${apisix_client_secret}"
EOF

  # 3. Create-if-missing keycloak-argocd-client-secret in iam
  cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: keycloak-argocd-client-secret
  namespace: iam
type: Opaque
stringData:
  argocd: "${argocd_client_secret}"
EOF

  # 4. Patch argocd-secret with oidc.keycloak.clientSecret via stdin
  printf '{"stringData":{"oidc.keycloak.clientSecret":"%s"}}' "${argocd_client_secret}" | \
    kubectl -n argocd patch secret argocd-secret --type merge --patch-file /dev/stdin

  # 5. Extract rootCA: wait for certificate/beluga-internal-ca Ready (180s timeout) and fail closed
  log_info "Waiting for internal CA certificate (certificate/beluga-internal-ca) to be Ready..."
  # wait-best-effort: the root_ca check below fails closed when no CA material exists.
  kubectl -n cert-manager wait --for=condition=Ready certificate/beluga-internal-ca --timeout=180s || true

  local root_ca=""
  if kubectl -n cert-manager get secret beluga-internal-ca-secret >/dev/null 2>&1; then
    root_ca="$(kubectl -n cert-manager get secret beluga-internal-ca-secret -o jsonpath='{.data.ca\.crt}' | base64 -d 2>/dev/null || true)"
  fi
  if [[ -z "${root_ca}" ]] && kubectl -n platform-system get configmap beluga-internal-ca >/dev/null 2>&1; then
    root_ca="$(kubectl -n platform-system get configmap beluga-internal-ca -o jsonpath='{.data.ca\.crt}' 2>/dev/null || true)"
  fi

  if [[ -z "${root_ca}" ]]; then
    log_error "Internal CA certificate not found in cert-manager/beluga-internal-ca-secret or platform-system/beluga-internal-ca after waiting 180s. Cannot configure ArgoCD OIDC without rootCA."
    exit 1
  fi

  # 6. Patch argocd-cm: url and oidc.config via stdin
  local oidc_config indented_ca oidc_json
  indented_ca="$(printf '%s\n' "${root_ca}" | sed 's/^/  /')"
  oidc_config="name: Keycloak
issuer: https://sso.${base_domain}/realms/${realm}
clientID: argocd
clientSecret: \$oidc.keycloak.clientSecret
requestedScopes: [\"openid\", \"profile\", \"email\", \"groups\"]
rootCA: |
${indented_ca}"

  oidc_json="$(printf '%s' "${oidc_config}" | python3 -c 'import sys, json; print(json.dumps(sys.stdin.read()))')"

  printf '{"data":{"url":"https://argocd.%s","oidc.config":%s}}' "${base_domain}" "${oidc_json}" | \
    kubectl -n argocd patch configmap argocd-cm --type merge --patch-file /dev/stdin

  # 7. Patch argocd-rbac-cm: map admins LDAP group to role:admin via stdin
  printf '{"data":{"policy.csv":"g, admins, role:admin\\n"}}' | \
    kubectl -n argocd patch configmap argocd-rbac-cm --type merge --patch-file /dev/stdin

  # 8. Restart argocd-server
  kubectl -n argocd rollout restart deployment/argocd-server || true
  log_success "ArgoCD OIDC SSO and gateway secrets configured successfully."
}

# D-MSSO-11b (ADR-0009 롤아웃 ③): 감사 DB(manager-db) 롤 비밀번호 Secret. 값은 beluga-credentials에서만 오고
# Git/렌더 값에는 없다. 없을 때만 만든다 — 기존 Secret은 회전하지 않는다(CNPG가 롤 비밀번호를 이 Secret과 맞춘다).
# 라벨 cnpg.io/reload=true: 변경이 즉시 반영되도록 CNPG가 요구한다
# (https://cloudnative-pg.io/documentation/1.30/declarative_role_management/ — v1.30.0 소스 docs로 확인).
ensure_manager_db_secrets() {
  local role secret_name pass
  ensure_cred manager-db-owner-password
  ensure_cred manager-db-writer-password
  for role in owner writer; do
    secret_name="manager-db-${role}"
    if kubectl -n platform-system get secret "${secret_name}" >/dev/null 2>&1; then
      continue
    fi
    pass="$(get_cred "manager-db-${role}-password")"
    # 비밀번호는 stdin(manifest)로만 전달해 argv에 노출하지 않는다.
    cat <<MANIFEST | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: ${secret_name}
  namespace: platform-system
  labels:
    cnpg.io/reload: "true"
type: kubernetes.io/basic-auth
stringData:
  username: manager_${role}
  password: "${pass}"
MANIFEST
  done
}

# D-BCP-2 (#5): manager-db 백업용 SeaweedFS identity(manager-db-backup-service, beluga-manager-db-backups 버킷만)
# 자격 증명. platform-system/manager-db-backup-s3-credential(ObjectStore manager-db-backups가 읽는다)을 만들고,
# storage/seaweedfs-s3-credentials(identities 렌더 원천)가 이미 있으면 같은 두 키를 병합한다 —
# 기존 클러스터(--manager-db-secrets-only)에서도 beluga-data sync 전에 SeaweedFS가 새 identity를 렌더할 수 있다.
# 값은 stdin 매니페스트/패치로만 전달해 argv에 남기지 않는다. 멱등(같은 값 재적용).
ensure_manager_db_backup_secrets() {
  local ak sk
  ensure_cred seaweedfs-manager-db-backup-access-key
  ensure_cred seaweedfs-manager-db-backup-secret-key
  ak="$(get_cred seaweedfs-manager-db-backup-access-key)"
  sk="$(get_cred seaweedfs-manager-db-backup-secret-key)"
  cat <<MANIFEST | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: manager-db-backup-s3-credential
  namespace: platform-system
type: Opaque
stringData:
  access-key: "${ak}"
  secret-key: "${sk}"
MANIFEST
  if kubectl -n storage get secret seaweedfs-s3-credentials >/dev/null 2>&1; then
    printf '{"stringData":{"manager-db-backup-access-key":"%s","manager-db-backup-secret-key":"%s"}}' "${ak}" "${sk}" \
      | kubectl -n storage patch secret seaweedfs-s3-credentials --type merge --patch-file /dev/stdin >/dev/null
  fi
}

# D-AIRFLOW-RLOG-1 (#408): Airflow 원격 태스크 로그용 SeaweedFS identity(airflow-log-service, airflow-logs 버킷에만
# Read/Write/List) 자격 증명. orchestration/airflow-s3-log-credential(Airflow 파드가 연결을 조립한다)을 만들고,
# storage/seaweedfs-s3-credentials(identities 렌더 원천)가 이미 있으면 같은 두 키를 병합한다 —
# ensure_manager_db_backup_secrets(D-BCP-2)와 같은 방식이라 기존 클러스터(--airflow-log-secrets-only)도 동기화 전에
# SeaweedFS가 새 identity를 렌더할 수 있다. 값은 stdin 매니페스트/패치로만 전달해 argv/로그에 남기지 않는다. 멱등.
ensure_airflow_log_secrets() {
  local ak sk
  ensure_cred seaweedfs-airflow-log-access-key
  ensure_cred seaweedfs-airflow-log-secret-key
  ak="$(get_cred seaweedfs-airflow-log-access-key)"
  sk="$(get_cred seaweedfs-airflow-log-secret-key)"
  cat <<MANIFEST | kubectl apply -f - >/dev/null
apiVersion: v1
kind: Secret
metadata:
  name: airflow-s3-log-credential
  namespace: orchestration
type: Opaque
stringData:
  access-key: "${ak}"
  secret-key: "${sk}"
MANIFEST
  if kubectl -n storage get secret seaweedfs-s3-credentials >/dev/null 2>&1; then
    printf '{"stringData":{"airflow-log-access-key":"%s","airflow-log-secret-key":"%s"}}' "${ak}" "${sk}" \
      | kubectl -n storage patch secret seaweedfs-s3-credentials --type merge --patch-file /dev/stdin >/dev/null
  fi
}

# D-SHOP-4: create once outside ArgoCD, like manager-db credentials.
# Cost: run secrets-only on upgrades; escape hatch: disable the generator.
ensure_shop_generator_secret() {
  ensure_cred shop-generator-password
  if kubectl -n database get secret shop-generator-db >/dev/null 2>&1; then
    return
  fi
  local pass
  pass="$(get_cred shop-generator-password)"
  cat <<MANIFEST | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: shop-generator-db
  namespace: database
  labels:
    cnpg.io/reload: "true"
type: kubernetes.io/basic-auth
stringData:
  username: shop_generator
  password: "${pass}"
MANIFEST
}

# D-ALERT-34: Alertmanager -> Beluga Manager(내부 포털) 수신자 Secret. url은 클러스터 내부 Service FQDN이고(비밀은
# 아니지만 Alertmanager가 url_file로만 읽어 ConfigMap에 URL을 두지 않는다), token은 beluga-credentials의
# alertmanager-portal-token에서만 온다(Git/values에 없음). Alertmanager는 url+token을, Manager는 token만 마운트한다.
# 멱등: 같은 값을 다시 적용한다(토큰은 회전하지 않는다). 값은 stdin 매니페스트로만 전달해 argv/로그에 남기지 않는다.
ALERT_PORTAL_URL="http://manager-domain-api.platform-system.svc.cluster.local:8787/api/v1/alerts/alertmanager"
ensure_alert_receiver_secret() {
  local token
  ensure_cred alertmanager-portal-token
  token="$(get_cred alertmanager-portal-token)"
  cat <<MANIFEST | kubectl apply -f - >/dev/null
apiVersion: v1
kind: Secret
metadata:
  name: alertmanager-portal-receiver
  namespace: platform-system
type: Opaque
stringData:
  url: "${ALERT_PORTAL_URL}"
  token: "${token}"
MANIFEST
}

if [[ "${1:-}" == "--alert-receiver-secrets-only" ]]; then
  if ! kubectl get secret beluga-credentials -n platform-system >/dev/null 2>&1; then
    log_error "Secret 'beluga-credentials' in namespace 'platform-system' not found. Cannot run --alert-receiver-secrets-only without existing platform credentials. Run full bootstrap first."
    exit 1
  fi
  ensure_alert_receiver_secret
  log_success "Alertmanager portal receiver Secret is present (platform-system/alertmanager-portal-receiver: url, token)."
  exit 0
fi

# D-AIRFLOW-RLOG-1: existing clusters run this before the sync that turns on Airflow remote logging. If SeaweedFS
# already started without the keys (its init container then gives airflow-log-service an unusable random key),
# restart it afterwards: kubectl -n storage rollout restart statefulset/seaweedfs.
if [[ "${1:-}" == "--airflow-log-secrets-only" ]]; then
  if ! kubectl get secret beluga-credentials -n platform-system >/dev/null 2>&1; then
    log_error "Secret 'beluga-credentials' in namespace 'platform-system' not found. Cannot run --airflow-log-secrets-only without existing platform credentials. Run full bootstrap first."
    exit 1
  fi
  if ! kubectl get namespace orchestration >/dev/null 2>&1 || ! kubectl -n storage get secret seaweedfs-s3-credentials >/dev/null 2>&1; then
    log_error "namespace orchestration or storage/seaweedfs-s3-credentials not found: the Airflow log identity could not be added. Run full bootstrap first."
    exit 1
  fi
  ensure_airflow_log_secrets
  log_success "Airflow remote log credential is present (orchestration/airflow-s3-log-credential; storage/seaweedfs-s3-credentials carries the airflow-log identity)."
  exit 0
fi

if [[ "${1:-}" == "--shop-generator-secrets-only" ]]; then
  ensure_shop_generator_secret
  log_success "shop generator credential Secret is present."
  exit 0
fi

# Item 3: Check --argocd-oidc-only immediately after sourcing config, BEFORE any install.yaml fetch/apply or restarts
if [[ "${1:-}" == "--argocd-oidc-only" ]]; then
  if ! kubectl get secret beluga-credentials -n platform-system >/dev/null 2>&1; then
    log_error "Secret 'beluga-credentials' in namespace 'platform-system' not found. Cannot run --argocd-oidc-only without existing platform credentials. Run full bootstrap first."
    exit 1
  fi
  sync_sso_and_argocd_oidc
  exit 0
fi

if [[ "${1:-}" == "--manager-db-secrets-only" ]]; then
  if ! kubectl get secret beluga-credentials -n platform-system >/dev/null 2>&1; then
    log_error "Secret 'beluga-credentials' in namespace 'platform-system' not found. Cannot run --manager-db-secrets-only without existing platform credentials. Run full bootstrap first."
    exit 1
  fi
  ensure_manager_db_secrets
  if ! kubectl get namespace storage >/dev/null 2>&1 || ! kubectl -n storage get secret seaweedfs-s3-credentials >/dev/null 2>&1; then
    log_error "storage/seaweedfs-s3-credentials not found: the manager-db backup identity could not be added. Run full bootstrap first."
    exit 1
  fi
  ensure_manager_db_backup_secrets
  log_success "manager-db credentials Secrets are present (manager-db-owner, manager-db-writer, manager-db-backup-s3-credential; storage/seaweedfs-s3-credentials carries the backup identity)."
  exit 0
fi

# D-WAIT-1: readiness waits below record failures here instead of `|| true`, so the
# rest of the bootstrap (beluga-data, app-of-apps, OIDC) still applies and ArgoCD can
# retry the hooks, but the script exits non-zero at the end.
BOOTSTRAP_FAILURES=()

# #103: 업스트림 매니페스트는 SHA-256 검증을 통과한 파일만 apply한다(fail-closed).
FETCH_DIR="$(mktemp -d)"
trap 'rm -rf "${FETCH_DIR}"' EXIT

log_info "Bootstrapping ArgoCD v3.6.4..."

kubectl create namespace argocd --dry-run=client -o yaml | kubectl apply -f -
# D-ES-LR-3 (#408): ArgoCD 파드가 만들어지기 전에 ephemeral-storage 기본값을 건다.
apply_infra_limitrange argocd
# v3.x CRD는 256KB 초과라 client-side apply가 "annotations: Too long"으로 실패 (실측)
fetch_verified https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.4/manifests/install.yaml "${FETCH_DIR}/argocd.yaml"
kubectl apply --server-side --force-conflicts -n argocd -f "${FETCH_DIR}/argocd.yaml"

# APISIX가 TLS를 종료하고 argocd-server:80으로 평문 전달하므로 서버 자체 TLS를 끈다.
# 안 끄면 argocd-server가 매 요청을 같은 URL의 https로 307 리다이렉트해 무한 루프가 된다(실측).
kubectl -n argocd patch configmap argocd-cmd-params-cm --type merge \
  -p '{"data":{"server.insecure":"true"}}'
kubectl -n argocd rollout restart deployment/argocd-server

log_info "Waiting for ArgoCD server deployment..."
wait_rollout argocd deployment/argocd-server 180 \
  || BOOTSTRAP_FAILURES+=("argocd/deployment/argocd-server not ready")

# D11: ArgoCD는 APISIX route로 접근 (argocd.<BASE_DOMAIN>:443, TLS는 APISIX에서 종료)
# NodePort 패치 불필요

BELUGA_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"

log_info "Installing Kubernetes Operator CRDs (CNPG, Strimzi, Flink, APISIX)..."

# 네임스페이스 재편: beluga-system/beluga-data(2개) → 기능별 네임스페이스(narwhal 컨벤션 정합).
# helm 차트의 00-namespaces.yaml도 동일 네임스페이스를 선언하지만, 아래 오퍼레이터 설치는
# helm 차트 적용보다 먼저 실행되므로 여기서 먼저 만들어 둔다(멱등).
# #125 T-010: create only when missing, like the SSO step below (precaution: never re-apply a bare
# Namespace over one the chart labels).
for ns in platform-system iam database storage streaming lakehouse analytics orchestration governance; do
  kubectl get namespace "${ns}" >/dev/null 2>&1 \
    || kubectl create namespace "${ns}" --dry-run=client -o yaml | kubectl apply -f -
done

# D-ES-LR-2 (#408): LimitRange는 admission 시점에만 적용된다. 아래 오퍼레이터(streaming의 Strimzi·
# Flink operator)는 차트보다 먼저 뜨므로, 차트가 렌더하는 같은 LimitRange를 여기서 먼저 적용해
# 첫 설치의 오퍼레이터 파드도 ephemeral-storage 기본값(32Mi/1Gi)을 받게 한다. 원천은 차트 템플릿
# 하나이고 ArgoCD가 같은 오브젝트를 이어서 소유한다. 실패하면 이전 동작(재시작 때 적용)으로 남는다.
# 비용: 템플릿 경로 결합; 탈출구: 이 블록 삭제(기존 파드는 다음 교체 때 기본값을 받는다).
log_info "Applying chart-owned ephemeral-storage LimitRanges before operators..."
for chart in beluga-platform beluga-data; do
  helm template "${chart}" "${BELUGA_ROOT}/gitops/charts/${chart}" \
    --show-only templates/00-ephemeral-limitranges.yaml | kubectl apply -f - \
    || log_warn "LimitRange pre-apply failed for ${chart}; operator pods get defaults on their next restart"
done

# D15: Platform Secret & Credentials Generation (Idempotent)
if ! kubectl get secret beluga-credentials -n platform-system >/dev/null 2>&1; then
  log_info "Generating random platform credentials into secret 'beluga-credentials'..."
  kubectl create secret generic beluga-credentials -n platform-system \
    --from-file=pg-password=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=keycloak-admin-password=<(printf '%s' "$(openssl rand -hex 12)") \
    --from-file=ldap-admin-password=<(printf '%s' "$(openssl rand -hex 12)") \
    --from-file=superset-secret-key=<(printf '%s' "$(openssl rand -hex 24)") \
    --from-file=superset-admin-password=<(printf '%s' "$(openssl rand -hex 8)") \
    --from-file=client-secret-superset=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=client-secret-airflow=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=client-secret-openmetadata=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=client-secret-grafana=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=client-secret-trino=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=client-secret-dbt=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=client-secret-flink=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=client-secret-lakekeeper-admin=<(printf '%s' "$(openssl rand -hex 16)") \
    --from-file=openfga-preshared-key=<(printf '%s' "$(openssl rand -hex 32)")
fi


ensure_cred apisix-admin-key
# D-DBT-2: 기존 클러스터도 누락 키만 생성해 동일 Secret 복사 경로로 보낸다.
# 비용: 공유 Secret 키 추가. 탈출구: dbt 폐기 시 파생 Secret과 함께 제거.
ensure_cred client-secret-dbt
# D-MAINT-1: backfill existing clusters; cost: dedicated key; escape hatch: retire identity.
ensure_cred client-secret-maintenance
# D-MCAT-1: ensure_cred covers fresh installs and existing credential stores.
# Cost: one stored key; escape hatch: retire with both dedicated copies.
ensure_cred client-secret-manager-catalog-reader
# D-MQH-1 (ADR-0012): created even while managerQueryHistory.enabled=false so enabling never
# depends on a second bootstrap. Cost: one stored key; escape hatch: retire with both copies.
ensure_cred client-secret-manager-query-history
# D-DQC-2 (ADR-0015): created even while managerQualityReader.enabled=false, for the same reason.
ensure_cred client-secret-manager-quality-reader
ensure_cred client-secret-flink
ensure_cred client-secret-lakekeeper-admin
ensure_cred openfga-preshared-key
ensure_cred ldap-admin-password
ensure_cred user-password-admin
ensure_cred user-password-engineer
ensure_cred user-password-analyst
# Task 15: Trino 코디네이터 HTTPS 키스토어(PKCS12) 비밀번호 — D15 규칙대로 실제 값은 이
# 스크립트가 생성해 Secret으로만 넣고, 차트/Application에는 자리표시자만 남긴다.
ensure_cred trino-keystore-password
# Task 16(D-E 2/2) 실측 결함: OAuth2 인증이 켜지면 Trino 노드 간 내부 통신에도 공유
# 시크릿이 필수다(계획서에 없던 요구사항, 코디네이터 크래시루프로 실측) — 코디네이터·워커
# 전 노드가 동일 값을 써야 한다.
ensure_cred trino-internal-shared-secret
ensure_cred seaweedfs-trino-access-key
ensure_cred seaweedfs-trino-secret-key
ensure_cred seaweedfs-flink-access-key
ensure_cred seaweedfs-flink-secret-key
ensure_cred seaweedfs-lakekeeper-access-key
ensure_cred seaweedfs-lakekeeper-secret-key
ensure_cred seaweedfs-postgres-backup-access-key
ensure_cred seaweedfs-postgres-backup-secret-key
# 이슈 #5: 백업 버킷 생성 전용 identity(Admin:beluga-postgres-backups만) — backup writer와 분리.
ensure_cred seaweedfs-postgres-backup-admin-access-key
ensure_cred seaweedfs-postgres-backup-admin-secret-key
# D-BCP-2 (#5): manager-db 백업 identity(beluga-manager-db-backups 버킷만).
ensure_cred seaweedfs-manager-db-backup-access-key
ensure_cred seaweedfs-manager-db-backup-secret-key
# D-AIRFLOW-RLOG-1 (#408): Airflow 원격 로그 identity(airflow-logs 버킷만).
ensure_cred seaweedfs-airflow-log-access-key
ensure_cred seaweedfs-airflow-log-secret-key
# D-M(이슈 #110): Trino http-server.authentication.type=PASSWORD가 direct bind로 검증할
# 전용 LDAP 서비스 계정(uid=trino-svc,ou=services — openldap.yaml) 비밀번호.
ensure_cred trino-ldap-service-password
# D-N(이슈 #106): group-provider 전용 읽기 전용 LDAP bind 계정(uid=trino-reader,
# ou=services) 비밀번호 — cn=admin 루트 계정 재사용 제거.
ensure_cred ldap-reader-password
# D-SSO-3: APISIX Gateway OIDC client secret & session secret
ensure_cred apisix-oidc-client-secret
ensure_cred apisix-oidc-session-secret
# D-SSO-4: ArgoCD Keycloak OIDC client secret
ensure_cred client-secret-argocd
# 이슈 #366b: VictoriaMetrics 관리 엔드포인트(delete_series/snapshot/reload 등) 인증 키 — 아래
# victoria-metrics-admin-credential Secret으로 파생되어 파드에 파일로 마운트된다(로그/argv 미노출).
ensure_cred victoria-metrics-admin-key
# D-MSSO-11b: 감사 DB 롤 Secret (platform-system은 위에서 이미 만들어졌다)
ensure_manager_db_secrets
ensure_shop_generator_secret
# D-ALERT-34: Alertmanager 포털 수신자 Secret(platform-system/alertmanager-portal-receiver)
ensure_alert_receiver_secret

PG_PASS="$(get_cred pg-password)"
KC_ADMIN_PASS="$(get_cred keycloak-admin-password)"
LDAP_ADMIN_PASS="$(get_cred ldap-admin-password)"
SUPERSET_SECRET_KEY="$(get_cred superset-secret-key)"
SUPERSET_ADMIN_PASS="$(get_cred superset-admin-password)"
CLIENT_SECRET_SUPERSET="$(get_cred client-secret-superset)"
CLIENT_SECRET_AIRFLOW="$(get_cred client-secret-airflow)"
CLIENT_SECRET_OPENMETADATA="$(get_cred client-secret-openmetadata)"
CLIENT_SECRET_GRAFANA="$(get_cred client-secret-grafana)"
CLIENT_SECRET_TRINO="$(get_cred client-secret-trino)"
CLIENT_SECRET_DBT="$(get_cred client-secret-dbt)"
CLIENT_SECRET_MAINTENANCE="$(get_cred client-secret-maintenance)"
CLIENT_SECRET_MANAGER_CATALOG_READER="$(get_cred client-secret-manager-catalog-reader)"
CLIENT_SECRET_MANAGER_QUERY_HISTORY="$(get_cred client-secret-manager-query-history)"
CLIENT_SECRET_MANAGER_QUALITY_READER="$(get_cred client-secret-manager-quality-reader)"
CLIENT_SECRET_FLINK="$(get_cred client-secret-flink)"
CLIENT_SECRET_LAKEKEEPER_ADMIN="$(get_cred client-secret-lakekeeper-admin)"
APISIX_OIDC_CLIENT_SECRET="$(get_cred apisix-oidc-client-secret)"
APISIX_OIDC_SESSION_SECRET="$(get_cred apisix-oidc-session-secret)"
CLIENT_SECRET_ARGOCD="$(get_cred client-secret-argocd)"
OPENFGA_PRESHARED_KEY="$(get_cred openfga-preshared-key)"
TRINO_KEYSTORE_PASSWORD="$(get_cred trino-keystore-password)"
TRINO_INTERNAL_SHARED_SECRET="$(get_cred trino-internal-shared-secret)"
APISIX_ADMIN_KEY="$(get_cred apisix-admin-key)"
VM_ADMIN_KEY="$(get_cred victoria-metrics-admin-key)"
USER_PASS_ADMIN="$(get_cred user-password-admin)"
USER_PASS_ENGINEER="$(get_cred user-password-engineer)"
USER_PASS_ANALYST="$(get_cred user-password-analyst)"
LDAP_ADMIN_PASS="$(get_cred ldap-admin-password 2>/dev/null || true)"
SEAWEEDFS_TRINO_ACCESS_KEY="$(get_cred seaweedfs-trino-access-key)"
SEAWEEDFS_TRINO_SECRET_KEY="$(get_cred seaweedfs-trino-secret-key)"
SEAWEEDFS_FLINK_ACCESS_KEY="$(get_cred seaweedfs-flink-access-key)"
SEAWEEDFS_FLINK_SECRET_KEY="$(get_cred seaweedfs-flink-secret-key)"
SEAWEEDFS_LAKEKEEPER_ACCESS_KEY="$(get_cred seaweedfs-lakekeeper-access-key)"
TRINO_LDAP_SERVICE_PASSWORD="$(get_cred trino-ldap-service-password)"
LDAP_READER_PASSWORD="$(get_cred ldap-reader-password)"
SEAWEEDFS_LAKEKEEPER_SECRET_KEY="$(get_cred seaweedfs-lakekeeper-secret-key)"
SEAWEEDFS_POSTGRES_BACKUP_ACCESS_KEY="$(get_cred seaweedfs-postgres-backup-access-key)"
SEAWEEDFS_POSTGRES_BACKUP_SECRET_KEY="$(get_cred seaweedfs-postgres-backup-secret-key)"
SEAWEEDFS_POSTGRES_BACKUP_ADMIN_ACCESS_KEY="$(get_cred seaweedfs-postgres-backup-admin-access-key)"
SEAWEEDFS_POSTGRES_BACKUP_ADMIN_SECRET_KEY="$(get_cred seaweedfs-postgres-backup-admin-secret-key)"
SEAWEEDFS_MANAGER_DB_BACKUP_ACCESS_KEY="$(get_cred seaweedfs-manager-db-backup-access-key)"
SEAWEEDFS_MANAGER_DB_BACKUP_SECRET_KEY="$(get_cred seaweedfs-manager-db-backup-secret-key)"
SEAWEEDFS_AIRFLOW_LOG_ACCESS_KEY="$(get_cred seaweedfs-airflow-log-access-key)"
SEAWEEDFS_AIRFLOW_LOG_SECRET_KEY="$(get_cred seaweedfs-airflow-log-secret-key)"

# #3: inside <( ) an unset variable only ends that subshell, so set -u would no longer stop the script and an empty
# value would be stored. Check them here first (unset aborts, as it did with --from-literal).
: "${PG_PASS?}" "${KC_ADMIN_PASS?}" "${OPENFGA_PRESHARED_KEY?}" "${TRINO_KEYSTORE_PASSWORD?}" \
  "${LDAP_ADMIN_PASS?}" "${LDAP_READER_PASSWORD?}" "${TRINO_LDAP_SERVICE_PASSWORD?}" "${USER_PASS_ADMIN?}" \
  "${USER_PASS_ENGINEER?}" "${USER_PASS_ANALYST?}" "${CLIENT_SECRET_SUPERSET?}" "${CLIENT_SECRET_AIRFLOW?}" \
  "${CLIENT_SECRET_OPENMETADATA?}" "${CLIENT_SECRET_GRAFANA?}" "${CLIENT_SECRET_TRINO?}" \
  "${CLIENT_SECRET_DBT?}" "${CLIENT_SECRET_MAINTENANCE?}" "${CLIENT_SECRET_MANAGER_CATALOG_READER?}" \
  "${CLIENT_SECRET_MANAGER_QUERY_HISTORY?}" "${CLIENT_SECRET_MANAGER_QUALITY_READER?}" \
  "${CLIENT_SECRET_FLINK?}" "${CLIENT_SECRET_LAKEKEEPER_ADMIN?}" \
  "${SUPERSET_SECRET_KEY?}" "${SUPERSET_ADMIN_PASS?}" "${APISIX_ADMIN_KEY?}" "${VM_ADMIN_KEY?}" \
  "${TRINO_INTERNAL_SHARED_SECRET?}" "${SEAWEEDFS_TRINO_ACCESS_KEY?}" "${SEAWEEDFS_TRINO_SECRET_KEY?}" \
  "${SEAWEEDFS_FLINK_ACCESS_KEY?}" "${SEAWEEDFS_FLINK_SECRET_KEY?}" "${SEAWEEDFS_LAKEKEEPER_ACCESS_KEY?}" \
  "${SEAWEEDFS_LAKEKEEPER_SECRET_KEY?}" "${SEAWEEDFS_POSTGRES_BACKUP_ACCESS_KEY?}" \
  "${SEAWEEDFS_POSTGRES_BACKUP_SECRET_KEY?}" "${SEAWEEDFS_POSTGRES_BACKUP_ADMIN_ACCESS_KEY?}" \
  "${SEAWEEDFS_POSTGRES_BACKUP_ADMIN_SECRET_KEY?}" "${SEAWEEDFS_MANAGER_DB_BACKUP_ACCESS_KEY?}" \
  "${SEAWEEDFS_MANAGER_DB_BACKUP_SECRET_KEY?}" "${SEAWEEDFS_AIRFLOW_LOG_ACCESS_KEY?}" \
  "${SEAWEEDFS_AIRFLOW_LOG_SECRET_KEY?}"

log_info "Creating derived credential secrets..."
# postgres-admin-credential: CNPG Cluster(database)의 bootstrap.initdb.secret,
# OpenMetadata(governance)의 DB_USER_PASSWORD 외에도 Lakekeeper(lakehouse), Airflow(orchestration),
# Superset(analytics)이 secretKeyRef로 참조한다. streaming에서는 Debezium Connect가 password 키만
# 읽기 전용 파일로 마운트해 config provider로 푼다(D-CDC-SECRET-1, #609; 등록 Job은 Secret을 읽지 않는다).
# Secret은 네임스페이스 스코프라 필요한 만큼 동일 값으로 복제한다.
for ns in database governance streaming lakehouse orchestration analytics; do
  kubectl create secret generic postgres-admin-credential -n "${ns}" \
    --from-literal=username=beluga_admin \
    --from-file=password=<(printf '%s' "${PG_PASS}") \
    --dry-run=client -o yaml | kubectl apply -f -
done

kubectl create secret generic keycloak-admin-credential -n iam \
  --from-literal=username=admin \
  --from-file=password=<(printf '%s' "${KC_ADMIN_PASS}") \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl create secret generic keycloak-db-credential -n iam \
  --from-literal=username=beluga_admin \
  --from-file=password=<(printf '%s' "${PG_PASS}") \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl create secret generic openfga-db-credential -n iam \
  --from-file=password=<(printf '%s' "${PG_PASS}") \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret generic openfga-authn-credential -n iam \
  --from-file=keys=<(printf '%s' "${OPENFGA_PRESHARED_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -
kubectl create secret generic openfga-authn-credential -n lakehouse \
  --from-file=key=<(printf '%s' "${OPENFGA_PRESHARED_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

# Task 15: trino-keystore-password — cert-manager Certificate(analytics)의
# keystores.pkcs12.passwordSecretRef가 참조한다. cert-manager 문서상 이 Secret은
# Certificate와 같은 네임스페이스(analytics)에 있어야 한다.
kubectl create secret generic trino-keystore-password -n analytics \
  --from-file=password=<(printf '%s' "${TRINO_KEYSTORE_PASSWORD}") \
  --dry-run=client -o yaml | kubectl apply -f -

# D-K(이슈 #104): 아래부터는 예전에 helm --set credentials.*로 렌더 시점에 굽던 값들이다.
# ArgoCD Application이 git에서 관리하는 리소스가 아니므로 selfHeal이 되돌릴 수 없다.
# ldap-admin-credential: openldap 서버/init Job, keycloak-ldap-federation Job(모두 iam)이
# 쓴다 — 이슈 #106: Trino group-provider(analytics)는 더 이상 이 쓰기 가능한 루트 계정을
# 재사용하지 않는다(아래 ldap-reader-credential로 교체). analytics에 이 admin Secret을
# 복제할 이유가 사라져 iam에만 생성한다.
kubectl create secret generic ldap-admin-credential -n iam \
  --from-file=password=<(printf '%s' "${LDAP_ADMIN_PASS}") \
  --dry-run=client -o yaml | kubectl apply -f -

# D-N(이슈 #106): ldap-reader-credential — Trino group-provider가 그룹 조회에만 쓰는
# 읽기 전용 bind 계정(uid=trino-reader,ou=services). ldapium의 기본 ACL(olcAccess {2}:
# to * by self write by users read by anonymous none — 실측 확인, cn=config 조회)이
# 인증된 모든 bind에 이미 트리 전체 read를 부여하므로 별도 ACL 등재 없이 일반 계정
# 생성만으로 최소 권한 읽기가 성립한다. openldap-init Job(iam)이 계정을 시딩하고,
# Trino coordinator/worker(analytics)가 group-provider.properties 인증에 쓴다.
for ns in iam analytics; do
  kubectl create secret generic ldap-reader-credential -n "${ns}" \
    --from-literal=username=trino-reader \
    --from-file=password=<(printf '%s' "${LDAP_READER_PASSWORD}") \
    --dry-run=client -o yaml | kubectl apply -f -
done

# D-M(이슈 #110): trino-ldap-service-credential — openldap-init Job(iam)이 uid=trino-svc
# 계정 생성 시 해시할 원문 비밀번호로, superset-dashboard-import Job(analytics)이 Trino
# PASSWORD 인증 연결 문자열을 만들 때 같은 값을 읽는다.
for ns in iam analytics; do
  kubectl create secret generic trino-ldap-service-credential -n "${ns}" \
    --from-literal=username=trino-svc \
    --from-file=password=<(printf '%s' "${TRINO_LDAP_SERVICE_PASSWORD}") \
    --dry-run=client -o yaml | kubectl apply -f -
done

# keycloak-user-passwords: keycloak-users Job(iam)이 beluga-admin/-engineer/-analyst
# 계정 생성에 쓴다.
kubectl create secret generic keycloak-user-passwords -n iam \
  --from-file=admin=<(printf '%s' "${USER_PASS_ADMIN}") \
  --from-file=engineer=<(printf '%s' "${USER_PASS_ENGINEER}") \
  --from-file=analyst=<(printf '%s' "${USER_PASS_ANALYST}") \
  --dry-run=client -o yaml | kubectl apply -f -

# keycloak-client-secrets: keycloak-clients Job(iam)이 realm 클라이언트 시크릿을 교정할 때,
# Superset(analytics)/Airflow(orchestration)/OpenMetadata(governance)가 각자의 OIDC
# client_secret을 읽을 때 참조한다. 5개 키를 5개 네임스페이스에 복제한다
# (이슈 #366: Grafana(platform-system)가 grafana 키로 generic_oauth client_secret을 읽는다).
for ns in iam analytics orchestration governance platform-system; do
  kubectl create secret generic keycloak-client-secrets -n "${ns}" \
    --from-file=superset=<(printf '%s' "${CLIENT_SECRET_SUPERSET}") \
    --from-file=airflow=<(printf '%s' "${CLIENT_SECRET_AIRFLOW}") \
    --from-file=openmetadata=<(printf '%s' "${CLIENT_SECRET_OPENMETADATA}") \
    --from-file=grafana=<(printf '%s' "${CLIENT_SECRET_GRAFANA}") \
    --from-file=trino=<(printf '%s' "${CLIENT_SECRET_TRINO}") \
    --dry-run=client -o yaml | kubectl apply -f -
done
# D1: dbt credentials reach only the reconciler and dbt pods; cost: one dedicated
# Secret per namespace; escape hatch: extend this list when a new consumer is approved.
for ns in iam analytics; do
  kubectl create secret generic keycloak-dbt-client-secret -n "${ns}" \
    --from-file=dbt=<(printf '%s' "${CLIENT_SECRET_DBT}") \
    --dry-run=client -o yaml | kubectl apply -f -
done
# D-MAINT-1: only reconciler and maintenance pods consume this credential.
# Cost: two Secret copies; escape hatch: remove both when retiring the identity.
for ns in iam analytics; do
  kubectl create secret generic keycloak-maintenance-client-secret -n "${ns}" \
    --from-file=maintenance=<(printf '%s' "${CLIENT_SECRET_MAINTENANCE}") \
    --dry-run=client -o yaml | kubectl apply -f -
done
# D-MCAT-1: only Keycloak reconcile and Manager receive this credential.
# Cost: two Secret copies; escape hatch: retire together, never use shared secrets.
for ns in iam platform-system; do
  kubectl create secret generic keycloak-manager-catalog-reader-secret -n "${ns}" \
    --from-file=manager-catalog-reader=<(printf '%s' "${CLIENT_SECRET_MANAGER_CATALOG_READER}") \
    --dry-run=client -o yaml | kubectl apply -f -
done
# D-MQH-1: only Keycloak reconcile and Manager receive this credential.
# Cost: two Secret copies; escape hatch: retire together, never use shared secrets.
for ns in iam platform-system; do
  kubectl create secret generic keycloak-manager-query-history-secret -n "${ns}" \
    --from-file=manager-query-history=<(printf '%s' "${CLIENT_SECRET_MANAGER_QUERY_HISTORY}") \
    --dry-run=client -o yaml | kubectl apply -f -
done
# D-DQC-2: only Keycloak reconcile and Manager receive this credential.
# Cost: two Secret copies; escape hatch: retire together, never use shared secrets.
for ns in iam platform-system; do
  kubectl create secret generic keycloak-manager-quality-reader-secret -n "${ns}" \
    --from-file=manager-quality-reader=<(printf '%s' "${CLIENT_SECRET_MANAGER_QUALITY_READER}") \
    --dry-run=client -o yaml | kubectl apply -f -
done
for ns in iam streaming; do
  kubectl create secret generic keycloak-flink-client-secret -n "${ns}" \
    --from-file=flink=<(printf '%s' "${CLIENT_SECRET_FLINK}") \
    --dry-run=client -o yaml | kubectl apply -f -
done
for ns in iam lakehouse; do
  kubectl create secret generic keycloak-lakekeeper-admin-secret -n "${ns}" \
    --from-file=lakekeeper-admin=<(printf '%s' "${CLIENT_SECRET_LAKEKEEPER_ADMIN}") \
    --dry-run=client -o yaml | kubectl apply -f -
done

# superset-credential: Superset Deployment/import Job(analytics)이 SECRET_KEY와 admin 계정
# 비밀번호를 읽는다.
kubectl create secret generic superset-credential -n analytics \
  --from-file=secret-key=<(printf '%s' "${SUPERSET_SECRET_KEY}") \
  --from-file=admin-password=<(printf '%s' "${SUPERSET_ADMIN_PASS}") \
  --dry-run=client -o yaml | kubectl apply -f -

# apisix-admin-credential: APISIX 데이터 플레인(config.yaml 환경변수 치환)과 ingress
# controller(platform-system)가 admin API 인증에 쓴다.
kubectl create secret generic apisix-admin-credential -n platform-system \
  --from-file=key=<(printf '%s' "${APISIX_ADMIN_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

# victoria-metrics-admin-credential: VictoriaMetrics(platform-system)가 -deleteAuthKey 등 관리 엔드포인트
# 인증 키를 file:// 로 읽는다(이슈 #366b). 기존 클러스터는 롤아웃 전에 이 Secret이 있어야 파드가 뜬다.
kubectl create secret generic victoria-metrics-admin-credential -n platform-system \
  --from-file=auth-key=<(printf '%s' "${VM_ADMIN_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

# D-SSO-3: apisix-oidc-credential — APISIX openid-connect 플러그인용 (platform-system)
cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: apisix-oidc-credential
  namespace: platform-system
type: Opaque
stringData:
  client-secret: "${APISIX_OIDC_CLIENT_SECRET}"
  session-secret: "${APISIX_OIDC_SESSION_SECRET}"
EOF

# D-SSO-3: keycloak-apisix-client-secret — keycloak-clients Job(iam) reconcile용
cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: keycloak-apisix-client-secret
  namespace: iam
type: Opaque
stringData:
  apisix-gateway: "${APISIX_OIDC_CLIENT_SECRET}"
EOF

# D-SSO-4: keycloak-argocd-client-secret — keycloak-clients Job(iam) reconcile용
cat <<EOF | kubectl apply -f -
apiVersion: v1
kind: Secret
metadata:
  name: keycloak-argocd-client-secret
  namespace: iam
type: Opaque
stringData:
  argocd: "${CLIENT_SECRET_ARGOCD}"
EOF

# trino-internal-shared-secret: Task 16(D-E 2/2) — 코디네이터·워커(둘 다 analytics) 내부
# 통신 인증용, 두 노드가 동일 값을 써야 한다.
kubectl create secret generic trino-internal-shared-secret -n analytics \
  --from-file=secret=<(printf '%s' "${TRINO_INTERNAL_SHARED_SECRET}") \
  --dry-run=client -o yaml | kubectl apply -f -

# SeaweedFS S3 자격증명: storage에는 전체 identities 렌더링용 풀 세트를, 각 소비자
# 네임스페이스에는 자기 자신의 access/secret pair만 복제한다(최소 권한 + 최소 배포).
kubectl create secret generic seaweedfs-s3-credentials -n storage \
  --from-file=trino-access-key=<(printf '%s' "${SEAWEEDFS_TRINO_ACCESS_KEY}") \
  --from-file=trino-secret-key=<(printf '%s' "${SEAWEEDFS_TRINO_SECRET_KEY}") \
  --from-file=flink-access-key=<(printf '%s' "${SEAWEEDFS_FLINK_ACCESS_KEY}") \
  --from-file=flink-secret-key=<(printf '%s' "${SEAWEEDFS_FLINK_SECRET_KEY}") \
  --from-file=lakekeeper-access-key=<(printf '%s' "${SEAWEEDFS_LAKEKEEPER_ACCESS_KEY}") \
  --from-file=lakekeeper-secret-key=<(printf '%s' "${SEAWEEDFS_LAKEKEEPER_SECRET_KEY}") \
  --from-file=postgres-backup-access-key=<(printf '%s' "${SEAWEEDFS_POSTGRES_BACKUP_ACCESS_KEY}") \
  --from-file=postgres-backup-secret-key=<(printf '%s' "${SEAWEEDFS_POSTGRES_BACKUP_SECRET_KEY}") \
  --from-file=postgres-backup-admin-access-key=<(printf '%s' "${SEAWEEDFS_POSTGRES_BACKUP_ADMIN_ACCESS_KEY}") \
  --from-file=postgres-backup-admin-secret-key=<(printf '%s' "${SEAWEEDFS_POSTGRES_BACKUP_ADMIN_SECRET_KEY}") \
  --from-file=manager-db-backup-access-key=<(printf '%s' "${SEAWEEDFS_MANAGER_DB_BACKUP_ACCESS_KEY}") \
  --from-file=manager-db-backup-secret-key=<(printf '%s' "${SEAWEEDFS_MANAGER_DB_BACKUP_SECRET_KEY}") \
  --from-file=airflow-log-access-key=<(printf '%s' "${SEAWEEDFS_AIRFLOW_LOG_ACCESS_KEY}") \
  --from-file=airflow-log-secret-key=<(printf '%s' "${SEAWEEDFS_AIRFLOW_LOG_SECRET_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl create secret generic trino-s3-credential -n analytics \
  --from-file=access-key=<(printf '%s' "${SEAWEEDFS_TRINO_ACCESS_KEY}") \
  --from-file=secret-key=<(printf '%s' "${SEAWEEDFS_TRINO_SECRET_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl create secret generic flink-s3-credential -n streaming \
  --from-file=access-key=<(printf '%s' "${SEAWEEDFS_FLINK_ACCESS_KEY}") \
  --from-file=secret-key=<(printf '%s' "${SEAWEEDFS_FLINK_SECRET_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl create secret generic lakekeeper-s3-credential -n lakehouse \
  --from-file=access-key=<(printf '%s' "${SEAWEEDFS_LAKEKEEPER_ACCESS_KEY}") \
  --from-file=secret-key=<(printf '%s' "${SEAWEEDFS_LAKEKEEPER_SECRET_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

# 버킷 프로비저닝 훅 Job(storage ns)용 전용 pair — 집계 Secret 전체를 Job에 노출하지 않는다.
kubectl create secret generic postgres-backup-provisioner-credential -n storage \
  --from-file=access-key=<(printf '%s' "${SEAWEEDFS_POSTGRES_BACKUP_ADMIN_ACCESS_KEY}") \
  --from-file=secret-key=<(printf '%s' "${SEAWEEDFS_POSTGRES_BACKUP_ADMIN_SECRET_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

kubectl create secret generic postgres-backup-s3-credential -n database \
  --from-file=access-key=<(printf '%s' "${SEAWEEDFS_POSTGRES_BACKUP_ACCESS_KEY}") \
  --from-file=secret-key=<(printf '%s' "${SEAWEEDFS_POSTGRES_BACKUP_SECRET_KEY}") \
  --dry-run=client -o yaml | kubectl apply -f -

# D-BCP-2: platform-system/manager-db-backup-s3-credential (ObjectStore manager-db-backups).
ensure_manager_db_backup_secrets
# D-AIRFLOW-RLOG-1: orchestration/airflow-s3-log-credential (Airflow remote task logs).
ensure_airflow_log_secrets

# 0. cert-manager (v1.21.3) — Task 15: Trino 코디네이터 TLS 전제, Task 16(OAuth2)이
# "코디네이터 자체가 TLS로 보안돼야 한다"를 요구하므로 다른 오퍼레이터보다 먼저 설치한다.
# 실측(2026-08-21, GitHub Releases API): 1.21 지원 K8s 1.33–1.36 → k3s 1.36.x 커버(#757에서 v1.21.3).
log_info "Installing cert-manager v1.21.3..."
# D-ES-LR-3 (#408): 업스트림 매니페스트가 같은 namespace를 선언하므로 없을 때만 만들고 기본값을 먼저 건다.
ensure_infra_namespace cert-manager
apply_infra_limitrange cert-manager
fetch_verified https://github.com/cert-manager/cert-manager/releases/download/v1.21.3/cert-manager.yaml "${FETCH_DIR}/cert-manager.yaml"
kubectl apply --server-side --force-conflicts -f "${FETCH_DIR}/cert-manager.yaml"
log_info "Waiting for cert-manager webhook to be ready..."
kubectl rollout status deployment/cert-manager-webhook -n cert-manager --timeout=180s

# 1. CNPG Operator (v1.30.2)
log_info "Installing CloudNativePG (CNPG) Operator..."
ensure_infra_namespace cnpg-system
apply_infra_limitrange cnpg-system
fetch_verified https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/v1.30.2/releases/cnpg-1.30.2.yaml "${FETCH_DIR}/cnpg.yaml"
# D6 (#665): a failed apply of a digest-verified operator manifest must stop the bootstrap (set -e), not be swallowed.
kubectl apply --server-side -f "${FETCH_DIR}/cnpg.yaml"

# 2. Strimzi Kafka Operator (1.3.1 — K8s 1.36 호환, fabric8 신버전. 0.45는 /version 파싱 실패로 기동 불가였음)
# 릴리스 YAML의 RoleBinding들은 기본 네임스페이스(myproject)를 참조 — sed 치환 없이는
# 오퍼레이터가 lease RBAC 403으로 리더 선출조차 못 함 (E2E 실측, Strimzi 공식 설치 절차)
log_info "Installing Strimzi Kafka Operator CRDs & Controller..."
fetch_verified https://github.com/strimzi/strimzi-kafka-operator/releases/download/1.3.1/strimzi-cluster-operator-1.3.1.yaml "${FETCH_DIR}/strimzi.yaml"
sed 's/namespace: .*/namespace: streaming/' "${FETCH_DIR}/strimzi.yaml" \
  | kubectl apply --server-side --force-conflicts -n streaming -f -

# 3. Flink Kubernetes Operator (1.16.1) — CRD만 설치하고 오퍼레이터 본체를 빠뜨려
# FlinkDeployment가 리컨실 없이 방치됐던 갭 수정 (E2E 실측). 웹훅 비활성으로 cert-manager 의존 회피
log_info "Installing Flink Kubernetes Operator (helm, 1.16.1)..."
fetch_verified https://archive.apache.org/dist/flink/flink-kubernetes-operator-1.16.1/flink-kubernetes-operator-1.16.1-helm.tgz "${FETCH_DIR}/flink-kubernetes-operator-1.16.1-helm.tgz"
helm upgrade --install flink-kubernetes-operator "${FETCH_DIR}/flink-kubernetes-operator-1.16.1-helm.tgz" \
  --version 1.16.1 \
  --namespace streaming \
  --set webhook.create=false

# 4. APISIX Ingress Controller CRDs — 컨트롤러 버전 태그(2.2.0)의 config/crd/bases 전체 세트(#757)
# 2.x 컨트롤러는 ApisixRoute/Upstream/Tls/GlobalRule 외에도 GatewayProxy·ApisixPluginConfig·
# BackendTrafficPolicy·HTTPRoutePolicy 등을 무조건 watch한다. 일부만 설치하면 1.x 때와 같이
# informer 캐시 sync가 끝나지 않아 라우트가 하나도 반영되지 않는다 (1.8.0 시절 라우트 0개·전 도메인 404로 실측).
# 차트(beluga-platform)의 GatewayProxy·IngressClass·Apisix* 리소스보다 먼저 있어야 한다.
log_info "Installing APISIX Ingress Controller CRDs (full set, 2.2.0)..."
APISIX_CRD_BASE="https://raw.githubusercontent.com/apache/apisix-ingress-controller/2.2.0/config/crd/bases"
for crd in apisixroutes apisixupstreams apisixtlses apisixglobalrules apisixpluginconfigs apisixconsumers \
  gatewayproxies backendtrafficpolicies httproutepolicies pluginconfigs consumers l4routepolicies; do
  fetch_verified "${APISIX_CRD_BASE}/apisix.apache.org_${crd}.yaml" "${FETCH_DIR}/apisix.apache.org_${crd}.yaml"
  kubectl apply --server-side --force-conflicts -f "${FETCH_DIR}/apisix.apache.org_${crd}.yaml"
done

log_info "Waiting for operators to become ready (webhook race 방지 — sleep 금지)..."
kubectl rollout status deployment/cnpg-controller-manager -n cnpg-system --timeout=180s
# D-BCP-1 (#5): Barman Cloud Plugin — needs cert-manager (installed above) and a ready CNPG 1.30; must
# precede the beluga-platform apply below (ObjectStore kind, manager-db spec.plugins). Fail closed.
install_barman_cloud_plugin
wait_rollout streaming deployment/strimzi-cluster-operator 180 \
  || BOOTSTRAP_FAILURES+=("streaming/deployment/strimzi-cluster-operator not ready")

log_info "Applying beluga-platform Helm Chart..."
# D-K(이슈 #104): credentials.* --set 제거 — 차트가 더 이상 이 값들을 렌더 시점에 쓰지
# 않는다(위에서 생성한 네임스페이스별 Secret을 secretKeyRef로 읽는다).
# D-KAKAO-9: 클라우드는 BELUGA_PLATFORM_VALUES_EXTRA=values-kakao.yaml 경로를 넘겨 NodePort
# 오버레이를 적용한다(ArgoCD Application의 helm.valueFiles와 같은 값이어야 selfHeal이 되돌리지
# 않는다). 미지정이면 기존 렌더와 동일(빈 배열 확장).
# D-DOM-7: 도메인은 노드의 BASE_DOMAIN(cluster.env / override env). 기본이면 차트 기본값과 같아 렌더 무변경.
PLATFORM_EXTRA_VALUES=(-f "${BELUGA_ROOT}/gitops/values/sso.yaml" --set "baseDomain=${BASE_DOMAIN:-local.beluga.internal}")
if [[ -n "${BELUGA_PLATFORM_VALUES_EXTRA:-}" ]]; then
  PLATFORM_EXTRA_VALUES+=(-f "${BELUGA_PLATFORM_VALUES_EXTRA}")
fi
# D-BCP-5 (#5): this one-shot apply ignores sync-waves, and a ScheduledBackup takes its first base backup at once. On the
# 2026-12-28 clean install it ran 76 s before the bucket existed and failed, so there was no restorable backup until the
# next daily run. Both renders leave the ScheduledBackups out; ArgoCD creates them after the bucket wait below.
PLATFORM_EXTRA_VALUES+=(--set managerDb.backup.scheduled=false)
DATA_PROFILE_VALUES+=(--set cnpg.scheduledBackup=false)
helm template beluga-platform "${BELUGA_ROOT}/gitops/charts/beluga-platform" \
  "${PLATFORM_EXTRA_VALUES[@]}" \
  --namespace platform-system | kubectl apply -f - || true

log_info "Applying beluga-data Helm Chart..."
# D-K(이슈 #104): credentials.* --set 제거 — 위와 동일한 이유.
# D-SSO-1: sso.yaml 단일 선언 소스 주입
helm template beluga-data "${BELUGA_ROOT}/gitops/charts/beluga-data" \
  --set baseDomain="${BASE_DOMAIN:-local.beluga.internal}" \
  --namespace storage \
  "${DATA_PROFILE_VALUES[@]}" | kubectl apply -f - || true

# D-NP-RESTART-1 (#737): ArgoCD and cert-manager were installed above, before the beluga-platform apply that just
# created their namespaces' default-deny-all, so their pods ran their start-up connections without it (tests/43 and
# tests/44 fail by design until they restart). Restart only the pods that predate the deny, in the runbook order
# (scripts/common/deny-restart.sh): cert-manager first, webhook last, waiting for each rollout, so the webhook is
# serving again before anything later writes Certificates; then ArgoCD one workload at a time. ArgoCD is idle
# here (no Application exists before the root apply below), and restart_predating_deny returns only after the
# application-controller rollout, so the root Application lands on a ready controller and repo-server.
# Placed after the beluga-data apply so the restarts overlap the postgres-main and Keycloak start-up that the Job
# waits below sit out anyway. A namespace whose deny the chart does not render (argocd.ciliumPolicies or
# certManager.ciliumEntityPolicies off) is skipped; a deny that is rendered but never appears is a failure.
# Cost: up to ~10 rollouts on a clean cluster; a re-run restarts nothing. Escape hatch: remove this block and use
# scripts/gitops/restart-predating-deny.sh by hand (the runbooks' restart step).
# Sourced here, not at the top: only this step uses it (tests/26 probes the top of this script with stubbed sources).
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../common/deny-restart.sh"
# The same render as the apply above, one template only. Returns 0 when the deny renders, 1 when the template
# renders nothing (helm: "could not find template", the gate is off) or has no default-deny-all, and 2 on any
# other render error, so a broken render is not logged as a skip. The caller sends stderr to
# ${FETCH_DIR}/deny-<template>.err (not redirected on the helm line: check-pin-enforcement parses that line).
platform_renders_deny() {
  local out="${FETCH_DIR}/deny-$1" rc=0
  helm template beluga-platform "${BELUGA_ROOT}/gitops/charts/beluga-platform" \
    "${PLATFORM_EXTRA_VALUES[@]}" \
    --namespace platform-system --show-only="templates/$1" > "${FETCH_DIR}/deny-$1" || rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    grep -q 'could not find template' "${out}.err" && return 1
    return 2
  fi
  grep -q '^  name: default-deny-all$' "${out}" || return 1
}
for entry in "cert-manager cert-manager-network-policy.yaml" "argocd argocd-network-policy.yaml"; do
  deny_ns="${entry%% *}"
  deny_rc=0
  platform_renders_deny "${entry##* }" 2> "${FETCH_DIR}/deny-${entry##* }.err" || deny_rc=$?
  if [[ "${deny_rc}" -eq 1 ]]; then
    log_info "beluga-platform renders no default-deny-all for ${deny_ns}; no restart needed."
    continue
  elif [[ "${deny_rc}" -ne 0 ]]; then
    log_error "beluga-platform render failed while probing the ${deny_ns} deny: $(tail -3 "${FETCH_DIR}/deny-${entry##* }.err" 2>/dev/null)"
    BOOTSTRAP_FAILURES+=("${deny_ns}: beluga-platform render failed; pods predating default-deny-all not checked (bash scripts/gitops/restart-predating-deny.sh ${deny_ns})")
    continue
  fi
  log_info "Restarting ${deny_ns} workloads that started before default-deny-all..."
  restart_predating_deny "${deny_ns}" \
    || BOOTSTRAP_FAILURES+=("${deny_ns}: pods predating default-deny-all not restarted (bash scripts/gitops/restart-predating-deny.sh ${deny_ns})")
done
# The Strimzi and Flink operators were installed above too, before the beluga-data apply created the streaming deny
# (tests/42 failed on the 2026-12-27 clean install, #23). That chart always renders its deny, so there is no gate to probe.
log_info "Restarting streaming operators that started before default-deny-all..."
restart_predating_deny streaming \
  || BOOTSTRAP_FAILURES+=("streaming: operators predating default-deny-all not restarted (bash scripts/gitops/restart-predating-deny.sh streaming)")

# Keycloak and its Jobs use postgres-main (CNPG, created by the beluga-data chart), so these waits must come
# after the beluga-data apply: before it, a clean bootstrap always timed out here (2 x 180 s) and failed `make up` (#665).
# D19: keycloak-group-mapper Job은 keycloak-ldap-federation Job이 만든 LDAP 프로바이더
# 컴포넌트 ID를 조회해서 쓴다 — 이 스크립트의 kubectl apply는 ArgoCD sync-wave를 타지 않는
# 1회성 적용이라 순서가 보장되지 않으므로, 여기서 명시적으로 완료를 기다려 순서를 강제한다.
# 600 s, not 180 s: on a clean cluster postgres-main must be created and Keycloak started before this Job can finish;
# the second clean bootstrap (#701) completed it a few minutes after the beluga-data apply, past the old 180 s.
log_info "Waiting for Keycloak LDAP federation Job (그룹 매퍼가 의존하는 프로바이더 생성 대기)..."
wait_job_complete iam keycloak-ldap-federation 600 \
  || BOOTSTRAP_FAILURES+=("iam/job/keycloak-ldap-federation (kubectl -n iam logs job/keycloak-ldap-federation)")
log_info "Waiting for Keycloak group-ldap-mapper Job (사용자→그룹→롤 사슬 연결)..."
wait_job_complete iam keycloak-group-mapper 180 \
  || BOOTSTRAP_FAILURES+=("iam/job/keycloak-group-mapper (kubectl -n iam logs job/keycloak-group-mapper)")

log_info "Waiting for shop-seed Job (CDC 원천 테이블 및 시드 데이터 준비)..."
wait_job_complete database shop-seed 180 \
  || BOOTSTRAP_FAILURES+=("database/job/shop-seed (kubectl -n database logs job/shop-seed)")

# D-BCP-5: before the root Application below, which creates the ScheduledBackups.
log_info "Waiting for the PostgreSQL backup buckets (first base backup needs them)..."
wait_job_complete storage postgres-backup-bucket 300 \
  || BOOTSTRAP_FAILURES+=("storage/job/postgres-backup-bucket (kubectl -n storage logs job/postgres-backup-bucket)")

# Debezium task가 shop-seed 완료 전에 기동하여 실패했을 경우를 대비한 멱등 복구
# (best-effort: the connector may not exist yet on a fresh install; readiness is
# verified by tests/02-ingest-cdc.sh, not here).
log_info "Ensuring Debezium shop-cdc connector task is refreshed..."
CONNECT="http://debezium-connect.streaming.svc.cluster.local:8083"
if curl -sf "${CONNECT}/connectors/shop-cdc" > /dev/null 2>&1; then
  curl -s -X POST "${CONNECT}/connectors/shop-cdc/tasks/0/restart" > /dev/null 2>&1 || true
fi

log_info "Applying App-of-Apps root manifest..."
# D-KAKAO-9: BELUGA_APP_OF_APPS 로 클라우드 루트 Application(csp/kakao-cloud/gitops)을 지정한다.
# D-PROF-3: a live self-managed root can selfHeal child drift before a directory
# apply reaches it, reverting the full profile; apply only the root and let ArgoCD
# render children. Cost: bootstrap no longer directly applies overlay children;
# escape hatch: use the root Application's source.path for an explicit migration.
if [[ -d "${APP_OF_APPS}" ]]; then
  rendered_apps="$(kubectl kustomize "${APP_OF_APPS}")" || {
    log_error "Unable to render Kustomize output for ${APP_OF_APPS}"
    exit 1
  }
  root_count="$(printf '%s\n' "${rendered_apps}" | grep -cE '^    beluga\.internal/app-role: root$' || true)"
  if [[ "${root_count}" != "1" ]]; then
    log_error "Expected exactly one root-labeled Application in ${APP_OF_APPS}, found ${root_count}"
    exit 1
  fi
  # D-PROF-4: root apply failure must stop bootstrap; the file branch retains its legacy behavior.
  printf '%s\n' "${rendered_apps}" | kubectl apply -l beluga.internal/app-role=root -f - || {
    log_error "Unable to apply root-labeled Application from ${APP_OF_APPS}"
    exit 1
  }
elif [[ -f "${APP_OF_APPS}" ]]; then
  kubectl apply -f "${APP_OF_APPS}" || true
else
  log_error "BELUGA_APP_OF_APPS must name an existing file or directory: ${APP_OF_APPS}"
  exit 1
fi

# D-SSO-4: configure ArgoCD OIDC SSO and SSO credentials against Keycloak (at the end of full bootstrap)
sync_sso_and_argocd_oidc

if (( ${#BOOTSTRAP_FAILURES[@]} > 0 )); then
  log_error "Bootstrap applied its manifests, but ${#BOOTSTRAP_FAILURES[@]} readiness check(s) failed:"
  for failure in "${BOOTSTRAP_FAILURES[@]}"; do
    log_error "  - ${failure}"
  done
  log_error "The platform is NOT verified ready. Fix the cause, then re-run 'make up' or sync the ArgoCD Application to re-run its hooks."
  exit 1
fi

log_success "GitOps applications and data platform stack applied successfully."
log_info "To retrieve any credential from Secret 'beluga-credentials':"
log_info "  kubectl -n platform-system get secret beluga-credentials -o jsonpath='{.data.<key>}' | base64 -d"
