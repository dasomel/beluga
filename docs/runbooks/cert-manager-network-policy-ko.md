# cert-manager 네임스페이스 네트워크 정책

[English](cert-manager-network-policy.md) | 한국어

결정: D-NP-CM-1(`cert-manager` 네임스페이스 전체 default-deny와 양방향 API 서버 경로·메트릭 스크레이프에 대한 명시 허용),
#125 T-011/T-015. 원천:
[`cert-manager-network-policy.yaml`](../../gitops/charts/beluga-platform/templates/cert-manager-network-policy.yaml).

상태: 정적·렌더 검증(`tests/test_cert_manager_netpol.py`, `make validate`). 허용 목록은 변경 전 라이브 Hubble 흐름과
라이브 객체에 대조했다(아래). **deny 하의 라이브 클러스터에는 아직 적용·검증되지 않았다**: 동기화 후 Deployment 세 개를
재시작하고 `tests/43-cert-manager-netpol.sh`를 실행한다.

## 소유권

부트스트랩(`scripts/gitops/01-argocd-bootstrap.sh`)이 ArgoCD보다 먼저 네임스페이스를 만들고 고정된 업스트림
`cert-manager.yaml`(`VERSIONS.md`, `configs/upstream-artifacts.sha256`)로 cert-manager v1.21.1을 설치한다.
`beluga-platform`은 이미 `cert-manager` Namespace(`platform-services.yaml`, Pod Security 레이블)를 선언하고 그 안의
`beluga-internal-ca` Certificate(`cert-manager-issuer.yaml`)를 소유하므로, 이 네임스페이스의 정책도 같은 차트의 같은
`certManager.enabled` 스위치 아래 둔다. 워크로드는 부트스트랩 소유로 남고 정책만 GitOps 관리(selfHeal 적용)다. 이 갭을
고정하던 게이트는 `check-k8s-security-baseline.py`의 `EXTRA_DEFAULT_DENY_BASELINE`이었다(G7 아님: 차트가 여기에 워크로드를
렌더하지 않는다). `cert-manager`를 거기서 뺐다.

## 워크로드와 기동 경로

고정된 정적 매니페스트에는 Deployment 세 개뿐이다: init 컨테이너 없음, `hostNetwork` 없음, Job 없음(Helm 전용
`startupapicheck`는 정적 매니페스트에 없다). 세 파드 모두 `app.kubernetes.io/instance=cert-manager`를 단다.

| 파드 | 기동 | 정상 상태 |
|---|---|---|
| controller(`component=controller`) | API: 리더 선출 Lease `kube-system/cert-manager-controller`, 인포머, `beluga-internal-ca-issuer`의 CA Secret | API watch·쓰기(Certificate, CertificateRequest, Secret, Lease 갱신); 메트릭 9402 |
| cainjector(`component=cainjector`) | API: Lease `kube-system/cert-manager-cainjector-leader-election`, 웹훅 설정에 첫 `caBundle` 주입 | API watch·patch; 메트릭 9402 |
| webhook(`component=webhook`) | API: 서빙 CA Secret `cert-manager-webhook-ca` 생성·읽기(동적 서빙, `--secure-port=10250`) | 클러스터의 모든 `cert-manager.io`/`acme.cert-manager.io` 객체에 대해 10250에서 어드미션 응답(`failurePolicy: Fail`); API 읽기; 메트릭 9402 |

기동 의존성은 모두 API 서버다. D-NP-STREAM-API-1의 교훈(정상 상태 캡처는 기동 시 읽기를 놓친다)대로 API 규칙은 API 호출이
관측된 파드만이 아니라 세 파드 전부에 적용된다.

## 라이브 인벤토리(2026-12-03/04, 변경 전)

객체: 위 Deployment 세 개(각 1 레플리카; controller와 webhook은 `master-1`, cainjector는 워커); 네임스페이스에
NetworkPolicy 없음; ClusterIssuer `selfsigned-bootstrap`(selfSigned)과 `beluga-internal-ca-issuer`(CA); 네임스페이스
Issuer는 `cnpg-system/selfsigned-issuer`(selfSigned, Barman Cloud 플러그인 매니페스트) 하나; ACME Order/Challenge 없음.
validating·mutating 웹훅 `webhook.cert-manager.io`, `sideEffects: None`, `failurePolicy: Fail`, Service
`cert-manager-webhook` 443 -> `https`(10250). CRD 변환 전략 `None`(변환 웹훅 없음).

