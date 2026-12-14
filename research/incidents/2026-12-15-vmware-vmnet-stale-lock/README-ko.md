# 사고 보고서: VMware Fusion vmnet 중단(낡은 networking 잠금)으로 클러스터 정지

[English](README.md) | 한국어

## 요약

**실측:** 2026-12-09 00:40:12 KST부터 2026-12-15 약 08:00 KST까지 Vagrant VM 4대(master-1, worker-1..3)가 모두 꺼져 있었고 API `192.168.77.10:6443`에 접속할 수 없었다. #605, #665, #11, #47, #6의 라이브 작업이 막혔다.

**실측:** 각 VM의 `vmware.log`가 2026-12-08T15:40:12Z(00:40:12 KST)에 `Caught signal 15`로 끝나며 4대가 같은 순간이다. 직전에 VNET `MACVNetPortVirtApiPrimaryIfaceChanged ... primary if: en0` 이벤트가 있었다. `/Library/Preferences/VMware Fusion/networking.lck/M52222.lck`의 시각이 2026-12-08T15:40:14Z이고 소유 pid 52222는 없었다. 이 잠금이 있는 동안 `vagrant up`은 "Verifying vmnet devices are healthy"에서 멈췄고 `vmnet*` 인터페이스가 없었다.

**미확정:** SIGTERM을 보낸 주체. 그 시각에 호스트는 절전·종료하지 않았다(pmset: 00:39:03 HID 입력, `caffeinate` pid 68067이 00:39:50 종료, 다음 덮개 절전 12-09 20:12, 12-10 재부팅). **추론:** 호스트 기본 인터페이스(en0) 변경으로 Fusion이 vmnet과 VM을 내렸고 낡은 잠금이 vmnet 재시작을 막았다. 미증명.

## 복구 (권한 단계는 소유자가 실행)

1. 소유자가 `sudo rm -rf "/Library/Preferences/VMware Fusion/networking.lck"`, `vmnet-cli --configure`, `vmnet-cli --start`를 실행했다. vmnet3(192.168.77.0)이 올라왔다. vmnet1/8 DHCP와 vmnet8 NAT는 "Failed to start"였다(소유자 터미널 출력, raw에 없음). **추론:** VM이 부팅되고 vmnet3에서 동작하므로 이 클러스터는 이들에 의존하지 않는다. 그 이상은 미검증.
2. master-1을 `vagrant up --no-provision`으로, 이어서 워커를 하나씩 시작했다(master-1 raw/02, 워커 raw/08). 프로비저닝, VM 디렉터리 잠금 삭제, VM 삭제는 없었다.
3. 확인: 노드 4대 Ready(k3s v1.36.6), 약 7분 뒤 Running/Completed 외 파드 0, ArgoCD beluga-root/platform/data Synced+Healthy, `tests/01-13,16,18` 통과(raw/03); 증적 파일 raw/04(vmware.log), raw/05(pmset·메모리), raw/06(삭제 전 소유자 관찰 잠금), raw/07(클러스터 상태). `tests/14,15,17,19`는 호스트에 PyYAML이 없어서만 실패했다(알려진 호스트 결함).

## 남은 위험

- `configs/cluster.env`가 `BELUGA_PROFILE=64`(VM RAM 6+3x12 = 42 GiB)인데 호스트는 32 GiB다. 4대 시작 뒤 여유 메모리가 67%에서 38%로 줄었고 당시 스왑은 쓰지 않았다. 프로파일 유지 여부는 소유자 결정.
- VM이 전부 꺼져도 경보가 없어 수동으로 발견했다.

## 예방

`vagrant up`이 "vmnet devices are failing to start"로 실패하고 `vmnet*` 인터페이스가 없으면 충돌하는 네트워크를 의심하기 전에 소유 pid가 죽은 `networking.lck/*.lck`가 있는지 본다. 지우려면 root가 필요하다.
