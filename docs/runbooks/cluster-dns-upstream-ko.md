# 클러스터 DNS 상류: CoreDNS를 VMware NAT DNS에서 떼기

[English](cluster-dns-upstream.md) | 한국어

결정 D-POD-DNS-1, D-POD-DNS-2, D-POD-DNS-3 (2026-12-02). Vagrant 프로바이더에 적용된다.
Kakao와 Colima는 `K3S_POD_UPSTREAM_DNS`를 지정하지 않는 한 바뀌지 않는다.

후속 결정 D-DNS-HA-1 및 D-CP-SOFT-1 (#548, 2026-12-03)은 Vagrant/Colima k3s에 CoreDNS 복제본
최소값과 컨트롤 플레인 soft 스케줄링 선호도를 추가한다. kubeconfig 서버 호스트가 `MASTER_IP`와
같으면 자동 실행하고, 그 외 프로바이더는 `COREDNS_HA_ENABLE=1` 명시가 필요하다. Kakao는 이
옵트인을 설정하지 않는다. Colima는 런북에서 설정하며 kubeconfig가 VM IP를 직접 가리키는 경우에도
옵트인이 필요하다. 루프백 터널은 Kakao와 마찬가지로 기본 건너뛴다.

## 증상

- ArgoCD Application이 `ComparisonError`를 보인다:
  `lookup github.com on 10.43.0.10:53: no such host`. GitOps 동기화가 모두 멈춘다.
- glibc를 쓰는 프로그램(노드나 파드의 `curl`, `git`, `nslookup`)은 같은 이름을 해석한다.
  Go 프로그램(ArgoCD, helm, 컨트롤러)만 실패한다.

**먼저 볼 것:** 노드에서 상류 DNS를 EDNS 켜고/끄고 질의한다.

```bash
dig github.com @<상류>            # EDNS 켬 (dig 기본값, Go와 같음)
dig +noedns github.com @<상류>    # EDNS 끔 (glibc와 같음)
```

첫 응답의 ANSWER 섹션에 `. 5 CLASS1232 OPT ...`가 있고(dig가 "malformed message packet" 경고를
낼 수도 있다) 두 번째는 A 레코드를 돌려주면 그 상류가 EDNS를 깨뜨린다. VMware Fusion NAT DNS
프록시(`192.168.219.2`, vmnet-natd)가 그렇다. 2026-12-02에 vmnet-natd 재시작이나 호스트 DNS(Tailscale)
변경으로는 고쳐지지 않았다.

## 원인 (2026-12-01 15:14Z ~ 2026-12-02 약 14:00Z, 약 23시간)

1. k3s CoreDNS는 외부 이름을 `forward . /etc/resolv.conf`로 넘긴다. CoreDNS 파드의 이 파일은
   kubelet의 `resolvConf`에서 오며, k3s는 그것을 노드에서 가져온다. Vagrant 워커에서는
   `/run/systemd/resolve/resolv.conf`이고 그 서버 목록에 VMware NAT DNS가 들어 있다. 실행 중이던
   CoreDNS 파드(worker-2, 2026-11-27 생성)에는 `nameserver 192.168.219.2`뿐이었다.
2. 2026-12-01까지는 부트스트랩의 `10-dnsmasq.sh`가 그 Corefile 줄을 `forward . 8.8.8.8 8.8.4.4`로
   바꿔 두었다. 그 ConfigMap은 k3s 소유이고, k3s는 서버가 시작할 때마다 CoreDNS 매니페스트를 다시
   적용한다(deploy 컨트롤러, 시작 시 강제). D-NODE-RES-1 때문에 master-1의 k3s를 재시작하면서
   2026-12-01T15:10:55Z에 그렇게 됐고(`managedFields`: `deploy@master-1`), Corefile이 `/etc/resolv.conf`로
   돌아가 15:14Z부터 Go 조회가 실패했다.
3. 라이브 핫픽스 2026-12-02 13:59Z: Corefile을 `forward . 192.168.77.10 /etc/resolv.conf { policy sequential }`로
   고쳤다. 부트스트랩 수정과 마찬가지로 다음 k3s 서버 시작 때 사라진다.

## 수정

**D-POD-DNS-1, kubelet `resolv-conf` (선택).** `scripts/cluster/k3s-pod-dns.sh`가
`/etc/beluga/k3s-resolv.conf`(`nameserver` 줄만)와 k3s 드롭인
`/etc/rancher/k3s/config.yaml.d/40-beluga-pod-dns.yaml`(`resolv-conf: /etc/beluga/k3s-resolv.conf`)을 쓴다.
`resolv-conf`는 k3s agent·server 옵션(`--resolv-conf`, `K3S_RESOLV_CONF`)이며, k3s v1.36.6+k3s1은 이를
kubelet의 `resolvConf`로 넘기고 자체 감지(`locateOrGenerateResolvConf`)를 건너뛴다.
Vagrant 상류: `${MASTER_IP} 8.8.8.8 1.1.1.1`. master-1 dnsmasq(8.8.8.8/8.8.4.4로 전달)와 운영 주체가 다른
공개 리졸버 둘이며, dnsmasq가 이미 상류에 닿는 것과 같은 VM NAT 경로로 닿는다. CoreDNS `forward`는
질의를 셋에 나눠 보내고 헬스체크에 실패한 서버는 쓰지 않으므로 master-1이 단일 장애점이 되지 않는다.
같은 파일이 모든 hostNetwork 파드(Cilium, MetalLB, 둘 다 Go)와 `dnsPolicy: Default` 파드에도 쓰인다.
CoreDNS만 고치는 방법은 이들을 NAT DNS에 남긴다.

- 부트스트랩: `02-k8s-init.sh`가 k3s 설치 전에 헬퍼를 실행하므로 CoreDNS가 처음부터 이 파일로 뜬다.
- 게이트: `K3S_POD_UPSTREAM_DNS`(`configs/cluster.env`, 주석). `auto`(기본)는 Vagrant 노드
  (`BELUGA_SRC=/vagrant`이고 동기화된 Vagrantfile이 있음)에서만 동작한다. Kakao는
  `BELUGA_SRC=/opt/beluga`로 돌아 VPC DNS를 유지하고, Colima는 k3s 감지를 유지한다. `off`는 끄고,
  주소 1-3개 목록은 어느 프로바이더에서든 강제한다.
- k3s 재시작·업그레이드에도 남는다: 설정 파일은 k3s가 관리하지 않는다.

**D-POD-DNS-2, Corefile은 k3s 관리 상태로 둔다.** 드롭인이 있으면 `10-dnsmasq.sh`가 Corefile을 고치지
않는다(Kakao·Colima는 기존 수정 유지). `coredns-custom`의 `local.beluga.internal` 서버 블록
(`beluga.server`)은 그대로다.

**D-POD-DNS-3, 회귀 테스트.** `tests/36-cluster-dns-upstream.sh`(라이브, `tests/run-all.sh` 포함)가
argocd-server 안에서 github.com, ghcr.io, quay.io(`DNS_PROBE_HOSTS`로 바꾼다)에 Go 프로그램(`GODEBUG=netdns=go+1`의
`git lfs locks`)을 실행한다. argocd-server는 ArgoCD 이미지 파드 중 argocd default-deny(D-NP-ARGO-1)가 repo-server 앞에 둔
Cilium DNS 프록시를 거치지 않는 파드다(프록시는 응답을 다시 패킹해 비정상 응답을 가릴 수 있다). CoreDNS를 거치는 EDNS 포함
Go 조회이며 해석에 성공해야 한다(deny 아래 서버는 인터넷 egress가 없어 `dial tcp <ip>:443: i/o timeout`도 해석 성공이고,
그 밖에서는 HTTP 응답이 그렇다). `no such host`나 `server misbehaving`이면 실패다. Vagrant 레퍼런스 클러스터에서는
모든 노드의 kubelet `resolvConf`가 Beluga 파일이고 Corefile이 k3s의 `forward . /etc/resolv.conf`인지도
요구한다. 오프라인 `tests/test_pod_dns_upstream.py`(`make validate` 포함)가 헬퍼, 게이트, 부트스트랩
순서, 적용 스크립트의 거부 동작을 검사한다.

> **라이브 Vagrant 클러스터에서는 `apply-pod-dns.sh --apply`를 실행하기 전까지 `tests/36`(따라서
> `make test` / `tests/run-all.sh`)이 의도대로 실패한다:** kubelet이 아직 k3s가 감지한 resolv.conf를 쓰고
> Corefile에 2026-12-02 손수정이 남아 있기 때문이다. 그동안 첫 단계의 Go 조회는 그 핫픽스 덕분에 통과한다.

### 기각한 대안

- **`coredns-custom` `*.override`에 별도 `forward .`** (k3s 문서: `*.override`는 `.:53` 블록에 import,
  `*.server`는 별도 블록). CoreDNS 1.14.7은 한 블록의 두 번째 `forward`를 받아 체인으로 잇기 때문에
  k3s 줄 앞에 둔 override가 이긴다. 기각 이유: CoreDNS만 고친다(Cilium, MetalLB, `dnsPolicy: Default`
  파드는 NAT DNS 그대로), k3s 문서가 설명하지 않는 forward 체인 동작에 기댄다(문서 예시는 하위 존 하나만
  넘긴다), k3s의 `forward . /etc/resolv.conf`가 NAT DNS 폴백으로 남는다.
- **`coredns` ConfigMap 직접 수정**(기존 부트스트랩 수정, 핫픽스): k3s 서버가 시작할 때마다 되돌려지며
  이번 사고의 원인이다.
- **k3s CoreDNS 비활성화(`--disable=coredns`) 후 자체 배포:** k3s가 유지·업그레이드하는 구성요소를
  떠안지만 kubelet 파일보다 나은 점이 없다.
- **노드 systemd-resolved DNS 변경:** VM의 모든 호스트 DNS가 바뀐다. kubelet 파일은 변경을 파드로 한정한다.

## 라이브 절차 (기존 클러스터, 노드 접근 권한이 있는 운영자)

### Pod DNS 상류 절차 (D-POD-DNS-1/2/3)

```bash
cd <저장소 루트>   # Vagrant: Vagrantfile이 있는 디렉터리
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-pod-dns.sh           # 계획 + EDNS 사전 점검(읽기 전용)
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-pod-dns.sh --apply   # 노드 변경
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-pod-dns.sh --verify  # 읽기 전용 최종 상태 점검
```

`--apply` 순서:

1. 사전 점검(계획 모드에서도): 모든 노드에서 모든 상류에 `dig +edns=0 github.com @<상류>`가 A 레코드를
   돌려주고 answer에 OPT 레코드가 없어야 한다. 하나라도 실패하면 아무것도 바꾸기 전에 멈춘다.
   2026-12-02 실측(계획 모드): 192.168.77.10, 8.8.8.8, 1.1.1.1이 네 노드 모두에서 통과했고,
   `K3S_POD_UPSTREAM_DNS="192.168.219.2 8.8.8.8"`은 거부됐다(`BAD 192.168.219.2 ... CLASS1232 OPT`).
2. 워커를 하나씩: 두 파일을 쓰고 `systemctl restart k3s-agent`, kubelet `configz`가
   `resolvConf: /etc/beluga/k3s-resolv.conf`를 보일 때까지 기다린다.
3. CoreDNS를 다시 만든다. `forward . /etc/resolv.conf`를 읽게 될 파드가 더는 NAT DNS를 갖지 않게 한다.
4. master-1: 2와 같되 `k3s`. 이 k3s 서버 시작이 CoreDNS 매니페스트를 다시 적용해 핫픽스를 없앤다
   (Corefile이 `forward . /etc/resolv.conf`로 돌아감). 그 뒤에도 Corefile이 손으로 고친 상태면 스크립트가
   `coredns` Addon의 checksum을 비우고 master-1의 `/var/lib/rancher/k3s/server/manifests/coredns.yaml`을
   touch해 15초 안에 k3s가 다시 적용하게 한다(deploy 컨트롤러는 mtime이 바뀐 파일만 checksum을 비교한다).
5. CoreDNS를 한 번 더 다시 만들어 어느 노드에 뜨든 resolv.conf가 Beluga 파일이 되게 한다.
6. 검증: 모든 노드의 kubelet `resolvConf`, k3s 관리 Corefile, CoreDNS 파드 샌드박스 `resolv.conf`
   (`/var/lib/rancher/k3s/agent/containerd/io.containerd.grpc.v1.cri/sandboxes/<id>/resolv.conf`)가 상류
   목록과 같음, 모든 노드에서 `dig +edns=0 github.com @10.43.0.10`, 마지막으로 `tests/36`.

**예상 영향:** k3s 유닛은 `KillMode=process`라 재시작해도 컨테이너는 계속 돈다. master-1 재시작 중
API 서버가 약 30-60초 멈춘다(ArgoCD와 컨트롤러는 재시도). CoreDNS 롤아웃 두 번(레플리카 1개)마다
클러스터 DNS가 몇 초 끊길 수 있다.

**노드별 롤백:** `sudo bash /vagrant/scripts/cluster/k3s-pod-dns.sh --remove`, `k3s-agent`(워커) 또는
`k3s`(master) 재시작, 그다음 `kubectl -n kube-system rollout restart deployment coredns`.
드롭인이 없으면 워커는 NAT DNS로 돌아가므로, Corefile 핫픽스는 임시 조치로만 다시 쓴다(다음 k3s 서버
시작 때 사라진다).

`NODE_EXEC`(기본 `vagrant ssh`)와 `REMOTE_ROOT`(기본 `/vagrant`)는 `apply-kubelet-reserve.sh`와 같다.
`vagrant`는 저장소 루트에서 돌리거나 `VAGRANT_CWD`를 그곳으로 지정한다. 다른 프로바이더에서는 `auto`가
off로 풀려 스크립트가 아무것도 하지 않는다.

### CoreDNS 고가용성 및 컨트롤 플레인 soft 회피 (D-DNS-HA-1, D-CP-SOFT-1)

새 Vagrant 클러스터는 Cilium 준비 뒤 `scripts/up.sh`가 master-1에서 `https://127.0.0.1:6443`을
대상으로 적용하며, Vagrant 부트스트랩임을 알고 `COREDNS_HA_ENABLE=1`을 전달한다. Colima는
`COREDNS_HA_ENABLE=1`을 지정해 수동 라이브 절차를 사용한다. 기존 Vagrant 또는 Colima k3s 클러스터에서는 격리 kubeconfig를 지정한다:

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/cluster/apply-coredns-ha.sh        # Vagrant: MASTER_IP 자동 판별
KUBECONFIG=/tmp/beluga-kubeconfig.yaml bash tests/37-cluster-dns-ha.sh
KUBECONFIG=/tmp/colima-kubeconfig.yaml COREDNS_HA_ENABLE=1 scripts/cluster/apply-coredns-ha.sh # Colima
KUBECONFIG=/tmp/colima-kubeconfig.yaml COREDNS_HA_ENABLE=1 bash tests/37-cluster-dns-ha.sh
```

`COREDNS_REPLICAS` 기본값은 2이며 1 이상의 정수여야 한다. 스크립트는 `kube-system/coredns`를
그 수(단, Ready이고 스케줄 가능한 노드 수를 넘지 않게. k3s CoreDNS 템플릿이 hostname 기준
`DoNotSchedule`로 분산하므로 단일 노드 Colima에서는 1)로 맞추고 롤아웃을 기다린다. 측정된 k3s v1.36.6+k3s1 적용 애드온 매니페스트는
`spec.replicas`를 소유하지 않는다. k3s 재시작 뒤 유지 여부는 이 매니페스트로부터 추론했으며
라이브로 관측하지 않았다. 직접 IP를 가리키는 Colima kubeconfig도
`COREDNS_HA_ENABLE=1`이 필요하다. `CONTROL_PLANE_PREFER_NO_SCHEDULE` 기본값은 true다.
`PreferNoSchedule`은 선호도만 낮추며 DaemonSet, toleration 없는 파드 또는 local-path PV 파드의
필수 배치를 막지 않는다. false로 taint 적용을 끌 수 있다. 부트스트랩은 새 클러스터의 k3s
서버 플래그를 설정하고, 라이브 절차는 기존 컨트롤 플레인 노드에 taint를 멱등 적용한다.

`tests/37`은 서로 다른 노드의 kube-dns EndpointSlice 준비 endpoint 수가
`min(COREDNS_REPLICAS, Ready schedulable 노드 수)` 이상인지, 설정이 켜졌으면 모든 컨트롤
플레인 노드에 soft taint가 있는지 확인하는 읽기 전용 라이브 검사다.

## 증거 등급

- 정적: `make lint`, `make validate`(`tests/test_pod_dns_upstream.py`, `tests/test_cluster_dns_ha.py` 포함).
- 라이브, 읽기 전용, 변경 전 2026-12-02: `apply-pod-dns.sh` 계획(위 EDNS 사전 점검). 핫픽스 상태의
  클러스터에서 `--verify`와 `tests/36`은 예상대로 실패한다(kubelet `resolvConf`가 Beluga 파일이 아님,
  Corefile 손수정, CoreDNS 파드 resolv.conf `192.168.219.2`). `tests/36` 1단계의 Go 조회는 핫픽스 덕분에
  통과한다.
- `--apply` 뒤: `--verify`가 통과해야 한다. 결과를 PR에 기록한다.
