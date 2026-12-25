# orchestration 네임스페이스 네트워크 정책

[English](orchestration-network-policy.md) | 한국어

결정: D-NP-ORCH-1(`orchestration` 네임스페이스 전체 default-deny와 명시적 허용 규칙), D-NP-ORCH-2(Airflow 기동 시
Python 잠금 파일을 `--no-index`로 오프라인 설치), #125 T-011/T-015. 원천:
[`07b-orchestration-network-policy.yaml`](../../gitops/charts/beluga-data/templates/07b-orchestration-network-policy.yaml).

상태: 정적·렌더 검증(`tests/test_orchestration_netpol.py`, `make validate`)과 오프라인 설치를 확인한 고정 Airflow
이미지의 로컬 `--network none` 실행까지. **라이브 클러스터에는 아직 적용·검증되지 않았다**: 동기화 후
`tests/39-orchestration-netpol.sh`를 실행한다.

## 허용되는 흐름

`orchestration`에는 파드 하나, `airflow-webserver`(라벨 `app=airflow`; scheduler, dag-processor, API
서버가 한 LocalExecutor 파드에 있다. triggerer는 기본으로 꺼져 있다)만 있다. 표에 없는 흐름은 모두 버려진다(drop).

| 흐름 | 규칙 | 이유 |
|---|---|---|
| 모든 파드 -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | 이름 해석(storage, lakehouse, governance와 같은 규칙) |
| `platform-system` `app=apisix` -> airflow 8080 | `airflow-ingress` | `airflow.<baseDomain>` 게이트웨이 라우트. 그 밖에 네트워크로 Airflow를 부르는 주체는 없다 |
| airflow -> `database` `postgres-main` 5432 | `airflow-egress` | 메타데이터 DB(`SQL_ALCHEMY_CONN`, 기동 시 마이그레이션) |
| airflow -> `platform-system` `app=apisix` 443 | `airflow-egress` | `sso.<baseDomain>` 경유 Keycloak OIDC(토큰, userinfo, 디스커버리, JWKS). 이 이름은 게이트웨이로 풀리므로 `lakekeeper-egress`와 같은 헤어핀이다 |
| airflow -> `storage` `app=seaweedfs` S3 포트 | `airflow-egress`(`airflow.remoteLogging.enabled`일 때만) | 원격 태스크 로그. storage 쪽은 `seaweedfs-data-plane-restrict` |
| airflow -> kube-apiserver 6443/443 | `CiliumNetworkPolicy` `airflow-kube-apiserver-egress`(`toEntities`) | `analytics`의 KubernetesPodOperator 태스크 파드 |

CiliumNetworkPolicy는 `airflow.ciliumEntityEgress`(기본 `true`, beluga-platform `observability.ciliumEntityEgress`와 같은
스위치)로 켜고 끈다. Cilium이 없는 클러스터에서만 `false`로 둔다: 그러면 차트가 여기서 Cilium CRD를 렌더하지 않지만
KubernetesPodOperator DAG는 API 서버 경로를 잃고, 별도 이그레스 경로를 설계할 때까지 실패한다(443/6443으로 가는 단순
`ipBlock`은 D-ALERT-14가 거부한다). `tests/39-orchestration-netpol.sh`는 이 CiliumNetworkPolicy를 요구하므로
스위치가 `false`인 동안에는 실패한다.

일부러 허용하지 않은 것: Keycloak 내부 서비스, Trino, Lakekeeper, OpenFGA, 인터넷, 패키지 인덱스. DAG 태스크
파드가 Keycloak과 Trino를 `analytics`에서 부르며 이 파드는 부르지 않는다(라벨 `app=airflow-trino-task`, [analytics 정책](analytics-network-policy-ko.md)이 허용). kubelet readiness probe는 노드에서
오므로 영향이 없다.

순서: 허용 규칙은 ArgoCD sync-wave -3, `default-deny-all`은 -2, Airflow Deployment는 0이다. 허용 규칙이 deny보다
먼저 생기고, 파드는 둘 다 적용된 상태에서 재시작한다.

## 차단된 흐름 진단

증상: Airflow에서 (거부가 아니라) 타임아웃, 토큰 교환에서 UI 로그인이 실패, `airflow db check`가 멈춤,
KubernetesPodOperator 태스크가 파드를 만들거나 관찰하지 못함, 파드 기동 실패(예: 아래의 오프라인 설치 오류).

1. 먼저 kubeconfig를 격리하고(`AGENTS.md`) 배포 상태를 확인한다:
   `kubectl -n orchestration get networkpolicy,ciliumnetworkpolicy`.
