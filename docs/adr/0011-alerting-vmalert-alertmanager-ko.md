# ADR-0011: 스토리지/CDC 경보용 vmalert와 Alertmanager

[English](0011-alerting-vmalert-alertmanager.md) | 한국어

- 상태: 수락 (구현 선언, 라이브 검증 대기)
- 날짜: 2026-11-13
- 오너: dasomel, 이슈 #408 (2026-11-13 결정)
- 승인 범위: 두 컴포넌트 추가와 metrics 읽기 RBAC, 그 외 권한 확대 없음

## 배경

[2026-11-12 인시던트](../../research/incidents/2026-11-12-cdc-slot-wal-disk-pressure/README.md)는
Connect 로그가 root disk를, 슬롯 WAL이 data disk를 각각 채웠음을 기록한다.
테스트 29는 시점 검사이고 연속 탐지가 아니다. node-exporter·kube-state-metrics·
Prometheus Operator는 없다. 오너가 Grafana-managed 평가 대신 vmalert와
Alertmanager를 선택했다. ADR-0010이 사용 중이므로 0011을 쓴다.

## 결정

- **D-ALERT-1 — 직접 kubelet과 제한된 SD.** VM Kubernetes SD로 nodes와 CNPG
  exporter pods를 찾는다. ClusterRole은 `list/watch nodes`, `get nodes/metrics`만,
  namespace Role은 database/platform-system `list/watch pods`만 허용한다.
  SA 토큰+CA로 kubelet `:10250`의 `/metrics`, `/metrics/cadvisor`,
  `/metrics/resource`를 수집한다. API proxy는 임의 kubelet API까지 허용하는
  `nodes/proxy`가 필요하므로 제외한다. node SD 기본 InternalIP:10250을 유지한다
  (주소 재작성 없음). 오너 제공 colima 실측(2026-11-13): `nodes/metrics get`과
  nodes list/watch로 충분하며 proxy 불필요. kubelet 인증서는 `k3s-server-ca` 발급,
  SA `ca.crt`로 검증 성공, SAN에 노드 이름과 InternalIP `192.168.5.3` 포함.
  `tls_config.ca_file` 전체 검증을 유지하고 `insecure_skip_verify`는 설정하지 않는다.
  비용: 다른 환경의 CA/SAN과 인증된 수집은 추가 실측 필요. 탈출구: 네트워크/인증서 수정; proxy 전환은
  별도 보안 검토·승인, TLS 검증 생략 금지. Secret API 권한 없음. Pod SD는
  CNPG cluster 라벨과 9187로 제한하며 monitor CRD·exporter 추가 없음.
- **D-ALERT-2 — 이미지.** vmalert v1.155.0은 VM과 일치한다. Alertmanager는
  v0.35.0 출시 4일 시점이라 오너 제공 v0.34.2를 쓴다. 두 이미지 모두
  Apache-2.0, 오너 제공 amd64/arm64 멀티아치 digest 고정이다. 비용: 최신 수정
  지연. 탈출구: 회귀 검사 후 VERSIONS.md·이미지·라이선스 원자적 갱신.
- **D-ALERT-3 — null 수신자.** alertname/namespace로 묶고 integration 없는
  `name: "null"`만 기본 설정한다. 외부 통지는 없다. 비용: 자동 호출·외부
  Watchdog 감시 없음. 탈출구: 오너가 채널/라우팅/자격증명을 결정한 뒤
  `alertmanager.config`, `extraEgress` 값 변경; 비밀 필요 시 Secret 투영 별도 설계.
- **D-ALERT-4 — 상태와 Grafana.** vmalert는 VM query·remote write/read로
  pending 상태를 재시작 후 복원한다(업스트림 lookback 범위). 이 경로에는 VM
  admin 키가 필요 없어 기존 file:// 관리 키를 VM에만 유지한다. VM
  `-vmalert.proxyURL`과 `manageAlerts: true`, `prometheusType: Prometheus`로
  Grafana에서 외부 규칙을 조회한다(규칙 원천은 GitOps). 내장 Alertmanager
  데이터소스는 Prometheus 구현, `handleGrafanaManagedAlerts: false`다.
  플러그인·공개 호스트명 추가 없음. 비용: 단일 VM/평가기 장애 영역.
  탈출구: 별도 검토한 HA 설계.
