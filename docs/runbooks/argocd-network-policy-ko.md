# argocd 네임스페이스 네트워크 정책

[English](argocd-network-policy.md) | 한국어

결정: D-NP-ARGO-1(`argocd` 네임스페이스 전체 default-deny와 GitOps 경로·게이트웨이·SSO·메트릭 스크레이프에 대한 명시
허용), #125 T-011/T-015. 원천:
[`argocd-network-policy.yaml`](../../gitops/charts/beluga-platform/templates/argocd-network-policy.yaml).

상태: 정적·렌더 검증(`tests/test_argocd_netpol.py`, `make validate`). 허용 목록은 변경 전 라이브 Hubble 흐름, 라이브
객체, 파드 로그에 대조했다(아래). **deny 하의 라이브 클러스터에는 아직 적용·검증되지 않았다**: 동기화 후 먼저 refresh를
확인하고, 아래 순서로 워크로드를 재시작한 뒤 `tests/44-argocd-netpol.sh`를 실행한다.

이 네임스페이스는 핵심이다: 이 정책을 동기화하는 ArgoCD가 여기서 돈다. repo-server나 application-controller 경로의 흐름
하나가 빠지면 revert의 동기화를 포함해 모든 동기화가 멈춘다. 롤아웃 전에 [ArgoCD 없이 복구](#argocd-없이-복구)를 읽는다.

## 소유권과 공존

부트스트랩(`scripts/gitops/01-argocd-bootstrap.sh`)이 네임스페이스를 만들고 고정된 업스트림 `install.yaml`(`VERSIONS.md`,
`configs/upstream-artifacts.sha256`)로 ArgoCD v3.6.4를 설치한다. `beluga-platform`은 이미 그 안에 매니저의 get 전용
Role/RoleBinding(`manager.yaml`, D-MSSO-16)을 렌더하므로, 이 네임스페이스의 Beluga 정책도 같은 차트의
`argocd.ciliumPolicies`(기본 `true`) 아래 둔다. 워크로드는 부트스트랩 소유로 남고 정책만 GitOps 관리(selfHeal 적용)다.
이 갭을 고정하던 게이트는 `check-k8s-security-baseline.py`의 `EXTRA_DEFAULT_DENY_BASELINE`(SE-012)이었고, `argocd`를 거기서
뺐다.

모든 Beluga 정책은 레이블 `beluga.internal/policy-set=argocd-default-deny`를 단다. 업스트림 설치는 어떤 Application도
추적하지 않는 자체 NetworkPolicy 일곱 개를 함께 배포한다:

| 업스트림 정책 | 선택 | 허용하는 ingress |
|---|---|---|
| `argocd-application-controller-network-policy` | controller | 모든 네임스페이스에서 8082 |
| `argocd-applicationset-controller-network-policy` | appset controller | 모든 네임스페이스에서 7000, 8080 |
| `argocd-dex-server-network-policy` | dex | `argocd-server`에서 5556, 5557; 모든 네임스페이스에서 5558 |
| `argocd-notifications-controller-network-policy` | notifications controller | 모든 네임스페이스에서 9001 |
| `argocd-redis-network-policy` | redis | server, repo-server, controller에서 6379 |
| `argocd-repo-server-network-policy` | repo-server | server, controller, notifications, appset에서 8081; 모든 네임스페이스에서 8084 |
| `argocd-server-network-policy` | server | 전부(`ingress: [{}]`) |

일곱 개 모두 Ingress 전용이다. NetworkPolicy는 합산되므로 Beluga 정책 옆에서도 그대로 유효하다: 모든 ArgoCD 파드는 이
변경 전에도 ingress가 격리돼 있었고, 업스트림의 넓은 허용(어디서나 server, 모든 네임스페이스에서 메트릭·appset·dex 메트릭
포트)은 Beluga 정책으로 좁힐 수 없다. Beluga ingress 규칙은 업스트림 정책이 사라져도 홀로 서도록 Beluga에 필요한 것을
다시 적은 것이다. Beluga 정책이 더하는 것은 네임스페이스 모든 파드의 egress 격리다. **`argocd`에서는 절대 `--all`로 지우지
않는다**: 업스트림 정책은 부트스트랩만 다시 만든다.

## 워크로드와 기동 경로

고정된 `install.yaml`에는 Deployment 여섯 개와 StatefulSet 하나가 있다. 각 파드는 `app.kubernetes.io/name=<이름>`
레이블만 달고 `hostNetwork`를 쓰지 않는다. CMP 사이드카와 commit-server(hydrator 꺼짐)는 없고, dex는 돌지만 설정되지
않았다(`argocd-cm`에 `oidc.config`만 있고 `dex.config`는 없다. dex 로그 "dex is not configured").

| 파드 | 기동 | 정상 상태 |
|---|---|---|
| `argocd-application-controller`(StatefulSet) | API 인포머 | API watch·적용; redis 6379; repo-server 8081; 메트릭 8082 |
| `argocd-repo-server` | init `copyutil`이 바이너리 복사(네트워크 없음) | `github.com`에서 HTTPS로 git `ls-remote`/fetch; redis 6379; 8081 제공; 메트릭 8084. API 미사용 |
| `argocd-server` | API(설정), redis | API; redis; repo-server 8081(매니페스트, 앱 상세); OIDC issuer `https://sso.<baseDomain>`(첫 `/auth/login`의 discovery, `/auth/callback`의 토큰 교환, 모든 ID 토큰의 JWKS); 8080 제공; 메트릭 8083 |
| `argocd-applicationset-controller` | API 인포머 | API; git generator용 repo-server 8081(ApplicationSet 없음) |
| `argocd-notifications-controller` | API 인포머 | API; repo-server 8081(템플릿 함수); `argocd-notifications-cm`이 비어 있어 서비스·웹훅 egress 없음; 메트릭 9001 |
| `argocd-dex-server` | API(`argocd-cm`/`argocd-secret`을 읽어 설정 생성) | API watch만 |
| `argocd-redis` | init `secret-init`이 `argocd admin redis-initial-password` 실행: 매 기동마다 Secret `argocd-redis`를 API로 읽거나 생성 | 없음(6379 제공) |

redis 행이 D-NP-STREAM-API-1의 교훈이다: `secret-init`은 파드 기동 때만 API를 부르므로 정상 상태 캡처에는 나오지 않는다
(로그 "Argo CD Redis secret state confirmed"에는 나온다). 그래서 API 규칙이 redis를 포함한다.

원격 콘텐츠: 모든 Application(`gitops/apps`, `full` 프로파일, `csp/kakao-cloud/gitops`)이 path 소스로
`https://github.com/dasomel/beluga.git`을 쓴다(Kakao app-of-apps는 소스가 둘이지만 모두 이 저장소다). Helm 저장소 차트,
OCI 소스, 다른 호스트의 소스, 차트 의존성, 원격
kustomize 리소스, 서브모듈이 없으므로 repo-server가 가져오는 호스트는 `github.com` 하나다(추가되면
`tests/test_argocd_netpol.py`가 실패한다).

## 라이브 인벤토리(2026-12-04, 변경 전)

객체: 위 파드 일곱 개(각 1 레플리카, `worker-1`..`worker-3`); 업스트림 NetworkPolicy 일곱 개; CiliumNetworkPolicy 없음;
Application `beluga-root`, `beluga-platform`, `beluga-data` 모두 `eef6902`에서 Synced/Healthy; AppProject `default` 하나;
ApplicationSet 없음; 저장소 Secret 없음(공개 저장소).

Hubble: 네 Cilium 에이전트 모두에서 `hubble observe --namespace argocd`(링 버퍼 00:38-00:43 UTC와 팔로우 캡처
00:44-00:51 UTC), 캡처 중 게이트웨이 경유 읽기 전용 GET(`/`, `/api/v1/settings`, `/auth/login`, `/api/version`). 드롭 없음.

| 출발지 | 목적지 | 포트 | 관측 | 허용 규칙 |
|---|---|---|---|---|
| controller | API 서버 192.168.77.10(`kube-apiserver` + `remote-node`) | 6443 | 라이브 | `beluga-argocd-kube-apiserver-egress` |
| controller | redis | 6379 | 라이브 | `beluga-argocd-application-controller-egress`, `beluga-argocd-redis-ingress` |
| controller | repo-server | 8081 | 라이브 | `beluga-argocd-application-controller-egress`, `beluga-argocd-repo-server-ingress` |
| server | API 서버 | 6443 | 라이브 | `beluga-argocd-kube-apiserver-egress` |
| server | redis | 6379 | 라이브 | `beluga-argocd-server-egress`, `beluga-argocd-redis-ingress` |
| server | repo-server | 8081 | 설정(UI 매니페스트 조회) | `beluga-argocd-server-egress`, `beluga-argocd-repo-server-ingress` |
| server | `sso.<baseDomain>` = 게이트웨이 파드 `platform-system/app=apisix` | 443 | 설정 + 로그("Web login successful" 2026-12-03 20:31Z; 파드 안 `getent`가 이름을 VIP 192.168.77.200으로 해석) | `beluga-argocd-server-egress` |
| repo-server | `github.com`(20.200.245.247, `world`) | 443 | 라이브 | `beluga-argocd-repo-server-github-egress` |
| repo-server | redis | 6379 | 라이브 | `beluga-argocd-repo-server-egress`, `beluga-argocd-redis-ingress` |
| appset controller | API 서버 | 6443 | 라이브 | `beluga-argocd-kube-apiserver-egress` |
| appset, notifications | repo-server | 8081 | 설정 | `beluga-argocd-repo-client-egress` |
| notifications controller | API 서버 | 6443 | 라이브 | `beluga-argocd-kube-apiserver-egress` |
| dex | API 서버 | 6443 | 라이브 | `beluga-argocd-kube-apiserver-egress` |
| redis(`secret-init`) | API 서버 | 6443 | 기동 때만(로그) | `beluga-argocd-kube-apiserver-egress` |
| 모든 파드 | `kube-system/coredns` | 53 | 라이브 | `allow-cluster-dns`(repo-server는 DNS 프록시 규칙도) |
| `platform-system/apisix` | server | 8080 | 라이브 | `beluga-argocd-server-ingress` |
| `platform-system/victoria-metrics-0` | controller 8082, server 8083, repo-server 8084, notifications 9001 | | 라이브 | `beluga-argocd-*-ingress` 규칙 네 개 |
| 노드(`host`, kubelet 프로브) | server 8080, repo-server 8084, controller 8082, notifications 9001 | | 라이브 | 정책 대상 아님 |

관측되지 않았고 허용하지 않는 것: server에서 dex(dex 미설정), appset 웹훅 7000으로의 모든 호출, repo-server의 `github.com`
외 인터넷 egress, repo-server의 API 호출. 매니저는 ArgoCD API가 아니라 Kubernetes API(`manager-argocd-app-reader`)로
Application 두 개를 읽는다.

## 허용 목록

| 파드 | 흐름 | 규칙 |
|---|---|---|
| 모두 | -> `kube-system` `kube-dns` UDP/TCP 53 | `allow-cluster-dns` |
| server | `platform-system` `app=apisix` -> 8080; `app=victoria-metrics` -> 8083 | `beluga-argocd-server-ingress` |
| repo-server | controller, server, appset, notifications -> 8081; VictoriaMetrics -> 8084 | `beluga-argocd-repo-server-ingress` |
| redis | controller, server, repo-server -> 6379 | `beluga-argocd-redis-ingress` |
| controller | VictoriaMetrics -> 8082 | `beluga-argocd-application-controller-ingress` |
| notifications | VictoriaMetrics -> 9001 | `beluga-argocd-notifications-controller-ingress` |
| server | -> redis 6379, repo-server 8081, `platform-system` `app=apisix` 443 | `beluga-argocd-server-egress` |
| controller | -> redis 6379, repo-server 8081 | `beluga-argocd-application-controller-egress` |
| repo-server | -> redis 6379 | `beluga-argocd-repo-server-egress` |
| appset, notifications | -> repo-server 8081 | `beluga-argocd-repo-client-egress` |
| controller, server, appset, notifications, dex, redis | -> Kubernetes API(6443/443) | `CiliumNetworkPolicy` `beluga-argocd-kube-apiserver-egress`(`toEntities: kube-apiserver`) |
| repo-server | Cilium DNS 프록시를 거친 DNS; -> `github.com` 443 | `CiliumNetworkPolicy` `beluga-argocd-repo-server-github-egress`(`toFQDNs`) |
| 없음 | 그 밖의 전부 | `default-deny-all` |

GitHub에 `toFQDNs`를 쓰는 이유: 443의 `ipBlock`은 D-ALERT-14가, `world` 엔티티는 D-ALERT-19가 거부하고 GitHub 주소 대역은
바뀐다. DNS 프록시의 영향: repo-server의 조회만 프록시를 거친다(다른 파드는 평범한 `allow-cluster-dns`). CoreDNS 뒤의 리졸버
경로(master dnsmasq, D-POD-DNS-1)는 정책으로 바뀌지 않지만, 프록시는 모든 응답을 파싱해 다시 패킹하므로 2026-12-02의 가짜 EDNS
OPT 레코드 같은 비정상 상류 응답이 repo-server에는 정리된 채로 또는 다른 오류로 도착할 수 있다: repo-server 자신의
조회(`tests/44` 3·4단계)는 그 장애에 대한 증거가 아니다. 그래서 `tests/36`은 `github.com`, `ghcr.io`, `quay.io`의 Go(EDNS)
조회를 DNS가 프록시되지 않는 `argocd-server`에서 실행한다(CiliumNetworkPolicy DNS 규칙이 이 파드를 선택하게 되면 테스트가
실패한다). 이것은 CoreDNS의 수정되지 않은 응답이 Go 클라이언트에서 동작함을 증명할 뿐, 비정상 응답을 프록시가 어떻게
다룰지는 증명하지 않는다. repo-server 노드의 Cilium 에이전트 재시작은 조회를 잠깐 지연시킨다; FQDN 허용은 정책이 생긴 뒤의
조회에서만 주소를 배운다. git over HTTPS에는 `codeload.github.com`, `api.github.com`,
LFS 호스트가 필요 없어 허용하지 않는다. 잔여 위험: repo-server는 이 저장소만이 아니라 `github.com`의 모든 것에 닿는다.
Kakao 노드는 NAT가 없다(배스천 squid로 egress, D1). repo-server에 `HTTPS_PROXY`를 주게 되면 먼저 이 규칙을 프록시로의
egress로 바꾼다.

게이트웨이 헤어핀: `sso.<baseDomain>`은 게이트웨이(Vagrant: LB VIP, Kakao: 고정 `apisix-gateway` ClusterIP, D-KAKAO-2)로
풀리고 Cilium이 정책 전에 `apisix` 파드 443으로 변환한다. `trino-egress`, `lakekeeper-egress`와 같은 규칙이다. 잔여
위험(그쪽과 같음): server는 443의 모든 게이트웨이 라우트에 닿고, 각 라우트는 자체 인증 뒤에 있다.

default-deny를 포함한 전체가 `argocd.ciliumPolicies`(기본 `true`)로 켜고 꺼진다. Cilium이 없는 클러스터에서만 `false`로
둔다: CiliumNetworkPolicy 두 개 없이 deny만 있으면 ArgoCD가 API와 GitHub에서 끊기므로 `false`면 argocd 정책을 하나도
렌더하지 않는다.

순서: 허용 규칙은 ArgoCD sync-wave -3, `default-deny-all`은 -2. 부트스트랩은 `install.yaml` 뒤에 렌더된 차트를
`kubectl apply`(웨이브 없음)로 적용하므로 새 클러스터에서는 정책이 함께 들어간다. 그때 ArgoCD는 이미 떠 있으므로
부트스트랩은 이어서 `default-deny-all`보다 먼저 뜬 파드를 가진 워크로드를 아래 순서로 재시작한 뒤 루트 Application을
적용한다(#737, `scripts/common/deny-restart.sh`의 `restart_predating_deny`). 실패는 부트스트랩 끝에 나열되고 `make up`을
실패시킨다.

## 롤아웃과 재시작 순서

1. 머지 후 ArgoCD가 `beluga-platform`을 동기화하게 둔다. 정상 상태 흐름은 새 연결부터 즉시 적용되므로(repo-server는 fetch마다
   GitHub로 새 연결을 연다) 몇 분 안에 이것부터 확인한다:
   `kubectl -n argocd annotate application beluga-root argocd.argoproj.io/refresh=normal --overwrite` 뒤
   `kubectl -n argocd get applications`로 세 개 모두 새 리비전에서 `Synced`이고 `status.reconciledAt`이 새로운지 본다.
   실패하면 바로 [ArgoCD 없이 복구](#argocd-없이-복구)로 간다.
2. 한 번에 하나씩, 각 롤아웃을 기다리며 재시작한다. 덜 중요한 것부터, GitOps 경로를 마지막에 두어 빠진 기동 흐름을 동기화
   경로가 살아 있을 때 찾는다. 스크립트 형태(`default-deny-all`보다 오래된 파드가 있는 워크로드만 재시작하고, 각 롤아웃을
   기다리며, 첫 실패에서 멈춘다; 다시 돌리면 아무것도 재시작하지 않는다):
   `KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash scripts/gitops/restart-predating-deny.sh argocd`. 아래 refresh는 하지
   않는다. 순서(단일 원천 `scripts/common/deny-restart.sh`, tests/44도 읽는다):
   `deployment/argocd-dex-server`, `deployment/argocd-notifications-controller`,
   `deployment/argocd-applicationset-controller`, `deployment/argocd-server`(뒤에 `https://argocd.<baseDomain>`로 로그인),
   `deployment/argocd-redis`(캐시만 잃음; `secret-init` 증명), `deployment/argocd-repo-server`, 마지막으로
   `statefulset/argocd-application-controller`.
   각각: `kubectl -n argocd rollout restart <워크로드> && kubectl -n argocd rollout status <워크로드> --timeout=180s`, 뒤에
   1단계처럼 refresh.
3. `bash tests/44-argocd-netpol.sh`(`BELUGA_GATEWAY_IP` 설정), 뒤에 `tests/36`, `tests/20`, `tests/22`, `tests/31`.

## 드롭된 흐름 진단

증상은 거부가 아니라 타임아웃이다. Application이 `dial tcp ... i/o timeout`이나 `context deadline exceeded`와 함께
`ComparisonError`를 보이거나(repo-server에서 GitHub, controller에서 repo-server), 동기화 상태가 `Unknown`이거나, 게이트웨이
경유 UI가 504를 돌려주거나, SSO 로그인이 `/auth/callback`에서 실패하거나, 재시작한 파드가 Ready가 되지 않는다(redis
`secret-init`, dex).

1. 먼저 kubeconfig를 격리한다(`AGENTS.md`). 배포 상태 확인:
   `kubectl -n argocd get networkpolicy,ciliumnetworkpolicy --show-labels`.
2. 파드가 도는 노드에서 드롭을 본다:

   ```bash
   NODE="$(kubectl -n argocd get pod -l app.kubernetes.io/name=argocd-repo-server -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace argocd --verdict DROPPED -f
   ```

3. FQDN 경로: `kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium fqdn cache list | grep github`가 배운 주소를
   보여 준다. 비어 있으면 repo-server의 조회가 DNS 프록시를 거치지 않은 것이다.
4. ArgoCD가 아직 동기화할 수 있으면 빠진 허용(증거 포함)을 템플릿과 렌더 테스트에 더해 커밋·푸시하고 ArgoCD가 동기화하게
   둔다. 동기화할 수 없으면 아래 복구를 쓴다. 정책 하나만 `kubectl apply`하면 selfHeal이 되돌린다.

## ArgoCD 없이 복구

ArgoCD가 동기화하지 못하면(repo-server가 fetch 불가, controller가 repo-server나 API에 닿지 못함) revert도 동기화하지 못한다.
`argocd` CLI와 UI도 죽어 있을 수 있으므로 **`argocd app set`으로 자동 동기화를 멈추는 방법은 쓸 수 없다**. 아래는 모두
API 서버에 대한 `kubectl`만 쓰며, 정책은 파드만 선택하므로 이것을 막지 않는다:

```bash
# 1. kubectl로 Application CR의 자동 동기화를 멈춘다. 부모 먼저(아니면 beluga-root의 selfHeal이 자식의
#    syncPolicy를 되살린다). controller가 돌고 있으면 즉시 따른다.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
# 1b. `automated`를 지워도 이미 진행 중인 동기화나 그 재시도는 취소되지 않고, 2단계 뒤에 정책을 다시 적용할 수 있다.
#     대기 중인 operation을 지운다. 경로가 없다는 오류는 진행 중인 것이 없었다는 뜻이다.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/operation"}]' || true
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/operation"}]' || true
# 2. Beluga 정책만 레이블로 지운다(--all 금지: 업스트림 정책까지 지운다).
kubectl -n argocd delete networkpolicy,ciliumnetworkpolicy -l beluga.internal/policy-set=argocd-default-deny
# 3. 업스트림 argocd-*-network-policy 일곱 개만 남았는지 확인한다.
kubectl -n argocd get networkpolicy,ciliumnetworkpolicy
```

`default-deny-all`만 지우는 것으로는 부족하다: 파드를 선택하는 Beluga 정책이 하나라도 남으면 그 파드는 그 방향으로 계속
격리된다(예: `allow-cluster-dns`는 egress로 모든 파드를 선택한다). 레이블이 붙은 전체가 사라져야 egress가 다시 열린다.
재시작은 필요 없다. 1단계를 할 수 없고 ArgoCD의 조정을 즉시 멈춰야 하면 `kubectl -n argocd scale statefulset
argocd-application-controller --replicas=0`이 selfHeal을 포함한 모든 조정을 멈춘다. 수정 뒤 1로 되돌린다.

그다음 git에서 고치고(빠진 허용 추가, 또는 D-NP-ARGO-1 커밋을 `git revert`하고 `argocd`를 `EXTRA_DEFAULT_DENY_BASELINE`에
되돌림) 푸시한 뒤, 자식부터 자동 동기화를 다시 켠다:

```bash
kubectl -n argocd patch application beluga-platform --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd get application beluga-root beluga-platform -o jsonpath='{range .items[*]}{.metadata.name} {.spec.syncPolicy.automated}{"\n"}{end}'
```

(`beluga-root`는 어차피 커밋된 `beluga-platform` Application을 다시 적용하므로, 루트가 동기화되면 syncPolicy도 git 상태로
돌아간다.)

### 업스트림 정책 복원

업스트림 정책 일곱 개가 지워졌다면(예: `delete --all`) 부트스트랩이 설치하는 같은 고정 매니페스트에서, 체크섬을
`configs/upstream-artifacts.sha256`과 대조한 뒤 다시 적용한다:

```bash
URL=https://raw.githubusercontent.com/argoproj/argo-cd/v3.6.4/manifests/install.yaml
curl -fsSL "${URL}" -o /tmp/argocd-install.yaml
grep -F "${URL}" configs/upstream-artifacts.sha256   # 비교: shasum -a 256 /tmp/argocd-install.yaml
python3 -c 'import sys; d=open(sys.argv[1]).read().split("\n---\n"); print("\n---\n".join(x for x in d if "\nkind: NetworkPolicy\n" in "\n"+x+"\n"))' \
  /tmp/argocd-install.yaml | kubectl apply --server-side --force-conflicts -n argocd -f -
```

부트스트랩의 설치 단계를 다시 실행해도(`01-argocd-bootstrap.sh`처럼 검증한 매니페스트 전체를
`kubectl apply --server-side --force-conflicts -n argocd -f`) 복원된다. 이 경우 모든 업스트림 객체를 다시 적용한다.

## 검증

- 정적: `python3 tests/test_argocd_netpol.py`, `python3 scripts/ci/check-k8s-security-baseline.py`,
  `python3 tests/15-k8s-security-baseline-inventory.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`,
  `python3 scripts/ci/check-alerting-pipeline.py`(알림 네트워크 계약: CiliumNetworkPolicy 두 개와 VictoriaMetrics 전용
  메트릭 규칙).
- 라이브, `beluga-platform` 동기화와 위 재시작 뒤: `bash tests/44-argocd-netpol.sh`(정책과 업스트림 세트 존재, deny보다
  새로운 파드와 깨끗한 로그, repo-server의 `git ls-remote`와 GitHub Go fetch, 세 Application refresh가 HEAD에서
  Synced/Healthy, 게이트웨이 경유 UI/API, issuer discovery, `/auth/login` 리다이렉트와 전체 SSO 로그인, 실제 파드의 egress
  프로브, 목록에 없는 파드의 ingress 드롭, VictoriaMetrics argocd 잡 up). 뒤에 `tests/36`(프록시되지 않는
  `argocd-server`에서 `github.com`, `ghcr.io`, `quay.io` Go DNS), `tests/20`과 `tests/22`(게이트웨이 SSO), `tests/31`(알림 시계열).
