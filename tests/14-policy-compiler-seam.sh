#!/usr/bin/env bash
# Beluga Static Preflight 14: 정책 컴파일러 Seam 드리프트 정적 검증
#
# MDP Seam 계약(AGENTS.md):
#   beluga/policies/ 선언(catalog, groups, resources, roles)과
#   manager/의 정책 컴파일러(policyctl)가 상호 호환되어야 하며,
#   컴파일 산출물(trino.rego, keycloak.json)이 GitOps 배포 상태와 일치해야 한다.
#
# 클러스터 없이 다음을 정적 검증한다:
#   1) beluga/policies/ YAML 문법 및 필수 선언 파일 존재 확인
#   2) gitops/charts/beluga-platform/files/opa/trino.rego 존재 및 생성 헤더 확인
#   3) manager/ policyctl 컴파일러가 존재할 경우:
#      - policies/를 컴파일하여 생성된 trino.rego가 배포된 파일과 0 diff인지 확인
#      - keycloak.json의 realmRoles/groups가 선언과 정확히 일치하는지 확인
#      - 컴파일된 roles.sql과 db-roles.sql의 Generated Body가 바이트 단위로 일치하는지,
#        그리고 body가 기본 거부 원칙을 깨는 REVOKE/ALTER DEFAULT PRIVILEGES를 만들지 않는지 확인
#      - db-roles.sql의 hand-maintained prelude/epilogue가 ADR-0013 고정 문장(E1 부트스트랩
#        배선, E2 레거시 정리)과만 같은지 확인 (컴파일러가 낼 수 있는 문장의 수기 재유입 금지)
#   4) 자가 검증: trino.rego / db-roles.sql Generated Body에 변조가 발생했을 때
#      감지기가 실제로 실패하는지 확인
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"

log_info "[TEST 14] Beluga ↔ Beluga-Manager 정책 컴파일러 Seam 검증..."

POLICIES_DIR="${REPO_ROOT}/policies"
DEPLOYED_REGO="${REPO_ROOT}/gitops/charts/beluga-platform/files/opa/trino.rego"
# D-MONO-2: the policy compiler now lives in this repo (manager/), so the default is
# ${REPO_ROOT}/manager and compiler and committed artifacts change atomically in one PR.
# BELUGA_MANAGER_DIR still overrides it (e.g. to test against another compiler checkout).
MANAGER_DIR="${BELUGA_MANAGER_DIR:-${REPO_ROOT}/manager}"
LDAP_MANIFEST="${REPO_ROOT}/gitops/charts/beluga-platform/templates/openldap.yaml"
DB_ROLES_SQL="${REPO_ROOT}/gitops/charts/beluga-data/files/db-roles.sql"
# D107 (issue #107): without this, a missing manager/ directory or npm silently downgrades
# test 3/4 to a log_warn and the step still passes ("false-green") — CI used to have no
# compiler checkout, so the live policyctl recompile diff never actually ran. CI=true (set
# automatically by GitHub Actions) or an explicit REQUIRE_POLICY_SEAM_LIVE=1 makes that skip
# fail-closed instead. Local runs outside CI are unaffected.
REQUIRE_POLICY_SEAM_LIVE="${REQUIRE_POLICY_SEAM_LIVE:-}"
if [[ "${CI:-}" == "true" ]]; then
  REQUIRE_POLICY_SEAM_LIVE="1"
fi

