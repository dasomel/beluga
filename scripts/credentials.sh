#!/usr/bin/env bash
# Beluga 자격증명 조회 (D15, 이슈 #3) — 비밀값은 요청할 때만 출력한다.
#
# 사용법: bash scripts/credentials.sh --help
# 값은 전부 K8s Secret에서 실시간 조회한다 — 리포에는 실값이 없다(D15).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BELUGA_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/common/logging.sh"

# 이름은 beluga-credentials의 키 이름이다(argocd-admin-password만 별도 Secret).
NAMES=(pg-password keycloak-admin-password superset-admin-password apisix-admin-key
  argocd-admin-password user-password-admin user-password-engineer user-password-analyst)

usage() {
  cat <<EOF
사용법:
  bash scripts/credentials.sh                 # 이름·계정·저장 위치만 출력 (비밀값 없음)
  bash scripts/credentials.sh --show <name>   # 하나만: stdout에는 값만 출력
  bash scripts/credentials.sh --show-all      # 전체 요약 (비밀값 포함)
  bash scripts/credentials.sh --raw           # key=value 형태 (비밀값 포함, 스크립트/파이프용)
  bash scripts/credentials.sh --help

종료 코드: 0 정상, 1 필요한 Secret/키를 읽지 못함(이름은 stderr), 2 사용법 오류.

<name>: ${NAMES[*]}
EOF
}

usage_error() {
  log_error "$1"
  usage >&2
  exit 2
}

MODE=list
SHOW_NAME=""
if [[ $# -gt 0 ]]; then
  case "$1" in
    -h | --help | --raw | --show-all)
      [[ $# -eq 1 ]] || usage_error "$1 은(는) 인자를 받지 않는다 (추가 인자 $(($# - 1))개)."
      case "$1" in
        --raw) MODE=raw ;;
        --show-all) MODE=all ;;
        *)
          usage
          exit 0
          ;;
      esac
      ;;
    --show)
      [[ $# -eq 2 ]] || usage_error "--show 는 <name> 하나가 필요하다 (받은 인자 $(($# - 1))개)."
      for n in "${NAMES[@]}"; do
        if [[ "$2" == "$n" ]]; then SHOW_NAME="$n"; fi
      done
      [[ -n "${SHOW_NAME}" ]] || usage_error "알 수 없는 자격증명 이름: '$2'"
      MODE=show
      ;;
    *) usage_error "알 수 없는 옵션: '$1'" ;;
  esac
fi

# --show의 stdout은 값 하나, --raw의 stdout은 key=value 줄뿐이어야 하므로 env.sh의 안내 로그를 stderr로 보낸다.
if [[ ${MODE} == show || ${MODE} == raw ]]; then
  # shellcheck source=/dev/null
  source "${SCRIPT_DIR}/common/env.sh" >&2
else
  # shellcheck source=/dev/null
  source "${SCRIPT_DIR}/common/env.sh"
fi

export KUBECONFIG="${KUBECONFIG:-${BELUGA_ROOT}/.kube/config}"
[[ -f "${KUBECONFIG}" ]] || { log_error "kubeconfig가 없다. 먼저 실행: bash scripts/kubeconfig.sh"; exit 1; }
kubectl get ns platform-system >/dev/null 2>&1 || { log_error "클러스터에 접속할 수 없다. bash scripts/kubeconfig.sh 로 확인."; exit 1; }

D="${BASE_DOMAIN:-local.beluga.internal}"

# 이름 -> 저장 위치(NS, SECRET, KEY)와 계정(ACCOUNT)
locate() {
  NS=platform-system SECRET=beluga-credentials KEY="$1"
  case "$1" in
    pg-password) ACCOUNT="beluga_admin" ;;
    keycloak-admin-password) ACCOUNT="admin" ;;
    superset-admin-password) ACCOUNT="superset-admin" ;;
    apisix-admin-key) ACCOUNT="-" ;;
    argocd-admin-password) NS=argocd SECRET=argocd-initial-admin-secret KEY=password ACCOUNT="admin" ;;
    user-password-admin) ACCOUNT="beluga-admin, admin" ;;
    user-password-engineer) ACCOUNT="beluga-engineer" ;;
    user-password-analyst) ACCOUNT="beluga-analyst" ;;
  esac
}

# 값을 읽지 않고 Secret 존재만 확인한다: -o 없는 get은 서버가 표(이름·타입·개수)만 돌려준다.
secret_state() {
  local out
  if ! out="$(kubectl -n "$1" get secret "$2" --ignore-not-found 2>/dev/null)"; then
    echo UNREADABLE
  elif [[ -n "${out}" ]]; then
    echo present
  else
    echo MISSING
  fi
}