- **D-ALERT-5 — Cilium 네트워크.** platform-system의 namespaced
  `victoria-metrics-entity-egress` CiliumNetworkPolicy는 `app=victoria-metrics`만
  선택한다. 가산 적용되는 두 egress 규칙은 `kube-apiserver` TCP 6443/443,
  `host, remote-node` TCP 10250만 허용한다. `ipBlock`은 이 Cilium identity를
  선택하지 못한다(보안 기준선 REQ-015).
  오너 제공 colima 실측(2026-11-13, k3s+Cilium tunnel mode,
  `policy-cidr-match-mode` 미설정): VM Pod에서 nodeIP:10250과
  kubernetes.default.svc는 CIDR 정책 아래 타임아웃, 임시 entity 정책 추가 후
  HTTP 401, 제거 후 다시 타임아웃이었다. 401은 연결 증거이며 인증된 수집 증거는 아니다.
  지원 환경 Vagrant/Kakao 모두 Cilium이고 실측 colima에 CRD가 존재한다.
  `observability.ciliumEntityEgress` 기본값 true. 비용: Cilium CRD 의존;
  탈출구: 비 Cilium 클러스터는 false로 끌 수 있으나 별도 네트워크 경로 설계 없이는
  노드 메트릭 수집 불가. CIDR 값은 제거한다. 신규 파드 경로 양쪽은 개별 정책으로
  제한하고 Alertmanager 기본 egress는 DNS만 허용한다. `manager-db-ingress`에
  VM 전용 TCP 9187만 추가한다(D-ALERT-15). 두 차트 모두 database NetworkPolicy가
  없어 postgres-main 인그레스는 변경하지 않는다. 기존 DB 클라이언트·namespace 기본 정책 유지.
- **D-ALERT-6 — 저장소 범위.** cAdvisor는 `id="/",device=~"/dev/.+",device!="/dev/shm"`
  usage/limit만 보존해 tmpfs/overlay 시리즈를 버린다. D-ALERT-16은 용량
  >1073741824 bytes(1 GiB)를 `node, device`별로 평가해 root/data disk를 포함한다.
  Colima 실측에서 cloud-init ISO `/dev/vdc`는 항상 100% 사용하므로 전체 장치
  최솟값은 영구 오탐을 낸다. 비용: 1 GiB 이하 또는 `/dev/` 밖 파일시스템은 제외한다.
  동일 라벨 selector(용량 비교 없음)의 전체 부재 경보와 테스트 31이 보완한다.
  테스트 31은 노드마다 선택된 용량 >1 GiB 시리즈를 요구하고 장치를 출력한다.
  탈출구: mountpoint 라벨이 있는 node-exporter. 경보 이름은 유지한다.
  `NodeRootFilesystemMetricAbsent`는 15m 후 warning; 규칙은 총 28개(스크레이프 job 14개. D-ALERT-33 전 13개이며 `seaweedfs-backup-sync` job은 백업 사본을 켠 동안에만 있다. D-ALERT-29 Flink 신선도 경보 2개 추가 전 18개, D-ALERT-30 전 20개, D-ALERT-31 kubelet 퇴거 경보 전 21개, D-ALERT-33 백업 사본 경보 전 22개, D-ALERT-35 인증서 경보 전 23개, D-ALERT-36 ArgoCD 경보 전 26개)다.
  kubelet은 volume stats·node/pod CPU/memory resource(및 Flink 재시작 탐지용
  `container_start_time_seconds`, D-ALERT-21)만 보존한다.
  local-path available bytes는 PVC quota가 아니라 공유 data filesystem 신호다.
  container fs는 전체 로그/emptyDir를 보장하지 않아 PodEphemeralStorageHigh 생략.
  비용: 파드별 저장소 원인 경보 없음. 탈출구: 신뢰 가능한 사용량·분모 실측 후 추가.
