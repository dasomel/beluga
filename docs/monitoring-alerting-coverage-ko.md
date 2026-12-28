# 서비스 수준 모니터링, 알림 및 인시던트 대응 커버리지 (제안)


## 핵심 서비스·Kafka 브로커 존재 경보 (2026-12-23, #14)

규칙 50개(그룹 6개), scrape job은 그대로 14개: 새 규칙 파일 `rules/services.yml`. exporter·파드·RBAC·NetworkPolicy·버전은
바꾸지 않았다. 런북: [서비스 중단](runbooks/service-down-ko.md).

- **D-ALERT-38:** 핵심 서비스가 사라져도(파드 삭제, 0으로 축소, 이미지 pull 실패, 스케줄 불가) 경보가 없었고 재시작
  루프만 잡았다. kubelet `/metrics/resource`는 실행 중인 컨테이너에만 `container_start_time_seconds`를 보고하므로
  (2026-12-23 실측: 실행 중 87개 전부, 종료된 17개는 0개) 시리즈 부재를 신호로 쓴다.

  | 경보 | 심각도, `for` | 발생 조건 |
  |---|---|---|
  | `ServiceDown` (`service`) | critical, 10m | 실행 중 컨테이너 없음: `apisix`, `apisix-ingress-controller`, `manager-domain-api`, `manager-web`, `keycloak`, `openldap`, `opa`, `openfga`, `lakekeeper`, `seaweedfs`(`master-volume-s3`), `airflow`, `trino-coordinator`, `superset`, `debezium-connect` |
  | `KafkaBrokerMissing` | warning, 10m | 실행 중인 브로커가 3개 미만(0개 포함) |
  | `KafkaQuorumLost` | critical, 0m | 최근 15분 중 10분 동안 2개 미만(0개 포함)이었고 지금도 빠진 브로커가 있음 |
  | `KafkaAllBrokersDown` | critical, 10m | 실행 중인 브로커 없음 |

  - *누적 조건.* 브로커 조건 셋은 일부러 겹친다. 배타적 구간은 개수가 바뀔 때마다 `for`가 초기화되어, 깜빡이는
    브로커가 손실된 브로커를 가리고 순차 손실이 "resolved"로 보였다. `or vector(0)`이 0개인 경우를 포함한다.
  - *윈도.* `KafkaQuorumLost`는 쿼럼 미만이었던 분 수를 세므로 브로커가 잠깐 돌아와도 초기화되지 않는다. 지금도 빠진
    브로커가 있어야 하므로 `KafkaBrokerMissing`과 함께 해제된다. 3개가 모두 실행 중인 순간에는 둘 다 해제된다.
    나머지 둘이 떠 있는데 하나만 깜빡이는 경우는 `ContainerRestartingFrequently`가 담당한다.
  - *Inhibition.* `KafkaAllBrokersDown`은 나머지 둘을, `KafkaQuorumLost`는 `KafkaBrokerMissing`을 억제한다
    (`inhibit_rules`, 계약 검사 대상). 억제된 경보는 vmalert에서 계속 firing이다. Alertmanager v0.35.1(로컬 실행,
    webhook 수신자)은 경보가 억제될 때 "resolved"를 보내지 않으므로, 이미 통지된 하위 경보는 포털에 firing으로 남는다.
    억제 중에 해제된 경보의 "resolved"도 보내지 않는다. 누적 조건이 하위 경보가 상위보다 먼저 해제되지 않게 한다.
  - *포털.* `manager-domain-api`의 `ServiceDown`은 Beluga Manager 포털에 전달될 수 없다. 포털이 바로 그 서비스이고
    기본으로 켜진 유일한 수신자다. vmalert, Alertmanager, Grafana에서만 보인다.
  - *한계.* 실행 중이지만 멈췄거나 Ready가 아닌 컨테이너는 탐지하지 않는다. 10분 안에 컨테이너가 다시 뜨는 크래시
    루프도 마찬가지다(`ContainerRestartingFrequently`가 담당하며 이제 브로커도 포함한다).
  - *10분.* 정상 rolling·recreate 롤아웃, 브로커 순차 재시작, 노트북 부팅보다 길고 `ScrapeTargetDown`과 같다. 그보다
    오래 걸리는 부팅이나 이미지 pull은 보고되며 그것이 옳다.
  - *스크레이프 게이트.* `kubelet-resource` 스크레이프가 하나 이상 성공할 때만 평가하므로 수집이 끊겨도 모든 서비스가
    한꺼번에 울리지 않는다. 조용하지는 않다: 스크레이프 실패는 `ScrapeTargetDown`(warning, 10m), 타깃 디스커버리 상실은
    `NodeMemoryMetricsMissing`(warning, 15m)이 알린다. VictoriaMetrics나 vmalert가 내려가면 어떤 규칙도 평가되지 않고,
    Manager의 Watchdog 하트비트가 낡는 것(30분)으로만 드러난다.
  - *노드 손실.* 실행 중인지 알 수 없으므로 그 노드에 있던 서비스와 브로커에 대해 `ScrapeTargetDown`과 함께 발생한다.
    비용: 노드는 정상인데 kubelet만 스크레이프되지 않아도 같은 경보가 난다. 이 메트릭으로는 둘을 구분할 수 없다.
  - *목록 제외.* 모니터링 스택 자체, 선택·실습 전용 워크로드(`trino-worker`, OpenMetadata, OpenSearch,
    `clickstream-gen`, `shop-gen`, 단일 노드 실습에서 끄는 백업 복사본과 follower), CNPG(`CNPGDatabaseDown`), Flink
    JobManager(`FlinkNoRunningJobs`), 두 차트 밖에서 설치하는 operator.
  - *드리프트.* 규칙 파일은 템플릿이 아니다. `check-alerting-pipeline.py`가 제공 프로파일 전부(Colima 오버라이드 포함)를
    렌더해, 목록의 컨테이너가 렌더되지 않거나 새 Deployment·StatefulSet이 목록에도 제외에도 없거나 `KafkaNodePool`
    replica 수가 3이 아니면 실패한다.
  - *증거.* 정적·렌더·`vmalert-tool` v1.158.0. 읽기 전용 라이브 질의에서 모든 selector가 실행 중 컨테이너 하나(브로커는
    셋)와 일치했고 참인 식은 없었다. 라이브 발화는 확인하지 않았다.

## CNPG 백업·DB 경보 (2026-12-23, #5)

규칙 33개(그룹 5개), scrape job은 그대로 14개: 새 규칙 파일 `rules/cnpg.yml`과 `cnpg` scrape job이 보존하는 시리즈 세 개
추가. RBAC·NetworkPolicy·버전·백업 일정은 바꾸지 않았다.

- **D-ALERT-37:** `postgres-main`과 `manager-db`의 base backup 실패·노후, DB 중단을 알리는 경보가 없었다. 다섯 경보는 모두
  [CNPG 장애 런북](runbooks/cnpg-failure-ko.md)(경보 링크는 영문판)으로 연결된다.

  | 경보 | 심각도, `for` | 발생 조건 |
  |---|---|---|
  | `CNPGDatabaseDown` | critical, 10m | `cnpg_collector_up`이 0이거나 클러스터의 시리즈가 아예 없음(파드 삭제, `Running` 아님, 미수집) |
  | `CNPGBackupMetricsMissing` | warning, 15m | DB는 떠 있는데 플러그인 백업 시리즈가 없음(플러그인 비활성·이름 변경) |
  | `CNPGBackupFailed` | warning, 5m | 마지막 실패 백업이 마지막 완료 백업보다 최신 |
  | `CNPGBackupStale` | critical, 1h | 마지막 완료 백업이 26시간보다 오래됨 |
  | `CNPGBackupNeverSucceeded` | critical, 1h | 완료 백업 시각이 0 |

  - *플러그인 시리즈만 사용.* Barman Cloud Plugin에서는 exporter의 `cnpg_collector_*_backup_timestamp`와
    `..._first_recoverability_point`가 항상 0이므로 규칙은 `barman_cloud_cloudnative_pg_io_*`를 읽는다. exporter의
    `cluster` 레이블은 스크레이프 타깃 레이블과 충돌해 `exported_cluster`가 되고, 규칙은 파드 레이블 `cnpg.io/cluster`에서
    온 `cluster`를 쓴다.
  - *26시간.* 두 `ScheduledBackup`은 매일(02:00, 02:30 UTC) 돈다: 주기 24시간에 실행 시간 2시간. 0은 "없음"이며 경과
    시간으로 계산하지 않는다.
  - *VM을 꺼 둔 경우(노트북).* 일정을 지나 부팅하면 `Stale` 조건은 참이며 옳다. CNPG 1.30.2는 `lastCheckTime` 다음 실행
    시각이 지났으면 바로 백업을 만들므로(`scheduledbackup_controller.go` 코드 확인, 실행 검증 안 함) `for: 1h`는 기동과 그
    백업에 시간을 준다. 보충 백업의 업로드가 오류를 내면 `CNPGBackupFailed`가 발생한다.
    플러그인 v0.16.0은 `backupCmd.Take`가 오류를 낼 때만 실패 시각을 기록한다. instance manager 재시작 뒤 CNPG가 `failed`로
    표시한 백업은 시리즈를 바꾸지 않으므로 `CNPGBackupStale`만 발생한다(마지막 정상 백업 후 약 27시간). 한계: VM이 한 시간 이상 켜져 있지 않으면
    `Stale`은 발생하지 않는다.
  - *새 클러스터.* `immediate: true`가 생성 직후 첫 백업을 만들고 `NeverSucceeded`는 1시간 기다린다. 플러그인을 켜기 전부터
    있던 클러스터는 다음 정기 실행까지 이 경보가 날 수 있다.
  - *클러스터 이름 명시.* `absent()`에는 두 클러스터 이름이 필요하다. CNPG 클러스터를 추가하면 규칙, scrape job,
    `check-alerting-pipeline.py`에도 추가해야 한다. `managerDb.backup.enabled=false`면 `manager-db`에
    `CNPGBackupMetricsMissing`이 발생한다(백업이 없는 상태다).
  - *다루지 않음.* `ContinuousArchiving=False` 자체(`WalArchiveBacklog`만 있음), 백업의 복원 가능 여부(`tests/34` 참고),
    경보 스택까지 멈추는 VM 전체 장애.
