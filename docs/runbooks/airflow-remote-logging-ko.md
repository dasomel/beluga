# Airflow 원격 태스크 로그(SeaweedFS S3)

[English](airflow-remote-logging.md) | 한국어

결정: D-AIRFLOW-RLOG-1 (#408). 이전에는 Airflow 태스크 로그가 파드의 `airflow-state` emptyDir에만 있었다
(`/clean-logs` 3일 보존, D-ES-AIRFLOW-RETENTION,
[ephemeral storage 한도](../ephemeral-storage-bounds.md#airflow-log-retention-and-the-2gib-observation) 참고). 단일
LocalExecutor 파드가 퇴거되거나 재시작되면 사라졌고, 오래된 로그는 UI에서 볼 수 없었다.

상태: 정적·렌더 검증과, 당시 고정이던 Airflow 3.3.0 이미지(고정은 #757에서 3.4.0으로 이동했고 이 증거는 그 이전이므로 3.4.0에서 S3 원격 로그 경로를 `tests/38-*`로 재검증해야 한다)를 로컬 SeaweedFS 4.41에 붙인 로컬 실행으로 확인했다(아래 검증).
**라이브 클러스터에는 아직 적용·검증하지 않았다.**

| 구성 | 위치 |
|---|---|
| 토글 | `gitops/charts/beluga-data/values.yaml`의 `airflow.remoteLogging` (`enabled: true`, `bucket: airflow-logs`, `connId: beluga_s3_logs`). 배포 프로필(Vagrant, full, Kakao)이 모두 그대로 상속한다 |
| Airflow 설정 | `AIRFLOW__LOGGING__REMOTE_LOGGING=True`, `REMOTE_BASE_LOG_FOLDER=s3://airflow-logs/logs`, `REMOTE_LOG_CONN_ID=beluga_s3_logs` (`07-airflow.yaml`) |
| 연결 | `AIRFLOW_CONN_BELUGA_S3_LOGS`. 컨테이너 명령이 기동 시 Secret 키로 조립한다: `conn_type` `aws`, `extra.endpoint_url` `http://seaweedfs-s3.storage.svc.cluster.local:8333`, `region_name` `us-east-1`, path-style 주소. 렌더·저장·출력하지 않는다 |
| Secret | `orchestration/airflow-s3-log-credential` (`access-key`, `secret-key`). 부트스트랩(`ensure_airflow_log_secrets`)이 만든다. 키 쌍은 `beluga-credentials`에 `seaweedfs-airflow-log-*`로 보관되고 `storage/seaweedfs-s3-credentials`에 병합된다 |
| SeaweedFS identity | `airflow-log-service`: `airflow-logs`에만 `Read`, `Write`, `List` (Tagging·Admin 없음) |
| 버킷 | `airflow-logs`. 기존 `postgres-backup-bucket` Sync 훅이 만든다(provisioner identity에 `Admin:airflow-logs` 추가) |
| 네트워크 | `seaweedfs-data-plane-restrict`가 `orchestration/app=airflow`를 S3 포트로만 받는다(인증 없는 filer 포트는 아님). 짝이 되는 egress는 네임스페이스 default-deny 아래의 `orchestration/airflow-egress`다([orchestration 네트워크 정책](orchestration-network-policy-ko.md), D-NP-ORCH-1) |
| 프로브 | DAG `beluga_remote_log_probe`(수동 전용, 마커만 출력, 데이터 접근 없음)와 `tests/38-airflow-remote-logging.sh` |

## 로그 흐름

- 태스크가 도는 동안 로그는 `/opt/airflow/logs` 아래 로컬 파일에 쓰이고 UI도 거기서 읽는다.
- 태스크가 끝나면 태스크 supervisor가 파일을 `s3://airflow-logs/logs/dag_id=.../run_id=.../task_id=.../attempt=N.log`로
  올리고(객체가 있으면 이어 붙인다) 로컬 파일을 **비운다**(`delete_local_logs`는 `False` 그대로라 파일은 남고 내용만
  지워진다). 이후 UI는 S3에서 읽는다.
- `/clean-logs`는 여전히 3일 지난 로컬 `*.log`를 지운다. 끝난 로그는 이미 S3에 있으므로 이력은 사라지지 않는다.
- 업로드가 실패해도 태스크는 실패하지 않는다. provider가 `Could not write logs to ...`를 남기고, 로컬 파일은
  `/clean-logs`가 지울 때까지 내용을 유지한다.

## 알려진 한계

- **DAG 코드가 로그 자격 증명을 읽을 수 있다.** `AIRFLOW_CONN_BELUGA_S3_LOGS`는 in-process `@task`/PythonOperator
  코드를 포함한 모든 Airflow 프로세스의 환경에 있다. DAG를 올릴 수 있는 사람은 `airflow-logs`의 객체를 읽고
  덮어쓰고 지울 수 있다(SeaweedFS `Write`는 DeleteObject 포함). 피해 범위는 그 버킷 하나지만(다른 버킷은 거부,
  `tests/38`이 확인) 원격 로그는 변조를 감지하지 못한다. DAG가 이 저장소에서만 오므로(ConfigMap 마운트, 리뷰된 PR)
  수용한다. DAG 작성 권한이 넓어지면 다시 본다.
- **버킷 이름을 바꾸면 SeaweedFS 재시작이 필요하다.** SeaweedFS StatefulSet에 identities ConfigMap 체크섬이 없어
  `airflow.remoteLogging.bucket`만 바꾸면 identities가 다시 읽히지 않는다. 동기화 뒤
  `kubectl -n storage rollout restart statefulset/seaweedfs`를 실행한다. `tests/09`와
  `scripts/ci/check-postgres-backup-config.py`도 `airflow-logs`를 이름으로 기대하므로 함께 바꿔야 한다.

## 보존

원격 로그 객체는 **정리하지 않는다**. 이 저장소에는 아직 어떤 버킷에도 SeaweedFS lifecycle 규칙이 없어서 여기서도
추가하지 않았다. 후속: 보존 기간이 정해지면 `airflow-logs`에 S3 lifecycle `Expiration` 규칙(SeaweedFS 4.41 지원,
[데이터 수명주기 정책](../data-lifecycle-policy-ko.md) 참고)이나 주기적 정리를 둔다. 그때까지는 SeaweedFS PVC와
호스트 디스크를 지켜본다.

## 기존 클러스터에서 켜기(한 번)

1. 이 변경이 동기화되기 전에 자격 증명을 만든다(멱등, 비밀을 출력하지 않음, `beluga-credentials` 필요):

   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/gitops/01-argocd-bootstrap.sh --airflow-log-secrets-only
   ```

   전체 부트스트랩도 같은 일을 한다.
2. 머지하고 동기화한다. SeaweedFS 파드가 한 번 재시작하고(새 identity) `airflow-webserver`가 한 번 롤링되며, 버킷
   훅이 `airflow-logs`를 만든다.
3. 확인:

   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml tests/38-airflow-remote-logging.sh
   ```

   `PASS: ... contains the run marker`와 `PASS: the Airflow log credential is denied on beluga-lake`가 나와야 한다.
   태스크가 끝난 뒤 Airflow UI에서 프로브 실행을 열면 로그 머리에 `s3://airflow-logs/...` 키가 보인다.

1단계를 건너뛰었다면:

- SeaweedFS는 그래도 시작한다. init 컨테이너가 `WARN: airflow-log keys missing ...`를 남기고 `airflow-log-service`에
  아무도 모르는 무작위 키를 주므로 Airflow의 S3 접근만 실패한다. 1단계를 실행한 뒤
  `kubectl -n storage rollout restart statefulset/seaweedfs`로 SeaweedFS가 실제 키를 읽게 한다.
- 새 Airflow 파드는 `CreateContainerConfigError`에 머물고(Secret 참조가 optional이 아님) 이전 파드가 계속 서비스한다.
  1단계를 실행하면 시작한다.

## 끄기

`airflow.remoteLogging.enabled: false`로 둔다. Airflow 설정, 프로브 DAG, SeaweedFS identity, 버킷 생성, ingress
규칙이 빠지고 SeaweedFS와 Airflow가 한 번 재시작한다. 버킷과 객체는 남는다.

## 지금까지의 검증(2026-12-03, 로컬, 라이브 아님)

- 모든 프로필 렌더, `tests/test_airflow_remote_logging.py`, `make validate`.
- 당시 고정이던 `apache/airflow:3.3.0-python3.11` 이미지(amazon provider 9.31.0, boto3 1.43.0)를 렌더된 identities와 버킷 훅
  스크립트로 띄운 로컬 `chrislusf/seaweedfs:4.41`에 붙여: 로깅 설정이 `S3RemoteLogIO`를 고르고, 연결이 supervisor의
  `get_uri()` 왕복 뒤에도 endpoint·region·path style을 유지하며, 업로드·이어 붙이기·다시 읽기가 되고, 업로드 뒤 로컬
  파일이 비워지며, 로그 자격 증명은 `beluga-lake`, `beluga-postgres-backups`, `DeleteBucket airflow-logs`에서
  `AccessDenied`를 받는다.
- 실행하지 않음: scheduler·supervisor를 거친 실제 태스크, UI 읽기 경로, 라이브 네트워크 정책.
