#!/usr/bin/env bash
# Beluga E2E Test 20: Gateway SSO 및 OIDC 통합 라이브 검증 (D-SSO)
#
# 1) Gateway OIDC 보호 엔드포인트 완주 및 미인증 차단 (302 Redirect to Keycloak):
#    - Flink Dashboard: https://flink.local.beluga.internal/
#    - SeaweedFS Filer: https://filer.local.beluga.internal/
#    - Lakekeeper Catalog UI: https://catalog.local.beluga.internal/ui
#    Keycloak 로그인 완료 및 콜백 토큰 교환 완주(200 OK) 확인, 쿠키 없는 재요청 시 302 리다이렉트 확인.
#    위 세 경로의 인가 리다이렉트에 PKCE code_challenge(S256)가 있는지 확인(이슈 #9).
#    code_challenge 없는 apisix-gateway 인가 요청은 Keycloak이 로그인 폼 없이 거부해야 한다(이슈 #9).
# 2) Iceberg REST / Management / Health API 경로 SSO 바이패스:
#    - Lakekeeper Health: https://catalog.local.beluga.internal/health -> 200 OK (인증 없이 접근 허용).
# 3) allowedGroups(D-MSSO-14) 그룹 게이트 — gitops/values/sso.yaml의 flink/filer allowedGroups=[admins, engineers]:
#    - flink: beluga-admin 200(위 로그인 완주), beluga-engineer 200, beluga-analyst 403(본문 "Forbidden: group not allowed")
#    - filer: beluga-engineer 200, beluga-analyst 403
#    비밀번호는 Secret iam/keycloak-user-passwords의 engineer/analyst 키에서 0600 임시파일로 읽는다(출력 금지).
# 4) ArgoCD OIDC 로그인 완주 및 구성 확인:
#    - ArgoCD Settings API: https://argocd.local.beluga.internal/api/v1/settings (oidcConfig 선언)
#    - /auth/login -> Keycloak -> /auth/callback 토큰 교환 -> userinfo(loggedIn=true, groups=[admins]) 및 applications 200 OK.
# 6) 게이트웨이 액세스 로그(이슈 #9): 경로 표식은 남고 쿼리 표식은 남지 않으며 request id로 끝난다 (라이브 전용).
# 5) 게이트웨이 TLS 인증서 체인은 Beluga internal-ca로 검증 (--cacert 필수, -k 금지).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

export KUBECONFIG="${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}"
BASE_DOMAIN="${BASE_DOMAIN:-local.beluga.internal}"
GATEWAY_IP="${BELUGA_GATEWAY_IP:-127.0.0.1}"

# Preflight check for rollout order (Item 6):
# APISIX Deployment requires apisix-oidc-credential and internal CA; verify presence before testing.
if ! kubectl get secret apisix-oidc-credential -n platform-system >/dev/null 2>&1; then
  log_error "Preflight check failed: Secret 'apisix-oidc-credential' not found in namespace platform-system."
  log_error "Required rollout order: run 'scripts/gitops/01-argocd-bootstrap.sh --argocd-oidc-only' BEFORE syncing gateway SSO."
  exit 1
fi

# Reuse test 22 helpers (CA, credentials, run_curl, login verification)
# shellcheck source=tests/22-sso-login-e2e.sh
source "${SCRIPT_DIR}/22-sso-login-e2e.sh"

log_info "=========================================================="
log_info " [TEST 20] Gateway SSO (D-SSO) 라이브 검증 시작..."
log_info " Base domain: ${BASE_DOMAIN}"
log_info " Gateway IP:  ${GATEWAY_IP}"
log_info "=========================================================="

# 1. Gateway OIDC 차단 및 Keycloak 리다이렉트 / 로그인 완주 검증
log_info "1/4: Gateway OIDC 보호 엔드포인트 로그인 완주 및 미인증 차단 검증..."
verify_apisix_oidc_login "flink" "flink.${BASE_DOMAIN}" "/" "/config" '("flink-version"|"features"|"taskmanagers")'
verify_apisix_oidc_login "filer" "filer.${BASE_DOMAIN}" "/" "/" 'SeaweedFS'
verify_apisix_oidc_login "catalog-ui" "catalog.${BASE_DOMAIN}" "/ui/" "/ui/" '(<!DOCTYPE html>|<html|Lakekeeper)'

