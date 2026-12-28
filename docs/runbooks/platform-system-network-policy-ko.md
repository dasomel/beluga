# platform-system 네임스페이스 네트워크 정책

[English](platform-system-network-policy.md) | 한국어

결정: D-NP-PS-1 (`platform-system` 네임스페이스 전체 default-deny에 게이트웨이와 그 인그레스 컨트롤러(etcd는 #757에서 제거), Beluga
Manager, 감사 DB, 내부 CA 훅만 명시 허용), #125 T-011/T-015. 원천:
[`platform-system-network-policy.yaml`](../../gitops/charts/beluga-platform/templates/platform-system-network-policy.yaml).
커버리지 상한의 마지막 네임스페이스다: `scripts/ci/networkpolicy-baseline.yaml`과 `ACCEPTED_BASELINE_NAMESPACES`는
이제 비어 있다.

상태: 정적·렌더 검증 완료(`tests/test_platform_system_netpol.py`, `make validate`). 허용 목록은 변경 전에 라이브
Hubble 흐름과 Cilium conntrack에 대조했다(아래). **deny 상태의 라이브 클러스터에는 아직 적용·검증되지 않았다**:
동기화 뒤 아래 순서로 재시작하고 `tests/46-platform-system-netpol.sh`를 실행한다.

가장 중요한 네임스페이스인 이유: APISIX는 모든 `*.<baseDomain>` 진입점(모든 웹 UI)이자, 공개 issuer를 쓰는 모든
OIDC 클라이언트가 타는 `sso.<baseDomain>` 클러스터 내부 헤어핀이다. 허용이 빠지면 게이트웨이 502/504, 멈춘 로그인,
모든 호스트의 404로 나타난다. `kubectl`은 계속 동작한다(정책은 파드만 선택하고 API 서버, k3s, sshd는 영향이 없다).
그래서 복구는 `kubectl`만으로 한다.

## 소유권과 공존

`platform-system`의 모든 워크로드는 `beluga-platform`이 렌더한다(`apisix-gateway.yaml`, `manager.yaml`, `manager-db.yaml`, `observability.yaml`, `observability-alerting.yaml`, 그리고
`internal-ca-distribution` / `manager-db-migrate` Sync 훅). `beluga-data`는 여기에 워크로드도 정책도 렌더하지 않는다.
DaemonSet도 `hostNetwork` 파드도 없다.

새 정책은 모두 `beluga.internal/policy-set=platform-system-default-deny` 라벨을 단다. 네임스페이스에는 이미 파드 범위
NetworkPolicy 12개와 CiliumNetworkPolicy 1개가 있었고(이후 ADR-0016의 `victoria-logs` 정책이 추가됨), 이들은 그대로, 변경 없이, **라벨 없이** 남는다:
`apisix-admin-restrict`(데이터 플레인 9080/443은 모든 출발지, 관리 9180은 컨트롤러만), `manager-ingress`,
`manager-db-ingress`, `manager-alert-intake-ingress`, `victoria-metrics-ingress`/`-egress`, `grafana-ingress`/`-egress`,
`vmalert-ingress`/`-egress`, `alertmanager-ingress`/`-egress`, CNP `victoria-metrics-entity-egress`. 이들은 deny보다
먼저 있었으므로 라벨 기준 비상 복구는 네임스페이스를 정확히 deny 이전 상태로 되돌린다. 여기서 `delete --all`은 절대
쓰지 않는다: 그 정책들까지 지워진다(그러면 APISIX 관리 API가 클러스터의 모든 파드에 열린다). 변경 전 라이브 확인:
네임스페이스에 다른 정책은 없다(추적되지 않는 것도, 업스트림에서 온 것도 없음).

## 워크로드와 경로

| 파드 (`app=`) | 기동 | 정상 상태 | API |
|---|---|---|---|
| `apisix` (데이터 플레인) | 업스트림 이름의 DNS; 컨트롤러가 밀어 넣기 전까지 빈 메모리 설정으로 기동(API-driven standalone, #757부터 etcd 없음) | 모두에게 9080/443 제공(MetalLB VIP 또는 Kakao NodePort 경유 외부, kubelet 프로브, 클러스터 내부 헤어핀), 컨트롤러에 9180; 모든 ApisixUpstream 대상, 자기 자신 443(`openid-connect` 플러그인의 `https://sso.<baseDomain>` discovery·토큰·JWKS 호출)으로 egress | 아니오 |
| `apisix-ingress-controller` (컨트롤러 + ADC 사이드카) | API watch(CRD, EndpointSlice, lease) | ADC 사이드카가 각 APISIX 파드의 관리 API 9180으로 설정 전체를 푸시(`PUT /apisix/admin/configs`) | 예 |
| `manager-domain-api` | 없음 | `manager-db-rw` 5432, Keycloak 8080(토큰 엔드포인트), Lakekeeper 8181, Trino 8443, Flink REST 8081, 게이트웨이 443(issuer JWKS), API(Application, 라이브 리더), `api.github.com` 443 | 예 |
| `manager-web` (nginx, 정적 SPA) | 없음 | DNS만 | 아니오 |
| `manager-db` (CNPG 인스턴스 파드 + `plugin-barman-cloud` 사이드카; 오퍼레이터의 Job 파드도 같은 `cnpg.io/cluster` 라벨) | API(인스턴스 매니저), ObjectStore | SeaweedFS S3 8333(WAL 아카이브, 베이스 백업), API, 피어 5432/8000 | 예 |
| `victoria-metrics`, `grafana`, `vmalert`, `alertmanager` | 자체 정책으로 이미 양방향 격리(변경 없음) | | VM만(자체 CNP) |
| 훅 `internal-ca-distribution` (wave -1) | API만(cert-manager CA Secret 읽기, ConfigMap 쓰기) | - | 예 |
| 훅 `manager-db-migrate` (wave 5) | `manager-db-rw` 5432만 | - | 아니오 |
| CronJob `cnpg-cert-expiry` (매시, D-ALERT-39) | CNPG `Cluster` 2개 읽기 | VictoriaMetrics 8428 push | 예 |

API 정책이 선택할 수 있도록 `internal-ca-distribution` 훅 파드에 이제 `app: internal-ca-distribution` 라벨이 붙는다.

## 라이브 인벤토리 (2026-12-04, 변경 전)

원천: 네 Cilium 에이전트 모두에서 `--tcp-flags SYN`과 `--protocol udp`로 `hubble observe --namespace platform-system`을
02:52~03:37 UTC 동안 추적(:00과 :30 DAG 실행 포함), 그리고 모든 에이전트의 `cilium-dbg bpf ct list global`(etcd watch,
API informer 같은 장기 연결은 짧은 창에서 새 SYN을 내지 않는다).

| 출발지 | 목적지 | 포트 | 증거 | 담당 정책 |
|---|---|---|---|---|
| world(VIP 경유 호스트 192.168.77.1), host/remote-node(노드 SNAT) | apisix | 443, 9080 | Hubble, conntrack | `apisix-admin-restrict`(변경 없음) |
| 클러스터 내부 헤어핀: trino, airflow, superset, lakekeeper, argocd-server, openmetadata, grafana, manager-domain-api | apisix | 443 | Hubble(trino, lakekeeper), conntrack(전부) | `apisix-admin-restrict`; 호출자의 egress 허용 |
| apisix-ingress-controller | apisix | 9180 | Hubble | `apisix-ingress-controller-egress`, `apisix-admin-restrict` |
| apisix | keycloak, trino, superset, airflow, lakekeeper, seaweedfs 8333/8888, flink-cluster, openmetadata, argocd-server, grafana, manager-web | 업스트림 포트 | Hubble(keycloak, trino, superset, airflow, argocd-server, openmetadata, grafana, manager-web, seaweedfs 8333), conntrack(전부, lakekeeper, flink, seaweedfs 8888 포함) | `apisix-egress` + 각 대상의 ingress |
| apisix-ingress-controller, manager-db, victoria-metrics | API 서버 | 6443 | conntrack | API CNP |
| manager-domain-api | keycloak 8080, manager-db 5432, apisix 443, api.github.com(20.200.245.245) 443 | | Hubble, conntrack | `manager-domain-api-egress`, `manager-domain-api-github-egress` |
| manager-db (barman 사이드카) | seaweedfs | 8333 | Hubble, conntrack | `manager-db-egress` |
| alertmanager | manager-domain-api | 8787 | Hubble | `alertmanager-egress`, `manager-alert-intake-ingress`(변경 없음) |
| vmalert | victoria-metrics / alertmanager | 8428 / 9093 | Hubble | 기존 정책 |
| victoria-metrics | cert-manager 9402, postgres-main 9187, manager-db 9187, opa 8181, argocd 8084, flink 9249, kubelet 10250 | | Hubble, conntrack | `victoria-metrics-egress`, `victoria-metrics-entity-egress`(변경 없음) |
| 모든 파드 | kube-dns | 53 | Hubble(UDP, CoreDNS만) | `allow-cluster-dns` |
| cnpg-system 오퍼레이터 | manager-db | 8000 | Hubble | `manager-db-ingress`(변경 없음) |
| 노드(kubelet 프로브) | apisix 9080, grafana 3000, manager-*, victoria-metrics 8428, vmalert 8880, alertmanager 9093, manager-db 8000 | | Hubble(`reserved:host`) | 정책 대상 아님 |
| manager-domain-api | iam openldap 389, opa 8181, openfga 8081 | | Hubble(iam ingress DROPPED) | 실제 흐름 아님: 다른 세션의 `tests/45` 차단 경로 프로브 |
| iam keycloak, iam 무라벨 파드 | apisix | 443 | Hubble DROPPED(iam egress) | 실제 흐름 아님: `tests/45` 차단 경로 프로브 |

구성에서만 유지(캡처 창에 없음): manager-domain-api에서 Lakekeeper 8181, Trino 8443, Flink 8081, API(요청 시), 두 훅(창
이전에 실행), 기동 시 manager-db에서 API, `openid-connect` discovery 헤어핀(APISIX가 discovery 문서를 캐시). 보이지
않았고 허용하지도 않음: APISIX, etcd, manager-web, 훅에서 인터넷; `api.github.com` 이외에 platform-system 파드에서
인터넷.

다른 네임스페이스에서 `platform-system`을 향하는 egress 허용(`apisix:443` 호출자)과, 다른 곳에서 `platform-system`
파드를 받아들이는 ingress 허용(APISIX에서 업스트림, manager에서 Keycloak·Lakekeeper·Trino·Flink, VictoriaMetrics에서
수집 대상, manager-db에서 SeaweedFS)은 모두 같은 포트의 짝이 여기에 있다. 렌더 테스트가 양방향을 강제하고 모든
ApisixUpstream을 해당 파드로 풀어 확인한다.

## 허용 목록 (신규, 라벨 있음)

| 정책 | 선택 | 허용 |
|---|---|---|
| `allow-cluster-dns` | 모든 파드 | `kube-system` `k8s-app=kube-dns` UDP/TCP 53으로 egress |
| `apisix-egress` | `app=apisix` | `apisix` 443(헤어핀); grafana 3000, manager-domain-api 8787, manager-web 80; `iam` keycloak 8080; `argocd` argocd-server 8080; `orchestration` airflow 8080; `analytics` trino 8443, superset 8088; `lakehouse` lakekeeper 8181; `storage` seaweedfs 8333/8888; `streaming` flink-cluster 8081; `governance` openmetadata 8585 |
| `apisix-ingress-controller-egress` | `app=apisix-ingress-controller` | `app=apisix` 9180 |
| `manager-domain-api-egress` | `app=manager-domain-api` | manager-db 5432; `apisix` 443; `streaming` flink-cluster 8081; 카탈로그 리더, 쿼리 이력, 품질 리더 중 하나가 켜지면 `iam` keycloak 8080; 카탈로그 리더: `lakehouse` lakekeeper 8181; 이력 또는 품질 리더: `analytics` trino 8443 |
| `manager-db-egress` | `cnpg.io/cluster=manager-db` | 피어 5432/8000; 백업이 켜지면 `storage` seaweedfs 8333 |
| `manager-db-migrate-egress` | `app=manager-db-migrate` | manager-db 5432 |
| `cnpg-cert-expiry-egress` | `app=cnpg-cert-expiry` | `app=victoria-metrics` 8428 |
| `platform-system-kube-apiserver-egress` (CNP) | `app in (apisix-ingress-controller, cnpg-cert-expiry, internal-ca-distribution, manager-domain-api)` | `kube-apiserver` 엔티티 6443/443 |
| `manager-db-kube-apiserver-egress` (CNP) | `cnpg.io/cluster=manager-db` | `kube-apiserver` 엔티티 6443/443 |
| `manager-domain-api-github-egress` (CNP) | `app=manager-domain-api` | Cilium DNS 프록시 경유 DNS; `api.github.com` 443(toFQDNs) |
| `default-deny-all` | 모든 파드 | 없음(Ingress + Egress) |

의도적으로 허용하지 않음: APISIX, manager-web, `manager-db-migrate`, 관측성 파드(VictoriaMetrics 자체 CNP 제외)의
API 사용; manager의 `api.github.com`을 제외한 모든 인터넷 egress. 데이터 플레인 포트는 모든
출발지에 열린 채 둔다: NetworkPolicy는 `ipBlock` 없이 world/host 식별자를 지정할 수 없기 때문이다. 클러스터 내부
호출자는 각자 네임스페이스의 egress 허용 목록이 제한한다(다른 모든 Beluga 네임스페이스는 egress 격리 상태).
`platformSystem.ciliumPolicies=false`는 라벨 세트 전체를 뺀다(비 Cilium 클러스터).

순서: 허용은 sync-wave -3, `default-deny-all`은 -2; ObjectStore(-2), CNPG Cluster와 `internal-ca-distribution`(-1),
Deployment(0), `manager-db-migrate`(5)는 둘 다 지난 뒤에 온다.

잔여 위험: deny 이전에 시작한 파드는 이미 맺은 연결을 유지한다(Cilium conntrack): API informer,
게이트웨이의 업스트림 keep-alive. 그래서 deny는 각 파드가 그 아래에서 재시작해야만 증명된다. `openid-connect`
discovery 헤어핀은 APISIX에 캐시된 discovery 문서가 없을 때만 돈다(재시작 뒤 아래 9단계가 증명). NetworkPolicy는
호스트 이름으로 좁힐 수 없으므로 APISIX는 자기 443으로, manager는 게이트웨이를 통해 모든 라우트에 닿는다. 각 라우트는
자체 인증 뒤에 있다.

## 롤아웃과 재시작 순서

`beluga-platform`이 정책을 동기화한 뒤, 덜 중요한 것부터 하나씩, 게이트웨이는 마지막에 재시작하고 각 롤아웃을
기다린다(`kubectl -n platform-system rollout status <workload> --timeout=300s`):

1. `kubectl -n platform-system rollout restart deployment/manager-web`
2. `kubectl -n platform-system rollout restart deployment/manager-domain-api`
3. `kubectl -n platform-system rollout restart deployment/grafana` (Recreate: 짧은 Grafana 중단)
4. `kubectl -n platform-system rollout restart deployment/alertmanager`
5. `kubectl -n platform-system rollout restart deployment/vmalert`
6. `kubectl -n platform-system rollout restart statefulset/victoria-metrics`
7. `kubectl -n platform-system rollout restart deployment/victoria-logs`
8. 감사 DB(짧은 manager-db 중단; CNPG가 같은 PVC로 파드를 재생성):
   `kubectl -n platform-system delete pod "$(kubectl -n platform-system get cluster manager-db -o jsonpath='{.status.currentPrimary}')"`,
   그다음 `kubectl -n platform-system wait --for=condition=Ready cluster/manager-db --timeout=600s`.
9. `kubectl -n platform-system rollout restart deployment/apisix-ingress-controller`
10. 마지막으로 `kubectl -n platform-system rollout restart deployment/apisix`. 새 데이터 플레인 파드는 빈 설정으로
   뜨고, `apisix-admin` EndpointSlice에 나타나는 즉시(늦어도 `sync_period` 1분 안에) 컨트롤러가 설정 전체를 밀어
   넣으므로 잠깐 404가 날 수 있다. 이 재시작이 deny 아래의 컨트롤러→관리 API 푸시와 discovery 헤어핀도 증명한다.

두 훅은 `beluga-platform`의 다음 동기화 때 다시 실행된다(Sync 훅). `tests/46`은 deny 이후에 생성된 실행을 요구한다.

## 차단된 흐름 진단

증상은 거부가 아니라 타임아웃이다:

- 게이트웨이: 모든 호스트가 404(재시작한 APISIX 파드가 아직 설정을 받지 못함: 컨트롤러가 관리 API나 API 서버를 잃음), 또는 한 호스트가
  502/504(APISIX가 그 업스트림에 닿지 못함).
- SSO: `openid-connect` 라우트(카탈로그 UI, filer, flink)가 500이거나 리다이렉트 전에 멈춤(`sso.<baseDomain>`
  discovery 헤어핀). 앱 OIDC 클라이언트는 각자 네임스페이스가 다룬다.
- Manager: `/api/v1/*`가 503(게이트웨이 경유 JWKS, 감사 DB, 업스트림), SSO 변경 소스 실패(GitHub), 적용 상태 알 수
  없음(API).
- 감사 DB: Cluster가 Ready가 아님(API) 또는 `ContinuousArchiving`이 False(SeaweedFS S3).

1. 먼저 kubeconfig를 격리하고(`AGENTS.md`) 배포 상태를 확인한다:
   `kubectl -n platform-system get networkpolicy,ciliumnetworkpolicy --show-labels`.
2. 파드가 도는 노드에서 차단을 본다:

   ```bash
   NODE="$(kubectl -n platform-system get pod -l app=apisix -o jsonpath='{.items[0].spec.nodeName}')"
   AGENT="$(kubectl -n kube-system get pod -l k8s-app=cilium --field-selector "spec.nodeName=${NODE}" -o name)"
   kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- hubble observe --namespace platform-system --verdict DROPPED -f
   ```

3. FQDN 경로: `kubectl -n kube-system exec "${AGENT}" -c cilium-agent -- cilium-dbg fqdn cache list | grep github`가
   학습된 `api.github.com` 주소를 보여 준다.
4. 빠진 허용을 (증거와 함께) 템플릿과 렌더 테스트에 추가해 앞으로 고치고, 커밋·푸시 후 ArgoCD 동기화를 기다린다.
   정책의 `kubectl apply`/`delete`는 selfHeal이 되돌린다.

## 게이트웨이·SSO 없이 복구 (비상 복구)

게이트웨이나 로그인이 깨졌고 수정 배포를 기다릴 수 없을 때 쓴다. `kubectl`과 격리 kubeconfig만 필요하다. ArgoCD UI는
바로 이 게이트웨이 뒤에 있으므로 필요 없다.

```bash
# 1. Application CR의 자동 동기화를 부모부터 멈춘다(그러지 않으면 beluga-root의 selfHeal이 자식의 syncPolicy를
#    되살린다). 실행 중인 컨트롤러는 즉시 따른다.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/spec/syncPolicy/automated"}]'
# 1b. `automated`를 지워도 이미 진행 중인 동기화와 재시도는 취소되지 않아 2단계 뒤에 정책을 다시 적용할 수 있다.
#     대기 중인 operation을 지운다. 경로가 없다는 오류는 진행 중인 것이 없었다는 뜻이다.
kubectl -n argocd patch application beluga-root --type json -p '[{"op":"remove","path":"/operation"}]' || true
kubectl -n argocd patch application beluga-platform --type json -p '[{"op":"remove","path":"/operation"}]' || true
# 2. 새 정책 세트만 라벨로 정확히 지운다(--all 금지: 기존 파드 범위 정책은 남아야 한다).
kubectl -n platform-system delete networkpolicy,ciliumnetworkpolicy -l beluga.internal/policy-set=platform-system-default-deny
# 3. 라벨 없는 NetworkPolicy 13개와 victoria-metrics-entity-egress만 남았는지 확인한다.
kubectl -n platform-system get networkpolicy,ciliumnetworkpolicy
```

`default-deny-all`만 지우는 것으로는 부족하다: 파드를 선택하는 라벨 정책이 하나라도 남으면 그 방향으로 파드가 격리된
채다(`allow-cluster-dns`는 egress로 모든 파드를 선택). 라벨 세트 전체가 사라져야 deny 이전 상태로 돌아간다. 새 연결에는
재시작이 필요 없다. 그래도 게이트웨이가 모든 호스트에 404면 `deployment/apisix-ingress-controller`를 재시작해 전체 푸시를 강제한다. 1단계가 효과가 없으면
(ArgoCD가 계속 다시 적용하면) `kubectl -n argocd scale statefulset argocd-application-controller --replicas=0`으로
selfHeal을 포함한 모든 조정을 멈춘다. 수정 뒤 1로 되돌린다.

그다음 앞으로 고치거나(또는 커밋을 되돌리고 같은 revert에서 `platform-system`을 `networkpolicy-baseline.yaml`과
`ACCEPTED_BASELINE_NAMESPACES`에 다시 넣고) 푸시한 뒤, 자식부터 자동 동기화를 다시 켠다:

```bash
kubectl -n argocd patch application beluga-platform --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd patch application beluga-root --type merge -p '{"spec":{"syncPolicy":{"automated":{"prune":true,"selfHeal":true}}}}'
kubectl -n argocd get application beluga-root beluga-platform -o jsonpath='{range .items[*]}{.metadata.name} {.spec.syncPolicy.automated}{"\n"}{end}'
```

(`beluga-root`는 커밋된 `beluga-platform` Application을 어차피 다시 적용하므로, 루트가 동기화되면 syncPolicy는 git
상태로 돌아간다.)

## 검증

순서: 정적 먼저, 동기화와 재시작 뒤 라이브, 그다음 종단 간.

- 정적: `python3 tests/test_platform_system_netpol.py`, `python3 scripts/ci/check-networkpolicy-coverage.py`
  (baseline 비어 있음), `python3 scripts/ci/check-alerting-pipeline.py`(platform-system CNP 세 개 고정),
  `python3 scripts/ci/check-k8s-security-baseline.py`, `make validate`.
- 라이브, `beluga-platform` 동기화 뒤:
  1. 위 순서로 재시작하고, 훅 Job이 deny보다 오래됐으면 `beluga-platform`을 한 번 더 동기화한다.
  2. `BELUGA_GATEWAY_IP=192.168.77.200 bash tests/46-platform-system-netpol.sh`(Vagrant): 라벨 세트와 기존 정책
     세트 외에는 없음, 모든 파드와 두 훅이 deny보다 새롭고 로그가 깨끗함, manager-db Ready 및 아카이빙, 모든 게이트웨이
     호스트가 APISIX를 통해 응답(502/503/504 없음, HTTP 301), `openid-connect` 라우트가 issuer로 리다이렉트,
     discovery/JWKS, manager 헬스 API, 실제 APISIX·manager·manager-db 파드의 egress(허용과 차단), 컨트롤러와 훅의
     라벨 대역 파드, DNS로만 제한된 무라벨 파드, 데이터 플레인으로만 제한된 `default`발 ingress, VictoriaMetrics의
     grafana/manager-db 수집 up.
     "깨끗한 로그"(`scripts/common/log-scan.sh`, #125): 네트워크 실패 줄은 Ready 전후와 무관하게 모두 실패한다.
     예외는 헬퍼의 검토된 콜드 스타트 허용 목록뿐이며, 현재는 VictoriaMetrics 수집 타임아웃 하나다: 그 컨테이너의
     `startedAt` + `BELUGA_LOG_READY_GRACE_SECONDS`(기본 120, 최대 600) 이전이면 건수와 최대 세 개의 샘플을 붙인
     `WARN`이고, 그 이후이거나 재시작·준비 상태 플랩·Ready가 아닌 파드에서는 실패한다. 이 경고만 지우려고 파드를
     재시작하지 않는다. 허용 목록 패턴만 낮추는 이유는 #690이다: Grafana의 일회성 플러그인 키 조회(grafana.com)가
     빠진 허용 때문에 매 기동마다 Ready 전에 타임아웃났고, 프로브는 선언된 경로만 시험하므로 선언되지 않은 경로는
     로그가 유일한 탐지 수단이다. 허용 목록 항목 추가에는 검토와 증거(실제 로그 줄, 콜드 스타트일 수밖에 없는
     이유)가 필요하다.
  3. 종단 간: `tests/08`, `tests/12`, `tests/20`, `tests/22`(게이트웨이, 라우트, SSO, 연합 로그인), `tests/23`-`25`와
     `tests/30`(manager, 감사 DB, GitHub 소스, Lakekeeper), `tests/31`(알림 파이프라인과 Watchdog 수신), `tests/45`
     (게이트웨이 경유 iam); 그다음 게이트웨이를 통한 ArgoCD, Airflow, Superset, Grafana, manager 브라우저 로그인.