# 정책/컴파일러/LDAP의 그룹 이름은 단일 원천이어야 한다. OpenLDAP는 이미지 초기 시드와
# 재배포 시 수렴시키는 init Job이라는 두 실제 CN 소스를 가지므로 둘 다 읽는다.
verify_keycloak_group_seam() {
  local keycloak_spec="$1"

  python3 - "${keycloak_spec}" "${POLICIES_DIR}/groups.yaml" "${POLICIES_DIR}/roles.yaml" "${LDAP_MANIFEST}" <<'PY'
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml


GROUP_DN = re.compile(r"^cn=([^,]+),ou=groups,dc=beluga,dc=internal$", re.IGNORECASE)
INIT_GROUP = re.compile(
    r'''add_if_missing\s+"cn=([^,"]+),ou=groups,\$BASE_DN"\s+"dn:\s*cn=([^,]+),ou=groups,\$BASE_DN
\s*objectClass:\s*groupOfNames
\s*cn:\s*([^\s"]+)''',
    re.IGNORECASE,
)


def group_cns_from_seed_ldif(manifest):
    # D-HOOK-5: named template 도입 뒤에도 시드와 init Job 양쪽 CN을 실제 출력에서 검사한다.
    # 비용: 기존 validate 의존성인 Helm으로 오프라인 렌더 1회. 탈출구: 공용 렌더 fixture 도입 시 공유.
    chart = Path(manifest).parent.parent
    rendered = subprocess.run(
        ["helm", "template", str(chart), "--show-only", "templates/openldap.yaml"],
        check=True, capture_output=True, text=True,
        env={**os.environ, "KUBECONFIG": os.devnull},
    )
    documents = list(yaml.safe_load_all(rendered.stdout))
    config_maps = [
        document for document in documents
        if document and document.get("kind") == "ConfigMap"
        and document.get("metadata", {}).get("name") == "openldap-seed-ldifs"
    ]
    if len(config_maps) != 1:
        raise ValueError("expected exactly one openldap-seed-ldifs ConfigMap")

    groups = set()
    for ldif in config_maps[0].get("data", {}).values():
        for entry in re.split(r"\n\s*\n", ldif.strip()):
            attributes = {}
            for line in entry.splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    attributes.setdefault(key.lower(), []).append(value.strip())
            dn = attributes.get("dn", [None])[0]
            match = GROUP_DN.fullmatch(dn or "")
            if match and "groupofnames" in {value.lower() for value in attributes.get("objectclass", [])}:
                cn = match.group(1)
                if attributes.get("cn") != [cn]:
                    raise ValueError(f"seed LDIF group CN does not match DN: {dn}")
                groups.add(cn)
    if not groups:
        raise ValueError("no groupOfNames CNs found in openldap seed LDIF")
    return groups, documents


def group_cns_from_init_job(documents):
    jobs = [
        document for document in documents
        if document and document.get("kind") == "Job"
        and document.get("metadata", {}).get("name") == "openldap-init"
    ]
    if len(jobs) != 1:
        raise ValueError("expected exactly one openldap-init Job")
    containers = jobs[0]["spec"]["template"]["spec"]["containers"]
    container = next((item for item in containers if item.get("name") == "openldap-init"), None)
    if container is None:
        raise ValueError("openldap-init container not found")
    command = container.get("command", [])
    scripts = [command[index + 1] for index, value in enumerate(command[:-1]) if value == "-c"]
    if len(scripts) != 1:
        raise ValueError("openldap-init must contain exactly one shell script")

    groups = set()
    for dn_cn, ldif_dn_cn, attribute_cn in INIT_GROUP.findall(scripts[0]):
        if len({dn_cn, ldif_dn_cn, attribute_cn}) != 1:
            raise ValueError(f"init Job group CN does not match DN: {dn_cn}, {ldif_dn_cn}, {attribute_cn}")
        groups.add(dn_cn)
    if not groups:
        raise ValueError("no groupOfNames CNs found in openldap-init Job")
    return groups


def named_role_assignments(groups, role_key, source_name):
    assignments = {}
    for group in groups:
        name = group.get("name")
        roles = group.get(role_key)
        if not isinstance(name, str) or not name:
            raise ValueError(f"{source_name} group has invalid name: {name!r}")
        if not isinstance(roles, list) or not all(isinstance(role, str) and role for role in roles):
            raise ValueError(f"{source_name} group {name} has invalid {role_key}")
        if name in assignments:
            raise ValueError(f"{source_name} has duplicate group: {name}")
        if len(roles) != len(set(roles)):
            raise ValueError(f"{source_name} group {name} has duplicate {role_key}")
        assignments[name] = sorted(roles)
    return assignments


def named_roles(roles, source_name):
    names = set()
    for role in roles:
        name = role.get("name")
        if not isinstance(name, str) or not name:
            raise ValueError(f"{source_name} role has invalid name: {name!r}")
        if name in names:
            raise ValueError(f"{source_name} has duplicate role: {name}")
        names.add(name)
    return names


def assert_same_names(expected, actual, source_name):
    if expected != actual:
        missing = sorted(expected - actual)
        unexpected = sorted(actual - expected)
        raise ValueError(f"{source_name} group CN drift (missing={missing}, unexpected={unexpected})")


try:
    with open(sys.argv[1], encoding="utf-8") as source:
        compiled = json.load(source)
    with open(sys.argv[2], encoding="utf-8") as source:
        policy = yaml.safe_load(source)
    with open(sys.argv[3], encoding="utf-8") as source:
        role_policy = yaml.safe_load(source)
    policy_groups = named_role_assignments(policy.get("groups", []), "roles", "policy declaration")
    compiled_groups = named_role_assignments(compiled.get("groups", []), "realmRoles", "compiled Keycloak")
    policy_role_names = named_roles(role_policy.get("roles", []), "policy declaration")
    compiled_role_names = named_roles(compiled.get("realmRoles", []), "compiled Keycloak")
    seed_groups, ldap_documents = group_cns_from_seed_ldif(sys.argv[4])
    init_groups = group_cns_from_init_job(ldap_documents)

    expected_names = set(policy_groups)
    assert_same_names(expected_names, set(compiled_groups), "compiled Keycloak")
    assert_same_names(expected_names, seed_groups, "OpenLDAP seed LDIF")
    assert_same_names(expected_names, init_groups, "OpenLDAP init Job")
    assert_same_names(policy_role_names, compiled_role_names, "compiled Keycloak realmRoles")
    unknown_group_roles = {
        name: sorted(set(roles) - compiled_role_names)
        for name, roles in compiled_groups.items()
        if set(roles) - compiled_role_names
    }
    if unknown_group_roles:
        raise ValueError(f"Keycloak groups reference undeclared realmRoles: {unknown_group_roles}")
    if policy_groups != compiled_groups:
        differences = {
            name: {"policy": policy_groups.get(name), "compiled": compiled_groups.get(name)}
            for name in sorted(set(policy_groups) | set(compiled_groups))
            if policy_groups.get(name) != compiled_groups.get(name)
        }
        raise ValueError(f"Keycloak group realmRoles drift: {differences}")
except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError, SyntaxError, subprocess.CalledProcessError) as error:
    print(f"Cannot verify Keycloak policy/OpenLDAP group seam: {error}", file=sys.stderr)
    sys.exit(1)
