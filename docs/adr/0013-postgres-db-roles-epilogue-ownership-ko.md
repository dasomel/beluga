# ADR-0013: db-roles.sql 수기 Epilogue의 소유 경계

[English](0013-postgres-db-roles-epilogue-ownership.md) | 한국어

- 상태: Accepted
- 날짜: 2026-12-04
- 소유자: dasomel (이슈 #107에 대한 상시 지시: 결정마다 권장안을 택하고 끝까지 진행)

## 배경

`gitops/charts/beluga-data/files/db-roles.sql`은 `db-roles-setup` Sync 훅이 `beluga-data`
동기화 때마다 `beluga_admin`으로 실행한다. 정책 컴파일러 산출물은 `BEGIN/END GENERATED BODY`
구간뿐이다(`cd manager && npm run policyctl`, AGENTS.md "manager Seam" 참고). 이 ADR 이전에
body에는 정책 롤, 그 상속, 스키마/테이블/시퀀스 GRANT가 있었고, 나머지는 수기 Prelude와
Epilogue에 있었다.

이슈 #107(PostgreSQL 권한을 컴파일러 산출물로 컷오버)은 사람의 결정 하나, 곧 Epilogue를 어떻게
다룰지에 막혀 있었다. 컴파일러 쪽은 이미 준비되어 있었다. beluga-manager #66/#78(현재
`manager/`) 이후 `policyctl`은 선택적 `policies/logins.yaml`을 읽어 D20 LOGIN 계정, 정책 롤
멤버십, `CONNECT`를 생성한다. 그런데 `policies/`에 `logins.yaml`이 없어 이 경로는 쓰이지 않았다.
CI fail-closed 게이트(#145)와 라이브 컷오버 런북(#143,
`docs/postgres-grants-cutover-runbook.md`)은 완료되었다.

### 문장 인벤토리 (이 ADR 이전 수기 구간)

컴파일러 열은 `manager/packages/policy-compiler/src/compiler/pgddl.ts`와 대조해 확인했다.
행 라벨은 I1–I7(인벤토리)이다. 뒤에서 쓰는 E1과 E2는 새 Epilogue의 두 구간 이름이다:
E1 = I3 + I4, E2 = I7.