Hubble: Cilium 에이전트 네 개 모두에서 `hubble observe --namespace cert-manager`, 약 23:50 UTC부터의 링 버퍼와
23:53-00:05 UTC follow 캡처. 드롭 없음.

| 출발 | 목적지 | 포트 | 담당 규칙 |
|---|---|---|---|
| controller(`master-1`) | API 서버 192.168.77.10(`host`, `reserved:kube-apiserver` 포함) | 6443 | `cert-manager-kube-apiserver-egress` |
| cainjector(워커) | API 서버 192.168.77.10(`kube-apiserver`) | 6443 | `cert-manager-kube-apiserver-egress` |
| webhook(`master-1`) | API 서버 192.168.77.10(`host`) | 6443 | `cert-manager-kube-apiserver-egress` |
| `platform-system/victoria-metrics-0` | controller, cainjector, webhook | 9402 | `cert-manager-metrics-ingress` |
| 노드(`host`, kubelet 프로브) | webhook 6080, controller 9403 | | 정책 대상 아님 |
| API 서버, `master-1`의 `cilium_host` 10.42.0.193에서(아이덴티티 1: `reserved:host` + `reserved:kube-apiserver`) | webhook(`master-1`) | 10250 | `cert-manager-webhook-apiserver-ingress` |

어드미션 행은 수동 캡처에는 없었다(어드미션은 cert-manager 객체 쓰기 때만 일어난다). 독립 리뷰가 Certificate의
`kubectl apply --dry-run=server` 중에 라이브로 관측했다(Hubble, 2026-12-04): 10.42.0.193에서 아이덴티티 1로 FORWARDED.
워커에 스케줄된 웹훅은 같은 리뷰가 대역으로 확인했다. API 서버가 `worker-1`의 `metrics-server` 10250을 호출할 때 출발지는
역시 10.42.0.193이었고, 거기서는 아이덴티티 6(`reserved:remote-node`뿐)이었다. 관측되지 않았지만 구성상 유지: DNS(파드는
in-cluster 환경의 API 서버 IP를 쓴다; 모든 커버된 네임스페이스의 필수 첫 예외).

`cilium identity get`과 `cilium ip list`로 확인한 아이덴티티: API 서버 자신의 노드에서 API 서버는 아이덴티티 1
(`reserved:host` + `reserved:kube-apiserver`); 다른 노드에서 192.168.77.10은 `reserved:kube-apiserver` +
`reserved:remote-node`지만 `master-1`의 `cilium_host` 주소(10.42.0.193)는 `reserved:remote-node`뿐이다.

## 허용 내용

