# 신원 복구 (Keycloak, OpenLDAP)

[English](identity-recovery.md) | 한국어

[이슈 #32](https://github.com/dasomel/beluga/issues/32) 복구 시나리오의 일부이며, 결과는
[dr-exercise-log-ko](../dr-exercise-log-ko.md)에 기록한다. **상태: 차트와 2026-12-19 라이브 조회를 근거로 작성했다.
신원 데이터 손실은 실행한 적이 없다.** 증거가 있는 복구 경로는 2026-12-18/19 전체 플랫폼 재구축 하나뿐이며, 새 볼륨과
새 데이터베이스에서 아래 신원 체인을 실행했다(VM을 파기했으므로 볼륨은 새것이며, 디렉터리가 비어 있었는지는 확인하지 않았다). 각 단계는 관찰한 것인지 절차일 뿐인지 밝힌다.

## 신원 상태가 있는 곳

| 상태 | 위치 | 백업? | 재구성 원천 |
|---|---|---|---|
| Keycloak realm `beluga`, 클라이언트, 사용자의 Keycloak 쪽, 세션 | `postgres-main`의 `keycloak` 데이터베이스(`keycloak.yaml`의 `KC_DB_URL`) | 예, 클러스터 전체와 함께(SeaweedFS로의 Barman Cloud, 노드 밖 사본; 복구 훈련은 [dr-exercise-log-ko](../dr-exercise-log-ko.md)) | 복구, 또는 realm ConfigMap(첫 기동 때만) |
| 디렉터리 항목(`ou=users`, `ou=groups`, `ou=services`) | OpenLDAP PVC `openldap-data`(2Gi)와 `openldap-config`(1Gi), `local-path`, 만들어진 노드(2026-12-19에는 worker-1) | **아니오**(PostgreSQL 백업이 포함하지 않음) | `openldap-init` Job과 `keycloak-*` Job |
| 자격 증명: 관리자 비밀번호, 클라이언트 시크릿, 사용자 비밀번호 | Kubernetes Secret만(`platform-system`의 `beluga-credentials`, `iam`의 컴포넌트별 Secret) | **아니오** | Git에 없음; 부트스트랩 때 생성 |

디렉터리 내용은 두 곳에서 온다. `openldap-init`(Sync 훅, 웨이브 2)이 멱등한 add-if-missing으로 구조, 그룹, 서비스 계정을
넣는다. 일반 사용자는 `keycloak-ldap-federation`(웨이브 3)이 디렉터리를 `WRITABLE`로 붙인 뒤 `keycloak-users`(웨이브 5)가
Keycloak에 만들고, Keycloak이 이를 LDAP에 쓴다. 순서가 중요하며 페더레이션 전에 만든 사용자는 Keycloak에만 있다.

## 시나리오

| # | 장애 | 데이터 | 상태 |
|---|---|---|---|
| A | Keycloak 파드 재시작 | 손실 없음(상태는 PostgreSQL에 있음) | `keycloak` 재시작 횟수 4, 마지막은 2026-12-19의 20시간 전으로 재구축 뒤 기동 중이었을 가능성이 높고(로그는 읽지 않음) 이후 안정적; 전용 훈련 아님 |
| B | OpenLDAP 볼륨 또는 노드 손실 | 디렉터리 전체 | 재구축 경로는 2026-12-18/19 재구축에서 한 번 실행(새 볼륨); Keycloak DB가 살아 있는 상태의 손실은 **실행하지 않음** |
| C | Keycloak 데이터베이스 손실, PostgreSQL은 정상 | realm 상태, 세션, Keycloak 쪽 사용자 | **실행하지 않음** |
| D | 자격 증명 손실(Secret 소실) | 모든 비밀번호와 클라이언트 시크릿 | **실행하지 않음**; 별도 시나리오이며 여기서 다루지 않음 |

## 신원이 동작하는지 확인 (읽기 전용)

```bash
kubectl -n iam get pods                       # keycloak, openldap은 Running, Job은 Completed
tests/22-sso-login-e2e.sh                     # BELUGA_GATEWAY_IP 필요; 로그인, 토큰 클레임, LDAP의 그룹
tests/20-gateway-sso.sh                       # 게이트웨이가 SSO로 리다이렉트
```

기준선, 2026-12-19 실행 중인 클러스터에서 측정해 [dr-exercise-log-ko](../dr-exercise-log-ko.md)에 기록: `tests/22`가 통과했고, Manager 로그인의 `groups`에 `/admins`가 있었으며
변조 토큰은 401이었다.

## A. Keycloak 파드 재시작

`Ready`를 기다린다. 복원할 것은 없다. 돌아오지 않으면 `kubectl -n iam logs deploy/keycloak`과 데이터베이스 연결을 먼저
읽는다: `postgres-main-rw.database.svc.cluster.local`이 응답해야 하고 `keycloak-db-credential`(`keycloak` 데이터베이스의 소유자인 `beluga_admin` 사용자)이 유효해야 한다.

## B. OpenLDAP 볼륨 또는 노드 손실

**Keycloak DB가 살아 있는 경우는 절차일 뿐이다. 새 볼륨 경로는 2026-12-18/19 재구축에서 실행했다.**

1. 볼륨이 빈 채로 돌아오게 한다(정상 노드의 새 PV). Keycloak 데이터베이스는 지우지 않는다.
2. ArgoCD에서 `beluga-platform`을 동기화해 `openldap-init`을 다시 실행한다(`BeforeHookCreation`인 Sync 훅). 구조, 그룹, 서비스
   계정(`svc-dbt`, `svc-maintenance`, `svc-manager-quality-reader`, `trino-svc`, `trino-reader`)을 없는 곳에만 추가한다.
   같은 동기화가 다른 신원 훅도 웨이브 순서로 다시 실행한다: 페더레이션(3), 그룹 매퍼와 롤 마이그레이션(4), 클라이언트와
   사용자(5). 그룹 매퍼가 토큰 `groups`에 `/admins`를 넣고 사용자 Job은 롤 마이그레이션을 필요로 하므로 사용자 Job만 따로
   실행하지 않는다. 그러면 Keycloak이 일반 사용자를 LDAP에 다시 쓴다.
3. `tests/22`와 `tests/07-trino-authz-live.sh`를 실행한다.

미검증: Keycloak DB에 이미 없어진 디렉터리 항목에 연결된 사용자(페더레이션 링크, 사용자 ID, 세션)가 남아 있을 때 동작과,
Job이 이를 깨끗이 다시 만드는지 충돌로 실패하는지. 부트스트랩 뒤 디렉터리에 손으로 만든 것은 어떤 저장소에도 없어 잃는다.

## C. Keycloak 데이터베이스 손실

**실행하지 않았다.** 데이터베이스 상태를 읽은 뒤 고르는 두 경로:

- PostgreSQL 자체를 잃음: 객체 저장소에서 `postgres-main`을 복구한다(`tests/34`, 2026-12-19 측정 82초). `keycloak` 데이터베이스도
  함께 돌아온다.
- `keycloak` 데이터베이스만 잃음: realm import는 첫 기동 때만 실행되므로 빈 데이터베이스는 `keycloak-realm`(ConfigMap)에서
  realm을 받지만, 클라이언트 시크릿과 사용자는 설계상 그 JSON에 없다(`keycloak-clients`와 `keycloak-users`가 설정). Job이 거기서
  쓸 수 있는 realm을 다시 만드는지는 **미검증**이다.

## 열린 질문

- 디렉터리와 자격 증명 Secret 모두 백업되지 않는다. 백업해야 하는지(또는 디렉터리를 Git과 Keycloak에서 재현 가능하게 둘지)는
  소유자 결정이며, [ha-dr-objectives-ko](../ha-dr-objectives-ko.md)는 OpenLDAP과 Keycloak을 T5로 두고 컴포넌트별 지원이
  검증되지 않았다고 적는다.
- B나 C의 훈련은 공유 실습 환경의 신원 데이터를 지우므로 소유자 승인이 필요하다.