| # | 문장 | 분류 | 현재 컴파일러 | 라이브 의미 |
|---|---|---|---|---|
| I1 | `\set ON_ERROR_STOP on` | 부트스트랩 전용(psql 클라이언트 지시어) | 아니오. SQL이 아니며 Job 래퍼의 관심사다. | 첫 SQL 오류에서 Job이 멈춘다. 권한 영향 없음. |
| I2 | `GRANT CONNECT ON DATABASE shop TO analysts, engineers, admins;` | `policies/`로 표현 가능한 그랜트 | 예, `logins.yaml`이 있으면 §6이 `analysts`, `engineers`(로그인이 도달하고 Postgres 테이블 그랜트를 가진 롤)에 `CONNECT`를 낸다. 직접 테이블 그랜트가 없는 `admins`에는 내지 않는다. | 이 롤들과 그 로그인이 `shop`에 접속할 수 있다. `PUBLIC`은 PostgreSQL 기본값인 DB `CONNECT`/`TEMPORARY`를 그대로 가진다(회수하는 곳 없음). 인증 가능한 사용자는 pg_hba가 제한한다. 따라서 이 그랜트는 유일한 관문이 아니라 심층 방어다. |
| I3 | `GRANT admins TO beluga_admin;` | 외부 소유 신원의 부트스트랩 배선(설계서 §10.2 D-I) | 아니오. `beluga_admin`은 CNPG가 암호와 함께 만들고 DB를 소유한다. `logins.yaml`은 LDAP 로그인 계정 모델이라, 여기에 넣으면 컴파일러가 CNPG 소유 롤에 `CREATE ROLE`과 `CONNECT` 로직을 낸다. 별도의 "서비스 바인딩" 스키마가 필요하며, 제안하지 않는다. | 훅 Job과 Airflow/Superset/OpenMetadata/Lakekeeper가 쓰는 DB 소유자 겸 서비스 로그인이 `admins`를 상속한다. |
| I4 | `GRANT ALL PRIVILEGES ON DATABASE shop TO admins;` | 작은 스키마 확장이 있으면 `policies/`로 표현 가능한 DB 수준 그랜트 | 아니오. 새 `databaseGrants` 필드와 이미터가 필요하다. | `admins`(그리고 `beluga-admin`, `beluga_admin`)가 `shop`에 `CONNECT`, `CREATE`(`shop`에 스키마 생성), `TEMPORARY`를 가진다. |
| I5 | `DO $$ … CREATE ROLE "beluga-analyst"/"beluga-engineer"/"beluga-admin" WITH LOGIN INHERIT … $$` | 로그인 생성 | 예, `logins.yaml`이 있으면 §4. 이름은 LDAP uid의 하이픈을 보존한다(`toPgLoginIdentifier`). | 암호를 저장하지 않는(pg_hba `ldap`) LDAP 인증 로그인 계정 3개. |
| I6 | `GRANT analysts TO "beluga-analyst";` `GRANT engineers TO "beluga-engineer";` `GRANT admins TO "beluga-admin";` | 롤 멤버십 | 예, `logins.yaml`이 있으면 §5. | 각 로그인이 자기 정책 롤을, D19 상속을 거쳐 그 아래 롤까지 상속한다. |
| I7 | `DO $$` Task 18 레거시 정리(`ALTER DEFAULT PRIVILEGES … REVOKE`, `REVOKE …`, `DROP ROLE beluga_engineer/beluga_analyst`) `$$` | 일회성 마이그레이션(멱등) | 설계상 아니오. 컴파일러는 `REVOKE`/`ALTER DEFAULT PRIVILEGES`를 절대 내지 않고, test 14가 body 안의 두 구문을 거부한다. | Task 18 이전 특권 롤이 있으면 지운다. 정리된 클러스터에서는 아무것도 하지 않는다. |

파일에는 소유권 문장(`ALTER … OWNER`)이 없다. 소유권은 CNPG 부트스트랩에서 온다:
`beluga_admin`이 `shop`과 그 `public` 스키마를, `shop-seed`를 거쳐 테이블을 소유한다. 기본 권한도
부여하지 않는다. 이전 컷오버가 `ALTER DEFAULT PRIVILEGES … GRANT`를 제거했고(라이브 잔여분은
런북 §3-1이 회수), I7은 회수만 한다.

## 선택지

- **(A) 표현 가능한 것을 모두 흡수.** 로그인(I2, I5, I6)을 선언하고, I4용 `databaseGrants`
  스키마와 이미터를 추가하고, I1·I3·I7만 수기로 둔다. 모든 그랜트의 원천이 하나가 된다. 비용은
  최소 권한 여부가 아직 열려 있는 문장 하나(`admins`에 `shop` `CREATE`가 필요한가?)를 위한 새
  컴파일러 계약이다. 답이 "축소"라면 먼저 흡수한 작업은 헛일이 된다. I3과 I7은 어느 경우든 수기로
  남는다.
- **(B) Epilogue를 수기로 두고 드리프트 검사기로 고정.** 정책 변경이 없다. 비용은 로그인 계정의
  원천이 둘이 된다는 점이다. 컴파일러가 `logins.yaml`을 지원하는데 쓰지 않으므로, D20 계정과 그
  멤버십, `CONNECT`가 `policies/`와 Manager 정책 투영 밖에 남는다.
- **(C) 하이브리드(채택).** 컴파일러가 이미 표현하는 것(I2, I5, I6)을 `policies/logins.yaml`
  추가로 흡수하고, 컴파일러는 바꾸지 않는다. I3, I4, I7은 수기로 두고(새 Epilogue 구간
  E1 = I3 + I4, E2 = I7), 남은 Prelude와 Epilogue를
  test 14에서 정규화 텍스트 정확 일치로 고정한다.