# 1-1. 인가 요청의 PKCE 확인 (이슈 #9): 게이트웨이 302의 Location에 code_challenge(S256, 43자)가 있어야 한다.
# Location에는 state가 들어 있으므로 출력하지 않는다.
verify_pkce_redirect() {
  local name="$1" host="$2" path="$3" headers code location
  headers="$(run_curl "${host}" -o /dev/null -D - "https://${host}${path}" 2>/dev/null || true)"
  code="$(awk '/^HTTP\/[0-9.]+ / {print $2}' <<<"${headers}" | tail -n1)"
  location="$(awk 'tolower($1)=="location:" {print $2}' <<<"${headers}" | tr -d '\r' | tail -n1)"
  if [[ "${code}" != "302" || "${location}" != *"/protocol/openid-connect/auth?"* ]]; then
    fail "[${name}] 인가 리다이렉트를 받지 못함 (HTTP ${code:-없음})"
  elif ! grep -Eq '[?&]code_challenge_method=S256(&|$)' <<<"${location}"; then
    fail "[${name}] 인가 리다이렉트에 code_challenge_method=S256 없음"
  elif ! grep -Eq '[?&]code_challenge=[A-Za-z0-9_-]{43}(&|$)' <<<"${location}"; then
    fail "[${name}] 인가 리다이렉트에 43자 code_challenge 없음"
  else
    log_success "[${name}] 인가 리다이렉트 PKCE(S256) 확인"
  fi
}
verify_pkce_redirect "flink" "flink.${BASE_DOMAIN}" "/"
verify_pkce_redirect "filer" "filer.${BASE_DOMAIN}" "/"
verify_pkce_redirect "catalog-ui" "catalog.${BASE_DOMAIN}" "/ui/"

# 1-2. Keycloak의 PKCE 강제 (이슈 #9): code_challenge 없는 apisix-gateway 인가 요청은 로그인 폼 없이
# 등록된 콜백으로 invalid_request(code_challenge 누락)를 돌려야 한다. 다른 원인의 400은 통과시키지 않는다.
verify_gateway_client_requires_pkce() {
  local sso_host="sso.${BASE_DOMAIN}" redirect_uri="https://flink.${BASE_DOMAIN}/.apisix/redirect"
  local headers code location
  headers="$(run_curl "${sso_host}" -o /dev/null -D - "https://${sso_host}/realms/beluga/protocol/openid-connect/auth?client_id=apisix-gateway&response_type=code&scope=openid&state=pkce-check&redirect_uri=https%3A%2F%2Fflink.${BASE_DOMAIN}%2F.apisix%2Fredirect" 2>/dev/null || true)"
  code="$(awk '/^HTTP\/[0-9.]+ / {print $2}' <<<"${headers}" | tail -n1)"
  location="$(awk 'tolower($1)=="location:" {print $2}' <<<"${headers}" | tr -d '\r' | tail -n1)"
  if [[ "${code}" == "302" && "${location}" == "${redirect_uri}?"* ]] \
    && grep -Eq '[?&]error=invalid_request(&|$)' <<<"${location}" \
    && grep -Eq '[?&]error_description=[^&]*code_challenge' <<<"${location}"; then
    log_success "[apisix-gateway] code_challenge 없는 authorize 요청 거부 확인 (Keycloak PKCE 강제)"
  else
    fail "[apisix-gateway] code_challenge 없는 authorize 요청이 거부되지 않음 (HTTP ${code:-없음}, Location: ${location%%\?*})"
  fi
}
verify_gateway_client_requires_pkce

# 2. Iceberg REST / Catalog API 바이패스 검증
log_info "2/4: Catalog API (/health) SSO 바이패스 및 200 OK 검증..."
CATALOG_HOST="catalog.${BASE_DOMAIN}"
CATALOG_HEALTH_URL="https://${CATALOG_HOST}/health"

health_status="$(run_curl "${CATALOG_HOST}" -o /dev/null -w "%{http_code}" "${CATALOG_HEALTH_URL}" 2>&1 || true)"
if [ "${health_status}" == "200" ]; then
  log_success "Catalog /health 엔드포인트 200 OK 응답 확인 (SSO 바이패스 정상)."
else
  fail "Catalog /health 엔드포인트가 HTTP 200이 아닌 ${health_status} 반환"
fi