- **D-ALERT-7/8 — 설정·영속성.** 규칙 파일은 tpl 없이 ConfigMap에 넣어 annotation
  템플릿을 보존하고 checksum으로 rollout한다. Alertmanager 설정도 checksum을
  쓰며 Recreate Deployment+256Mi local-path PVC에 silence/nflog를 보존한다.
  비용: 노드 의존·교체 중 중단. 탈출구: 복제 스토리지/HA 검토; emptyDir로 조용히
  바꿔 silence를 버리지 않는다.
- **D-ALERT-9 — 임계값.** root/data 여유 <20% warning 10m / <12% critical 2m,
  대략 10–15% eviction 전 탐지. 슬롯 WAL >512MiB warning 10m / >900MiB critical
  2m은 checkpoint 시점 1GiB cap 전 탐지. 비활성 슬롯 15m, pg_wal >2GiB 10m,
  archive ready >20 15m, scrape down 10m, Watchdog 1m. 비용: 급증 시 대응 시간
  보장 불가. 탈출구: 증가율·평가 지연 실측 후 조정. 모든 규칙에 severity·for·
  summary·description·런북([CDC/스토리지](../runbooks/cdc-slot-wal-retention-ko.md) 또는 [Flink HA](../runbooks/flink-ha-broken-checkpoint-ko.md)) 링크 포함.
- **D-ALERT-10/11/12 — 증거.** 기존 PyYAML+stdlib 검사기는 렌더 YAML·정확한
  메트릭 이름 allowlist·인증/TLS·RBAC·digest·null 수신자를 검사하고 음성 fixture
  25개와 네트워크 음성 fixture 32개를 거부한다. 양쪽 차트와 새 파드 경로의
  양방향 정책을 검사한다(D-ALERT-14). PromQL 평가기가 아니다. 테스트 31은 격리 kubeconfig와 임시
  포트 forward로 상태/API만 읽는다. 비용: 오프라인 엔진·통지 증명 없음.
  탈출구: 라이브 테스트와 후속 엔진 테스트.

- **D-ALERT-13 — 외부 호출 인벤토리.** 정확한 런북 annotation은 사람용 링크이므로
  해당 경로/URL 패턴만 제외한다. 비용: 제한된 추출 예외. 탈출구: 구조적 endpoint
  파서. 회귀 fixture로 원래 오탐을 재현하고 같은 파일의 실제 URL·실행 소스의 동명 키는
  계속 탐지한다. 외부 호출 기준선 추가 없음.
