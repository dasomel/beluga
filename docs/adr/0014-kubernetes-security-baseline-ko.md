# ADR-0014: Kubernetes 보안 기준선: 네임스페이스별 정책, Cilium CRD, 단계적 적용

[English](0014-kubernetes-security-baseline.md) | 한국어

- 상태: Proposed(#125 Change Package가 아직 `Draft`; 아래 결정은 이미 `main`에 적용되어 있고 소유자 수용을
  기다린다)
- 날짜: 2026-12-04
- 소유자: dasomel(#125 Change Package 소유자)
- Change Package: [`docs/change/125-k8s-security-baseline/`](../change/125-k8s-security-baseline/CHANGE.md)
  (`T-031`). 이 ADR이 채택하는 OpenForge의 ADR-0014(포트폴리오 기준선 표준)와 혼동하지 않는다.

## 맥락

Issue #125는 OpenForge Kubernetes Zero Trust 기준선을 `production` 프로파일로 채택한다. Change Package
(`CHANGE.md` "ADR threshold result")는 이 변경이 보안 경계를 넘고 이식성을 깎는 Cilium 전용 정책 CRD를 들여오므로
ADR을 요구한다. 기록할 선택은 두 가지다: 네임스페이스별 `NetworkPolicy`와 클러스터 전체 `CiliumClusterwideNetworkPolicy`
하나 중 무엇을 쓰는가, 그리고 ArgoCD `selfHeal` 아래에서 default-deny를 어떤 순서로 적용하는가.

#125 이전에 이미 정해진 제약: k3s는 `--disable-network-policy`로, kube-proxy 없이 돌아가므로 Cilium 1.20
(`kubeProxyReplacement=true`)이 유일한 정책 집행자이며 이미 필수 의존성이다(`T-003`, 라이브 확인
[`evidence-2026-12-04-live-sweep.md`](../change/125-k8s-security-baseline/evidence-2026-12-04-live-sweep.md)).
`beluga-platform`과 `beluga-data`는 self-heal하므로 수동 정책 변경은 되돌려진다. `storage`와 `governance`에는 이미
DNS 허용이 붙은 네임스페이스 전체 default-deny가 있었다.

이후 구현 PR이 나머지 아홉 네임스페이스에 PR 하나당 하나씩 default-deny를 적용하고 각각 라이브로 검증했다:
`orchestration` #560, `analytics` #565, `database` #569, `streaming` #574/#576, `cert-manager` #580, `argocd` #583,
`iam` #585, `platform-system` #588(`lakehouse`는 그 전, #212/#215). 아래 결정은 그 PR들이 한 일이다. 이 ADR은 그
코드에 없는 결정을 더하지 않는다.

## 선택지

- **(A) 클러스터 전체 `CiliumClusterwideNetworkPolicy` 기준선 하나.** 객체 수는 적지만 모든 규칙이 Cilium CRD가 되고,
  `make validate`의 이식 가능한 검사(G7)가 보지 못하며, 객체 하나의 변경이 모든 네임스페이스에 동시에 영향을 준다.
- **(B) 네임스페이스별 이식 가능한 `NetworkPolicy`, Cilium CRD는 필요한 곳에만(선택).** `storage`/`governance`가 이미
  쓰던 패턴. 객체가 많지만 네임스페이스마다 따로 리뷰·배포·롤백되고, G7이 정적으로 검사한다.
- **단계 (S1) 클러스터 전체 `policyAuditMode`.** 집행 전에 default-deny를 관찰할 수 있지만, 그 기간 동안 이미 집행 중인
  `apisix-admin-restrict`와 `seaweedfs-data-plane-restrict`가 꺼지고(`tests/08`, `tests/09` 실패), 엔드포인트별 audit은
  GitOps로 선언할 수 없다.
- **단계 (S2) 네임스페이스별 허용 먼저(선택).** 네임스페이스의 실제 흐름을 인벤토리하고, 허용을 내보내고, 그다음
  deny, 그다음 필수·차단 흐름을 라이브로 검증한다.

## 결정

### D-K8SSEC-1: 이식 가능한 NetworkPolicy로 네임스페이스별 default-deny

Beluga 워크로드가 도는 모든 네임스페이스(`analytics`, `argocd`, `cert-manager`, `database`, `governance`, `iam`,
`lakehouse`, `orchestration`, `platform-system`, `storage`, `streaming`)에 Ingress·Egress 네임스페이스 전체
`default-deny-all` `NetworkPolicy`와 DNS 허용, 명시 허용이 있다. 파드 트래픽에는 `CiliumClusterwideNetworkPolicy`를
쓰지 않는다. G7(`check-networkpolicy-coverage.py`)은 두 방향이 모두 없는 워크로드 네임스페이스에 실패하며, 기준선
상한은 비어 있다.
비용: 네임스페이스마다 객체 십여 개. 탈출구: 네임스페이스 PR을 단독으로 되돌린다.

### D-K8SSEC-2: NetworkPolicy로 표현할 수 없는 것에만 Cilium CRD

`CiliumNetworkPolicy`는 다음에만 쓴다:

- Kubernetes API(`toEntities: [kube-apiserver]`), API를 부르는 파드;
- API 서버가 시작하는 어드미션 호출(`fromEntities: [kube-apiserver, host, remote-node]`, cert-manager 웹훅, D-NP-CM-1);
- 이름이 정해진 외부 호스트(DNS 프록시 규칙이 붙은 `toFQDNs`): Superset과 clickstream-gen의 패키지 인덱스,
  `argocd-repo-server`의 `github.com`, manager의 `api.github.com` 등. 이들에는 `ipBlock`이나 `world` 규칙을 쓰지 않는다
  (D-ALERT-14).

게이트웨이 헤어핀(클러스터 안에서 `sso.<baseDomain>`)은 VIP에 대한 `ipBlock`이 아니라 `platform-system`
`app=apisix` 파드를 선택해 허용한다(#212/#215).
비용: 이 규칙들은 Cilium 전용이라 다른 CNI로 옮겨지지 않는다. Cilium은 이미 kube-proxy 대체에 필요하므로 새
의존성은 없다. 대부분 차트 스위치 뒤에 있으며(예: `certManager.ciliumEntityPolicies`, `argocd.ciliumPolicies`,
`platformSystem.ciliumPolicies`), 알림 네트워크 계약(`scripts/ci/check-alerting-pipeline.py`)이 이를 고정한다.

### D-K8SSEC-3: 허용 먼저, 그다음 deny, 한 번에 한 네임스페이스

네임스페이스마다: 흐름을 인벤토리하고(저장소와 라이브 Hubble, D-NP-STREAM-API-1 장애 이후로는 각 워크로드의 시작
경로 포함), 같은 PR에서 허용과 `default-deny-all`을 내보내고(#560 이후의 #125 PR에서는 허용을 ArgoCD sync-wave -3에, deny를 -2에;
그 전의 `lakehouse` 정책 #212/#215에는 sync-wave가 없다), 오래 사는 파드를 deny 아래에서
재시작하고, 네임스페이스의 라이브 테스트(`tests/16`, `tests/39`-`tests/46`)를 돌린다. 영향 범위 순서로, 게이트웨이
(`platform-system`)는 마지막. 클러스터 전체 `policyAuditMode`는 쓰지 않는다.
비용: 네임스페이스마다 PR 하나와 라이브 검증 한 번. 탈출구: 네임스페이스 PR의 `git revert`.

### D-K8SSEC-4: 복구 경로가 그 네임스페이스에 달린 곳은 라벨 범위 break-glass

`argocd`, `iam`, `platform-system`에서 Beluga가 더한 정책은 `beluga.internal/policy-set=<namespace>-default-deny`
라벨을 단다. break-glass는 `kubectl`로 Application CR을 패치해 자동 동기화를 멈추고(ArgoCD UI, SSO, 게이트웨이가 고장의
원인일 수 있다) 그 라벨로만 삭제하므로, 업스트림 정책이나 기존 파드 단위 정책은 남는다(`CHANGE.md` "Rollback by
enforcement type", 네임스페이스별 런북).

## 여기서 정하지 않은 것

- Pod Security `enforce`: 라벨은 `audit`/`warn`뿐이다(`T-010` 1단계). 언제 enforce할지는 열려 있다.
- `make validate`의 `--strict` 게이트(`T-020`)와 SeaweedFS root init(`SE-009`).
- Cilium Host Firewall: `CHANGE.md`는 audit 모드의 호스트 `CiliumClusterwideNetworkPolicy`를 계획한다(`T-018`).
  구현되지 않았고, 이 ADR은 이를 정하지 않는다.

## 결과

- 새 워크로드 네임스페이스는 허용이 붙은 default-deny가 생길 때까지 `make validate`에 실패한다.
- 새 외부 호스트나 API 호출자에는 `CiliumNetworkPolicy`와 알림 네트워크 계약 리뷰가 필요하다.
- 라이브 테스트 `tests/39`-`tests/46`이 네임스페이스별 흐름의 회귀 검사이며 `make test`에서 돈다.

## 참고

- [`CHANGE.md`](../change/125-k8s-security-baseline/CHANGE.md), [`TASKS.md`](../change/125-k8s-security-baseline/TASKS.md)
- [`docs/security-exceptions-ko.md`](../security-exceptions-ko.md), [`docs/security-gates-ko.md`](../security-gates-ko.md)(G6, G7)
- 런북: `docs/runbooks/*-network-policy-ko.md`
- dasomel/openforge#77, OpenForge `docs/kubernetes-zero-trust-security-baseline.md`