# 3. allowedGroups 그룹 게이트 (D-MSSO-14): 로그인은 성공하지만 그룹이 허용 목록 밖이면 게이트웨이가 403
# verify_group_gate <이름> <호스트> <경로> <사용자> <Secret 키> <기대 HTTP 코드> [forge]
# forge=forge면 로그인 세션 쿠키에 위조 'X-Userinfo'(groups=[admins])를 붙여 요청한다 — openid-connect가
# rewrite 단계에서 클라이언트 헤더를 지우므로 여전히 403이어야 한다(D-MSSO-14 라이브 증거).
verify_group_gate() {
  local name="$1" host="$2" path="$3" user="$4" key="$5" want="$6" forge="${7:-}"
  local jar="${TMP_DIR}/${name}_${user}${forge:+_forge}_cookies.txt" pass_file="${TMP_DIR}/${user}.pass"
  rm -f "${jar}"

  local pw
  pw="$(kubectl get secret -n iam keycloak-user-passwords -o jsonpath="{.data.${key}}" | base64 -d || true)"
  if [[ -z "${pw}" ]]; then
    fail "[${name}] Secret keycloak-user-passwords 키 '${key}' 비밀번호 조회 실패"
    return 1
  fi
  printf '%s' "${pw}" > "${pass_file}"
  chmod 600 "${pass_file}"

  local login_html action
  login_html="$(run_curl "${host}" -c "${jar}" -b "${jar}" -L "https://${host}${path}" 2>&1 || true)"
  action="$(extract_login_action "${login_html}")"
  if [[ -z "${action}" ]]; then
    fail "[${name}/${user}] Keycloak 로그인 폼 action URL 추출 실패"
    return 1
  fi
  run_curl "${host}" -c "${jar}" -b "${jar}" \
    -d "username=${user}" --data-urlencode "password@${pass_file}" -d "credentialId=" \
    -L "${action}" >/dev/null 2>&1 || true

  local body_file="${TMP_DIR}/${name}_${user}${forge:+_forge}.body" code
  local forge_args=()
  if [[ -n "${forge}" ]]; then
    forge_args=(-H "X-Userinfo: $(printf '%s' '{"groups":["admins"],"preferred_username":"beluga-admin"}' | base64 | tr -d '\n')")
  fi
  code="$(run_curl "${host}" -c "${jar}" -b "${jar}" -L ${forge_args[@]+"${forge_args[@]}"} -o "${body_file}" -w "%{http_code}" "https://${host}${path}" 2>&1 || true)"
  if [[ "${code}" != "${want}" ]]; then
    fail "[${name}/${user}] 그룹 게이트: HTTP ${code} (기대 ${want})"
    return 1
  fi
  if [[ "${want}" == "403" ]] && ! grep -q 'Forbidden: group not allowed' "${body_file}"; then
    fail "[${name}/${user}] 403 응답 본문에 'Forbidden: group not allowed' 없음 (게이트웨이가 아닌 다른 계층의 403 가능)"
    return 1
  fi
  log_success "[${name}/${user}${forge:+/위조 X-Userinfo}] 그룹 게이트 HTTP ${code} 확인"
}

log_info "3/4: allowedGroups 그룹 게이트(admins, engineers 허용 / analysts 차단) 검증..."
verify_group_gate "flink" "flink.${BASE_DOMAIN}" "/config" "beluga-engineer" "engineer" "200"
verify_group_gate "flink" "flink.${BASE_DOMAIN}" "/config" "beluga-analyst" "analyst" "403"
verify_group_gate "filer" "filer.${BASE_DOMAIN}" "/" "beluga-engineer" "engineer" "200"
verify_group_gate "filer" "filer.${BASE_DOMAIN}" "/" "beluga-analyst" "analyst" "403"
# 위조 X-Userinfo 음성 케이스: analyst 세션 + 'admins' 위조 헤더 -> 그래도 403
verify_group_gate "flink" "flink.${BASE_DOMAIN}" "/config" "beluga-analyst" "analyst" "403" forge
verify_group_gate "filer" "filer.${BASE_DOMAIN}" "/" "beluga-analyst" "analyst" "403" forge

# 4. ArgoCD OIDC 로그인 완주 확인
log_info "4/4: ArgoCD OIDC 로그인 완주 확인..."
verify_argocd_oidc_login "argocd.${BASE_DOMAIN}"

# 5. 게이트웨이 액세스 로그에 쿼리 문자열이 남지 않는지 확인 (이슈 #9, 라이브 전용)
log_info "액세스 로그 쿼리 문자열 비기록 확인..."
LOG_MARK="aclog-$$-$(date +%s)"
run_curl "${CATALOG_HOST}" -o /dev/null "${CATALOG_HEALTH_URL}/path-${LOG_MARK}?code=query-${LOG_MARK}" || fail "표식 요청 전송 실패"
access_lines=""
for _ in $(seq 1 10); do
  # nginx 로그 버퍼 flush=3초. 액세스 로그 줄만 고른다(오류 로그의 'request: "..."'는 쿼리를 포함할 수 있음: 알려진 한계).
  gateway_log="$(kubectl -n platform-system logs deploy/apisix -c apisix --since=5m 2>/dev/null || true)"
  access_lines="$(grep -F "${LOG_MARK}" <<<"${gateway_log}" | grep -E '^[^ ]+ - [^[]* \[' || true)"
  [[ -n "${access_lines}" ]] && break
  sleep 2
done
if ! grep -Eq "\"GET /health/path-${LOG_MARK} HTTP/[0-9.]+\" .* [0-9a-f]{32}$" <<<"${access_lines}"; then
  fail "액세스 로그에 경로 표식과 request id가 있는 줄이 없음"
elif grep -qF "query-${LOG_MARK}" <<<"${access_lines}"; then
  fail "액세스 로그에 쿼리 문자열 표식이 남음"
else
  log_success "액세스 로그: 경로만 기록, 쿼리 문자열 비기록 확인."
fi

if [ "${FAILED}" -ne 0 ]; then
  log_error "[TEST 20] Gateway SSO 라이브 검증 실패."
  exit 1
fi

log_success "[TEST 20] Gateway SSO 라이브 검증 전체 통과."