- **증거.** 시리즈와 값은 리드가 2026-12-22에 각 인스턴스의 `:9187/metrics`에서 읽었다. 정적:
  `check-alerting-pipeline.py`, `tests/test_alerting_pipeline_contract.py`(식·윈도우·심각도·keep 필터 고정). 동작:
  `tests/test_cnpg_backup_alerts.py`를 `vmalert-tool` v1.158.0으로 작성자 호스트에서 실행했다. `vmalert-tool`이 없는 곳(현재
  CI 포함)에서는 건너뛴다. **라이브 검증 대기:** VictoriaMetrics를 거친 시리즈, 규칙 로드(`tests/31`은 이제 33개를 기대),
  실제 발생.

## ArgoCD Application 경보 (2026-12-21, #14)

규칙 28개(그룹 4개), scrape job은 그대로 14개: `rules/pipeline.yml`에 규칙 두 개 추가. scrape job·컴포넌트·RBAC·네트워크
변경 없음. [GitOps 드리프트 제어](gitops-drift-control-ko.md) 4.2의 탐지 계층 1을 구현한다.

- **D-ALERT-36:** `argocd_app_info`는 이미 스크레이프되고 있었지만(job `argocd-application-controller`, `argocd-metrics:8082`)
  이를 쓰는 규칙이 없었다. `ArgoCDAppOutOfSync`(warning, `for: 30m`)는 Application이 `Synced`가 아닐 때(`OutOfSync` 또는
  `Unknown`), `ArgoCDAppUnhealthy`(warning, `for: 15m`)는 헬스가 `Degraded`, `Missing`, `Unknown`일 때 발생한다. 둘 다 새 절
  [GitOps 상태 복구: 증상과 경보](runbooks/gitops-state-recovery-ko.md)(경보 링크는 영문판 `#symptoms-and-alerts`)로 연결된다.
  - *Application 이름 없음.* 선택자는 `job`만 거르므로 Kakao Application과 이후의 것도 포함된다. `tests/31`은 이름이 아니라
    라이브 Application마다(`kubectl get applications -A`로 읽음) 시리즈 하나를 요구한다.
  - *Application별 집계.* ArgoCD v3.5.0은 info 메트릭에 `autosync_enabled`, `repo`, `dest_server`, `dest_namespace`,
    `sync_status`, `health_status`, `operation`을 레이블로 붙인다(v3.5.0의 `controller/metrics/metrics.go`). 따라서 동기화
    재시도(`operation`이 빈 값과 `sync` 사이를 오감), break-glass 일시 중지(`autosync_enabled`가 바뀜), `Progressing` 깜빡임은
    새 시리즈를 만들어 `for` 타이머를 다시 시작시킨다. 라이브에서는 2026-12-18 이후 Application 3개에 시리즈 12개였다. 그래서 두
    규칙은 `max by (namespace, name, project) (...) == 1`을 쓴다. `namespace`는 Application의 네임스페이스(`argocd`)이며
    Alertmanager의 `alertname, namespace` 그룹화도 유지된다.
  - *헬스 값.* v3.5.0(`gitops-engine/pkg/health/health.go`)은 `Healthy`, `Progressing`, `Suspended`, `Degraded`, `Missing`,
    `Unknown`을 내고 동기화 상태는 `Synced`, `OutOfSync`, `Unknown`이다. `Progressing`은 제외한다(모든 롤아웃과 훅이 거치며 라이브에서
    최대 1.5분). `Suspended`도 제외한다(의도적 일시 중지). 멈춘 롤아웃은 progress deadline이 지나면 결국 `Degraded`가 된다.
  - *심각도: warning, Degraded 포함.* critical은 직접 신호가 있는 데이터 손실이나 계층 중단에 쓴다(`FlinkNoRunningJobs`,
    `FlinkCheckpointsStalled`, `CertificateExpiringSoon`, `NodeMemoryLow` <10%). Application 헬스는 차트 전체의 집계라서 준비되지 않은
    선택 컴포넌트 하나만으로 `beluga-data`가 `Degraded`가 되고, 드리프트 제어 4.1은 Degraded 헬스를 tolerated(보고만)로 분류한다.
    같은 장애의 컴포넌트 경보가 계층 맥락과 함께 critical을 담당하므로 ArgoCD critical 단계는 중복이다. 탈출구: 실측 에피소드 뒤
    critical 단계 추가.
  - *창.* 30m은 조정 주기(기본 3분) 여러 번과 재시도를 덮는다. 15m은 기존 `NodeMemoryMetricsMissing`, 인증서 유예 창과 같다.
  - *비용.* 자동 동기화를 30분 넘게 멈추는 승인된 break-glass는 `beluga-root`와 멈춘 자식에 `ArgoCDAppOutOfSync`를 발생시킨다(예상된
    것이며 런북은 기록에 적고 만료까지 silence하라고 한다). application controller가 다운되면 시리즈가 사라져 두 규칙 모두 발생하지
    않고 `ScrapeTargetDown`만 덮는다(`absent()` 규칙은 ArgoCD 메트릭이 없는 모든 프로필에서 발생하므로 두지 않음). 삭제된
    Application도 조용하다.
- **증거.** 2026-12-21 Vagrant 클러스터에서 VictoriaMetrics로 레이블을 읽기 전용 실측(`name`, `namespace=argocd`, `project=default`,
  `sync_status`, `health_status`, `autosync_enabled`, `operation`, `dest_namespace`, `dest_server`, `repo`): `beluga-root`,
  `beluga-platform`, `beluga-data` 모두 `Synced`/`Healthy`, 두 식 모두 시리즈 없음. 저장된 이력(2026-12-18 15:15Z 재구축 이후)을
  30초 간격으로 재생: `Synced` 아닌 에피소드 6.0, 1.0, 1.0, 4.5, 4.5분(마지막 둘은 2026-12-20 break-glass 훈련)이라 30분에 닿은 것이
  없고, `Degraded`/`Missing`/`Unknown` 샘플은 전혀 없으며 `Progressing`만 최대 1.5분. 정적: `check-alerting-pipeline.py`(job 필터, 두
  제외, 집계, 창, 심각도, 런북 앵커, summary에 대한 self-test 변형), `tests/test_alerting_pipeline_contract.py`,
  `tests/test_external_endpoints.py`. **아직 라이브 아님:** 규칙은 머지와 `beluga-platform` ArgoCD 동기화 뒤에만 적재되며, 그 뒤
  `tests/31`은 규칙 28개를 기대한다. 발생은 검증되지 않았다.

## 인증서 경보 (2026-12-08, #47)

규칙 26개(그룹 4개), scrape job은 그대로 14개: 규칙 파일 하나 추가. scrape job·컴포넌트·RBAC·네트워크 변경 없음.