PY
}

# PostgreSQL: Generated Body(정책 롤, D20 LOGIN 계정·멤버십, CONNECT, 스키마/테이블/시퀀스
# GRANT — policies/logins.yaml 포함)는 policyctl의 roles.sql과 바이트 단위로 같아야 하고,
# hand-maintained Epilogue는 ADR-0013이 고정한 부트스트랩 배선(E1)과 레거시 정리(E2)만 담는다
# (verify_postgres_epilogue_pin). 아래 기존 가드는 롤 참조 정합성을 계속 점검한다:
#   a) 컴파일러가 CREATE/GRANT하는 롤 이름 ⊆ db-roles.sql에 이미 선언된 롤 이름
#   b) groups.yaml의 그룹→롤 매핑이 db-roles.sql에도 참조되는지 (기존 Keycloak/그룹 seam이
#      쓰는 것과 같은 groups.yaml 스키마를 재사용 — 새 매핑 포맷을 만들지 않는다)
#   c) AGENTS.md가 폐기를 선언한 레거시 D19 특권 롤 별칭(beluga_analyst/beluga_engineer,
#      Task 18 리네임 이전 이름)이 마이그레이션 정리 구간(Epilogue E2) 밖에 남아있지 않은지
#      — "beluga-analyst"류(하이픈, quoted)는 레거시가 아니라 pg_hba ldap이 매칭하는 현재도
#      쓰이는 로그인 uid이므로(policies/logins.yaml 주석 참고) 대상에서 제외한다.
verify_postgres_role_seam() {
  local compiled_roles_sql="$1"

  python3 - "${compiled_roles_sql}" "${DB_ROLES_SQL}" "${POLICIES_DIR}/groups.yaml" <<'PY'
import re
import sys

import yaml

CREATE_ROLE = re.compile(r'^\s*CREATE ROLE\s+"?([A-Za-z0-9_-]+)"?', re.MULTILINE)
GRANT_TARGETS = re.compile(r'^\s*GRANT\s.*\sTO\s+([^;]+);\s*$', re.MULTILINE)
# Task 18 이전 D19 특권 롤 이름(밑줄) — 리네임으로 폐기되어 E2 마이그레이션 정리 구간에서만
# 등장해야 한다. "beluga-analyst" 등 하이픈 로그인 uid는 폐기 대상이 아니므로 포함하지 않는다.
LEGACY_ROLE_ALIASES = {"beluga_analyst", "beluga_engineer"}


def known_roles(sql_text):
    roles = set(CREATE_ROLE.findall(sql_text))
    for targets in GRANT_TARGETS.findall(sql_text):
        for target in targets.split(","):
            roles.add(target.strip().strip('"'))
    return roles


def to_pg_role(name):
    return name.replace("-", "_").lower()


try:
    with open(sys.argv[1], encoding="utf-8") as source:
        compiled_sql = source.read()
    with open(sys.argv[2], encoding="utf-8") as source:
        db_roles_sql = source.read()
    with open(sys.argv[3], encoding="utf-8") as source:
        groups = yaml.safe_load(source).get("groups", [])

    compiler_roles = known_roles(compiled_sql)
    handwritten_roles = known_roles(db_roles_sql)

    # a) 컴파일러 산출 롤 ⊆ 손수 작성된 db-roles.sql
    missing = sorted(compiler_roles - handwritten_roles)
    if missing:
        raise ValueError(
            f"compiler-emitted role(s) not found in db-roles.sql: {missing}"
        )

    # b) groups.yaml 그룹→롤 매핑이 db-roles.sql에도 참조되는지
    unmapped = {}
    for group in groups:
        name = group.get("name")
        for role in group.get("roles", []):
            pg_role = to_pg_role(role)
            if pg_role not in handwritten_roles:
                unmapped.setdefault(name, []).append(role)
    if unmapped:
        raise ValueError(
            f"groups.yaml role mapping not referenced in db-roles.sql: {unmapped}"
        )

    # c) 레거시 D19 롤 별칭이 E2 마이그레이션 정리 구간 밖에 실제 SQL 식별자로 남아있지
    # 않은지. 배경 설명용 주석 줄(역사적 맥락으로 이름을 언급하는 것)은 누출이 아니므로 순수
    # 주석 줄은 제외하고 코드 줄만 검사한다. ADR-0013: Generated Body가 이제 "-- 6. CONNECT"
    # 섹션을 내므로 숫자 마커(^-- 6\.)는 정리 구간이 아니라 생성 섹션에 먼저 걸려 그 뒤 코드를
    # 검사에서 빼 버린다 — 정리 구간 고유 마커(E2)를 END GENERATED BODY 뒤에서만 찾는다.
    end_marker = re.search(r'^-- END GENERATED BODY$', db_roles_sql, re.MULTILINE)
    if not end_marker:
        raise ValueError("db-roles.sql: END GENERATED BODY marker not found")
    section_marker = re.compile(r'^-- E2\. Task 18 ', re.MULTILINE).search(db_roles_sql, end_marker.end())
    if not section_marker:
        raise ValueError("db-roles.sql: legacy migration section (E2) marker not found after the generated body")
    outside_section_6_code = "\n".join(
        line for line in db_roles_sql[: section_marker.start()].splitlines()
        if not line.strip().startswith("--")
    )
    leaked = sorted(
        alias
        for alias in LEGACY_ROLE_ALIASES
        if re.search(rf'\b{re.escape(alias)}\b', outside_section_6_code)
    )
    if leaked:
        raise ValueError(
            f"legacy role alias(es) found outside the migration cleanup section: {leaked}"
        )
except (OSError, KeyError, TypeError, ValueError, AttributeError, yaml.YAMLError) as error:
    print(f"Cannot verify Postgres role seam: {error}", file=sys.stderr)
    sys.exit(1)
PY
}