| 파드(레이블) | 흐름 | 규칙 | 이유 |
|---|---|---|---|
| 전부 | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` | 이름 해석 |
| 세 파드(`app.kubernetes.io/instance=cert-manager`) | `platform-system` `app=victoria-metrics` -> 9402 | `cert-manager-metrics-ingress` | `files/observability/scrape.yml` 잡 `cert-manager`; `victoria-metrics-egress`는 이미 cert-manager 9402를 명시 |
| 세 파드 | -> Kubernetes API(6443/443) | `CiliumNetworkPolicy` `cert-manager-kube-apiserver-egress`(`toEntities: kube-apiserver`) | 위의 기동·정상 상태 API 사용 |
| webhook(`component=webhook`) | `kube-apiserver`, `host`, `remote-node` 엔티티 -> 10250 | `CiliumNetworkPolicy` `cert-manager-webhook-apiserver-ingress`(`fromEntities`) | 어드미션 호출 |

웹훅에 `fromEntities`를 쓰는 이유: 어드미션 호출은 파드가 아니라 API 서버에서 오므로 NetworkPolicy의
`podSelector`/`namespaceSelector`로는 허용할 수 없다. 라이브 관측(위): API 서버는 자기 노드의 `cilium_host` 주소에서
웹훅으로 다이얼한다. 웹훅이 API 서버 노드에 있으면 그 출발지는 아이덴티티 1(`host` + `kube-apiserver`)이고, 웹훅이 워커에
있으면 `kube-apiserver` 레이블 없는 `remote-node`뿐이다. 클러스터 밖 API 서버라면 `kube-apiserver`다. 세 가지를 모두 적어
웹훅이 어느 노드에 스케줄되든, 지원 환경 어디서든 동작하게 한다.

default-deny를 포함한 정책 전체가 `certManager.ciliumEntityPolicies`(기본 `true`)로 켜고 꺼진다. Cilium이 없는
클러스터에서만 `false`로 둔다: 두 CiliumNetworkPolicy 없이 deny만 있으면 cert-manager는 API가, 웹훅은 어드미션이 끊기므로
`false`는 cert-manager 정책을 하나도 렌더하지 않는다(D-NP-CM-1 이전처럼 네임스페이스 무제한). `tests/43`은 전체 집합을
요구한다.

의도적으로 막는 것: 어떤 파드든(다른 cert-manager 파드 포함) 10250, 9402, 9403, 6080으로; DNS와 API 서버 외 모든 egress.
모든 발급자가 `selfSigned`나 `ca`라 컨트롤러는 외부 egress가 필요 없다; ACME, Vault, Venafi 발급자는 먼저 여기에 명시
허용이 있어야 한다(`tests/test_cert_manager_netpol.py`가 실패한다). kubelet 프로브는 노드에서 오므로 영향이 없다.

순서: 허용은 ArgoCD sync-wave -3(웹훅이 deny 이전에 어드미션하는 `beluga-internal-ca` Certificate와 같은 웨이브),
`default-deny-all` -2, `internal-ca-distribution` Job -1. 네임스페이스는 ArgoCD 이전에 존재한다(부트스트랩
`ensure_infra_namespace cert-manager`).

잔여 위험: `remote-node`는 다른 노드의 호스트 네트워크 프로세스도 포함하므로 그 프로세스들은 웹훅 어드미션 포트에 TLS로
접속할 수 있다(클라이언트 인증 없음; 어드미션 리뷰에만 응답). deny 이전에 시작한 파드는 이미 맺은 연결을 유지하므로(Cilium
conntrack) 세 Deployment가 deny 아래에서 재시작해야 deny가 증명된다.

## 드롭된 흐름 진단

증상: 거부가 아니라 타임아웃.

- 웹훅 경로: Certificate, Issuer, ClusterIssuer의 `kubectl apply`나 ArgoCD 동기화가
  `failed calling webhook "webhook.cert-manager.io" ... context deadline exceeded`(30초 타임아웃)로 실패한다. 이런 객체를
  건드리는 `beluga-platform`·`beluga-data` 동기화가 막힌다.
- API 경로: Certificate 갱신이 멈추거나 새 Certificate가 `Issuing`에 머문다; `kube-system`의 Lease 갱신이 멈춘다;
  cainjector 재시작 후 웹훅 설정의 `caBundle`이 비어 있다; 파드 로그에 API 타임아웃.
- 메트릭: VictoriaMetrics `cert-manager` 타깃이 down.

1. 먼저 kubeconfig를 격리하고(`AGENTS.md`) 배포 상태를 확인한다:
   `kubectl -n cert-manager get networkpolicy,ciliumnetworkpolicy`.
2. 파드가 도는 노드에서 드롭을 본다(웹훅은 어느 노드든 출발지가 될 수 있다):

   ```bash
   NODE="$(kubectl -n cert-manager get pod -l app.kubernetes.io/component=webhook -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace cert-manager --verdict DROPPED -f
   ```

   10250 드롭 줄에 출발 아이덴티티가 나온다; `kube-apiserver`/`host`/`remote-node`가 아니면 그것이 빠진 엔티티다.
3. 아무것도 쓰지 않는 웹훅 확인: `kubectl apply --dry-run=server -f <Certificate 매니페스트>`.
4. 빠진 허용을 (근거와 함께) 템플릿과 렌더 테스트에 추가해 커밋·푸시하고 ArgoCD 동기화로 반영한다. 정책의
   `kubectl apply`/`delete`는 selfHeal이 되돌린다.

## 롤백

우선: 빠진 허용을 추가한다(위). 아니면 커밋을 되돌려 푸시하고 ArgoCD가 `beluga-platform`을 동기화하게 한다(`prune: true`가
정책 다섯 개를 지운다). 같은 revert에서 `cert-manager`를 `EXTRA_DEFAULT_DENY_BASELINE`에 되돌린다.

웹훅 경로가 깨진 경우에는 revert 동기화 자체가 실패할 수 있다: ArgoCD는 prune 전에 `beluga-internal-ca`
Certificate(웨이브 -3)를 적용하는데 그 갱신에 웹훅이 필요하다. 비상 조치: 상위 `beluga-root`의 자동 동기화를 먼저 끄고
`beluga-platform`도 끈다(`argocd app set beluga-root --sync-policy none`,
`argocd app set beluga-platform --sync-policy none`). 그다음
`kubectl -n cert-manager delete networkpolicy,ciliumnetworkpolicy --all`로 풀고 고쳐 나간다. `default-deny-all`만
지우면 부족하다: 파드를 선택하는 정책이 하나라도 남으면 그 파드는 해당 방향으로 계속 격리되므로(웹훅 ingress는
`cert-manager-webhook-apiserver-ingress`와 `cert-manager-metrics-ingress`, 모든 파드의 egress는 `allow-cluster-dns`와
`cert-manager-kube-apiserver-egress`) 다섯 개가 모두 사라져야 네임스페이스가 다시 열린다. 수정이 git에
들어가면 둘 다 다시 켜고(`argocd app set beluga-platform --sync-policy automated --auto-prune --self-heal`, 이어서
`beluga-root`) `argocd app get <app> -o json | jq '.spec.syncPolicy.automated'`로 확인한다. (라이브로 검증한 `kubectl patch` 방식과 이후의 필드 매니저 정리는 [GitOps break-glass 런북](gitops-break-glass-ko.md)에 있다.)

정책은 파드만 선택한다: k3s, sshd, API 서버는 계속 접근 가능하므로 클러스터는 언제나 `kubectl`로 복구할 수 있다. 정책 제거에
재시작은 필요 없다.

## 검증

- 정적: `python3 tests/test_cert_manager_netpol.py`, `python3 scripts/ci/check-k8s-security-baseline.py`,
  `python3 tests/15-k8s-security-baseline-inventory.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-alerting-pipeline.py`(알림 네트워크 계약: CiliumNetworkPolicy 두 개와 VictoriaMetrics 전용
  9402 규칙).
- 라이브, `beluga-platform` 동기화 후:
  1. deny 아래에서 재시작, 웹훅은 마지막(1 레플리카 Deployment는 이전 파드를 멈추기 전에 새 파드를 띄운다):
     `kubectl -n cert-manager rollout restart deployment/cert-manager-cainjector deployment/cert-manager`, 두 롤아웃을
     기다린 뒤 `kubectl -n cert-manager rollout restart deployment/cert-manager-webhook`을 기다린다. Ready는 kubelet
     프로브에서 오므로 어드미션을 증명하지 않는다; 2단계가 증명한다.
     스크립트 형태는 webhook을 마지막에 두되 하나씩(controller, cainjector, webhook; 단일 원천 `scripts/common/deny-restart.sh`, tests/43도 읽는다), `default-deny-all`보다
     오래된 파드가 있는 워크로드만 재시작한다; 다시 돌리면 아무것도 재시작하지 않는다:
     `KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash scripts/gitops/restart-predating-deny.sh cert-manager`. 새 부트스트랩은
     `beluga-platform` 적용 뒤에 이를 실행한다(#737).
  2. `bash tests/43-cert-manager-netpol.sh`: deny보다 새 파드, 새 파드가 쥐고 갱신한 Lease 두 개, 주입된 `caBundle`,
     서버 측 dry-run 허용과 웹훅 자신이 거부한 잘못된 dry-run, 임시 Certificate 발급, 모든 Certificate Ready,
     VictoriaMetrics 스크레이프 up, 목록 밖 파드의 ingress 드롭, DNS와 API 서버로 한정된 egress.
  3. 종단 간: `tests/10-tls-identity-boundary.sh`(발급된 TLS Secret 사용), `tests/31-alerting-pipeline.sh`(cert-manager
     시리즈), Certificate를 적용하는 `beluga-platform`·`beluga-data`의 ArgoCD 동기화.