# Secret 자체를 읽을 수 없는 이유. 값도 kubectl 출력도 싣지 않는다. 인자: ns secret state [key]
secret_error() {
  local cause
  if [[ $3 == MISSING ]]; then
    case "$1/$2" in
      argocd/argocd-initial-admin-secret) cause="초기 비밀번호 변경 후 삭제했거나 ArgoCD가 설치되지 않았다" ;;
      *) cause="bash scripts/gitops/01-argocd-bootstrap.sh 가 만들기 전이거나 다른 클러스터다" ;;
    esac
  else
    cause="RBAC 거부 또는 API 서버 오류. 확인: kubectl -n $1 get secret $2"
  fi
  log_error "Secret $1/$2${4:+/$4}: expected present, actual $3 (${cause})."
}

# stdout에 값 하나. 실패하면 이유를 stderr에 적고 1. 인자: (locate가 채운) NS SECRET KEY, Secret 상태
read_value() {
  local v
  if [[ $1 != present ]]; then
    secret_error "${NS}" "${SECRET}" "$1" "${KEY}"
    return 1
  fi
  if ! v="$(kubectl -n "${NS}" get secret "${SECRET}" -o jsonpath="{.data.${KEY}}" 2>/dev/null | base64 -d)"; then
    secret_error "${NS}" "${SECRET}" UNREADABLE "${KEY}"
    return 1
  fi
  if [[ -z "${v}" ]]; then
    log_error "Secret ${NS}/${SECRET}/${KEY}: expected a value, actual key missing or empty."
    return 1
  fi
  printf '%s' "${v}"
}

reveal_notice() {
  log_warn "비밀값을 출력한다 ($1). 터미널 스크롤백·로그에 남지 않게 주의." >&2
}

if [[ ${MODE} == list ]]; then
  platform_state="$(secret_state platform-system beluga-credentials)"
  argocd_state="$(secret_state argocd argocd-initial-admin-secret)"
  cat <<EOF

Beluga 자격증명 (D15) — 비밀값은 출력하지 않는다.

[웹 UI]  https://<서브도메인>.${D}
  superset · airflow · sso · argocd · metadata · trino · flink · filer · catalog · s3
  예: https://airflow.${D} (Keycloak SSO 로그인)

EOF
  printf '  %-24s %-20s %-60s %s\n' NAME ACCOUNT NAMESPACE/SECRET/KEY SECRET
  for n in "${NAMES[@]}"; do
    locate "$n"
    state="${platform_state}"
    [[ ${NS} == argocd ]] && state="${argocd_state}"
    printf '  %-24s %-20s %-60s %s\n' "$n" "${ACCOUNT}" "${NS}/${SECRET}/${KEY}" "${state}"
  done
  cat <<EOF

  하나 보기: bash scripts/credentials.sh --show <name>
  전체 보기: bash scripts/credentials.sh --show-all   (key=value: --raw)
  SECRET 열은 Secret 존재 여부이며 키의 존재는 확인하지 않는다.

EOF
  # ArgoCD 초기 Secret은 비밀번호 변경 후 지우는 것이 권장이라 없어도 실패가 아니다. 읽지 못한 것은 실패다.
  failed=0
  if [[ ${platform_state} != present ]]; then
    secret_error platform-system beluga-credentials "${platform_state}"
    failed=1
  fi
  if [[ ${argocd_state} == UNREADABLE ]]; then
    secret_error argocd argocd-initial-admin-secret "${argocd_state}"
    failed=1
  fi
  exit "${failed}"
fi

if [[ ${MODE} == show ]]; then
  locate "${SHOW_NAME}"
  value="$(read_value "$(secret_state "${NS}" "${SECRET}")")" || exit 1
  reveal_notice "--show ${SHOW_NAME}"
  printf '%s\n' "${value}"
  exit 0
fi

# --raw/--show-all: platform Secret이 없거나 못 읽으면 아무것도 출력하지 않고 끝낸다. 그 밖의 누락은
# 읽은 값은 출력하되 1로 끝낸다. 지워진 ArgoCD 초기 Secret만 정상(빈 값)이다.
platform_state="$(secret_state platform-system beluga-credentials)"
if [[ ${platform_state} != present ]]; then
  secret_error platform-system beluga-credentials "${platform_state}"
  exit 1
fi
argocd_state="$(secret_state argocd argocd-initial-admin-secret)"