# ADR-0013 (이슈 #107, D-PGEPI-3): hand-maintained 구간을 문장 단위로 고정한다.
#   - Prelude(BEGIN marker 앞): 주석 외에는 `\set ON_ERROR_STOP on` 한 줄만.
#   - Epilogue(END marker 뒤) DO 블록 밖: 정확히 E1의 두 문장(beluga_admin 바인딩, admins의
#     DATABASE ALL)만, 이 순서로.
#   - Epilogue DO 블록: 정확히 하나(E2 레거시 정리)이며, 주석을 뺀 각 줄을 trim한 정규화 텍스트가
#     EXPECTED_CLEANUP과 정확히 같아야 한다(E1과 같은 정확 일치 — 키워드 블랙리스트가 아니다).
#     ALTER ROLE, EXECUTE(동적 SQL), DROP OWNED, 추가 REVOKE 등 어떤 문장 추가·변경도 실패한다.
# 컴파일러가 낼 수 있는 문장(LOGIN 계정, 멤버십, CONNECT, 스키마/테이블/시퀀스 GRANT)을 손으로
# 다시 넣거나 E1을 조용히 넓히면 실패한다. E1/E2를 바꾸는 것은 ADR 개정 + 이 목록 갱신이다.
verify_postgres_epilogue_pin() {
  local db_roles_sql="${1:-${DB_ROLES_SQL}}"

  python3 - "${db_roles_sql}" <<'PY'
import re
import sys

BEGIN = "-- BEGIN GENERATED BODY: policyctl compile policies --out <dir> / roles.sql"
END = "-- END GENERATED BODY"
EXPECTED_PRELUDE = ["\\set ON_ERROR_STOP on"]
EXPECTED_EPILOGUE = [
    "GRANT admins TO beluga_admin;",
    "GRANT ALL PRIVILEGES ON DATABASE shop TO admins;",
]
# Epilogue E2: Task 18 legacy cleanup DO block, normalized (comment lines dropped, each line
# stripped). Exact match, like E1 — any added/changed statement (ALTER ROLE, EXECUTE, DROP OWNED,
# an extra REVOKE, ...) is drift.
EXPECTED_CLEANUP = [
    "DO $$",
    "BEGIN",
    "IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga_engineer') THEN",
    "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM beluga_engineer;",
    "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM beluga_engineer;",
    "REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public FROM beluga_engineer;",
    "REVOKE CONNECT ON DATABASE shop FROM beluga_engineer;",
    "REVOKE USAGE ON SCHEMA public FROM beluga_engineer;",
    "IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga_analyst') THEN",
    "REVOKE beluga_analyst FROM beluga_engineer;",
    "END IF;",
    'REVOKE beluga_engineer FROM "beluga-engineer";',
    'REVOKE beluga_engineer FROM "beluga-admin";',
    "DROP ROLE beluga_engineer;",
    "END IF;",
    "IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'beluga_analyst') THEN",
    "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM beluga_analyst;",
    "REVOKE CONNECT ON DATABASE shop FROM beluga_analyst;",
    "REVOKE USAGE ON SCHEMA public FROM beluga_analyst;",
    'REVOKE beluga_analyst FROM "beluga-analyst";',
    "DROP ROLE beluga_analyst;",
    "END IF;",
    "END $$;",
]


def code_lines(lines):
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("--")]


