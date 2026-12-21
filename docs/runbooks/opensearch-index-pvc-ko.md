# OpenSearch 인덱스 PVC 전환: 롤아웃, 재색인, 롤백

> 버전 참고(#757): 이 런북의 실측은 OpenMetadata 1.13.3 / OpenSearch 2.18.0에서 한 것이다. 2.1.1의 `openmetadata-ops.sh`에도 `reindex`와 `--force`가 있지만(이미지 jar 문자열로 확인) 2.1.1 / 3.10.1에서 이 절차를 다시 측정하지는 않았다.

[English](opensearch-index-pvc.md) | 한국어

## 범위

이 런북은 결정 **D-ES-OS-1**([이슈 #408](https://github.com/dasomel/beluga/issues/408)) 이후의
`Deployment/governance/opensearch`(full 프로파일, OpenMetadata의 검색 엔진)를 다룬다.
검색 인덱스는 이전에 2Gi `emptyDir`에 있었다. 파드 퇴거·재스케줄·노드 교체 때마다 인덱스가
비워졌고, 누군가 재색인할 때까지 검색 결과가 없었다. 이제 인덱스는
`governance/opensearch-data` PersistentVolumeClaim에 있다.

인덱스는 **파생 데이터**다. 원천은 OpenMetadata의 PostgreSQL 데이터베이스(`postgres-main`의
`openmetadata` DB)이고, 인덱스는 언제든 거기서 다시 만들 수 있다. 백업하지 않는다.

## 바뀐 점

| 항목 | 이전 | 현재 |
|---|---|---|
| 데이터 볼륨 | `emptyDir` 2Gi | PVC `opensearch-data`, 2Gi, `local-path`, ReadWriteOnce |
| PVC 보호 | 해당 없음 | `argocd.argoproj.io/sync-options: Prune=false,Delete=false` |
| 워크로드 종류 | Deployment | Deployment(변경 없음) |
| 롤아웃 전략 | RollingUpdate 25%/25%(기본값) | RollingUpdate `maxSurge: 0`, `maxUnavailable: 1` |
| 파드 `fsGroup` | 없음 | 1000, `OnRootMismatch`(이미지가 UID/GID 1000으로 실행). kubelet은 `local-path`(hostPath) 볼륨에는 이를 적용하지 않는다. 그 디렉터리는 0777로 만들어지며, 이 설정은 다른 프로비저너를 위한 것이다 |
| 컨테이너 임시 저장소 한도 | 4Gi | 2Gi(config 64Mi + logs 1Gi + tmp 512Mi + 쓰기 계층) |

크기 근거(2026-11-30 Vagrant 랩 실측): 데이터 디렉터리 12.7MiB(인덱스 477KB), 로그 3.4MiB,
tmp 64KiB. 2Gi는 기존 예산을 유지한 값이다. `local-path`는 용량을 강제하지 않는다. 볼륨이 노드의
백업 파일시스템을 공유하므로 2Gi는 선언된 예약이지 quota가 아니다.

StatefulSet이 아니라 Deployment와 독립 PVC를 쓰는 이유: 종류를 바꾸면 기존 Deployment를 지우는
별도 마이그레이션 단계가 필요하고, 검색 노드 하나에는 `volumeClaimTemplates`의 이점이 없다.

`strategy: Recreate`를 쓰지 않는 이유: 기존 Deployment에는 기본값으로 채워진 `rollingUpdate`
블록이 있어 ArgoCD의 server-side apply가 type을 제자리에서 바꾸지 못한다. 2026-11-30 서버
dry-run은 `spec.strategy.rollingUpdate: Forbidden: may not be specified when strategy type is
'Recreate'`를 돌려주었고, `rollingUpdate: null`을 넣어도 같았다. `maxSurge: 0`은 구 파드를 먼저
내린다. OpenSearch의 `node.lock`이 데이터 디렉터리당 프로세스 하나만 허용하므로 이 순서가 필요하다.

## 기존 클러스터의 첫 롤아웃

이 절차는 Vagrant 랩뿐 아니라 Kakao 클러스터를 포함해 **full 프로파일을 렌더하는 모든 기존
클러스터**에 해당한다. 첫 동기화에서 OpenSearch는 **새 빈 볼륨**으로 시작한다. 4단계가 끝날 때까지
OpenMetadata 검색은 비어 있다. 엔티티·리니지·설정은 PostgreSQL에 있어 영향이 없다.

동기화 뒤 4단계를 바로 실행한다. OpenMetadata 서버는 재시작하지 않고 엔티티 변경을 계속 검색 엔진에
쓴다. 인덱스가 없는 동안에는 그 쓰기가 실패하거나 올바른 매핑 없이 인덱스를 만든다. 어느 쪽이든
4단계의 재색인이 다시 만든다.

1. 머지하고 ArgoCD가 `beluga-data`를 동기화하게 둔다. 예상 동작:
   - PVC `opensearch-data`가 생성된다. 파드가 스케줄될 때까지 `Pending`이고
     (`WaitForFirstConsumer`), 그 뒤 `Bound`가 된다.
   - 구 OpenSearch 파드가 종료되고 새 파드 하나가 뜬다. 이 동안 검색이 중단된다. 랩 실행에서는
     2분을 넘었다. 구 파드는 01:48:57Z에 종료됐고 새 컨테이너는 01:51:11Z에 시작했다. 새 파드가
     이미지를 새로 받아야 하는 노드에 배치됐기 때문이다(2분 4초).
   - `openmetadata-migration` Sync 훅이 `migrate`를 실행해 없는 인덱스를 매핑과 함께 만든다.
     훅과 OpenSearch Deployment가 모두 sync wave 0이라 `migrate`가 구 파드를 상대로 돌거나
     OpenSearch가 내려가 있는 동안 돌 수 있다. 재시도는 하지만(`restartPolicy: OnFailure`)
     동기화 뒤 인덱스가 **없을 수 있다**. 랩 실행에서는 첫 훅 파드가 재시도를 모두 소진했고
     (`BackoffLimitExceeded`), ArgoCD 자체 재시도에서 다른 노드에 뜬 두 번째 훅 파드로 동기화가
     성공했다. D-GOV-NODE-1 이후 훅은 컨트롤 플레인 노드에 올라갈 수 없다. "governance JVM은 컨트롤 플레인 노드에
     두지 않는다"를 본다.
   - OpenMetadata 파드는 재시작하지 않는다.
2. 볼륨과 파드를 확인한다.

   ```bash
   kubectl -n governance get pvc opensearch-data
   kubectl -n governance rollout status deploy/opensearch --timeout=300s
   kubectl -n governance get pod -l app=opensearch \
     -o jsonpath='{.items[0].spec.volumes[?(@.name=="opensearch-data")].persistentVolumeClaim.claimName}{"\n"}'
   ```

3. 인덱스를 확인한다. 이 시점에는 문서 수 0이 정상이다. 1단계의 이유로 목록이 비어 있을(인덱스가
   아예 없을) 수도 있다. 두 경우 모두 4단계로 넘어간다. 2026-11-30 랩 롤아웃에서는 이 시점에 인덱스가
   있었다(인덱스 62개, 문서 1건). 그 실행에서는 `migrate`가 빈 OpenSearch에 인덱스를 만든 것이다.

   ```bash
   kubectl -n governance exec deploy/opensearch -c opensearch -- \
     curl -s 'localhost:9200/_cat/indices/*search_index*?h=index,docs.count' | sort | head
   ```

4. 데이터베이스에서 문서를 다시 만든다.
   - **권장: 서버 안에서(UI).** `https://metadata.<baseDomain>`에 관리자로 로그인해
     Settings → Applications → Search Indexing에서 Run now를 선택한다. 이미 실행 중인 서버 JVM을
     쓰므로 추가 프로세스를 띄우지 않는다. **이 경로는 랩 실행에서 써 보지 않았다.** 경로는
     OpenMetadata UI에 따른 것이고 여기서 측정한 것이 아니다.
   - **대안: CLI.** OpenMetadata 파드가 실행 중인 노드에 JVM을 하나 더 띄운다. 먼저 그 노드의
     메모리를 확인하고, 여유가 없으면 CLI를 실행하지 않는다.

     ```bash
     NODE=$(kubectl -n governance get pod -l app=openmetadata -o jsonpath='{.items[0].spec.nodeName}')
     echo "$NODE"; kubectl top node "$NODE"
     kubectl get events -A --field-selector reason=SystemOOM
     ```

     ```bash
     kubectl -n governance exec deploy/openmetadata -c openmetadata -- \
       env JAVA_TOOL_OPTIONS="-Xmx384m -XX:+UseSerialGC" \
       /opt/openmetadata/bootstrap/openmetadata-ops.sh reindex --force
     ```

     **이 명령은 한 번 완료됐지만 노드 OOM kill과 겹쳤고, 안전하다고 확인되지 않았다.** 랩 실행에서
     파드는 `master-1`(메모리 5.25Gi, 평소 약 75% 사용)에 있었고, 이 노드는 롤아웃 때문에 이미
     System OOM 상태였다. 힙 제한 없이 실행한 명령은 137로 끝났고 서버 컨테이너가 죽었다. 제한을 준
     명령은 0으로 끝났지만("Overall: 37/37 (100.0%) - Elapsed: 1m 41s") 그동안에도 노드는 다른
     프로세스를 계속 죽였다. "근거와 한계"를 본다.

     `--force`가 필요하다. 1.13.3 사용법은 이 옵션을 "Force reindexing even if no index mapping
     changes are detected"로 설명한다. 따라서 `migrate`가 이미 매핑을 만들어 두었다면 옵션 없는
     `reindex`는 아무것도 하지 않을 수 있다. `--recreate-indexes`는 효과 없는 폐기 옵션으로 나온다.

   재색인은 `<이름>_rebuild_<타임스탬프>` 스테이징 인덱스를 만든다. 랩 실행에서는 문서가 있는 엔티티
   유형만 rebuild 인덱스가 승격됐다(별칭을 가진 rebuild 인덱스 4개, 원래 인덱스 56개). 비어 있는
   유형은 원래 인덱스와 승격되지 않은 rebuild 인덱스를 둘 다 유지한다. 인덱스 수가 62에서 134로 늘어난
   이유다. 재색인이 없는 인덱스를 복구하는지는 관찰하지 못했다. 3단계에서 인덱스가 이미 있었기
   때문이다. 5단계에서도 인덱스가 없으면 `beluga-data`를 ArgoCD로 한 번 더 동기화해 `migrate` 훅이
   실행 중인 OpenSearch에 인덱스를 만들게 한 뒤 4단계를 반복한다.
5. 문서가 돌아왔는지, 게이트웨이를 거친 검색이 되는지 확인한다. 문서 수가 여전히 전부 0이면
   재색인이 아무것도 하지 않은 것이다. `--force`를 넘겼는지 확인하고 출력을 읽는다.

   ```bash
   kubectl -n governance exec deploy/opensearch -c opensearch -- \
     curl -s 'localhost:9200/_cat/indices/*search_index*?h=index,docs.count' | awk '$2>0'
   ```

   그다음 OpenMetadata UI에서 아는 엔티티를 검색한다.

새 클러스터에는 옮길 것이 없다. PVC는 첫 동기화에서 만들어지고, OpenMetadata가 엔티티 생성에 맞춰
인덱스를 채운다.

## 이후의 재시작

같은 노드에서의 파드 재시작·퇴거·재스케줄은 인덱스를 유지하므로 재색인이 필요 없다. 롤아웃 중
구 파드가 아직 종료 중이면 새 파드가 `failed to obtain node locks`로 한두 번 재시작할 수 있다.
종료 유예 시간 안에 저절로 풀린다.

## 노드 손실

`local-path` 볼륨은 한 노드에 묶인다. 파드는 그 노드에서만 실행되므로, 그 노드가 파드를 받을 수
없으면 `Pending`에 머문다.

- **노드가 cordon/drain된 경우:** uncordon할 때까지 파드는 `Pending`이다. 잃는 것은 없으니 PVC를
  지우지 않는다.
- **노드가 `NotReady`지만 등록은 남아 있는 경우:** 구 파드가 `Terminating`에 머물고, PVC 보호가 그
  파드가 사라질 때까지 PVC를 붙잡는다. 노드가 돌아올 것이면 기다린다. 돌아오지 않을 것이면 멈춘
  파드를 먼저 강제 삭제한다.

  ```bash
  kubectl -n governance delete pod -l app=opensearch --force --grace-period=0
  ```

- **노드가 영구히 사라진 경우:** PVC를 지운다. 명시적인 파괴 단계다(인덱스는 파생 데이터다).

  ```bash
  kubectl -n governance delete pvc opensearch-data
  ```

  `Pending` 파드는 볼륨을 마운트하지 않았으므로 삭제를 막지 않을 것이다(여기서 시험하지 않음).
  ArgoCD가 다음 동기화에서 PVC를 다시 만들고 파드는 다른 노드에 스케줄된다. 그 뒤 위 3–5단계를
  실행한다.

`Prune=false,Delete=false`는 ArgoCD가 PVC를 지우는 것만 막고, 수동 삭제는 막지 않는다.

## 롤백

1. Git에서 변경을 되돌리고(데이터 볼륨을 `sizeLimit: 2Gi` `emptyDir`로, 기본 전략, 컨테이너 한도
   4Gi) ArgoCD가 동기화하게 둔다. 파드는 빈 `emptyDir`로 재시작한다.
2. 3–5단계로 인덱스를 다시 만든다.
3. PVC는 `Prune=false` 때문에 남는다. 더 필요 없으면 직접 지운다:
   `kubectl -n governance delete pvc opensearch-data`.

## governance JVM은 컨트롤 플레인 노드에 두지 않는다 (D-GOV-NODE-1)

2026-11-30 랩 롤아웃에서 OpenMetadata 서버(메모리 한도 2Gi)와 첫 `openmetadata-migration` 훅 파드가
`master-1`에서 돌았다. `master-1`은 워크로드도 함께 돌리는 5.25Gi 컨트롤 플레인 노드이고, 이 노드가
System OOM에 빠졌다. "근거와 한계"를 본다.

[이슈 #516](https://github.com/dasomel/beluga/issues/516) 이후 OpenMetadata 서버, migration 훅 Job,
OpenSearch는 required 노드 어피니티(`node-role.kubernetes.io/control-plane` `DoesNotExist`)를 갖는다.
`openmetadata.avoidControlPlane`(차트 기본값 `true`)으로 켜고 끈다.

- **보장하는 것:** 스케줄러는 이 세 파드를 컨트롤 플레인 역할 라벨이 있는 노드에 둘 수 없다.
  `preferred` 규칙은 노드 순위만 매기므로 스케줄러가 여전히 컨트롤 플레인 노드를 고를 수 있어
  채택하지 않았다.
- **하지 않는 것:** 다른 워크로드를 컨트롤 플레인 노드에서 옮기지 않고, 이 JVM들이 워커에서 쓰는
  양을 제한하지도 않는다. 워커도 메모리가 부족해질 수 있으니 CLI 재색인 전에는 4단계대로
  `kubectl top node`를 확인한다.
- **실행 중인 파드:** 규칙은 `IgnoredDuringExecution`이다. 이미 컨트롤 플레인 노드에 있는 파드는 다시
  만들어질 때만 옮겨진다. 이 규칙을 들이는 동기화는 파드 템플릿을 바꾸므로 두 Deployment가 한 번
  롤링된다.
- **OpenSearch 볼륨:** `local-path` 볼륨은 OpenSearch를 그 볼륨이 있는 노드에 묶는다. 그 노드가
  컨트롤 플레인 노드라면 규칙이 켜진 상태에서 파드는 Pending으로 남는다. PVC를 지우고 재색인한다
  ("노드 손실" 참고). 랩에서는 볼륨이 `worker-3`에 있어 규칙과 볼륨이 어긋나지 않는다.
- **단일 노드 클러스터:** 워커가 없으면 세 파드 모두 Pending이 된다(`FailedScheduling`: node
  affinity). 그런 클러스터는 값 파일에서 `openmetadata.avoidControlPlane: false`로 둔다.
- **라이브 미측정:** 이 규칙이 들어간 동기화, 그리고 `SystemOOM` 이벤트 없이 끝나는 migration 훅과
  재색인. 이슈 #516의 수용 기준이다.

## 근거와 한계

- **정적/렌더:** `tests/test_opensearch_pvc.py`(`make validate`에 포함).
- **라이브, 비변경(Vagrant 랩, 2026-11-30):** 위 크기 실측; 이미지 사용자 `uid=1000 gid=1000`;
  렌더한 PVC와 Deployment를 ArgoCD 필드 매니저로 server-side dry-run했을 때 수락됨; `Recreate`
  변형은 위 인용대로 거부됨; `openmetadata-ops.sh`에 `reindex` 명령과 4단계에 인용한 `--force` 옵션이 있고, 마지막
  `openmetadata-migration` 로그에 `migrate`가 인덱스 매핑을 갱신한 기록이 있음.
- **라이브 롤아웃(Vagrant 랩, 2026-11-30, #511 머지 뒤). 스토리지 변경은 동작했고, 롤아웃이
  `master-1`의 메모리를 소진시켰다.**
  - **결과:** PVC `opensearch-data`는 `Bound`(2Gi, `local-path`)이고, 새 파드는 `worker-3`에서
    클레임을 마운트해 실행 중이다. 데이터 경로는 노드 파일시스템(975G, 5% 사용)을 보고한다.
    `local-path`에서 예상한 대로다.
  - **장애의 근본 원인:** OpenMetadata 서버와 첫 마이그레이션 훅 파드가 돌던 `master-1`의 메모리
    소진이다. 이 노드는 01:49:13Z부터 02:02:40Z까지 `SystemOOM` 이벤트 9건을 남겼다. 희생 프로세스는
    `java` 7번, 그다음 `frr-k8s`, 그다음 `bgpd`였다.
  - **타임라인(UTC):**
    - 01:48:39–01:57:24 ArgoCD 동기화.
    - 01:48:57 구 OpenSearch 파드 종료, 01:51:11 새 컨테이너 시작(이미지 pull 2분 4초).
    - 01:49:01–01:56:00 `master-1`의 첫 훅 파드가 7번 시작했고 01:56:09에 `BackoffLimitExceeded`로
      끝났다. 시작 시각이 `java` kill 7건과 맞물리므로 훅 JVM이 희생됐을 가능성이 크다. 파드 로그는
      확보하지 못했다.
    - 01:56:37 ArgoCD 재시도가 `worker-1`에 두 번째 훅 파드를 띄웠고 약 26초 만에 끝났다.
    - 01:57:58 `master-1`에서 `frr-k8s`가 kill됐다. 어떤 재색인도 시작하기 전이다.
    - 약 01:58 힙 제한 없는 `reindex --force` 시작. 약 01:59:36에 137로 끝났고, 이때 OpenMetadata
      서버 컨테이너가 OOMKilled됐다(재시작 횟수 1).
    - 약 02:00–02:02 힙을 제한한 실행(자체 출력 기준 1분 41초, 실제 시작·종료 시각은 기록하지 않음).
      02:00:59와 02:02:40–46의 노드 OOM kill이 **이 실행과 겹쳤다**.
  - **`master-1`의 영향 범위:** manager-web, clickstream-gen, shop-gen, alertmanager(종료 코드 137,
    01:58:34–35); metallb-frr-k8s reloader(01:58:35), openfga(01:58:54), openmetadata(01:59:36),
    metallb-speaker(02:00:59)는 모두 OOMKilled; metallb-frr-k8s의 controller, frr, frr-metrics,
    frr-status 컨테이너(02:02:46).
  - **약 02:02의 다른 노드:** cilium-operator 두 레플리카(종료 코드 255), Strimzi 클러스터 오퍼레이터와
    CNPG 컨트롤러(종료 코드 1)가 다른 노드에서 재시작했다. API 서버나 리더 리스를 잠시 잃은 것과
    부합한다. `worker-3`은 01:58:41에 몇 초간 `NotReady`였다.
  - **약 02:25의 상태:** 노드 4대 모두 Ready, not-ready 파드 없음, `master-1` 4053Mi(75%).
  - **인덱스와 문서 수:** 변경 전 인덱스 78개 / 문서 77건; 동기화 뒤 재색인 전 62 / 1; 힙을 제한한
    재색인 직후 134 / 32(user 18, tag 9, classification 2, team 1, metadata_service 1, 플러그인 문서
    1건); 02:11에 134 / 38(tag 13, classification 4). 서버가 계속 쓰므로 수치는 변한다.
- **확인되지 않은 것:**
  - 힙을 제한한 CLI 명령이 안전한지. 한 번 0으로 끝났지만, 같은 시각에 프로세스를 죽이고 있던
    노드에서였다.
  - 각 JVM이 얼마나 기여했는지. 노드는 첫 재색인 전에 이미 System OOM 상태였다. 2Gi 컨테이너 안의
    힙 제한 없는 CLI JVM은 기여 요인이지, 확인된 원인이 아니다.
  - 재색인 뒤 문서 합계(32–38)가 변경 전 합계(77)와 다른 이유. 이전 수치에 오래된 rebuild 인덱스나
    soft-delete된 엔티티가 포함됐을 수 있다.
- **라이브 미측정:** UI 재색인 경로; 재색인 뒤 게이트웨이 UI를 거친 검색; 인덱스가 전혀 없는
  OpenSearch에 대한 재색인; 이후 파드 재시작에서 인덱스가 유지되는지; 노드 손실의 모든 갈래; Kakao
  클러스터.