기준은 최소 권한, 명시적 언급 없는 권한 변화 금지, 되돌림 가능성, 단일 원천이다. C는 컴파일러가
이미 표현할 수 있는 문장을 전부 `policies/`로 옮긴다. 권한은 하나도 바꾸지 않는다(동치성 절
참고). Job이 추가만 하고 양쪽 ACL이 같으므로 `git revert` 한 번으로 되돌린다. 고정 검사가 있어
수기 그랜트가 몰래 돌아오지 못한다. A는 열린 최소 권한 문제를 새 컴파일러 계약 안에 남기고,
B는 로그인 계정의 두 번째 원천을 남긴다.

## 결정

### D-PGEPI-1: D20 로그인 계정은 정책 선언이다

`policies/logins.yaml`이 `beluga-analyst`(memberOf `analysts`), `beluga-engineer`
(`engineers`), `beluga-admin`(`admins`)을 데이터베이스 `shop`에 선언한다. 이제 Generated Body에
§4 LOGIN 계정, §5 멤버십, §6 `CONNECT`도 들어 있다. 로그인 이름은 LDAP uid 그대로다. 이들은
AGENTS.md가 금지하는 레거시 롤 별칭이 아니라 로그인 계정이며, 정책 롤과 충돌하는 로그인은
컴파일러의 `LOGIN_NAME_COLLISION` 검사가 거부한다.
비용: `CONNECT` 대상이 나열이 아니라 유도된다(`admins`는 동치성 절 참고).
탈출구: `logins.yaml`을 지우고 수기 줄을 복원한다.

### D-PGEPI-2: 부트스트랩 배선은 수기로, 원문 그대로 둔다

아래의 `CREATE` 문제는 2026-12-27 D-PGEPI-5로 결정되었다. E1은 여전히 수기로 둔다.

Epilogue E1은 `GRANT admins TO beluga_admin;`과 `GRANT ALL PRIVILEGES ON DATABASE shop TO
admins;`를 그대로 유지한다. `admins`에 `shop` DB `CREATE`가 필요한지는 별도의 최소 권한
결정이다. 축소는 권한 변화이므로 별도의 명시적 결정이 필요하다. 유지하기로 하면 나중에
`databaseGrants` 스키마로 흡수할 수 있다(이 문장에 한한 A안).
비용: `policies/` 밖의 그랜트 하나. 탈출구: 그 후속 작업.

### D-PGEPI-3: 수기 구간을 고정한다

이 결정의 E2 부분은 2026-12-27 D-PGEPI-4 완료로 끝났고, D-PGEPI-5로 E1은 세 문장이 되었다.

`tests/14-policy-compiler-seam.sh`(`verify_postgres_epilogue_pin`)는 다음을 요구한다: Prelude는
정확히 `\set ON_ERROR_STOP on`이다. Epilogue의 DO 블록 밖은 정확히 E1의 두 문장이 이 순서로
있다. Epilogue DO 블록(E2)은 정확히 하나이며, 정규화한 텍스트(주석 줄 제거, 줄마다 trim)가
고정된 정리 텍스트와 줄 단위로, 순서까지 정확히 같아야 한다. E1과 마찬가지로 키워드 검사가 아니라
정확 일치이므로, E2에 문장을 추가·삭제·변경하면 `ALTER ROLE`, `EXECUTE`(동적 SQL),
`DROP OWNED`, 추가 `REVOKE`를 포함해 모두 실패한다. 자가 검증은 블록 밖 `GRANT CONNECT` 추가,
E1 권한 확대, 그리고 E2 안에 주입한 `GRANT`, `ALTER ROLE … CREATEROLE`, `ALTER ROLE … LOGIN`,
`EXECUTE 'GR' || 'ANT …'`, `DROP OWNED BY`, `REVOKE CONNECT`를 다룬다. 레거시 별칭 가드는 이제 정리 구간을 `END GENERATED BODY` 뒤의 고유 마커
(`-- E2. Task 18`)로 찾는다. 예전 `^-- 6\.` 마커는 새로 생성되는 "`-- 6. CONNECT`" 섹션에 먼저
걸려 그 뒤를 전부 검사에서 빼 버린다.
비용: E1이나 E2를 바꾸려면 ADR 개정과 함께 이 테스트를 고쳐야 한다. 탈출구: 그 개정.