try:
    with open(sys.argv[1], encoding="utf-8") as source:
        lines = source.read().splitlines()
    if lines.count(BEGIN) != 1 or lines.count(END) != 1:
        raise ValueError("expected exactly one BEGIN and one END GENERATED BODY marker")
    begin, end = lines.index(BEGIN), lines.index(END)
    if begin > end:
        raise ValueError("END GENERATED BODY precedes BEGIN")

    prelude = code_lines(lines[:begin])
    if prelude != EXPECTED_PRELUDE:
        raise ValueError(f"hand-maintained prelude drift: {prelude}")

    epilogue = "\n".join(code_lines(lines[end + 1:]))
    blocks = re.findall(r"^DO \$\$\n.*?^END \$\$;$", epilogue, flags=re.MULTILINE | re.DOTALL)
    outside = re.sub(r"^DO \$\$\n.*?^END \$\$;$", "", epilogue, flags=re.MULTILINE | re.DOTALL)
    outside_statements = [line for line in outside.splitlines() if line.strip()]
    if outside_statements != EXPECTED_EPILOGUE:
        raise ValueError(f"hand-maintained epilogue drift (ADR-0013 E1 pin): {outside_statements}")
    if len(blocks) != 1:
        raise ValueError(f"expected exactly one epilogue DO block (E2 legacy cleanup), found {len(blocks)}")
    block = blocks[0].splitlines()
    if block != EXPECTED_CLEANUP:
        extra = [line for line in block if line not in EXPECTED_CLEANUP]
        missing = [line for line in EXPECTED_CLEANUP if line not in block]
        raise ValueError(
            f"hand-maintained epilogue drift (ADR-0013 E2 pin): extra={extra} missing={missing}"
            + ("" if extra or missing else " (order or duplicate lines differ)")
        )
except (OSError, ValueError) as error:
    print(f"Cannot verify hand-maintained db-roles.sql epilogue pin: {error}", file=sys.stderr)
    sys.exit(1)
PY
}

extract_postgres_generated_body() {
  awk '
    /^-- BEGIN GENERATED BODY: policyctl compile policies --out <dir> \/ roles\.sql$/ { inside = 1; next }
    /^-- END GENERATED BODY$/ { exit }
    inside { print }
  ' "$1"
}

verify_postgres_generated_body() {
  local compiled_roles_sql="$1"
  local deployed_db_roles_sql="${2:-${DB_ROLES_SQL}}"
  local generated_body
  generated_body="$(mktemp)"
  # RETURN 트랩은 이 함수 자신이 반환될 때 한 번만 걸리도록 트랩 액션 안에서
  # 스스로 해제한다(trap - RETURN). 그렇지 않으면 호출자(assert_tamper_detected 등)
  # 프레임이 반환될 때도 다시 발동해 이미 스코프를 벗어난 generated_body를
  # 참조하는 "unbound variable" 오류로 이어진다.
  trap 'rm -f "${generated_body}"; trap - RETURN' RETURN

  if ! extract_postgres_generated_body "${deployed_db_roles_sql}" > "${generated_body}"; then
    log_error "db-roles.sql Generated Body 추출 실패"
    return 1
  fi
  if [[ ! -s "${generated_body}" ]]; then
    log_error "db-roles.sql Generated Body marker가 없거나 비어 있음"
    return 1
  fi
  if ! diff -u "${compiled_roles_sql}" "${generated_body}"; then
    return 1
  fi
  if grep -Eqi '(^|[[:space:]])(REVOKE|ALTER[[:space:]]+DEFAULT[[:space:]]+PRIVILEGES)\b' "${generated_body}"; then
    log_error "Generated Body가 기본 거부 원칙을 깨는 REVOKE 또는 ALTER DEFAULT PRIVILEGES를 포함함"
    return 1
  fi
}

# db-roles.sql Generated Body 변조 자가 검증 공통 단언 헬퍼.
# what에는 조사(을/를)까지 포함한 절을 넘겨 실패 로그 문구를 원문 그대로 유지한다.
assert_tamper_detected() {
  local tampered="$1" what="$2"
  if verify_postgres_generated_body "${COMPILED_DIR}/roles.sql" "${tampered}"; then
    log_error "자가 검증 실패 — ${what} 탐지하지 못함"
    exit 1
  fi
}

# 1. 정책 선언 파일 확인
log_info "1/4: policies/ 선언 파일 및 YAML 문법 검증..."
for required_file in catalog.yaml groups.yaml resources.yaml roles.yaml; do
  if [[ ! -f "${POLICIES_DIR}/${required_file}" ]]; then
    log_error "필수 정책 파일 누락: ${POLICIES_DIR}/${required_file}"
    exit 1
  fi
done

python3 -c '
import sys, yaml
for p in sys.argv[1:]:
    with open(p, "r") as f:
        yaml.safe_load(f)
