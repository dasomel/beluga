# 보안 사고 대응

[English](security-incident-response.md) | 한국어

이슈 [#49](https://github.com/dasomel/beluga/issues/49). **상태: 2026-12-19에 저장소와 실행 중 클러스터의 읽기 전용 조회로 쓴, 측정된 격차
분석이 붙은 프로세스 제안이다.** 심각도, 대응 목표, 연락처, 통지 의무는 **Proposed**이며 소유자가 정해야 한다(9절). 실제 사고에
적용한 것은 없고, 유일한 훈련(8절)은 작성자 혼자 한 서면 점검이지 팀 모의훈련이 아니다. 증거 등급: *repo* = 저장소에서 읽음,
*live* = 실행 중 클러스터에서 읽음(`get`만, Secret 값 없음), *inferred* = 추론, 관찰하지 않음.

이 문서는 복구 런북을 대체하지 않는다. *보안* 이벤트가 의심될 때 시작하며, 가용성 장애는
[dr-exercise-log-ko](dr-exercise-log-ko.md)와 `docs/runbooks/`가 맡는다.

## 1. 심각도 (Proposed)

| 수준 | 의미 | Beluga 예 |
|---|---|---|
| S1 | 자격 증명, 데이터, 컨트롤 플레인의 침해나 노출이 확인됨 | 권한 없는 쪽이 `beluga-credentials`를 읽음; 악성 이미지 실행; k3s admin kubeconfig 유출 |
| S2 | 침해 가능성이 높거나 보안 통제가 깨진 것을 발견 | 로그에 클라이언트 시크릿; NetworkPolicy 누락; 인터넷에 노출된 컴포넌트의 악용 가능한 CVE |
| S3 | 의심스러운 이벤트, 영향 증거 없음 | 반복된 로그인 실패, 예기치 않은 Application diff |

대응 목표(인지까지, 격리까지의 시간)와 수준을 선언하는 사람은 **정의되지 않았다**. 9절 참조.

## 2. 워크플로

1. **탐지와 기록.** 비공개 기록(7절)을 열어 시각, 보고자, 본 것을 적는다.
2. **분류.** 수준, 영향받는 계층(신원, 게이트웨이, Kubernetes, 데이터, 스토리지, 공급망), 이벤트가 진행 중인지 정한다.
3. 무엇이든 지우거나 재시작하기 **전에 증거를 먼저 보존**한다(4절).
4. **격리**(5절): 확산을 막는 가장 덜 파괴적인 수단을 고른다.
5. 공격자가 읽었을 수 있는 것을 **제거하고 교체**한다(6절).
6. 해당 런북으로 **복구**한다: [신원](runbooks/identity-recovery-ko.md), [GitOps 상태](runbooks/gitops-state-recovery-ko.md),
   [컨트롤 플레인](runbooks/control-plane-loss-ko.md), [SeaweedFS](runbooks/seaweedfs-recovery-ko.md), [Kafka](runbooks/kafka-broker-loss-ko.md).
7. **검토.** 종결 뒤 정해진 시간 안에 원인과 시정 조치를 이슈로 기록한다(7절).

플랫폼 애플리케이션이 `selfHeal: true`이므로(repo: `gitops/apps/beluga-platform.yaml`, `beluga-data.yaml`) 수동 `scale 0`이나 `apply`는
되돌려진다. 지속되는 격리는 Git 커밋으로 하거나 [데이터베이스 네트워크 정책 런북](runbooks/database-network-policy-ko.md)이 설명하는 대로
ArgoCD 자동 동기화를 멈춘다: `beluga-root`를 먼저 멈춘다(그 `selfHeal`이 다른 앱의 자동 동기화를 되살리기 때문). 자동 동기화를 멈추는 것도
기록할 변경이다: 기록 양식, 라이브로 검증한 `kubectl` 명령, 복원 단계는 [GitOps break-glass 런북](runbooks/gitops-break-glass-ko.md)에 있다.

## 3. 탐지: 있는 것과 없는 것

| 출처 | 상태 | 등급 |
|---|---|---|
| 알림(vmalert `certificates`, `pipeline`, `storage`, `cdc-wal`, `logs`) | 인증서 만료와 인프라; 보안 알림은 `KeycloakLoginFailures`(Keycloak 로그인 실패 반복, 2026-12-28 라이브 확인) 하나; **권한 사용, RBAC 변경, 이미지·공급망 이벤트, NetworkPolicy 드롭에 대한 알림 없음** | live, repo |
| 알림 전달 | 기본 라우트는 `null` 수신자; `continue: true`인 라우트가 알림을 Manager 포털로 전송(Watchdog 하트비트는 자체 첫 라우트); Slack·웹훅 수신자는 가능하지만 기본으로 꺼져 있고 소유자가 승인한 values 변경이 필요 | repo |
| 메트릭과 로그 | VictoriaMetrics가 메트릭을 7일 보관; 감사 로그 중앙 저장소([ADR-0016](adr/0016-central-audit-log-store-ko.md), 2026-12-28 `tests/55`로 라이브 확인, 90일 만료 자체는 아직 관찰하지 못함)는 OPA, APISIX, Lakekeeper, Keycloak 로그만 90일 보관하며, 그 밖에는 Airflow 태스크 로그를 빼면 `kubectl logs`가 로그 출처다. Airflow 태스크 로그는 SeaweedFS의 `airflow-logs` 버킷에 업로드되며(`remoteLogging`, 지우지 않음; 그 버킷은 노드 밖 사본이 없음) | live, repo |
| Kubernetes API 감사 | 켜지 않음(k3s 플래그에 감사 옵션 없음) | repo |
| Keycloak 이벤트와 brute-force 방어 | keycloak-clients Sync hook(#49 C2)이 realm `beluga`에 사용자·관리자 이벤트와 임시 brute-force 잠금을 켠다 | repo |
| PostgreSQL | `pgaudit` 없음, `log_connections` 없음 | repo |
| 게이트웨이와 OPA | 접근 로그와 결정 로그는 컨테이너 stdout | repo |
| 지속되는 감사 기록 | `manager-db`의 `sso_change_event`뿐(Manager SSO 변경 요청; 권한(grant)으로만 append-only이며 데이터베이스 관리자는 막지 못함) | repo |
| CI 공급망 게이트 | 빌드 시점의 정적 검사; 런타임 admission이나 탐지 없음 | repo |

따라서 오늘은 대부분의 보안 이벤트가 **전혀 탐지되지 않고**, 로그인 실패 반복을 빼면 사람이 로그를 읽어야 발견된다. 탐지 설계는
[#35](https://github.com/dasomel/beluga/issues/35), [#44](https://github.com/dasomel/beluga/issues/44),
[audit-retention-ko](audit-retention-ko.md)에 있으며, 그 문서의 오래된 부분은 메트릭 스택 이전의 것이다.

## 4. 조치 전에 보존할 증거

읽기 전용으로 이 순서대로 수집하고 출력은 클러스터 밖의 비공개 사고 기록에 둔다:

```bash
kubectl -n <ns> logs <pod> --all-containers --timestamps > <file>          # 재시작한 컨테이너는 --previous도
kubectl -n <ns> get events --sort-by=.lastTimestamp > <file>               # 이벤트는 금방 사라진다
kubectl -n <ns> get <kind> <name> -o yaml > <file>                         # 오브젝트 상태; Secret은 커밋하지 않는다
kubectl -n argocd get applications.argoproj.io -o yaml > <file>            # 동기화 이력과 리비전
git log --since=<time> --format=fuller                                     # 당시 Git이 말한 것
```

한계: 컨테이너 로그는 노드에 있어 파드, 노드, VM과 함께 사라지고 컨테이너 런타임의 로그 로테이션으로 크기가 제한된다(Kafka Connect의 로그 파일
appender는 노드 스토리지를 채운 뒤 2026-11에 제거돼 Connect 로그는 stdout에만 있다; Airflow의 로컬 태스크 로그는 3일 뒤 지워지지만
`airflow-logs` 버킷의 사본은 남는다); 이벤트는 금방 만료; 메트릭은 7일; PostgreSQL 백업은 30일 보관. **불변 저장소가 없고** 볼륨이나 노드 메모리의
포렌식 스냅샷 절차도 문서화돼 있지 않다. 일찍 수집한다.

## 5. 격리 수단

| 목표 | 수단 | 상태 |
|---|---|---|
| 사람 신원 차단 | Keycloak에서 사용자를 비활성화하고 세션 종료; LDAP 그룹에서 제거 | **문서화된 절차 없음**; Keycloak 세션과 LDAP 인증 PostgreSQL 롤에 미치는 영향은 시험하지 않음(추정) |
| 서비스 클라이언트 차단 | 시크릿 교체(6절) | 모든 클라이언트에서 반복 가능하지는 않음 |
| 게이트웨이에서 라우트 차단 | Git 커밋으로 `apisix-routes.yaml`에서 제거 | repo; kill-switch 절차 없음 |
| 워크로드 격리 | 네임스페이스별 default-deny NetworkPolicy는 있음; 격리 정책이나 라벨은 없음 | repo |
| 워크로드 제거 | replicas를 0으로 하는 Git 커밋, 또는 먼저 자동 동기화 정지 | repo |
| 권한 회수 | `policies/`를 고치고 다시 컴파일(풀 리퀘스트) | 느리며 긴급 경로가 아님 |

조사 중 브로커 안에서 Kafka JVM 명령줄 도구를 실행하지 않는다. 이미 브로커가 OOM으로 죽은 적이 있다.

## 6. 자격 증명 교체: 현재 위치

플랫폼 자격 증명은 `scripts/gitops/01-argocd-bootstrap.sh`가 한 번 생성하며 `ensure_cred`는 **기존 키를 덮어쓰지 않으므로** 부트스트랩을
다시 실행해도 아무것도 교체되지 않는다. 2026-12-19 기준 종류별:

| 종류 | 오늘 반복 가능? | 이유 |
|---|---|---|
| SeaweedFS 액세스·시크릿 키 | **예** | [접근 가이드](access-guide.md)에 문서화: 키를 지우고 부트스트랩을 다시 실행한 뒤 SeaweedFS와 소비자를 재시작 |
| `alertmanager-portal-token` | **예** | [런북](runbooks/alertmanager-portal-receiver-ko.md): 키를 패치로 지우고 `--alert-receiver-secrets-only` 실행 |
| `pg-password`(`beluga_admin`) | **아니오** | 롤 비밀번호는 `initdb`에서만 설정됨; Secret을 바꾸면 `ALTER ROLE`을 함께 하지 않는 한 워크로드가 잠김([gitops-state-recovery-ko](runbooks/gitops-state-recovery-ko.md) 참조) |
| CNPG `postgres-main-*` Secret | **아니오** | "교체가 확립되지 않음"([privileged-access-inventory-ko](privileged-access-inventory-ko.md)) |
| Keycloak 관리자 비밀번호 | **아니오**(추정) | 부트스트랩 관리자는 첫 기동에만 적용; 절차 없음 |
| LDAP admin, reader, 사람 사용자 비밀번호 | **아니오**(추정) | `openldap-init` 실행 때 설정; 절차 없음 |
| Keycloak 클라이언트 시크릿 | **미검증** | 인벤토리에 한 줄("승인된 부트스트랩, Keycloak 동기화, Manager 재시작"); ADR은 폐기가 라이브 미검증이라고 적음 |
| OpenFGA 키, Trino 공유 시크릿·키스토어, Superset 키, APISIX 키 | **미검증** | 소비자와 재시작 순서가 적혀 있지 않음 |
| Kafka SCRAM 사용자와 Strimzi CA | **미검증** | Strimzi가 관리; 절차 없음 |
| cert-manager 리프 인증서 | 예(자동 갱신) | [certificate-lifecycle-ko](certificate-lifecycle-ko.md) |
| 내부 CA | **아니오** | 신뢰 배포 Job이 CA 하나로 덮어써서 겹치는 기간이 없음 |
| k3s secrets 암호화, admin kubeconfig 인증서 | **아니오** | 제안만 있음([encryption-at-rest-ko](encryption-at-rest-ko.md)) |

**"긴급 자격 증명 교체가 반복 가능하다"는 인수 기준은 충족되지 않았다.** 사고 중에 데이터베이스나 신원 자격 증명 교체를 즉흥으로 하지
않는다: 종류별 런북을 먼저 쓴다(8절, 시정 조치 C1).

## 7. 기록과 종결

각 사고를 비공개 기록(공개 저장소 밖)으로 둔다: 시간선(UTC와 KST), 수준, 영향받은 계층, 수집한 증거와 위치, 누가 언제 한 조치, 교체한 자격
증명, 소통, 종결 결정. 공격자가 읽었을 수 있는 모든 자격 증명이 교체되었거나 닿을 수 없음이 확인되고, 시정 조치가 이슈로 존재하며, 검토가
기록된 때에만 종결한다. 공개 이슈에는 비밀, 실습 내부 호스트명, 증거를 넣지 않고 비공개 기록은 식별자로만 연결한다. 이 기록의 보관 기간은
소유자 결정이다.

## 8. 훈련 1: 서면 점검 (2026-12-19, 작성자 혼자)

시나리오: 붙여넣은 로그에 Keycloak 클라이언트 시크릿(`client-secret-manager-query-history`)이 나타났다. 위 절을 따라가면:

| 단계 | 결과 |
|---|---|
| 탐지 | **설계상 놓침**: 로그 저장소가 없고 런타임에 로그를 비밀 스캔하지 않음(저장소 게이트는 저장소를 스캔하지 클러스터를 스캔하지 않음) |
| 보존 | 4절로 수동 가능; 이 문서 이전에는 체크리스트가 없었음 |
| 격리 | 클라이언트는 시크릿 교체로만 막을 수 있음; 절차 없음; 그 클라이언트에 최근 발급된 토큰을 나열할 방법 없음 |
| 교체 | 미검증: Secret 키를 바꾼 뒤 `keycloak-clients` Job이 시크릿을 다시 쓰는지, 어떤 소비자를 재시작해야 하는지 |
| 복구 | 해당 없음 |
| 기록 | 템플릿이 없었음 |

시정 조치(이슈로 만들 것, 우선순위는 소유자):

- C1 종류별 교체 런북: 6절에서 아니오·미검증인 종류부터, 각각 일회용 클러스터 시험과 함께.
- C2 Keycloak 이벤트와 관리 이벤트, brute-force 설정을 켜고 로그인 실패 알림. 선언됨: 이벤트와 brute-force 설정은 keycloak-clients Sync hook, 알림 `KeycloakLoginFailures`는 2026-12-28([런북](runbooks/central-log-store-ko.md#keycloakloginfailures)), 같은 날 라이브로 확인.
- C3 보안 관련 출처의 보관이 있는 로그 저장소, 또는 두지 않는다는 문서화된 결정([#35](https://github.com/dasomel/beluga/issues/35)). 2026-12-27 ADR-0016으로 일부 반영(네 소스, 변조에 견디지 않음).
- C4 Keycloak과 LDAP의 사용자·세션 차단 절차 문서와 그 시험.
- C5 워크로드용 격리 NetworkPolicy 라벨.
- C6 보안 알림 라우트(소유자가 고른 수신자)와 보안 연락처.

이것은 팀 모의훈련이 **아니다**: 두 번째 참가자도, 시간 측정도, 압박 속 의사결정도 없다. "훈련이 완료된다"는 인수 기준은 소유자가 하나를
실행할 때까지 열려 있다.

## 9. 소유자 결정 (여기서 하지 않음)

- 심각도 이름, 대응 목표, 사고를 선언하고 종결할 수 있는 사람.
- 연락처, 에스컬레이션 순서, 알림과 사고 조율의 채널.
- 데이터 노출 뒤 사용자, 파트너, 당국에 대한 통지 의무와 기한.
- 사고 기록의 보관과 저장.
- 공유 실습 환경에서 실제 격리나 교체 훈련을 해도 되는지(자격 증명을 바꾸므로 매번 승인이 필요).