# NAMES와 같은 순서. --raw의 변수 이름이다.
RAW_VARS=(PG_PASSWORD KEYCLOAK_ADMIN_PASSWORD SUPERSET_ADMIN_PASSWORD APISIX_ADMIN_KEY ARGOCD_ADMIN_PASSWORD
  KEYCLOAK_USER_ADMIN_PASSWORD KEYCLOAK_USER_ENGINEER_PASSWORD KEYCLOAK_USER_ANALYST_PASSWORD)
VALUES=()
READ=()
failed=0
for i in "${!NAMES[@]}"; do
  locate "${NAMES[$i]}"
  VALUES[i]="" READ[i]=1
  state="${platform_state}"
  if [[ ${NS} == argocd ]]; then
    state="${argocd_state}"
    if [[ ${state} == MISSING ]]; then
      log_warn "Secret ${NS}/${SECRET}: 없음 (초기 비밀번호 변경 후 삭제했으면 정상). 값은 비워 둔다." >&2
      continue
    fi
  fi
  VALUES[i]="$(read_value "${state}")" || { READ[i]=0 failed=1; }
done

if [[ ${MODE} == raw ]]; then reveal_notice --raw; else reveal_notice --show-all; fi

if [[ ${MODE} == raw ]]; then
  # 읽지 못한 값은 줄째 뺀다. 빈 KEY= 줄은 파이프 쪽에서 빈 비밀번호로 쓰일 수 있다.
  for i in "${!NAMES[@]}"; do
    if [[ ${READ[$i]} == 1 ]]; then printf '%s=%s\n' "${RAW_VARS[$i]}" "${VALUES[$i]}"; fi
  done
  exit "${failed}"
fi

PG_PASS="${VALUES[0]:-<미조회>}"
KC_PASS="${VALUES[1]:-<미조회>}"
SUPERSET_PASS="${VALUES[2]:-<미조회>}"
APISIX_KEY="${VALUES[3]:-<미조회>}"
ARGOCD_PASS="${VALUES[4]:-<미조회>}"
USER_PASS_ADMIN="${VALUES[5]:-<미조회>}"
USER_PASS_ENGINEER="${VALUES[6]:-<미조회>}"
USER_PASS_ANALYST="${VALUES[7]:-<미조회>}"

cat <<EOF

==========================================================
 Beluga 자격증명 (D15 — 부트스트랩 시 랜덤 생성)
==========================================================

[웹 UI]  https://<서브도메인>.${D} (통합 HTTPS 443, HTTP 80은 301 리다이렉트)

  서비스        URL                              계정 / 비밀번호
  ------------  -------------------------------  -----------------------------
  Superset      https://superset.${D}  Keycloak SSO / 로컬 API: superset-admin / ${SUPERSET_PASS}
  Airflow       https://airflow.${D}   Keycloak SSO (app-oidc, FAB)
  Keycloak      https://sso.${D}       admin / ${KC_PASS}
  ArgoCD        https://argocd.${D}    admin / ${ARGOCD_PASS}
  OpenMetadata  https://metadata.${D}  admin (custom-oidc)
  Trino         https://trino.${D}     Keycloak OAuth2 (+ LDAP basic for services)
  Flink         https://flink.${D}     Keycloak SSO (gateway-oidc)
  Filer         https://filer.${D}     Keycloak SSO (gateway-oidc)
  Lakekeeper    https://catalog.${D}   UI: Keycloak SSO (gateway-oidc) / REST: Keycloak bearer 토큰 (자체 검증)
  SeaweedFS S3  https://s3.${D}        서비스별 Kubernetes Secret

[SSO 사용자]  realm 'beluga' (Keycloak SSO)
  계정             비밀번호                      그룹 / 역할
  ---------------  ----------------------------  -----------------------------
  beluga-admin     ${USER_PASS_ADMIN}              admin (Superset Admin 등)
  beluga-engineer  ${USER_PASS_ENGINEER}              engineer (Superset Alpha 등)
  beluga-analyst   ${USER_PASS_ANALYST}              analyst (Superset Gamma 등)

[데이터베이스]  CNPG postgres-main (database)
  사용자: beluga_admin
  비밀번호: ${PG_PASS}
  DB: shop, beluga_meta, lakekeeper, keycloak, openmetadata

[내부용]  APISIX admin key: ${APISIX_KEY}

원본 Secret 직접 조회:
  kubectl -n platform-system get secret beluga-credentials -o jsonpath='{.data.<key>}' | base64 -d
  (키: pg-password, keycloak-admin-password, superset-secret-key,
        superset-admin-password, apisix-admin-key, client-secret-<앱>,
        user-password-admin, user-password-engineer, user-password-analyst)
==========================================================

EOF
exit "${failed}"