' "${POLICIES_DIR}"/*.yaml
log_success "policies/*.yaml 문법 정상."

# 2. 배포된 trino.rego 파일 검증
log_info "2/4: 배포된 trino.rego 헤더 및 패키지 검증..."
if [[ ! -f "${DEPLOYED_REGO}" ]]; then
  log_error "배포된 OPA rego 파일 누락: ${DEPLOYED_REGO}"
  exit 1
fi

if ! grep -q "^package trino" "${DEPLOYED_REGO}"; then
  log_error "${DEPLOYED_REGO}: package trino 선언 누락"
  exit 1
fi
log_success "배포된 trino.rego 정상 확인."

# 3. manager policyctl 컴파일 검증 (연동 가능한 환경일 때)
log_info "3/4: manager policyctl 컴파일 드리프트 검증..."
if [[ -d "${MANAGER_DIR}" ]] && command -v npm >/dev/null 2>&1; then
  COMPILED_DIR="$(mktemp -d)"
  trap 'rm -rf "${COMPILED_DIR}"' EXIT

  log_info "manager policyctl 컴파일 실행..."
  if ! (
    cd "${MANAGER_DIR}"
    npm run policyctl -- compile "${POLICIES_DIR}" --out "${COMPILED_DIR}" >/dev/null 2>&1
  ); then
    # 일부 제한된 실행 환경은 tsx CLI의 IPC 소켓만 막는다. 같은 엔트리포인트를 Node loader로
    # 재시도해 실제 정책 오류와 샌드박스 IPC 오류를 구분한다.
    log_warn "npm policyctl 실행 실패 — Node tsx loader로 재시도..."
    (
      cd "${MANAGER_DIR}"
      node --import tsx packages/policy-compiler/bin/policyctl.ts compile "${POLICIES_DIR}" --out "${COMPILED_DIR}" >/dev/null
    )
  fi

  if [[ ! -f "${COMPILED_DIR}/trino.rego" ]]; then
    log_error "컴파일 산출물 trino.rego 누락"
    exit 1
  fi

  if ! diff -u "${COMPILED_DIR}/trino.rego" "${DEPLOYED_REGO}"; then
    log_error "정책 선언(policies/)과 배포된 OPA 규칙(${DEPLOYED_REGO}) 사이에 드리프트 감지"
    exit 1
  fi
  log_success "trino.rego 0 diff 일치 확인 (드리프트 없음)."

  # keycloak.json 그룹/롤 정합성
  if [[ -f "${COMPILED_DIR}/keycloak.json" ]]; then
    # 자가 검증: 이름과 그룹별 역할 할당 두 드리프트가 모두 감지되는지 확인한다.
    NEGATIVE_KEYCLOAK="${COMPILED_DIR}/keycloak-group-drift.json"
    NEGATIVE_ROLE_KEYCLOAK="${COMPILED_DIR}/keycloak-role-drift.json"
    NEGATIVE_REALM_ROLE_KEYCLOAK="${COMPILED_DIR}/keycloak-realm-role-drift.json"
    python3 - "${COMPILED_DIR}/keycloak.json" "${NEGATIVE_KEYCLOAK}" "${NEGATIVE_ROLE_KEYCLOAK}" "${NEGATIVE_REALM_ROLE_KEYCLOAK}" <<'PY'
import copy
import json
import sys

with open(sys.argv[1], encoding="utf-8") as source:
    compiled = json.load(source)
group_drift = copy.deepcopy(compiled)
group_drift.setdefault("groups", []).append({"name": "__seam_negative__", "realmRoles": []})
with open(sys.argv[2], "w", encoding="utf-8") as output:
    json.dump(group_drift, output)

role_drift = copy.deepcopy(compiled)
if not role_drift["groups"]:
    raise ValueError("cannot self-check role drift without a compiled group")
role_drift["groups"][0]["realmRoles"].append("__seam_negative_role__")
with open(sys.argv[3], "w", encoding="utf-8") as output:
    json.dump(role_drift, output)

realm_role_drift = copy.deepcopy(compiled)
if not realm_role_drift.get("realmRoles"):
    raise ValueError("cannot self-check realm role drift without a compiled realm role")
realm_role_drift["realmRoles"].pop()
with open(sys.argv[4], "w", encoding="utf-8") as output:
    json.dump(realm_role_drift, output)