### D-PGEPI-4: 레거시 정리는 라이브 클러스터가 정리되었음을 확인할 때까지 둔다 (2026-12-27 완료)

Epilogue E2(구 6번 섹션)는 그대로 둔다. 모든 라이브 클러스터에 `beluga_analyst`/
`beluga_engineer` 롤이 없음을 확인한 뒤(런북 §7-1) 별도 변경으로 지운다. 그 변경에서
D-PGEPI-3 고정 목록도 함께 고친다.

2026-12-27 완료(#558): 유일한 라이브 클러스터(Vagrant)의 `pg_roles`에 두 롤이 모두 없고, Kakao 클러스터는 더 이상
없다. E2를 제거했다. test 14는 이제 Epilogue를 E1 문장으로만 고정하므로 DO 블록이 있으면 실패하고, 레거시 롤
이름이 SQL 코드 어디에 나와도 실패한다. 권한 변화는 없다: 정리된 클러스터에서 이 블록은 아무 일도 하지 않았다.
비용: Task 18 이전 백업으로 복원한 클러스터에는 옛 롤이 남는다. 탈출구:
`git show e0efb272:gitops/charts/beluga-data/files/db-roles.sql`에서 E2 구간의 `DO` 블록만 꺼내, Job이 하던 대로
`shop`에서 `beluga_admin`으로 한 번 실행한다. 다른 롤로 실행하면 `ALTER DEFAULT PRIVILEGES`가 `beluga_admin`이 부여한
항목을 건드리지 못해 `DROP ROLE`이 실패한다. 2026-08-12 이전(당일 포함) 백업에는 `beluga_analyst`에게 준 기본 `SELECT`가
남아 있을 수 있는데 이 블록은 그것을 회수하지 않는다. `pg_default_acl`에 보이면 먼저 `beluga_admin`으로
`ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE ALL ON TABLES FROM beluga_analyst;`를 실행한다.

### D-PGEPI-5: `admins`에는 `shop` DB `CREATE`가 없다 (2026-12-27)

소유자 결정(#558). 이제 E1은 `admins`에 `CONNECT`와 `TEMPORARY`만 주고 `CREATE`를 회수한다. 예전 `GRANT ALL`이 실행된
클러스터에는 권한이 남아 있으므로 `REVOKE`가 필요하다. DB `CREATE`가 있으면 새 스키마, publication, trusted 확장을 만들 수
있는데, 이 저장소에는 사람 관리자 계정으로 그것을 만드는 곳이 없다. 권한을 잃는 로그인은 `beluga-admin` 하나다. 서비스 로그인
`beluga_admin`은 `shop`의 소유자이고 직접 받은 권한도 있어 그대로다.
test 14가 E1의 세 문장을 순서까지 고정한다.
비용: 사람 관리자가 `shop`에 새 스키마를 만들려면 저장소에 선언하거나 소유자 로그인을 써야 한다.
탈출구: 이 변경을 되돌리면 다음 동기화가 `ALL`을 다시 준다.

## 동치성 (권한 변화 없음)

이 절은 2026-12-04 변경에 대한 것이다. 이후 D-PGEPI-5가 권한 하나를 의도적으로 뺐다.

증거 등급: 정적 분석뿐이다. 이전과 이후 `db-roles.sql`을 정규화한 문장 모델로 비교했다: 롤 속성,
멤버십, 직접 권한(DB `ALL`은 `CONNECT, CREATE, TEMPORARY`로 전개), 정리 블록, 모든 주체의 상속
포함 유효 권한.

- 롤 속성 8 = 8, 멤버십 6 = 6, 직접 권한 18 = 18, 정리 블록 1 = 1, 유효 권한 72 = 72. 추가되거나
  사라진 튜플은 없다.
- 텍스트 차이와 그것이 아무것도 바꾸지 않는 이유:
  1. `GRANT CONNECT ON DATABASE shop TO admins`를 더 이상 따로 쓰지 않는다. E1이 같은
     grantor(`beluga_admin`)로 `CONNECT`를 포함한 `ALL`을 준다. PostgreSQL은 grantee와 grantor 쌍마다
     aclitem 하나를 두므로 `shop.datacl`에는 같은 `admins=CTc/beluga_admin` 항목이 그대로 있다.
     `admins`는 `engineers` → `analysts` 상속으로도 `CONNECT`를 받는다.
  2. 이제 `CONNECT`는 로그인을 만들고 바인딩한 뒤에 부여된다. 로그인은 알파벳순으로 만든다.
     이 순서에 의존하는 문장은 없다.
  3. 주석만 바뀌었다: 섹션 헤더가 E1/E2로 옮겨 갔고, 로그인 이름 근거는 `policies/logins.yaml`로
     옮겨 갔다.
- 그 밖에 바뀌지 않은 것: trino.rego와 Keycloak 산출물(test 14: 0 diff).
  `overviewPolicy.generated.ts`는 `version` 해시(입력 파일 추가)와 `postgres-grant` 산출물 해시,
  줄 수만 바뀐다.

라이브 증명은 아직 남아 있다: 런북 §7의 동기화 전후 스냅샷이 같아야 한다.

## 컷오버 계획

이 계획은 2026-12-04 변경에 대한 것이다. D-PGEPI-5에서 바뀌어야 하는 두 값은 런북 §7에 있다.

1. **오프라인(이 변경).** `policies/logins.yaml`을 추가하고 Generated Body를 재생성한다
   (`cd manager && npm run policyctl -- compile <repo>/policies --out <dir>` 결과를 마커 사이에
   복사). Epilogue를 E1/E2로 줄인다. `npm run generate:overview-policy`를 실행한다. test 14에서
   Epilogue를 고정한다. 컴파일러와 스키마 코드는 바꾸지 않는다.
2. **정적 게이트.** `bash tests/14-policy-compiler-seam.sh`, `cd manager && make verify && npm test`.
3. **라이브 선행 조건(이 ADR과 별개).** `36a9614` 이전 Job이 한 번이라도 실행된 클러스터라면
   런북 §2–5(블랭킷 그랜트와 기본 권한 REVOKE)를 먼저 또는 따로 수행한다.
4. **라이브 컷오버(Vagrant 랩).** 런북 §7: 읽기 전용 스냅샷(7-1~7-7)을 뜨고, 머지하고,
   `beluga-data`를 전체 동기화하고(`--resource` 필터 없이, 그래야 Sync 훅이 돈다),
   `db-roles-setup` 로그를 확인하고, 스냅샷을 다시 떠서 차이 0을 요구한다. 그다음
   `beluga-analyst` LDAP 로그인을 확인하고 `tests/06-authz-defaults.sh`를 실행한다.
5. **롤백.** `git revert` 후 동기화한다. 양쪽의 ACL과 멤버십이 같으므로 REVOKE는 필요 없다. Job이
   실패하면 `ON_ERROR_STOP`이 이후 문장 전에 멈추고, 그 앞 문장은 기존 권한을 다시 주는 멱등
   그랜트다.

## 결과

- 사람의 PostgreSQL 접근에 쓰이는 로그인, 멤버십, `CONNECT`가 모두 `policies/`와 Manager 정책
  투영 안에 있다. 남은 수기 구간은 고정된 문장 세 개(E1)다(정리 블록 하나는 2026-12-27 제거,
  D-PGEPI-4).
- 새 D20 로그인 추가는 `logins.yaml` 변경이다. 다만 `02-cnpg.yaml`의 대응 pg_hba 줄은 생성되지
  않으므로 여전히 손으로 추가해야 한다.
- `admins`의 DB `CREATE`에 대한 최소 권한 검토(D-PGEPI-2)는 D-PGEPI-5로 끝났다. 열린 후속 과제는 없다.
