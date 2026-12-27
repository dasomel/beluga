# ADR-0016: 감사 로그 중앙 저장소(VictoriaLogs와 Fluent Bit)

[English](0016-central-audit-log-store.md) | 한국어

- 상태: 승인(구현 선언, 라이브 검증 대기)
- 날짜: 2026-12-27
- 담당: dasomel, 이슈 #9, #35, #44 (오너 결정 2026-12-27: VictoriaLogs, 90일, 감사 소스 우선)
- 변경: 새 컴포넌트 2개, 읽기 전용 `hostPath`를 쓰는 새 네임스페이스 1개(보안 예외 SE-015), RBAC 추가 없음

## 배경

감사에 필요한 기록은 컨테이너 stdout에만 남았다. 노드 로그 로테이션은 크기 기준으로 지우고, 파드가 교체되면 로그도
사라진다([audit-retention](../audit-retention-ko.md) 2.4). 네 소스의 실측 양은 합쳐서 시간당 약 2 MB다. 랩은 메모리
여유가 적은 컨트롤 플레인 1대와 워커 3대다.

## 결정

- **D-LOG-1: 저장소.** `platform-system`의 VictoriaLogs 단일 노드(이미 배포한 VictoriaMetrics와 같은 계열), 보존
  `90d`, 5Gi `local-path` PVC, `-retention.maxDiskSpaceUsageBytes=4GiB`. 게이트웨이 라우트 없음. `/delete/*`는 끈
  상태이며 관리 엔드포인트는 VictoriaMetrics용으로 이미 부트스트랩한 키가 필요하다.
- **D-LOG-2: 수집기.** `/var/log/pods`에서 네 소스의 컨테이너 로그 경로만 tail하는 Fluent Bit DaemonSet.
  ServiceAccount 토큰, RBAC, Kubernetes API egress가 없다.
- **D-LOG-3: 네임스페이스.** `hostPath`는 Pod Security `baseline` 밖이므로 `platform-system`을 낮추지 않고 DaemonSet만
  `log-collection`에 둔다(`audit=restricted`, `warn=privileged`, 양방향 default-deny).
- **D-LOG-4: 실행 계정.** uid 65534, gid 0, capability 전부 제거, 읽기 전용 루트. gid 0으로 런타임의 `0640 root:root`
  로그 파일을 읽는다. 상태는 `emptyDir`이라 교체된 수집기는 현재 파일을 다시 읽는다.
- **D-LOG-5: 저장 대상.** OPA: `Decision Log` 줄만. APISIX: stdout만(쿼리 문자열 없는 액세스 로그). stderr의 에러
  로그에는 OAuth 코드가 실릴 수 있다([privileged-access-logging](../privileged-access-logging-ko.md) 2.1.2).
  Lakekeeper: `"event_source":"audit"`만. Keycloak: 서버 로그 전체. 기본값은 실패만 출력하므로 차트가 성공 이벤트도
  `info`로 남긴다(`KC_SPI_EVENTS_LISTENER__JBOSS_LOGGING__SUCCESS_LEVEL`).
- **D-LOG-6: 알림.** 저장소 다운, 수집기 없는 노드, 30분간 적재 0건, 전송 재시도, 데이터 상한 근접.

## 검토한 대안

| 수집 방식 | 필요한 접근 | 선택 여부와 이유 |
|---|---|---|
| **Fluent Bit DaemonSet, 파일 tail** | 노드별 읽기 전용 `hostPath` `/var/log/pods` | 선택: API 자격증명 없음, 작은 자원, 저장소가 내려가도 파일을 계속 읽음 |
| Vector DaemonSet, `kubernetes_logs` | 같은 `hostPath` + 클러스터 전체 pod list/watch | 접근이 더 넓음, MPL-2.0, 큰 이미지 |
| vlagent Kubernetes 수집기 | 같은 `hostPath` + pod list/watch | 단순 파일 tail보다 접근이 넓음 |
| API의 `pods/log`를 읽는 Deployment 1개 | 세 네임스페이스의 `pods/log` Role, 토큰, API egress | `hostPath`가 없고 범위가 좁지만 RBAC와 API egress가 늘고, 따라가지 않는 동안 죽은 파드의 줄을 잃음 |
| 애플리케이션이 직접 전송 | 컴포넌트별 sink 설정 | 네 소스에 공통 수단 없음 |

## 비용

- 수집기는 네 소스만이 아니라 노드의 모든 파드 로그 파일을 읽을 수 있고, 설정만이 범위를 제한한다.
- request: VictoriaLogs CPU 50m, 메모리 128Mi. 수집기는 각 10m, 32Mi(노드 4개 합계 256Mi, 90m). limit은 512Mi와
  4 x 128Mi. 2026-12-27에 읽은 미요청 메모리는 약 980Mi(master-1), 1.9Gi(worker-1), 300Mi(worker-2),
  490Mi(worker-3)였다.
- 수집기 파드가 교체되면 중복이 생긴다. 노드의 수집기가 꺼져 있는 동안 파드가 삭제되면 그 줄은 잃을 수 있다.
- 2 MB/h는 90일에 원본 약 4.3 GB다. 저장 후 크기는 측정하지 않았다. 4GiB 상한을 넘으면 90일 전에 오래된 날부터
  지운다(알림 `LogStoreNearDiskCap`). `local-path`는 PVC 크기를 강제하지 않는다.
- 기록에는 사용자 이름과 주소가 있다. 읽을 수 있는 주체는 [런북](../runbooks/central-log-store-ko.md)을 본다.

## 제공하지 않는 것

분리된 장애·관리 도메인도 Object Lock도 없다([audit-retention](../audit-retention-ko.md) D2, D3). 클러스터 관리자는
기록을 읽고 바꾸고 지울 수 있으며 노드 볼륨을 잃으면 기록도 잃는다. 해시 체인과 서명도 없다. **변조에 견디는 감사
증거가 아니다.**

## 되돌리기

`observability.logStore.enabled: false`는 저장소, 수집기, 네임스페이스, scrape job을 제거한다. `rules/logs.yml`도
함께 지워야 한다(아니면 `LogStoreDown`, `LogCollectorDown`, `LogIngestionStopped`가 울린다). PVC를 지우면 저장된
기록도 지워진다. 외부 저장소로 옮기려면 Fluent Bit output을 바꾼다.