PY
    if verify_keycloak_group_seam "${NEGATIVE_KEYCLOAK}"; then
      log_error "자가 검증 실패 — Keycloak 그룹 이름 드리프트를 탐지하지 못함"
      exit 1
    fi
    if verify_keycloak_group_seam "${NEGATIVE_ROLE_KEYCLOAK}"; then
      log_error "자가 검증 실패 — Keycloak 그룹 realmRoles 드리프트를 탐지하지 못함"
      exit 1
    fi
    if verify_keycloak_group_seam "${NEGATIVE_REALM_ROLE_KEYCLOAK}"; then
      log_error "자가 검증 실패 — Keycloak 최상위 realmRoles 드리프트를 탐지하지 못함"
      exit 1
    fi
    log_success "자가 검증 통과 — Keycloak 그룹 이름/realmRoles/최상위 역할 드리프트 감지 정상 동작."

    if ! verify_keycloak_group_seam "${COMPILED_DIR}/keycloak.json"; then
      log_error "정책 선언, 컴파일된 Keycloak, OpenLDAP 그룹 사이에 드리프트 감지"
      exit 1
    fi
    log_success "policy groups.yaml, keycloak.json, OpenLDAP CN 및 그룹별 realmRoles 정합성 확인."
  fi

  # Postgres db-roles.sql Generated Body는 compiler output과 정확히 같아야 한다.
  if [[ -f "${COMPILED_DIR}/roles.sql" ]]; then
    log_info "Postgres db-roles.sql Generated Body 드리프트 검증..."
    if ! verify_postgres_generated_body "${COMPILED_DIR}/roles.sql"; then
      log_error "정책 선언(policies/)과 db-roles.sql Generated Body 사이에 드리프트 감지"
      exit 1
    fi
    log_success "db-roles.sql Generated Body 0 diff 및 기본 거부 가드 확인."

    # 자가 검증: db-roles.sql Generated Body가 변조되었을 때 감지기가 실제로 실패하는지 확인
    log_info "자가 검증 — db-roles.sql Generated Body 변조 감지 테스트..."
    TAMPERED_GRANT_SQL="${COMPILED_DIR}/db-roles-tampered-grant.sql"
    TAMPERED_ALTER_SQL="${COMPILED_DIR}/db-roles-tampered-alter.sql"
    TAMPERED_MARKER_SQL="${COMPILED_DIR}/db-roles-tampered-marker.sql"

    # a) Generated Body 내부의 GRANT 한 줄을 변조
    sed 's/^GRANT engineers TO admins;$/GRANT engineers TO admins_tampered;/' \
      "${DB_ROLES_SQL}" > "${TAMPERED_GRANT_SQL}"
    assert_tamper_detected "${TAMPERED_GRANT_SQL}" "Generated Body 내부 GRANT 변조를"

    # b) Generated Body 내부에 ALTER DEFAULT PRIVILEGES를 주입 (기본 거부 원칙 위반)
    #    (BSD/GNU sed의 `i` 삽입 문법 차이를 피하기 위해 awk로 구현)
    awk '
      /^-- END GENERATED BODY$/ && !injected {
        print "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM engineers;"
        injected = 1
      }
      { print }
    ' "${DB_ROLES_SQL}" > "${TAMPERED_ALTER_SQL}"
    assert_tamper_detected "${TAMPERED_ALTER_SQL}" "ALTER DEFAULT PRIVILEGES 주입을"

    # c) END marker 제거
    grep -v '^-- END GENERATED BODY$' "${DB_ROLES_SQL}" > "${TAMPERED_MARKER_SQL}"
    assert_tamper_detected "${TAMPERED_MARKER_SQL}" "END marker 제거를"
    log_success "자가 검증 통과 — db-roles.sql Generated Body 변조(GRANT 변경/ALTER DEFAULT PRIVILEGES 주입/END marker 제거) 감지 정상 동작."

    if ! verify_postgres_role_seam "${COMPILED_DIR}/roles.sql"; then
      log_error "컴파일러 롤/groups.yaml 매핑/레거시 별칭 중 하나가 db-roles.sql과 어긋남"
      exit 1
    fi
    log_success "compiler roles ⊆ db-roles.sql, groups.yaml 그룹→롤 매핑 참조, 레거시 별칭 정리 구간 확인."

    # ADR-0013: hand-maintained prelude/epilogue 문장 고정 + 자가 검증.
    if ! verify_postgres_epilogue_pin "${DB_ROLES_SQL}"; then
      log_error "db-roles.sql hand-maintained 구간이 ADR-0013 고정 목록과 어긋남"
      exit 1
    fi
    TAMPERED_EPI_GRANT_SQL="${COMPILED_DIR}/db-roles-tampered-epilogue-grant.sql"
    TAMPERED_EPI_DO_SQL="${COMPILED_DIR}/db-roles-tampered-epilogue-do.sql"
    TAMPERED_EPI_WIDEN_SQL="${COMPILED_DIR}/db-roles-tampered-epilogue-widen.sql"
    # a) 컴파일러가 낼 수 있는 GRANT를 Epilogue에 손으로 추가
    { cat "${DB_ROLES_SQL}"; echo "GRANT CONNECT ON DATABASE shop TO analysts;"; } > "${TAMPERED_EPI_GRANT_SQL}"
    # b) E2 정리 블록 안에 문장 주입 — GRANT, ALTER ROLE, EXECUTE(동적 SQL), DROP OWNED, 추가 REVOKE.
    #    (BSD/GNU sed의 개행 치환 차이를 피하기 위해 awk로 구현)
    inject_into_cleanup() {
      awk -v stmt="$1" '
        /^    DROP ROLE beluga_analyst;$/ { print "    " stmt }
        { print }
      ' "${DB_ROLES_SQL}" > "$2"
    }
    inject_into_cleanup "GRANT SELECT ON ALL TABLES IN SCHEMA public TO analysts;" "${TAMPERED_EPI_DO_SQL}"
    TAMPERED_EPI_ALTER_ROLE_SQL="${COMPILED_DIR}/db-roles-tampered-epilogue-alter-role.sql"
    TAMPERED_EPI_ALTER_LOGIN_SQL="${COMPILED_DIR}/db-roles-tampered-epilogue-alter-login.sql"
    TAMPERED_EPI_EXECUTE_SQL="${COMPILED_DIR}/db-roles-tampered-epilogue-execute.sql"
    TAMPERED_EPI_DROP_OWNED_SQL="${COMPILED_DIR}/db-roles-tampered-epilogue-drop-owned.sql"
    TAMPERED_EPI_REVOKE_SQL="${COMPILED_DIR}/db-roles-tampered-epilogue-revoke.sql"
    inject_into_cleanup 'ALTER ROLE "beluga-analyst" CREATEROLE;' "${TAMPERED_EPI_ALTER_ROLE_SQL}"
    inject_into_cleanup 'ALTER ROLE analysts LOGIN;' "${TAMPERED_EPI_ALTER_LOGIN_SQL}"
    inject_into_cleanup "EXECUTE 'GR' || 'ANT admins TO \"beluga-analyst\"';" "${TAMPERED_EPI_EXECUTE_SQL}"
    inject_into_cleanup 'DROP OWNED BY analysts;' "${TAMPERED_EPI_DROP_OWNED_SQL}"
    inject_into_cleanup 'REVOKE CONNECT ON DATABASE shop FROM analysts;' "${TAMPERED_EPI_REVOKE_SQL}"
    # c) E1 DATABASE 권한을 다른 롤로 넓힘
    sed 's/^GRANT ALL PRIVILEGES ON DATABASE shop TO admins;$/GRANT ALL PRIVILEGES ON DATABASE shop TO admins, analysts;/' \
      "${DB_ROLES_SQL}" > "${TAMPERED_EPI_WIDEN_SQL}"
    for tampered in "${TAMPERED_EPI_GRANT_SQL}" "${TAMPERED_EPI_DO_SQL}" "${TAMPERED_EPI_WIDEN_SQL}" \
      "${TAMPERED_EPI_ALTER_ROLE_SQL}" "${TAMPERED_EPI_ALTER_LOGIN_SQL}" "${TAMPERED_EPI_EXECUTE_SQL}" \
      "${TAMPERED_EPI_DROP_OWNED_SQL}" "${TAMPERED_EPI_REVOKE_SQL}"; do
      if cmp -s "${tampered}" "${DB_ROLES_SQL}"; then
        log_error "자가 검증 준비 실패 — 변조본이 원본과 같음: ${tampered}"
        exit 1
      fi
      if verify_postgres_epilogue_pin "${tampered}" 2>/dev/null; then
        log_error "자가 검증 실패 — Epilogue 변조를 탐지하지 못함: ${tampered}"
        exit 1
      fi
    done
    log_success "db-roles.sql hand-maintained 구간(ADR-0013 E1/E2) 고정 및 변조 감지 자가 검증 통과."
  fi