2. Airflow 파드가 도는 노드의 Cilium 에이전트에서 drop을 본다. Hubble은 설치돼 있지 않으므로(T-018) 에이전트
   monitor를 쓴다:

   ```bash
   NODE="$(kubectl -n orchestration get pod -l app=airflow -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   # Airflow 파드의 endpoint id를 찾고, 그 endpoint의 drop만 본다:
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg endpoint list | grep orchestration
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg monitor --type drop --related-to <endpoint-id>
   ```

   `Policy denied` 줄에 목적지 identity와 포트가 나온다. 예전 이름을 쓰는 이미지에서는
   `cilium monitor --type drop`이 같은 명령이다.
3. endpoint에 계산된 정책을 확인한다:
   `kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg endpoint get <endpoint-id> -o json`
   (`status.policy.realized`), 또는 전체 저장소는 `cilium-dbg policy get`.
4. 빠진 허용 규칙을 근거와 함께 `07b-orchestration-network-policy.yaml`에 추가하고 커밋·푸시해 ArgoCD로 동기화한다.
   정책을 `kubectl apply`/`delete`하면 selfHeal이 되돌린다.

### 오프라인 설치 실패

D-NP-ORCH-2로 기동 커맨드는 잠금 파일을 `--no-index`로 설치한다. 잠금 파일 변경이 고정 이미지에 없는 패키지를
추가하면 컨테이너는 "No matching distribution found"로 곧바로 종료한다. CI가 매 실행마다 확인한다(`ci.yml` 잡
`validate`, 스텝 "Airflow lock offline install"). 잠금 파일이나 이미지 변경을 머지하기 전에 로컬에서도 돌린다:

```bash
make airflow-lock-offline   # scripts/ci/check-airflow-offline-install.sh: 고정 airflow.image, --network none, 사용자 50000
```

`AIRFLOW_IMAGE=<repo:tag@sha256:...>`로 `airflow.image`를 바꾸기 전에 후보 이미지를 시험한다.

선택지: 그 패키지를 포함한 이미지로 옮기거나, `--no-index`를 빼고 패키지 인덱스용 `toFQDNs` 허용을
(`shop-gen-egress`처럼) 추가한다. 후자는 `check-k8s-security-baseline.py`의 D5 preflight가 요구한다.

## 롤백

우선: 빠진 허용 규칙을 추가한다(위). 그렇지 않으면:

1. 이 정책을 추가한 커밋을 `git revert`하고 푸시해 ArgoCD가 `beluga-data`를 동기화하게 한다(`prune: true`가 정책
   다섯 개를 지운다). 같은 revert에서 `orchestration`이 `scripts/ci/networkpolicy-baseline.yaml`과
   `ACCEPTED_BASELINE_NAMESPACES`로 돌아간다(커밋 전체를 되돌리면 그렇게 된다).
2. 동기화 자체가 막힌 비상시: 상위 `beluga-root`의 자동 동기화를 먼저 끄고 `beluga-data`도 끈다
   (`argocd app set beluga-root --sync-policy none`, `argocd app set beluga-data --sync-policy none`; `beluga-data`만
   끄면 `beluga-root`의 selfHeal이 git 선언대로 자동 동기화를 되살린다). 그다음
   `kubectl -n orchestration delete networkpolicy,ciliumnetworkpolicy --all`(deny만이 아니라 모든 정책: 남은 허용 규칙이 고르는 파드는 그 방향으로 계속 격리되므로 `default-deny-all`만 지우면 빠진 흐름이 돌아오지 않는다. 다시 켜면 ArgoCD가 차트 정책을 다시 만든다) 후 수정을 반영한다. 수정이 git에 들어간 뒤 둘 다 다시 켜고
   (`argocd app set beluga-data --sync-policy automated --auto-prune --self-heal`, 이어서 `beluga-root`도 같게)
   `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`로 확인한다. (라이브로 검증한 `kubectl patch` 방식과 이후의 필드 매니저 정리는 [GitOps break-glass 런북](gitops-break-glass-ko.md)에 있다.) 자동 동기화를 끄지 않고 지우기만 하면
   selfHeal이 다시 적용한다.

정책은 파드만 선택한다. k3s, sshd, API 서버는 계속 닿으므로 `kubectl`로 언제나 복구할 수 있다.

## 검증

- 정적: `python3 tests/test_orchestration_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-k8s-security-baseline.py`.
- 라이브: `BASE_DOMAIN=<baseDomain> bash tests/39-orchestration-netpol.sh`(기본 `local.beluga.internal`, 라이브 `airflow`
  ApisixRoute 호스트가 다르면 경고; Airflow 파드의 필수 흐름, 차단 흐름, 게이트웨이 경로), 이어서
  `tests/27-dbt-medallion.sh`, `tests/28-iceberg-maintenance.sh`(KubernetesPodOperator 종단 간),
  `tests/38-airflow-remote-logging.sh`(S3), `tests/22-sso-login-e2e.sh`(게이트웨이 경유 Airflow SSO 로그인).
