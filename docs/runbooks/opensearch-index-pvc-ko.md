# OpenSearch 인덱스 PVC 전환: 롤아웃, 재색인, 롤백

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
| 파드 `fsGroup` | 없음 | 1000, `OnRootMismatch`(이미지가 UID/GID 1000으로 실행) |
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

첫 동기화에서 OpenSearch는 **새 빈 볼륨**으로 시작한다. 4단계가 끝날 때까지 OpenMetadata 검색은
비어 있다. 엔티티·리니지·설정은 PostgreSQL에 있어 영향이 없다.

1. 머지하고 ArgoCD가 `beluga-data`를 동기화하게 둔다. 예상 동작:
   - PVC `opensearch-data`가 생성된다. 파드가 스케줄될 때까지 `Pending`이고
     (`WaitForFirstConsumer`), 그 뒤 `Bound`가 된다.
   - 구 OpenSearch 파드가 종료되고 새 파드 하나가 뜬다. 이 동안 검색이 중단된다
     (수십 초와 OpenSearch 기동 시간).
   - `openmetadata-migration` Sync 훅이 `migrate`를 실행해 없는 인덱스를 매핑과 함께 만든다.
     OpenSearch가 재시작하는 동안에는 재시도한다(`restartPolicy: OnFailure`).
   - OpenMetadata 파드는 재시작하지 않는다.
2. 볼륨과 파드를 확인한다.

   ```bash
   kubectl -n governance get pvc opensearch-data
   kubectl -n governance rollout status deploy/opensearch --timeout=300s
   kubectl -n governance get pod -l app=opensearch \
     -o jsonpath='{.items[0].spec.volumes[?(@.name=="opensearch-data")].persistentVolumeClaim.claimName}{"\n"}'
   ```

3. 인덱스가 있는지 확인한다(이 시점에는 문서 수 0이 정상이다).

   ```bash
   kubectl -n governance exec deploy/opensearch -c opensearch -- \
     curl -s 'localhost:9200/_cat/indices/*search_index*?h=index,docs.count' | sort | head
   ```

4. 데이터베이스에서 문서를 다시 만든다. 둘 중 하나를 쓴다.
   - **CLI**(UI 토큰 불필요). 메모리 한도 2Gi인 서버 컨테이너 안에 두 번째 JVM을 띄우므로 서버가
     한가할 때 실행한다.

     ```bash
     kubectl -n governance exec deploy/openmetadata -c openmetadata -- \
       /opt/openmetadata/bootstrap/openmetadata-ops.sh reindex
     ```

   - **UI**: `https://metadata.<baseDomain>`에 관리자로 로그인해
     Settings → Applications → Search Indexing에서 Run now를 선택한다.

   OpenMetadata 1.13.3의 `reindex`는 `<이름>_rebuild_<타임스탬프>` 스테이징 인덱스를 만들고
   별칭을 옮기므로, 없는 인덱스나 매핑도 함께 복구한다.
5. 문서가 돌아왔는지, 게이트웨이를 거친 검색이 되는지 확인한다.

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

`local-path` 볼륨은 한 노드에 묶인다. 그 노드가 영구히 사라지면 파드는 `Pending`에 머문다.
명시적인 파괴 단계로 복구한다(인덱스는 파생 데이터다).

```bash
kubectl -n governance scale deploy/opensearch --replicas=0   # ArgoCD self-heal이 1로 되돌린다
kubectl -n governance delete pvc opensearch-data
```

ArgoCD가 다음 동기화에서 PVC를 다시 만들고 파드는 다른 노드에 스케줄된다. 그 뒤 위 3–5단계를
실행한다. `Prune=false,Delete=false`는 ArgoCD가 PVC를 지우는 것만 막고, 이 수동 삭제는 막지 않는다.

## 롤백

1. Git에서 변경을 되돌리고(데이터 볼륨을 `sizeLimit: 2Gi` `emptyDir`로, 기본 전략, 컨테이너 한도
   4Gi) ArgoCD가 동기화하게 둔다. 파드는 빈 `emptyDir`로 재시작한다.
2. 3–5단계로 인덱스를 다시 만든다.
3. PVC는 `Prune=false` 때문에 남는다. 더 필요 없으면 직접 지운다:
   `kubectl -n governance delete pvc opensearch-data`.

## 근거와 한계

- **정적/렌더:** `tests/test_opensearch_pvc.py`(`make validate`에 포함).
- **라이브, 비변경(Vagrant 랩, 2026-11-30):** 위 크기 실측; 이미지 사용자 `uid=1000 gid=1000`;
  렌더한 PVC와 Deployment를 ArgoCD 필드 매니저로 server-side dry-run했을 때 수락됨; `Recreate`
  변형은 위 인용대로 거부됨; `openmetadata-ops.sh`에 `reindex` 명령이 있고, 마지막
  `openmetadata-migration` 로그에 `migrate`가 인덱스 매핑을 갱신한 기록이 있음.
- **라이브 미측정:** 롤아웃 자체, 빈 OpenSearch에 대한 `migrate` 훅, `reindex` 실행과 서버
  컨테이너에서의 메모리 사용, 노드 손실 절차.