- **D-ALERT-21 — Flink JobManager 스크레이프·재시작 탐지 및 네트워크 경로(#412).**
  Flink 2.3.1 기본 이미지(`/opt/flink/plugins/metrics-prometheus/flink-metrics-prometheus-2.3.1.jar`)에
  내장된 Prometheus 리포터(`metrics.reporter.prom.factory.class: org.apache.flink.metrics.prometheus.PrometheusReporterFactory`,
  포트 `9249`; `/opt/flink/opt/` 전용인 `ENABLE_BUILT_IN_PLUGINS`는 변경하지 않음)를 켜고,
  정적 `Service/flink-cluster-metrics`(`selector: {app: flink-cluster, component: jobmanager}`,
  타깃 `flink-cluster-metrics.streaming.svc.cluster.local:9249`, 스크레이프 job `flink`)로
  JobManager만 스크레이프한다. **새 RBAC이 전혀 필요 없다**(`streaming` pod SD나 `kube-state-metrics`는
  신규 RBAC·오너 승인이 필요). `FlinkNoRunningJobs`(`critical`, `5m`)는
  `up{job="flink"} == 0 or absent(flink_jobmanager_numRunningJobs{job="flink"}) or flink_jobmanager_numRunningJobs{job="flink"} < 1`,
  `FlinkJobManagerRestarting`(`warning`, `5m`)은
  `changes(container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="flink-main-container"}[15m]) >= 2 or resets(flink_jobmanager_Status_JVM_CPU_Time{job="flink"}[15m]) >= 2`
  (`kubelet-resource`에 `container_start_time_seconds` 보존 추가)로 평가하며
  [Flink HA 손상 체크포인트 런북](../runbooks/flink-ha-broken-checkpoint-ko.md)으로 연결한다.
  `victoria-metrics-egress`는 `streaming`/`app=flink-cluster` TCP `9249` 송신을 허용하고,
  `streaming`의 `flink-cluster-ingress`는 TCP `9249` 수신을 `platform-system`/`app=victoria-metrics`로만
  제한하면서 기존 REST(`8081`) 및 고정 내부 RPC/blob/data/metric-query(`6121-6125`) 피어를 함께 허용한다.
  비용: TaskManager 개별 메트릭 미수집; 탈출구: 오너 승인 후 `streaming` pod SD RBAC 추가.

- **D-ALERT-32 — 선택형 통지 수신자, 기본 꺼짐 (2026-11-30, #408).**
  목적지가 정해지지 않았으므로 출하 동작은 D-ALERT-3 그대로다. 기본 렌더는 바뀌지 않고
  클러스터 밖으로 나가는 통지도 없다. `observability.alertmanager.receiver`는 `enabled: true`일 때
  수신자 하나를 더한다: `type: webhook`(`url_file`) 또는 `type: slack`(Slack 호환 incoming
  webhook, `api_url_file`). URL은 운영자가 `platform-system`에 만든 Secret(`secretName`/`secretKey`)을
  `/etc/alertmanager-receiver/url`에 읽기 전용으로 투영한 파일에서만 읽는다. 차트 값이나 ConfigMap에는
  들어가지 않는다. 라우팅: `Watchdog`는 기본 수신자에 남고, `severity="critical"`은 `group_wait: 10s`,
  `repeat_interval: 1h`로, `severity="warning"`은 루트 주기(30s / 5m / 4h)로 수신자에 간다. 그 밖의
  경보는 기본 수신자에 남는다. fail-closed: Secret 참조가 없거나, 명시적 `extraEgress` 규칙이 없거나
  (없으면 파드 egress는 DNS뿐이다), `extraEgress` 규칙에 `to`나 `ports`가 없거나(빈 규칙은 전체 egress
  허용이다), 타입이 알 수 없는 값이거나, `sendResolved`가 불리언이 아니거나, 주기 형식이 틀리거나, 이름이
  기존 수신자와 겹치면 렌더가 실패한다. 렌더는 Secret을 볼 수 없다. 볼륨은 필수이고 Deployment는
  `Recreate`이므로, Secret과 키가 생기기 전에 켜면 실행 중인 Alertmanager가 멈추고 새 파드는
  `ContainerCreating`(`FailedMount`)에 머문다. Secret을 만들 때까지 UI와 silence를 쓸 수 없다.
  Secret을 먼저 만든다. 차트는 Secret을 만들지 않고 egress도 스스로 열지 않는다. Alertmanager는 통지 때마다 파일을
  다시 읽으므로 URL 교체에 재시작이 필요 없고, 수신자를 켜거나 라우팅을 바꾸면 `checksum/config`로
  파드가 교체된다.
  비용: 운영자가 Secret과 egress 규칙을 함께 준비해야 한다. 오프라인 네트워크 계약(D-ALERT-14)은
  TCP 443의 `ipBlock` 규칙을 여전히 거부하므로, 443으로 나가는 SaaS webhook은 계약 변경 리뷰(또는
  클러스터 내부 중계)가 먼저 필요하다. 이메일·PagerDuty·팀별 라우팅은 다루지 않는다.
  탈출구: `enabled: false`(null 수신자 렌더와 바이트 단위로 같음), 또는 이 블록이 다루지 않는 형태는
  `alertmanager.config`를 직접 작성한다.
  증거: `tests/test_alertmanager_receiver.py`와 `check-alerting-pipeline.py`는 렌더 검사일 뿐이며,
  라이브로 통지를 전달해 본 적은 없다.

- **D-ALERT-33 — 노드 밖 백업 사본 신선도 (2026-12-02, #5).** D-DR-2 사본은 재시작 없이 영원히 재시도하는
  `weed filer.sync` 팔로워(따라가는 버킷마다 컨테이너 하나, D-BCP-4)가 채우므로 D-ALERT-23은 멈춤을 보지 못한다.
  컨테이너마다 `metricsPort` + i에서 `SeaweedFS_filerSync_sync_offset`을 내고, 정적 job `seaweedfs-backup-sync`가
  `storage/seaweedfs-backup-sync-metrics`로 컨테이너마다 타깃 하나(`backup_path` 라벨)를 수집하며 그 게이지만 남긴다.
  `BackupCopySyncStalled`(`warning`, `10m`)는 경로별로
  `(time() - max by (backup_path) (SeaweedFS_filerSync_sync_offset{job="seaweedfs-backup-sync"}) / 1e9 > 900) or on(backup_path) (up{job="seaweedfs-backup-sync"} == 1 unless on(backup_path) SeaweedFS_filerSync_sync_offset{job="seaweedfs-backup-sync"})`에서
  울리고 [HA/DR 목표](../ha-dr-objectives-ko.md) 2.5로 연결한다. `victoria-metrics-egress`는 각 메트릭 포트로
  `storage`/`app=seaweedfs-backup-sync` 송신을 허용하고, `seaweedfs-backup-sync-metrics-ingress`는
  `platform-system`/`app=victoria-metrics`만 받는다. `observability.seaweedfsBackupSync`(enabled, port, paths)는
  beluga-data의 `seaweedfs.backupCopy`와 맞아야 하며 검사기가 렌더된 팔로워와 대조한다.
  비용: 사본을 다시 만든 뒤 전체 재생 중에 한 번 울릴 수 있다. 쓰기에 실패한 이벤트 하나는 6초 재시도 후 건너뛰고
  heartbeat가 게이지를 현재로 유지하므로, 그런 누락(예: 사본 볼륨 슬롯 고갈)은 `tests/35`와 팔로워 로그로만 잡는다.
  탈출구: 단일 노드 실습은 두 토글을 false로. 임계값은 라이브 지연 표본으로 조정. 증거: 4.41 소스와 스크래치 서버 둘로
  확인한 메트릭 의미, 렌더 검사. 발화는 라이브로 확인하지 않았다.

- **D-ALERT-34 — 내부 포털 수신자: Beluga Manager (2026-12-03).** 소유자 결정: 당분간 통지 목적지는 외부 채널이
  아니라 내부 포털이다. `observability.alertmanager.portal`은 웹훅 수신자 `manager-portal`(`send_resolved: true`,
  `max_alerts: 100`)을 추가해 Alertmanager webhook v4를 `manager-domain-api`의 `POST /api/v1/alerts/alertmanager`로
  보낸다([API 레퍼런스](../../manager/docs/api-reference-ko.md#경보)의 D-MALERT-1..4). URL과 bearer 토큰은
  부트스트랩이 만드는 Secret `alertmanager-portal-receiver`(`url`, `token`)의 파일이며(`url_file`,
  `http_config.authorization.credentials_file`) 차트 값이나 ConfigMap 본문에 들어가지 않는다.
  `01-argocd-bootstrap.sh --alert-receiver-secrets-only`가 출력 없이 멱등으로 만들고 전체 부트스트랩도 같은 함수를
  부른다. URL은 Service FQDN `manager-domain-api.platform-system.svc.cluster.local:8787`이며 Manager는 `token` 키만
  마운트한다. 두 마운트 모두 `optional`이다(Alertmanager v0.34.2는 파일이 없어도 시작해 ready가 되고, 전달은 실패로
  집계된다). 따라서 Secret이 없으면 전달만 저하되고 D-ALERT-32가 경고한 `Recreate` 롤아웃 정지는 생기지 않는다.
  라우팅: `Watchdog`은 포털로만 하트비트로 간다(10s / 5m / 10m). Manager는 이를 경보가 아니라 하트비트로 저장하고
  firing 전달이 30분 없으면 stale로 표시한다. 그 밖의 모든 경보는 `continue: true`로 포털에 가므로 그 뒤의 D-ALERT-32
  수신자 라우트도 그대로 매칭된다. 네트워크: `alertmanager-egress`에 `app=manager-domain-api` TCP 8787만 추가하고,
  `manager-alert-intake-ingress`는 Manager TCP 8787로 `app=alertmanager`만 받는다(일반 NetworkPolicy, 다른 Manager
  수신 정책은 그대로). 인테이크는 게이트웨이로 노출하지 않는다. APISIX가 항상 붙이는 `X-Forwarded-For`,
  `Forwarded`, `X-Real-IP` 중 하나라도 있으면 404로 답한다.
  `enabled: false`로 배포한다: 고정된 Manager 이미지에 인테이크가 없으므로, 이 변경으로 빌드된 Manager 이미지를
  고정하는 후속 PR이 `true`로 바꾼다(D-MQH-3 / D-MCAT-7의 2단계 패턴). `name`이 형식에 맞지 않거나 충돌하거나
  `secretName`이 비면 렌더가 실패한다.
  비용: 클러스터 내부 평문 HTTP 위 bearer 토큰(Beluga에는 메시 TLS가 없다). NetworkPolicy 외 인증은 토큰뿐이다.
  Alertmanager v0.34.2 전달 카운터에는 수신자 라벨이 없어, 테스트 31은 포털이 유일한 웹훅 수신자일 때만 웹훅
  성공을 포털 전달로 본다. 탈출구: `portal.enabled: false`(이전 렌더와 바이트 동일). 증거: 렌더 검사
  (`tests/test_alertmanager_portal_receiver.py`, `check-alerting-pipeline.py`의 `portal` / `portal-kakao`),
  `amtool check-config`, 고정 Alertmanager에서 실제 Manager 앱·Postgres로의 로컬 전달 실행. 라이브 클러스터 전달은
  아직 확인하지 않았다.

- **D-ALERT-35 — 인증서 경보 (2026-12-08, #47).** `cert-manager` job은 스크레이프되지만 쓰이지 않았다. 네 번째 규칙 파일
  `certificates.yml`(그룹 `certificates`)이 `CertificateNotReady`
  (`certmanager_certificate_ready_status{job="cert-manager",condition="True"} != 1`, `15m`, warning),
  `CertificateRenewalOverdue`(`time() - (certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"} > 0) > 3600`,
  `5m`, warning), `CertificateExpiringSoon`
  (`(certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"} > 0) - time() < 604800`, `5m`, critical)을 추가하고
  [인증서 수명주기](../certificate-lifecycle-ko.md) 3.1에 연결한다. 메트릭 이름·레이블은 라이브 cert-manager v1.21.1 컨트롤러에서
  읽기 전용으로 실측했다. 두 타임스탬프 게이지는 미발급 Certificate에도 값 0으로 존재하므로 두 규칙은 `> 0` 샘플만 쓰고 그 경우는
  `CertificateNotReady`에 맡긴다. 같은 `namespace`/`name`에 `CertificateExpiringSoon`이 발생하는 동안 억제 규칙이
  `CertificateRenewalOverdue`를 누른다. 1h 유예는 실패한 발급에 대한 cert-manager의 첫 1h 재시도를 덮고, 7d 하한은 사용 중인 모든
  renewBefore(최단 360h, barman 플러그인)보다 낮아 갱신이 며칠 실패한 뒤의 백스톱이다. 둘 다 그 문서의 소유자 결정 D4에 대한
  잠정값이다. 비용: `renewBefore`나 `duration`이 7d 미만인 인증서는 항상 발생; 컨트롤러가 멈추면 시계열이 사라진다
  (`ScrapeTargetDown`과 테스트 31 담당). 탈출구: 규칙 파일과 검사기의 값을 함께 조정. 증거: `check-alerting-pipeline.py`,
  `tests/test_alerting_pipeline_contract.py`, `vmalert -dryRun`, 식의 읽기 전용 라이브 조회(시계열 없음). `beluga-platform`
  동기화 뒤에만 적재되며 발생은 검증되지 않았다.
- **D-ALERT-36 — ArgoCD Application 경보 (2026-12-21, #14).** `argocd_app_info`(job `argocd-application-controller`)는
  스크레이프되지만 쓰이지 않았다. `pipeline.yml`에 `ArgoCDAppOutOfSync`
  (`max by (namespace, name, project) (argocd_app_info{job="argocd-application-controller",sync_status!="Synced"}) == 1`,
  `30m`, warning)와 `ArgoCDAppUnhealthy`(같은 집계로 `health_status=~"Degraded|Missing|Unknown"`, `15m`, warning)를 추가하고
  GitOps 상태 복구 런북의 `#symptoms-and-alerts` 절에 연결한다. Application 이름은 매칭하지 않는다. 집계는 ArgoCD v3.5.0이 시리즈
  식별자에 넣는 `operation`, `autosync_enabled`, 다른 상태 레이블이 바뀌어도 `for` 타이머를 유지한다. Degraded는 warning으로 둔다:
  Application 헬스는 차트 전체의 집계이고 critical은 컴포넌트 경보가 담당한다. 비용: 30분 넘는 승인된 break-glass 일시 중지는
  발생하고, 컨트롤러가 다운되면 시리즈가 사라진다(`ScrapeTargetDown` 담당). 탈출구: 실측 에피소드 뒤 critical 단계. 증거와 라이브
  재생: [커버리지](../monitoring-alerting-coverage-ko.md#argocd-application-경보-2026-12-21-14). `beluga-platform` 동기화 뒤에만
  적재되며 발생은 검증되지 않았다.
- **D-ALERT-39 — CNPG·Strimzi 인증서 경보 (2026-12-28, #47).** 이 오퍼레이터들이 발급하는 인증서는 cert-manager 메트릭에 나타나지
  않는다. CNPG Cluster 두 개의 `get` 권한만 가진 CronJob이 매시간 만료 시각을 VictoriaMetrics에 보내고, 정적 스크레이프 타깃이
  Strimzi 오퍼레이터의 CA 만료 게이지를 읽는다. warning 네 개: CNPG 5일 미만, Kafka CA 14일 미만, 그리고 각각의 값 누락. 비용: 시간당
  짧은 파드 하나와 Role 두 개, 실행이 실패하면 `beluga-platform`이 Degraded. 탈출구: `cnpg-cert-expiry.yaml`, 스크레이프 job, 규칙
  제거. 자세한 내용: [인증서 수명주기](../certificate-lifecycle-ko.md) 3.5. 동기화 전까지는 정적 증거뿐이다.

## 노드 보호 후속 작업 (#45 / #408)

D-ALERT-22는 working-set 여유 <15%/5m warning·<10%/2m critical을 추가하며
cAdvisor의 모든 필터에서 용량 메트릭을 보존한다. D-ALERT-23은 허용한 차트
Deployment/StatefulSet Pod/컨테이너별 start time 변경 >=3회/30m, warning /5m이다.
Job은 제외하며 커스텀/오퍼레이터 커버리지는 제한된다. D-ALERT-24/25는 신뢰할 수 있는
운영자 호스트 기준 API HTTP Date·Ready heartbeat를 테스트 32로 비교한다(기본 120초,
확인 불가 시 실패). 가짜 내부 시계 기준 규칙·컴포넌트·RBAC는 추가하지 않는다.
비용·탈출구·업스트림 확인 메트릭·배포 지원 추론·라이브 확인 항목은
[커버리지와 대응 절차](../monitoring-alerting-coverage-ko.md)에 기록했다.
총 규칙은 D-ALERT-29([데이터 신선도](../monitoring-alerting-coverage-ko.md#데이터-신선도-flink-체크포인트-경보-2026-11-28))와 D-ALERT-30, D-ALERT-31([파드 퇴거](../monitoring-alerting-coverage-ko.md#파드-퇴거-경보-2026-11-30-408)), D-ALERT-33([백업 사본 신선도](../monitoring-alerting-coverage-ko.md#백업-사본-신선도-경보-2026-12-02-5)), D-ALERT-35([인증서 경보](../monitoring-alerting-coverage-ko.md#인증서-경보-2026-12-08-47)), D-ALERT-36([ArgoCD Application 경보](../monitoring-alerting-coverage-ko.md#argocd-application-경보-2026-12-21-14)) 이후 28개이며 정적 검사는 라이브 평가나 외부 알림 전달을 입증하지 않는다.

## 검증·미결정

오프라인: `python3 scripts/ci/check-alerting-pipeline.py`, 개별 CI 게이트 및
Helm default/SSO/full/Kakao 렌더 및 비 Cilium opt-out. 이 worker는 라이브에
접근하지 않았으며 위 colima 실측은 오케스트레이터가 제공했다.
라이브 확인: 배포·1분 이상 준비 후 테스트 31; 차트 관리 Cilium 규칙과 모든 노드의
인증된 kubelet TLS 수집·두 CNPG 클러스터의 SD/메트릭·규칙 평가·Watchdog 전달, 실제 Grafana SSO 경유
규칙/Alertmanager 화면. 별도 승인된 재시작 시험에서 pending 상태 복구와 silence/nflog
보존 확인. D-ALERT-34부터 통지 목적지는 내부 포털이다. Manager 고정 PR이 켠 뒤 테스트 31의 포털 블록(라우팅·웹훅 전달 카운터·Manager 인테이크)과
콘솔 경보 화면을 확인한다. 외부 채널(그 Secret·egress 규칙. 메커니즘은 D-ALERT-32)·담당자/대응 목표·HA·파드별 저장소 경보는 미결정이다.
롤백: GitOps에서 차트/값/규칙/인벤토리를 함께 되돌린다. PVC 선언 제거는 데이터 삭제
승인이 아니다. 훅 추가 없음.

## 확인한 업스트림 원천

- [kubelet 인증/인가](https://kubernetes.io/docs/reference/access-authn-authz/kubelet-authn-authz/): metrics/proxy 차이.
- [VM Kubernetes SD](https://docs.victoriametrics.com/victoriametrics/sd_configs/#kubernetes_sd_configs): single-node node/pod SD.
- [vmalert](https://docs.victoriametrics.com/victoriametrics/vmalert/): 상태 복원과 rules/alerts API.
- [VM proxy](https://docs.victoriametrics.com/victoriametrics/single-server-victoriametrics/#vmalert): Grafana 규칙 프록시.
- [Grafana Prometheus](https://grafana.com/docs/grafana/latest/datasources/prometheus/configure/): 외부 규칙 조회.
- [Grafana Alertmanager](https://grafana.com/docs/grafana/latest/datasources/alertmanager/): 내장 데이터소스·silence.
- [CNPG 기본 쿼리](https://raw.githubusercontent.com/cloudnative-pg/cloudnative-pg/main/config/manager/default-monitoring.yaml): slot_name 라벨. 메트릭 존재 증거는 업스트림 추정이 아니라 오너 제공 2026-11-13 실측이다.