elif [[ "${REQUIRE_POLICY_SEAM_LIVE}" == "1" ]]; then
  log_error "manager 디렉토리(${MANAGER_DIR}) 또는 npm을 찾을 수 없음 — CI(CI=true) 또는 REQUIRE_POLICY_SEAM_LIVE=1에서는 policyctl 실시간 재컴파일 diff 검증을 건너뛸 수 없음 (false-green 방지, 이슈 #107)"
  exit 1
else
  log_warn "manager 디렉토리 또는 npm을 찾을 수 없어 policyctl 실시간 재컴파일 diff 검증을 건너뜁니다."
fi

# 4. 자가 검증: 변조 감지 회귀 테스트
log_info "4/4: 자가 검증 — OPA 규칙 변조 감지 테스트..."
MOCK_DIR="$(mktemp -d)"
trap 'rm -rf "${COMPILED_DIR:-}" "${MOCK_DIR}"' EXIT
cp "${DEPLOYED_REGO}" "${MOCK_DIR}/trino.rego"
echo "# tampered" >> "${MOCK_DIR}/trino.rego"

if diff -q "${MOCK_DIR}/trino.rego" "${DEPLOYED_REGO}" >/dev/null 2>&1; then
  log_error "자가 검증 실패 — diff가 변조를 탐지하지 못함"
  exit 1
fi
log_success "자가 검증 통과 — 변조 감지 정상 동작."

log_success "[TEST 14] Beluga ↔ Beluga-Manager 정책 컴파일러 Seam 검증 통과."