- **D-ALERT-35:** cert-manager는 이미 스크레이프되고 있었지만(job `cert-manager`, 9402) 이를 쓰는 규칙이 없었다.
  `rules/certificates.yml`(그룹 `certificates`)이 `CertificateNotReady`(warning, `Ready != True` 15m),
  `CertificateRenewalOverdue`(warning, `renewalTime` 후 1h 초과, `for: 5m`), `CertificateExpiringSoon`
  (critical, `notAfter`까지 7일 미만, `for: 5m`)을 `certmanager_certificate_ready_status{condition="True"}`,
  `certmanager_certificate_renewal_timestamp_seconds`, `certmanager_certificate_not_after_timestamp_seconds`로 추가한다.
  타임스탬프 규칙은 cert-manager가 미발급 Certificate에 내보내는 0 샘플을 무시하고, `CertificateExpiringSoon`이 같은 `namespace`/`name`의
  `CertificateRenewalOverdue`를 억제한다. 링크는 [인증서 수명주기 3.1](certificate-lifecycle-ko.md#31-인증서-알림-d-alert-35-2026-12-08)이며, 유예·하한 근거(그 문서 D4의 잠정값)와
  대응 절차가 거기 있다.
- **증거.** 메트릭 이름·레이블은 Vagrant 클러스터에서 읽기 전용으로 실측(cert-manager v1.21.1, Certificate 6개, 2026-12-08). 세 식은
  거기서 시계열을 반환하지 않는다. 정적: `check-alerting-pipeline.py`, `tests/test_alerting_pipeline_contract.py`, `vmalert -dryRun`(v1.155.0).
  **아직 라이브 아님:** 규칙은 머지와 `beluga-platform` ArgoCD 동기화 뒤에만 적재된다. 그 뒤 `tests/31`은 4개 그룹 26개 규칙과 라이브
  Certificate마다 `ready_status` 시계열 하나를 기대한다. 발생(firing)은 검증되지 않았다.

## 내부 포털 수신자: Beluga Manager (2026-12-03)

소유자 결정: 당분간 Alertmanager는 외부 채널 대신 내부 포털인 Beluga Manager로 통지한다. D-ALERT-34
([ADR-0011](adr/0011-alerting-vmalert-alertmanager-ko.md))는 `manager-portal` 웹훅 수신자와 Manager 인테이크
(D-MALERT-1..4, [API 레퍼런스](../manager/docs/api-reference-ko.md#경보))를 추가한다. 콘솔 **플랫폼 경보** 화면이
전달된 경보와 `Watchdog` 하트비트 패널을 보여 준다. 규칙은 바뀌지 않는다(23개).

- **Manager 고정 뒤로 켜짐.** Manager 이미지를 인테이크가 든 main `2f3ed0d` 빌드로 고정한 뒤로
  `observability.alertmanager.portal.enabled`는 `true`로 배포한다. 기존 클러스터에서는 그 동기화 전에
  `scripts/gitops/01-argocd-bootstrap.sh --alert-receiver-secrets-only`를 실행한다. 절차와 문제 해결:
  [런북](runbooks/alertmanager-portal-receiver-ko.md).
- **켰을 때 라우팅.** `Watchdog`은 10분마다 포털로만 가서 하트비트로 표시되므로(firing 전달이 30분 없으면 stale),
  vmalert -> Alertmanager -> Manager 경로가 조용히 끊기면 콘솔에서 보인다. 그 밖의 경보는 `continue: true`로 먼저
  포털에 가므로, 아래 D-ALERT-32 수신자를 켰다면 `critical`/`warning`은 그쪽에도 그대로 간다.
- **클러스터 안에서만.** URL과 토큰은 부트스트랩 Secret `alertmanager-portal-receiver`에서 온다. Alertmanager 송신은
  `manager-domain-api:8787`만 추가되고 `manager-alert-intake-ingress`는 그 포트로 Alertmanager만 받는다. 게이트웨이
  경로는 거부된다(프록시 헤더가 있으면 404).
- **증거.** 렌더 검사와 로컬 전달 실행(고정 Alertmanager v0.34.2 -> 실제 Manager 앱 -> Postgres: 전달 3회 수락,
  Watchdog 하트비트 저장, 시험 경보 한 행으로 저장 후 해소). #539 고정 뒤(2026-12-03) 라이브로 동작한다: `tests/31`의
  포털 검사(라우팅·웹훅 전달 카운터·Manager 인테이크)가 통과하고, Watchdog 하트비트가 저장되며, 실제
  `KubeletPodEvictions` 경보가 포털에 도달했다(아래 D-ALERT-31).

다루지 않는 것: 콘솔에서의 확인(ack)·silence(Alertmanager UI 사용), 사용자별 통지, `Watchdog`의 외부 dead-man 점검
(포털 하트비트는 같은 클러스터 안에 있다).

## 백업 사본 신선도 경보 (2026-12-02, #5)

규칙 23개, scrape job 14개: 정적 scrape job 하나 추가. 컴포넌트·RBAC 추가 없음.

- **D-ALERT-33:** PostgreSQL 백업의 노드 밖 사본(D-DR-2, [HA/DR 목표](ha-dr-objectives-ko.md) 2.5)은
  `weed filer.sync` 팔로워만큼만 최신이다. 팔로워는 재시작 없이 영원히 재시도하므로 `ContainerRestartingFrequently`는
  멈춤을 보지 못한다. 팔로워 컨테이너(따라가는 버킷 경로마다 하나: postgres-main 백업은 `filer-sync`,
  `seaweedfs.backupCopy.extraPaths` 항목마다 하나 더, D-BCP-4)는 각자 `-metricsPort`(`metricsPort` + i: 9327, 9328, ...;
  컨테이너들이 파드 네트워크를 공유한다)로 실행된다. VictoriaMetrics는 `storage/seaweedfs-backup-sync-metrics`로 컨테이너마다
  타깃 하나를 수집하고(job `seaweedfs-backup-sync`, 타깃 라벨 `backup_path`, `SeaweedFS_filerSync_sync_offset`만 유지.
  `observability.seaweedfsBackupSync.paths`는 같은 경로를 같은 순서로 나열하며 검사기가 렌더된 팔로워와 대조한다),
  `BackupCopySyncStalled`(warning, `for: 10m`)는 `backup_path`별로
  `time() - max by (backup_path) (SeaweedFS_filerSync_sync_offset) / 1e9 > 900`이거나 그 타깃은 up인데 오프셋을 한 번도
  보고하지 않았을 때 울린다. 메트릭 이름과 동작은 SeaweedFS 4.41 소스에서 확인했다:
  게이지는 마지막으로 처리한 이벤트 시각(unix ns)이고, 팔로워가 따라잡은 동안에는 filer의 5초 idle heartbeat가
  현재 시각으로 옮긴다. 스크래치 확인(일회용 4.41 서버 둘, 2026-12-02): 유휴 중에는 게이지가 현재 시각을 따랐고,
  filer B를 멈추자 팔로워는 재시작 없이 계속 돌았으며 게이지는 마지막 처리 이벤트에 머물러 지연이 커졌다. 네트워크:
  `victoria-metrics-egress`에 storage/`app=seaweedfs-backup-sync`의 각 메트릭 포트가 추가되고
  `seaweedfs-backup-sync-metrics-ingress`는 VictoriaMetrics만 받는다. 토글 `observability.seaweedfsBackupSync.enabled`
  (beluga-platform)는 `seaweedfs.backupCopy.enabled`(beluga-data)와 함께 바꾼다. 검사기가 둘의 일치를 요구한다.
  비용: 사본을 다시 만든 뒤 전체 재생 중에 한 번 울릴 수 있다. 탈출구: 라이브 지연 표본으로 임계값을 조정한다.
  **잡지 못하는 것:** 쓰기에 실패한 이벤트 하나는 6초 재시도 후 로그를 남기고 건너뛴다(저장된 오프셋은 가장 오래된 실패에
  머물러 재시작 때 재생된다). 팔로워가 따라잡은 동안에는 5초 heartbeat가 게이지를 현재 시각으로 유지한다. 그래서 사본 쪽
  볼륨 슬롯 고갈(`volumeMax` 16, "no free volumes")이나 청크 읽기 실패는 경보 없이 파일을 빠뜨린다. 이런 누락은
  `tests/35`와 팔로워 로그로만 잡는다(사본 디스크가 차는 것은 `DataFilesystemLow`가 잡는다).
  **발화는 라이브로 확인하지 않았다.** 대응: [HA/DR 목표 2.5](ha-dr-objectives-ko.md).

## 통지 수신자, 기본 꺼짐 (2026-11-30, #408)

Alertmanager의 출하 설정은 여전히 null 수신자다. 규칙 23개는 평가되고 Grafana에서 보이지만
**클러스터 밖으로 나가는 통지는 없다**. D-ALERT-32([ADR-0011](adr/0011-alerting-vmalert-alertmanager-ko.md))는
메커니즘만 추가한다. 목적지는 여전히 소유자 결정이다.

켜는 방법(세 가지가 모두 있어야 하며, 하나라도 없으면 차트 렌더가 실패한다):

1. webhook URL을 담은 Secret을 `platform-system`에 만든다. URL은 값이나 Git에 넣지 않는다:
   `kubectl -n platform-system create secret generic alertmanager-receiver --from-file=url=/path/to/url-file`
   (URL 한 줄, 끝 개행 없는 파일).
2. `observability.alertmanager.receiver.enabled: true`, `secretName: alertmanager-receiver`를 설정한다.
   Slack 호환 incoming webhook이면 `type: slack`을 쓴다(기본 `webhook`은 Alertmanager JSON 페이로드를 보낸다).
3. 목적지를 `observability.alertmanager.extraEgress`에 NetworkPolicy egress 규칙(피어와 포트)으로 추가한다.
   TCP 443의 `ipBlock` 규칙은 `check-alerting-pipeline.py`(D-ALERT-14)가 거부하므로 계약 변경 리뷰가 먼저 필요하다.

1번을 2번보다 먼저 한다. 차트는 Secret의 존재를 확인할 수 없고, Alertmanager Deployment는 `Recreate`이며
Secret 볼륨이 필수다. 변경이 동기화될 때 Secret이나 키가 없으면 실행 중인 Alertmanager 파드가 멈추고 새 파드는
`ContainerCreating`에 머문다(`kubectl -n platform-system describe pod -l app=alertmanager`에
`FailedMount ... secret "alertmanager-receiver" not found`가 보인다). 그동안 Alertmanager UI와 silence를 쓸 수 없고
`tests/31`이 실패한다. 조치: 설정한 키로 Secret을 만들면 파드가 스스로 뜬다. 또는 `receiver.enabled: false`로 되돌린다.

수신자를 켠 동안에는 모든 `extraEgress` 규칙에 `to`와 `ports`가 둘 다 있어야 한다. 빈 규칙은 전체 egress 허용이라
렌더가 실패한다.

켰을 때의 라우팅: `critical`과 `warning` 경보는 수신자로 간다(critical은 1시간, warning은 4시간마다 반복).
`Watchdog`와 그 밖의 심각도는 null 수신자에 남는다. 지금까지의 증거는 렌더 검사뿐이며
(`tests/test_alertmanager_receiver.py`) 전달은 라이브로 측정하지 않았다. 외부 서비스 없이 랩에서 확인하려면
`platform-system`에 `app: alert-sink` 라벨의 일회용 HTTP 수신 파드를 띄우고, Secret을
`http://<sink-service>.platform-system.svc.cluster.local:8080/`로 두고, `extraEgress`에 그 파드와 포트를 허용한 뒤
발화 중인 warning 경보의 POST가 수신 파드 로그에 찍히는지 본다.

다루지 않는 것: 이메일, PagerDuty, 팀별 라우트, `Watchdog`의 외부 dead-man 점검. Beluga Manager의 경보 표시는
[내부 포털 수신자](#내부-포털-수신자-beluga-manager-2026-12-03)(D-ALERT-34)가 맡는다.

## 파드 퇴거 경보 (2026-11-30, #408)

규칙 22개, scrape job 13개. scrape job·컴포넌트·RBAC 추가 없음.

- **D-ALERT-31:** kubelet `/metrics`에는 파드별 ephemeral-storage 사용량 시리즈가 없어서
  (D-ALERT-6) 파드가 #403/#408 경계를 넘어도 경보가 없었다. `KubeletPodEvictions`(warning,
  즉시)는 `kubelet_evictions{job="kubelet"}`이 최근 30분에 늘면 노드·`eviction_signal`별로
  울린다. 선언한 경계는 `ephemeralcontainerfs.limit`, `ephemeralpodfs.limit`, `emptydirfs.limit`
  신호로, 노드 압박은 `nodefs.available`, `imagefs.available`, `memory.available` 등으로
  나온다. kubelet job의 keep 필터가 이 카운터 하나를 더 보존한다. 이 시리즈는 노드에서 첫
  퇴거가 일어나기 전에는 없으므로 규칙은 30분 전 값(없으면 0)과 비교하고, 테스트 31은 시리즈
  존재를 요구할 수 없다.
  비용: 퇴거 뒤에 알리고, 노드와 신호만 알려 주며(파드는
  `kubectl get events -A --field-selector reason=Evicted`로 찾는다), 30분간 유지된다.
  탈출구: kube-state-metrics의 파드 상태 사유, 또는 검토된 파드별 사용량 원천.
  증거: 2026-11-30 랩 VictoriaMetrics에서 식을 평가했다(퇴거가 없어 빈 결과. 같은 형태를
  `vm_rows_inserted_total`에 적용하면 이전 샘플이 없는 분기를 포함해 증가분이 나온다).
  메트릭 이름과 limit 신호는 업스트림 kubelet 소스 기준이다. **2026-12-03 라이브로 발화를
  확인했다:** ephemeral-storage 한도 20Mi를 넘긴 일회용 파드가 `worker-3`에서 퇴거됐고, 약 20초 뒤
  `eviction_signal=ephemeralpodfs.limit`로 경보가 활성화돼 1분 안에 Beluga Manager 포털(D-ALERT-34)에
  도달했다. `emptydirfs.limit`은 실행하지 않았다
  ([증거](ephemeral-storage-bounds.md#confirmed-live-2026-12-03-vagrant-lab)).
  대응: [ephemeral storage bounds](ephemeral-storage-bounds.md#responding-to-kubeletpodevictions).

## 데이터 신선도: Flink 체크포인트 경보 (2026-11-28)

규칙 21개(D-ALERT-31부터 22개), scrape job 13개. scrape job·컴포넌트·RBAC 추가 없음.

- **D-ALERT-29:** Iceberg 싱크는 체크포인트가 완료될 때만 커밋하므로 Flink 잡이 `RUNNING`인
  채로 테이블 갱신이 조용히 멈출 수 있고, `FlinkNoRunningJobs`는 잡 개수만 본다.
  `FlinkCheckpointsStalled`(critical, 5m)는 보고되는 잡의
  `flink_jobmanager_job_numberOfCompletedCheckpoints`가 10분간 바뀌지 않으면 울린다(모든 잡이
  30초마다 체크포인트, 창마다 약 20개). `FlinkCheckpointsFailing`(warning, 5m)은
  `..._numberOfFailedCheckpoints`가 15분간 3회 이상 바뀌면 울린다. 둘 다 기존 `flink` job이
  이미 수집하는 잡별 시리즈를 쓴다. VictoriaMetrics는 새 시리즈의 첫 샘플도 변화로 세므로
  Stalled는 잡 시작 후 10분 동안 울리지 않고, Failing은 재제출·JobManager 재시작 후 15분 안에는
  실제 실패 2회로도 울린다. 알려진 공백: FAILED/CANCELED가 된 잡은 잡별 시리즈가 사라지고 다른
  잡이 `numRunningJobs >= 1`을 유지하므로 두 규칙 모두 울리지 않는다. 아래 D-ALERT-30이 이를
  막는다. 머지 전 라이브 실측: 모든 잡이 10분에 체크포인트 20개를 완료했고 두 식 모두 비어 있었다.
  비용: JobManager 지표만, 고정 창; 탈출구: 실측 체크포인트 시간으로 조정.
- **D-ALERT-30:** `FlinkJobMissing`(critical, 10m)은 기대하는 SQL 잡마다 하나씩
  `absent(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="<name>"})`를 둔다(`beluga_cdc_orders`, `beluga_cdc_customers`,
  `beluga_events_sessionization`. beluga-data `flink.sqlJobsEnabled`는 모든 프로파일에서 true).
  다른 잡은 실행 중인데 한 잡만 사라진 경우를 잡으며, 개수 기반·시리즈별 규칙은 이를 보지 못한다.
  머지 전 라이브: 식은 비어 있었고, 존재하지 않는 이름은 해당 `job_name` 라벨이 붙은 시리즈를 반환했다.
  식은 `and on() up{job="flink"} == 1`로 제한하므로 JobManager·스크레이프 장애는 critical 경보 세 개를
  더하지 않고 `FlinkNoRunningJobs`/`ScrapeTargetDown`으로만 알린다.
  비용: 새 SQL 잡은 여기와 tests/31에 검토된 항목이 필요하다. 탈출구: 잡을 폐기하면 항목을 뺀다.

## 노드 메모리·재시작·시계 검사 (2026-11-16, #45 / #408)

선언 상태이며 라이브 미검증: 규칙 18개, scrape job 13개. 컴포넌트·RBAC 추가 없음.

- **D-ALERT-22:** `NodeMemoryLow`는 `100 * (1 - working_set / capacity)`를 쓴다.
  서로 다른 job 라벨을 가진 두 입력을 먼저 `node`별 집계한 뒤 나눈다.
  여유 <15%가 5분 지속되면 warning, <10%가 2분 지속되면 critical이다.
  제공된 장애 추정치 22/24 GiB는 여유 8.3%로 두 임계값을 넘는다. 지속 시간까지
  확인한 재현이 아닌 추론이다. working set은 Linux `MemAvailable`과 다르며 slab·OOM
  횟수를 따로 측정하지 않는다. 비용: 휴리스틱·캐시 집계 차이. 탈출구: 실측 후 조정.
  cAdvisor의 `machine_memory_bytes`는 `id`/`device` 없이도 보존한다.
  기존 파일시스템 필터는 overlay/tmpfs와 `/dev/shm`을 계속 제외한다.
- **D-ALERT-26/27 (#428 후속):** `NodeMemoryMetricsMissing`은 메모리 입력의 정확한
  selector 중 하나가 전체에서 15분간 사라지면 warning을 낸다. 기존 파일시스템 부재
  유예와 맞춰 노드 재시작을 허용한다. 일부 노드 누락은 탐지하지 않으며 테스트 31은
  여전히 모든 노드 입력을 검사한다. kubelet scrape와 메트릭 필터를 확인한다.
  Alertmanager는 같은 `node`의 critical 동안 `NodeMemoryLow` warning을 억제한다.
  집계가 `instance`를 제거하므로 instance로 묶으면 다른 노드 warning도 억제된다.
  비용: 전체 부재만 지연 탐지·중복 warning 숨김. 탈출구: 검토된 노드별 인벤토리 또는
  집계·억제 설정의 동시 변경.
- **D-ALERT-23:** `ContainerRestartingFrequently`는 동일 Pod/컨테이너의 start time이
  30분 동안 3회 이상 바뀐 상태가 5분 지속될 때 warning이다. 롤아웃의 새 Pod 이름은
  별도 시계열이며 합산하지 않는다. resource 메트릭에 owner-kind 라벨이 없어 차트의
  Deployment/StatefulSet Pod 이름·Kubernetes safe-encoded 해시 패턴만 허용한다. migration·seed·hook을 포함한 차트
  Job은 제외된다. 오퍼레이터 관리 Kafka/CNPG/Flink와 커스텀 워크로드는 이 일반 규칙
  범위 밖이고 기존 Flink 재시작 경보는 유지한다. 허용된 컨트롤러와 같은 Pod 이름
  패턴을 의도적으로 쓰는 커스텀 Job은 이 입력만으로 구분할 수 없다. 비용: 제한된
  커버리지. 탈출구: 검토된 소유권 메타데이터 추가. 가짜 `owner_kind` selector는 쓰지 않는다.
- **D-ALERT-24/25:** 노드·exporter·평가기의 시계가 같으므로 클러스터 내부 vmalert만으로
  독립 기준 시계와 비교할 수 없다. 신뢰할 수 있는 운영자 호스트에서
  `KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash tests/32-node-clock-sanity.sh`를 실행한다.
  호출자/리포 kubeconfig를 비공개 임시 파일로 격리하고 kubectl의 CA·클라이언트 인증서
  검증을 유지한다. `/version` 본문 대신 `/healthz -v=8` 응답 `Date`를 읽고 API 시차와
  노드별 Ready heartbeat 미래 시차를 출력한다. `NODE_CLOCK_MAX_SKEW_SECONDS` 기본값은
  120이며 양의 정수만 허용한다. 절대 API 시차·미래 heartbeat가 임계값을 넘거나
  헤더/heartbeat 누락·TLS/인증 실패·API 불통이면 실패한다. 요청 지연과 Date의 1초
  정밀도는 API 비교에서 허용한다. 비용: 시점 검사·호스트/프록시 시계 신뢰·client-go
  텍스트 헤더 형식 의존. 탈출구: API/TLS 장애 시 호스트/게스트 직접 비교.
  연속 호출/페이징·NTP 설정·복구는 추가하지 않는다.

메트릭 근거: [Kubernetes v1.35 resource collector](https://raw.githubusercontent.com/kubernetes/kubernetes/v1.35.0/pkg/kubelet/metrics/collectors/resource_metrics.go)를
읽어 working set·start time 이름과 Pod/container/namespace 라벨을 확인했다.
[cAdvisor v0.53 machine collector](https://raw.githubusercontent.com/google/cadvisor/v0.53.0/metrics/prometheus_machine.go)를
읽어 용량 메트릭과 파일시스템 라벨 부재를 확인했다.
[client-go v0.35 transport](https://raw.githubusercontent.com/kubernetes/client-go/v0.35.0/transport/round_trippers.go)를
읽어 verbosity 8의 응답 헤더 출력을 확인했다. 이는 업스트림 계약이며 실제 kubelet의
노출/수집 여부는 추론이다. 이 작업자는 라이브 측정하지 않았다. 리포 인시던트 raw/28은
이전 14개 규칙 검사만 입증하며 신규 입력의 근거가 아니다.
[컨트롤러 해시](https://raw.githubusercontent.com/kubernetes/kubernetes/v1.35.0/pkg/controller/controller_utils.go)와
[safe-encoding 문자 집합](https://raw.githubusercontent.com/kubernetes/apimachinery/v0.35.0/pkg/util/rand/rand.go)도
읽었다. 해시에서 모음을 제외해 `keycloak-clients-*`·`lakekeeper-bootstrap-*`를 Deployment
Pod로 오인하지 않는다. 오프라인 검사기는 네 값 조합에서 렌더된 모든 차트 Job 제외와
Deployment/StatefulSet 포함을 확인한다.

대응: 호스트/VM 메모리·slab·OOM·컨테이너 이전 로그를 확인하고 가용성 영향을 검토한 뒤
원인 워크로드 부하를 낮춘다. API 불통이면 호스트/VM 진단을 사용한다. 신뢰할 수 있는
호스트 시계와 게스트/RTC를 비교한 뒤 [Colima 복구 절차](colima-single-node-ko.md)를 따른다.
자동 재부팅·워크로드 삭제·시각 교정은 추가하지 않았다. 기본 null 수신자는 외부로 보내지
않으므로 노드/평가기 전체 장애 탐지에는 외부 watchdog이 여전히 필요하다.

To confirm live: 테스트 31의 모든 노드 양수 용량/working set·node 라벨 일치·재시작
시계열·정상 규칙 18개를 확인한다. 테스트 32는 실제 클라이언트 인증서 kubeconfig로
Date를 읽고 미래 heartbeat/시차를 거부해야 한다. 별도 승인된 검사로 warning/critical
전이·캐시/slab 영향·알림 경로를 확인한다. 오프라인 구조·stub 검사는 PromQL 평가나
알림 전달을 입증하지 않는다.

> **갱신 2026-11-15 — 이슈 #408·#412, 선언 상태(라이브 미검증):** VictoriaMetrics에 전체 노드와 `database`/`platform-system` CNPG Pod SD를 추가하고, **새 RBAC 없이** 정적 `Service/flink-cluster-metrics`(`flink-cluster-metrics.streaming.svc.cluster.local:9249`, `D-ALERT-21`)로 Flink JobManager Prometheus 리포터(`:9249`)를 스크레이프한다. 직접 kubelet TLS `:10250`는 `victoria-metrics` ServiceAccount의 `nodes/metrics get` 및 node list/watch만 쓰며, pod list/watch는 두 namespace의 Role로 한정한다. `nodes/proxy`·Secret API 권한은 없다. kubelet 세 job은 filesystem/resource 메트릭(`kubelet-resource`는 Flink 재시작 탐지용 `container_start_time_seconds` 포함)만, cAdvisor는 machine memory capacity 및 `id="/",device=~"/dev/.+",device!="/dev/shm"`의 host fs usage/limit만 보존해 tmpfs/overlay를 제외한다. NodeRootFilesystemLow 이름은 유지하며 용량 >1073741824 bytes를 `node, device`별로 평가해 root/data disk를 포함한다. 실측한 cloud-init ISO는 항상 100%여서 전체 장치 최솟값은 오탐이다. 1 GiB 이하 또는 `/dev/` 밖 파일시스템은 제외되며 부재 경보와 테스트 31(모든 노드 용량 >1 GiB, 장치 출력)이 보완한다. 탈출구는 node-exporter mountpoint 라벨이다. node-exporter·kube-state-metrics는 추가하지 않는다. vmalert 규칙 18개(스크레이프 job 13개): root/data 여유 <20% warning / <12% critical, 슬롯 WAL >512MiB/10m warning / >900MiB/2m critical, 슬롯 비활성 /15m, pg_wal >2GiB/10m, archive ready >20/15m, scrape 실패 /10m, `NodeRootFilesystemMetricAbsent` /15m warning(동일 usage/limit selector의 전체 부재; 노드별 부재는 테스트 31), `FlinkNoRunningJobs` /5m critical(`up{job="flink"} == 0` 또는 `absent(flink_jobmanager_numRunningJobs{job="flink"})` 또는 `< 1`), `FlinkJobManagerRestarting` /5m warning(`changes(container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="flink-main-container"}[15m]) >= 2` 또는 `resets(flink_jobmanager_Status_JVM_CPU_Time{job="flink"}[15m]) >= 2`), Watchdog. container fs는 전체 로그/emptyDir 사용량을 보장하지 않아 파드별 ephemeral storage 경보는 생략한다. VM은 단일 장애 지점이다. Alertmanager silence/nflog는 256Mi PVC에 보존하며 기본 null 수신자는 **외부 알림을 보내지 않는다**. 채널/담당자는 오너 미결정이며 승인 후 `observability.alertmanager.config`와 `extraEgress` 값으로 확장한다. Grafana 내장 Alertmanager 데이터소스와 VM `-vmalert.proxyURL`로 경보/규칙을 조회하며 플러그인·공개 호스트명은 추가하지 않는다. `check-alerting-pipeline.py`는 구조만 검사하고 Ready·TLS/RBAC/SD·메트릭·평가·Watchdog 전달은 `tests/31-alerting-pipeline.sh` 라이브 확인이 필요하다. [ADR-0011](adr/0011-alerting-vmalert-alertmanager-ko.md), [CDC/스토리지 런북](runbooks/cdc-slot-wal-retention-ko.md), [Flink HA 손상 체크포인트 런북](runbooks/flink-ha-broken-checkpoint-ko.md). 아래 제안은 역사 기록이며 ‘평가기/Alertmanager 없음’은 이전 상태다.

> **2026-11-12 CDC 디스크 탐지:** `tests/29-cdc-slot-wal-retention.sh`는 읽기 전용으로 슬롯 보존 WAL(<1GiB), 모든 Connect Pod의 `/kafka/logs` 할당 사용량(<=200MiB), kubelet nodefs/imagefs 여유(>=20%)를 검사합니다. WAL이 imagefs를 채운 것과 별개로 Connect의 무제한 시간별 로그가 nodefs를 채웠습니다. GitOps에 콘솔 로깅·재접속 로거 ERROR·log/tmp emptyDir 상한·ephemeral-storage limit을 선언했으며 실제 로그 회전·eviction은 이번 변경에서 라이브 검증하지 않았습니다. 현재 VM scrape 목록에 CNPG 9187·노드 exporter가 없고, custom query ConfigMap·경보 평가기·프로비저닝 대시보드 관례도 없습니다. CNPG 기본 `cnpg_pg_replication_slots_*` 메트릭은 VM 수집/알림 증거가 아닙니다. 이 검사는 시점 검사이며 자동 알림/스케줄은 미구축입니다. [복구 런북](runbooks/cdc-slot-wal-retention-ko.md).

[English](monitoring-alerting-coverage.md) | 한국어

> **갱신 2026-11-09 (이슈 #366):** 아래 내용은 2026-10-07 시점 상태다. Prometheus Stack 서술은 VictoriaMetrics single-node + Grafana로 대체됐고(`gitops/charts/beluga-platform/templates/observability.yaml`, VERSIONS.md 행), `grafana-external` NodePort 껍데기는 삭제됐으며, Grafana는 APISIX를 거쳐 `grafana.<baseDomain>`에서 Keycloak SSO로 제공된다. 알림 규칙·Alertmanager·로그(Loki)는 범위 밖이며 로그는 Kubernetes Events로 유지한다.

[Issue #14](https://github.com/dasomel/beluga/issues/14) ("Define service-level monitoring, alerting, and incident response coverage") 관련 문서.

> **상태: 제안(PROPOSAL). 문서 전용.** 규칙, exporter, 대시보드, 스크립트, 매니페스트를 변경하지 않는다. 저장소 관련
> 서술에는 이 문서를 작성한 커밋에서 읽은 `file:line`을 붙였다. 라이브 관련 서술은 2026-10-07(약 14:07 UTC)에 실행한 읽기 전용 `kubectl`
> 명령에서 나왔으며 **L#** 로 표시한다. 측정하지 않은 항목은 **not verified live** 이다. 외부
> 서술은 공식 페이지 `[S#]`(접근일 2026-10-07)를 인용하거나 **no official recommendation** 이라고 밝힌다. 심각도, 대응
> 목표, 소유권은 **Owner decisions** 이며, 근거와 함께 선택지로 제시할 뿐 사실로 제시하지 않는다.
> (영문 라벨은 그대로 유지한다: **Proposed** = 제안, **Owner decision** = 소유자 결정, **not verified live** = 라이브 미검증,
> **no official recommendation** = 공식 권고 없음.)

---

## 1. 목적 및 이슈 매핑

| Issue #14 인수 기준 | 다루는 위치 |
|---|---|
| 핵심 서비스에 실행 가능한(actionable) 알림이 있다 | 3절(공백)과 4.2절(카탈로그) |
| 심각도와 대응 목표가 문서화되어 있다 | 4.3절(선택지) |
| 런북이 있고 알림에서 링크된다 | 4.5절 |
| 주요 계층마다 통제된 장애 1건으로 탐지를 시연한다 | 5절 |
| 운영 상태 리포트가 반복 가능하게 생성된다 | 4.6절 |

---

## 2. 현재 상태 (확인됨)

### 2.1 저장소

경보 스택이 생기기 전의 기준 기록(2026-10-07)이다.

| 사실 | 근거 |
|---|---|
| "Prometheus Stack 67.4.0 (`prometheus-community/kube-prometheus-stack`)"이 컴포넌트로 나열되어 있고 README 아키텍처 표에도 있다 | [`VERSIONS.md:20`](../VERSIONS.md#L20), [`README.md:66`](../README.md#L66) |
| 이와 관련해 저장소에 있는 산출물은 values 블록(`prometheusGrafana.enabled: true`, 포트)과 `app.kubernetes.io/name=grafana`를 선택하는 NodePort `Service` `grafana-external`뿐이다. 저장소 전체에서 `kube-prometheus`, `alertmanager`, `PrometheusRule`/`ServiceMonitor`를 검색하면 `VERSIONS.md` 행만 나오며, 스택을 설치하는 템플릿, 부트스트랩 단계, ArgoCD Application은 없다 | [`values.yaml:18-22`](../gitops/charts/beluga-platform/values.yaml#L18-L22), [`platform-services.yaml:8-21`](../gitops/charts/beluga-platform/templates/platform-services.yaml#L8-L21) |
| Kafka에는 `metricsConfig`가 없고, `prometheus.io/scrape` 어노테이션을 가진 파드도 없다(`gitops/` 검색 결과 일치 없음) | [`03-strimzi-kafka.yaml:34-108`](../gitops/charts/beluga-data/templates/03-strimzi-kafka.yaml#L34-L108) |
| Keycloak은 `grafana` OIDC 클라이언트를 등록한다(로그인 쪽은 있으나 서비스는 없음) | [`keycloak.yaml:211`](../gitops/charts/beluga-platform/templates/keycloak.yaml#L211) |
| `make test` / `tests/01-cluster-health.sh`는 노드 수와 파드 phase를 한 번 확인한다. 이는 상태 검사이지 모니터링이 아니다(`tests/01` 13-37행) | [`01-cluster-health.sh:13-37`](../tests/01-cluster-health.sh#L13-L37), [`run-all.sh:12-29`](../tests/run-all.sh#L12-L29) |
| 패턴으로 쓸 수 있는 기존 리포트형 도구: `make drift-live --out` JSON, `scripts/generate_sizing_report.py`, `scripts/generate_release_qa_report.py` | [`Makefile:147-155`](../Makefile#L147-L155) |
| 실수 로그에는 모니터링이 드러냈어야 할 조용한 실패가 있다: 멈춘 훅 Job, 10일간의 Keycloak CrashLoop, 8일간 정체된 import Job, 수정을 조용히 되돌린 `selfHeal` | [`mistakes-log.md:49`](mistakes-log.md#L49), [`:63`](mistakes-log.md#L63), [`:86`](mistakes-log.md#L86), 그리고 2026-09-08 항목 |

### 2.2 라이브 측정 (읽기 전용, 2026-10-07)

경보 스택이 생기기 전의 기준 기록이다. 현재 상태는 3절에 있다.

| # | 명령 | 결과 |
|---|---|---|
| L1 | `kubectl get prometheusrules,servicemonitors,podmonitors,alertmanagers,prometheuses -A` | `error: the server doesn't have a resource type "prometheusrules"` (Prometheus Operator CRD가 설치되어 있지 않음) |
| L2 | `kubectl get pods -A \| grep -E "prometheus\|alertmanager\|grafana\|kube-state\|node-exporter"` 및 `kubectl get svc -A \| grep -i -E "prom\|graf\|alert"` | 파드 없음. Service `platform-system/grafana-external`(NodePort 30000) 하나가 있으며 Endpoints는 `<none>` |
| L3 | `kubectl get apiservices \| grep metrics` | `metrics.k8s.io`를 `kube-system/metrics-server`가 제공(리소스 메트릭만 제공, 알림 평가 없음) |
| L4 | `kubectl -n argocd get cm argocd-notifications-cm` | `DATA 0`으로 존재(트리거/서비스 설정 없음). notifications 컨트롤러 파드는 실행 중 |
| L5 | `kubectl -n database get backup.postgresql.cnpg.io -o yaml`; 클러스터 `status.conditions` | 백업 2개(2026-10-05T02:00:00Z 시작, 둘째는 2026-10-07T02:09:09Z 생성)가 각각 약 2일, 약 7시간 50분 동안 멈춰 있다가 instance manager 재시작 때에야 `failed`로 표시됐다("instance manager was restarted during backup"). `lastSuccessfulBackup` 없음. `ContinuousArchiving=False`가 2026-10-04T07:19:43Z부터 계속(`AccessDenied ... CreateBucket`, [HA/DR 목표](ha-dr-objectives-ko.md) 2.2 참고). 이에 대해 알림이 없었다(알림 스택 없음, L1): 규칙은 "백업이 N시간 넘게 실행 중"과 "ContinuousArchiving false" 둘 다 다뤄야 한다 |
| L6 | `kubectl -n streaming get kafka beluga-kafka` conditions | `Ready=True`와 함께 `Warning` `KafkaMinInsyncReplicas`("min.insync.replicas ... defaults to 1 which does not guarantee reliability") |
| L7 | `kubectl get certificates -A` | Certificate 4개 `Ready=True`. 갱신 시각은 2026-12-03(리프 인증서 3개)과 2027-06-04(내부 CA) |
| L8 | `kubectl get pods -A` 재시작 횟수(누적, 클러스터 생성 후 3d6h) | 상위: `metallb-frr-k8s` 258, `metallb-speaker` 251, `cert-manager-cainjector` 242, `clickstream-gen` 217, `openldap` 205, `apisix-ingress-controller` 186, `seaweedfs-0` 165, `cnpg-controller-manager` 156. 원인은 조사하지 않음. Running이 아닌 파드 없음. 측정 시점에 Warning 이벤트 없음 |
| L9 | `kubectl get --raw .../flink-cluster-rest:8081/proxy/jobs/overview` | 잡 3개 `RUNNING`. 10:19 UTC에 시작됨(클러스터 생성 시각이 아님). 즉 아무 신호 없이 최소 한 번 재시작되었다 |

---

## 3. 인수 기준 대비 공백

| 기준 | 상태 | 공백 |
|---|---|---|
| 핵심 서비스에 실행 가능한 알림이 있다 | **Partial (2026-12-28)** | vmalert와 Alertmanager가 실행되고(ADR-0011) 모든 규칙이 런북을 링크한다. 아직 자체 경보가 없는 것의 예: Trino 쿼리 상태(메트릭 exporter 없음), Kafka lag와 under-replicated 파티션, 실패한 Kafka Connect 커넥터·태스크, PostgreSQL 복제 지연, 로그인 프로브, 실행 중이지만 멈춘 컨테이너 |
| 심각도와 대응 목표 | **Partial** | 모든 규칙에 심각도가 있다. 대응 목표, 소유권, 리포트 주기는 소유자 결정이다(6절) |
| 알림에서 링크되는 런북 | **Met** | 모든 규칙에 `runbook_url`이 있고 정적 게이트가 검사한다. 일부 링크는 런북이 아니라 참고 문서로 연결된다 |
| 계층별 통제된 장애 | **Met (2026-12-28)** | 5절의 여섯 계층마다 통제된 장애 하나가 Vagrant 클러스터에서 경보를 울렸다 |
| 반복 가능한 상태 리포트 | **Partial** | 특정 시점 리포트 패턴은 있으나(2.1) 서비스 상태나 추세를 다루는 것은 없다 |

이 표는 2026-12-28에 다시 썼다. 첫 판(2026-10-07)에서는 메트릭 스택이 아예 없었다.

---

## 4. 제안 (모두 **Proposed**)

### 4.1 원칙

사용자에게 중요한 증상에 대해 알림을 설정하고, 알림 수는 적게 유지하며, 짧은 일시적 변동은 허용하고, 모든 알림이 실행 가능하도록 하며 콘솔과 런북에 링크한다 [S1]. Alertmanager는 알림을 라우팅하고 그룹화할 뿐이며, 규칙 평가는 Prometheus의 일이다 [S2].

### 4.2 알림 카탈로그 (계층별 시작 세트)

메트릭 이름은 공식 페이지를 읽은 경우에만 인용했으며, 나머지 행은 "구현 중 확인"이라고 적었다.

| 계층 | 신호 (알림 조건) | 메트릭 / 소스 | 심각도 (선택지) |
|---|---|---|---|
| GitOps | Application이 30분 동안 `Synced`가 아님(`ArgoCDAppOutOfSync`) 또는 15분 동안 헬스 `Degraded`/`Missing`/`Unknown`(`ArgoCDAppUnhealthy`, D-ALERT-36, [런북](runbooks/gitops-state-recovery-ko.md)) | `argocd_app_info{job="argocd-application-controller"}` [S3], `max by (namespace, name, project)`로 집계 | warning(둘 다; Degraded도 warning, [D-ALERT-36](#argocd-application-경보-2026-12-21-14) 참고) |
| GitOps 드리프트 | 비인가 드리프트 보고됨 | `make drift-live` JSON ([GitOps 드리프트 제어](gitops-drift-control-ko.md) 참고) | warning |
| PostgreSQL | 인스턴스 다운. 복제 지연. **최근 성공한 백업 없음 / 복구 지점 없음** | `cnpg_collector_up`, `cnpg_pg_replication_lag`, `cnpg_collector_last_failed_backup_timestamp`, `cnpg_collector_last_available_backup_timestamp` (포트 9187, PodMonitor는 수동 생성) [S4]. Barman Cloud Plugin(manager-db, D-BCP-3 이후 postgres-main)에서는 백업 메트릭이 `barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp`, `..._last_available_backup_timestamp`, `..._first_recoverability_point`다(플러그인 v0.16.0 `web/docs/observability.md`, [D-ALERT-37](#cnpg-백업db-경보-2026-12-23-5)부터 스크레이프·경보; 복제 지연은 아님) | critical (다운, 백업 오래됨) |
| Kafka | 브로커/컨트롤러 다운, under-replicated 파티션, 컨슈머 랙(CDC) | `metricsConfig`(JMX exporter 또는 Strimzi Metrics Reporter)와 Strimzi 예시 규칙 필요 [S5]. 메트릭 이름: 확인 | critical / warning |
| Kafka Connect (Debezium) | 커넥터 또는 태스크 `FAILED` | Strimzi `KafkaConnector` 상태. 메트릭 이름: 확인 | critical |
| Flink | 잡이 `RUNNING`이 아님 / JobManager 비응답(`FlinkNoRunningJobs`); JobManager 반복 재시작(`FlinkJobManagerRestarting`); 데이터 신선도: 10분간 완료된 체크포인트(=Iceberg 커밋) 없음(`FlinkCheckpointsStalled`) 또는 체크포인트 반복 실패(`FlinkCheckpointsFailing`, D-ALERT-29) | 정적 `Service/flink-cluster-metrics` 경유 포트 9249 Prometheus reporter [S6](`flink_jobmanager_numRunningJobs`, `flink_jobmanager_Status_JVM_CPU_Time`, 잡별 `flink_jobmanager_job_numberOf{Completed,Failed}Checkpoints`) + `kubelet-resource` `container_start_time_seconds`(`D-ALERT-21`, [런북](runbooks/flink-ha-broken-checkpoint-ko.md)) | critical(`FlinkNoRunningJobs`, `FlinkCheckpointsStalled`, 5m) / warning(`FlinkJobManagerRestarting`, `FlinkCheckpointsFailing`, 5m) |
| Trino | 코디네이터 사용 불가. 큐 대기/실패 쿼리 비율(포화) | Trino JMX/메트릭: **미검증**, 확인 | warning |
| 오브젝트 스토리지 | 볼륨 용량(PVC는 5Gi), S3 엔드포인트 가용성 | kube-prometheus-stack의 kubelet 볼륨 통계(확인), blackbox 프로브 | 사용률이 높으면 critical |
| 인증/ID | Keycloak/OpenLDAP 다운, 로그인 프로브 실패 | blackbox/synthetic 프로브(tests 06/07/10 로직 재사용) | critical |
| 인증서 | Ready 아님(`CertificateNotReady`), 갱신 지연(`CertificateRenewalOverdue`), 만료 7일 미만(`CertificateExpiringSoon`, D-ALERT-35); CNPG와 Kafka CA 인증서(D-ALERT-39, [인증서 수명주기](certificate-lifecycle-ko.md) 3.5) | 포트 9402의 cert-manager 컨트롤러 [S7]: `certmanager_certificate_ready_status`, `certmanager_certificate_renewal_timestamp_seconds`, `certmanager_certificate_not_after_timestamp_seconds`(2026-12-08 라이브 실측; [인증서 수명주기 3.1](certificate-lifecycle-ko.md#31-인증서-알림-d-alert-35-2026-12-08)) | warning(Ready 아님 15m, 지연 1h) / critical(7일 미만) |
| 플랫폼 | 파드 재시작 비율, 노드 메모리/디스크 압박, 허용 중단 0인 PDB | 스택의 kube-state-metrics / node-exporter(확인) | warning |

### 4.3 심각도와 대응 목표 (선택지, **Owner decision**)

세 가지 등급을 제시한다. 수치 목표에 대한 **No official recommendation** 이 있으며, 소유자가 고른다.

| 등급 | 의미 | 대응 목표 선택지 | 알림 방식 |
|---|---|---|---|
| P1 critical | 데이터 손실 위험 또는 한 계층의 전면 장애(CNPG 다운, 백업 오래됨, Kafka ISR 미달, Flink 잡 중단) | 업무 시간 기준 수 시간 내 확인 vs 24x7: **Owner decision** | 페이지 |
| P2 warning | 성능 저하 또는 위험 상태이며 즉각적 손실은 없음 | 다음 영업일 | 티켓/채팅 |
| P3 info | 추세/위생(인증서 갱신 윈도우, 재시작) | 주간 검토 | 리포트만 |

### 4.4 소유권 및 에스컬레이션

저장소에는 온콜 담당자가 명시되어 있지 않다. 제안: 런북 인덱스에 역할(플랫폼 운영자, 데이터 엔지니어, ID 소유자), 주/부 연락처 필드, 저장소 소유자로의 에스컬레이션 단계를 담은 표를 둔다. 구체적인 이름은 **Owner decision** 이다.

### 4.5 런북

디렉터리 `docs/runbooks/`(+ `-ko`)에 이슈에 나열된 장애마다 한 페이지를 둔다. 각 페이지에는 증상과 알림, 처음 수행할 읽기 전용 확인 세 가지, 안전한 완화 조치, 에스컬레이션 시점, 사후 로그 항목(`mistakes-log.md`에 기록)을 담는다. 페이지: Kafka 랙, 커넥터 장애, Flink 잡 장애(훅 재제출 경로와 JobManager 재시작 시 잡 손실 포함, [업그레이드 절차](upgrade-rollback-procedures-ko.md) G1/G2 참고), Trino 포화, CNPG 장애와 실패한 백업, 오브젝트 스토리지 용량, Keycloak/LDAP 장애, ArgoCD 드리프트. 알림 어노테이션에 `runbook_url`을 넣는다.

페이지가 없던 두 항목은 작성했다: [CNPG 장애](runbooks/cnpg-failure-ko.md)(`postgres-main`, `manager-db`)와
[Trino 포화](runbooks/trino-saturation-ko.md). 둘 다 라이브 클러스터에서 실행한 적이 없다. CNPG 백업·DB 경보(D-ALERT-37)는 CNPG 장애
런북을 가리킨다. 후속: 이 런북들과 관련된 다른 알림은 가리키지 않고(예를 들어 `WalArchiveBacklog`의 `runbook_url` 변경은
차트 변경이다), Trino 알림은 여전히 없다.

### 4.6 주기적 상태 리포트

읽기 전용 스크립트 `scripts/ops/health-report.py`가 결정적(deterministic) JSON과 짧은 Markdown 요약을 작성한다: 노드와 파드 상태, Application sync/health, CNPG 백업 최신성, Flink 잡 상태, 인증서 만료, 재시작 이상치(측정 L5-L9가 첫 세트). `drift-live --out` 패턴을 재사용한다. 주기와 보존 기간은 **Owner decision** 이다.

### 4.7 개발 프로필의 노이즈

프로필에 따라 규칙 세트를 두 가지로 고른다([환경 프로필](environment-profiles-ko.md) 참고): 프로덕션 스타일은 모든 P1/P2를 켜고, 개발 프로필은 P1만 유지하며 P2/P3는 리포트로 보낸다. 단일 레플리카 워크로드와 허용 중단이 0인 PDB는 개발 프로필에서 정상이므로 페이지를 울려서는 안 된다.

---

## 5. 검증 및 테스트 아이디어 (통제된 장애, 랩 전용)

### 5.1 2026-12-28 훈련 (Vagrant, 32 GB 프로파일)

노드 4개를 모두 cordon하고 서비스마다 파드 하나를 삭제해, 대체 파드가 14분 동안 `Pending`에 머물게 했다. 수명이 짧은 테스트
Certificate와 존재하지 않는 경로를 가리키는 ArgoCD Application도 추가했다. 시간은 주입 시각(04:54:52 UTC) 기준이며 약 15초
간격으로 확인했다.

| 계층 | 장애 | 발생한 경보 | 경과 |
|---|---|---|---|
| 인증서 | 이미 7일 창 안에 든 Certificate | `CertificateExpiringSoon` | 6분 33초 |
| Flink | JobManager 파드 삭제 | `FlinkNoRunningJobs`, 이어서 `ScrapeTargetDown` | 6분 33초, 11분 35초 |
| 인증/ID | Keycloak 파드 삭제 | `ServiceDown` | 10분 49초 |
| Kafka | 브로커 3개 중 하나 삭제 | `KafkaBrokerMissing` | 11분 20초 |
| PostgreSQL | `manager-db` 인스턴스 삭제 | `CNPGDatabaseDown` | 11분 35초 |
| GitOps | 동기화 상태를 알 수 없는 Application | `ArgoCDAppOutOfSync` | 약 31분(규칙이 30분을 기다림) |

노드를 uncordon하고 1분 46초 뒤에는 삭제한 파드와 관련된 경보가 하나도 울리지 않았다. 표본은 vmalert가 VictoriaMetrics에 쓰는
`ALERTS` 시계열이다. 각 경보가
Manager 포털에 전달됐는지는 확인하지 않았고, 멈춘 컨테이너, 가득 찬 디스크, 노드 손실은 훈련에 없다.

### 5.2 처음의 테스트 아이디어

| 계층 | 장애 | 기대 탐지 |
|---|---|---|
| GitOps | `selfHeal`을 일시 중지한 상태에서 Deployment를 수동으로 스케일(소유자 실행) | 드리프트 리포트 발견 또는 `OutOfSync` 알림 |
| PostgreSQL | WAL 아카이빙을 막는다(예: 스크래치 클러스터에서 잘못된 버킷 지정, L5 조건 재현) | 한 번의 scrape와 규칙 윈도우 이내에 아카이빙 실패와 백업 오래됨 알림 |
| Kafka | 브로커 하나 중지 | under-replicated / broker-down 알림 (참고: RF=1이면 손실은 경고에 그치지 않고 데이터 사용 불가가 된다) |
| Flink | JobManager 파드 삭제(잡 손실 재현) | job-not-running 알림 |
| 인증/ID | Keycloak을 0으로 스케일 | 로그인 프로브 알림 |
| 인증서 | 수명이 짧은 테스트 인증서 발급 | 만료 윈도우 알림 |

각 항목은 리허설 클러스터에서만 실행한다. 5.1은 GitOps, PostgreSQL, 인증/ID에 다른 장애를 썼다. WAL 아카이빙 차단과 수동으로 만든
드리프트는 아직 훈련하지 않았다.

---

## 6. 남은 소유자 결정

| # | 결정 | 권고 (근거) |
|---|---|---|
| D1 | 저장소에서 Prometheus Stack을 설치할 것인가, 아니면 README/`VERSIONS.md`에서 해당 서술을 제거할 것인가 | 결정됨: VictoriaMetrics와 vmalert, Alertmanager([ADR-0011](adr/0011-alerting-vmalert-alertmanager-ko.md)) |
| D2 | 운영 시간(24x7 또는 합의된 시간)과 대응 목표 | 학습 프로필은 합의된 시간. HA 프로필과 함께 재검토 |
| D3 | 알림 채널(채팅/이메일) | 소유자 입력 필요. ArgoCD notifications는 비어 있음(L4) |
| D4 | 등급별 소유자와 에스컬레이션 담당 | 4.4의 소유권 표를 채운다 |
| D5 | 리포트 주기와 보존 기간 | 주간 리포트, 릴리스 산출물로 보관 |
| D6 | 장애 테스트 주기 | 릴리스 리허설마다 |

---

## 7. 후속 구현 작업 (순서대로, 작게)

| # | 작업 | 인수 테스트 아이디어 |
|---|---|---|
| T1 | 다른 스택으로 완료(ADR-0011). 원래 작업: 메트릭 스택(ArgoCD Application)과 null receiver를 가진 Alertmanager를 배포한다 | `kubectl get prometheusrules`가 동작하고 타깃이 up |
| T2 | Kafka, Flink, CNPG 메트릭을 노출한다(PodMonitor) | 각각에 대해 타깃이 나열됨 |
| T3 | 규칙: CNPG 백업 오래됨(완료: D-ALERT-37), ArgoCD 미동기화(완료: D-ALERT-36), 인증서(완료: D-ALERT-35), 파드 재시작 | 규칙이 로드되고 강제 장애에서 발화함 |
| T4 | `docs/runbooks/` 골격과 어노테이션 링크 | 모든 규칙에 런북 URL이 있는지 CI 검사 |
| T5 | `scripts/ops/health-report.py` | 두 번 실행해도 출력이 반복 가능 |
| T6 | 통제된 장애 훈련(2026-12-28 완료, 5.1절) | 계층별 증적 파일 1개 |

---

## 2026-11-12 업데이트: emptyDir·ephemeral-storage 상한 (#403)

두 차트가 렌더하는 Deployment/StatefulSet/DaemonSet/Job의 disk emptyDir 상한과
컨테이너(init 포함) ephemeral-storage request/limit을 선언했다. 렌더 검사는
기본·full·SSO·full+SSO에서 양수 sizeLimit과 request ≤ limit을 강제하며 Connect의
로그 마운트 검사도 유지한다. **이 범위의 Memory emptyDir는 0개**이며 검사에서 면제한다.
외부 CNPG 파드의 shm은 Memory이며 범위 밖이다. 상세 예산·퇴거 영향·오퍼레이터 후속 필드는
[저장소 상한 인벤토리](ephemeral-storage-bounds.md), 제공된 실측 원문은
[영문 증거 절](monitoring-alerting-coverage.md#2026-11-12-update-emptydir-and-ephemeral-storage-bounds-403)을 본다.

Airflow home 2,009,600KiB는 `/home/airflow` 설치본 포함 볼륨 전체 값이며 로그 크기로
단정하지 않는다. `/opt/airflow/logs`와 `/home/airflow/logs`에 공식 3.4.0 이미지
`/clean-logs`(3일 보존·15분 간격)를 기동한다. 로그 burst/열린 파일은 상한을 넘겨 단일
LocalExecutor 파드를 퇴거시키고 태스크를 중단할 수 있다. 확인한 것은 소스·정적 렌더·문법이며
실제 로그 정리·퇴거·복구는 라이브 미검증이다. **자동 수집/경보 평가/알림 파이프라인은 여전히 없다.**

---

## 출처

모두 2026-10-07에 접근했다.

| ID | 출처 |
|---|---|
| S1 | Prometheus, Alerting practices: https://prometheus.io/docs/practices/alerting/ |
| S2 | Alertmanager configuration: https://prometheus.io/docs/alerting/latest/configuration/ |
| S3 | ArgoCD metrics: https://argo-cd.readthedocs.io/en/stable/operator-manual/metrics/ |
| S4 | CloudNativePG 1.30 monitoring: https://cloudnative-pg.io/docs/1.30/monitoring |
| S5 | Strimzi deploying guide, metrics: https://strimzi.io/docs/operators/latest/deploying#assembly-metrics-config-files-str |
| S6 | Flink 1.20 metric reporters: https://nightlies.apache.org/flink/flink-docs-release-1.20/docs/deployment/metric_reporters/ |
| S7 | cert-manager Prometheus metrics: https://cert-manager.io/docs/devops-tips/prometheus-metrics/ |

`ContainerRestartingFrequently`에 선택 활성화한 `database/shop-gen`도 포함한다. DB 장애는 7회 시도 후, 숫자 설정 오류는 즉시 비정상 종료한다. pip 장애는 프로세스 안에서 재시도한다. [Shop 트래픽](shop-traffic-generator-ko.md) 참고.
