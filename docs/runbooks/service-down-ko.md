# 핵심 서비스 또는 Kafka 브로커가 없음

[English](service-down.md) | 한국어

[이슈 #14](https://github.com/dasomel/beluga/issues/14) 대응. 경보: `ServiceDown`(레이블 `service`),
`KafkaBrokerMissing`, `KafkaQuorumLost`, `KafkaAllBrokersDown`(`rules/services.yml`, D-ALERT-38). 경보 링크는 영문판이다.
**상태: 저장소를 근거로 작성했다. 발화와 이 절차는 라이브 클러스터에서 실행한 적이 없다.**

## 경보의 의미

10분 동안 kubelet이 해당 서비스의 실행 중 컨테이너를 하나도 보고하지 않았다(브로커는 적힌 수만큼만 실행). 파드가
없거나, 0으로 축소됐거나, 이미지를 받지 못하거나, 스케줄되지 못하거나, 그 노드가 스크레이프에 응답하지 않는다. 반대는
성립하지 않는다: 실행 중이지만 멈췄거나 Ready가 아니거나 오류를 내는 컨테이너는 이 경보를 만들지 않는다.

## 확인

격리된 kubeconfig를 쓴다([AGENTS.md](../../AGENTS.md)). `NS`는 경보의 `namespace` 레이블, `POD`는 첫 명령에서 본 파드
이름으로 설정한다.

```bash
NS=
POD=
kubectl -n "${NS:?}" get pods -o wide
kubectl -n "${NS:?}" get deployments,statefulsets
kubectl -n "${NS:?}" describe pod "${POD:?}"
kubectl -n "${NS:?}" get events --sort-by=.lastTimestamp
kubectl get nodes
```

| 관찰 | 가능한 원인과 다음 단계 |
|---|---|
| `ImagePullBackOff` | 레지스트리나 digest 문제. [VERSIONS.md](../../VERSIONS.md)와 비교 |
| `Pending` | 맞는 노드가 없음(메모리, affinity, PVC 노드 고정). 스케줄러 이벤트 확인 |
| `Init:` 미완료 | init 컨테이너 로그 확인(예: Superset 패키지 설치) |
| `CrashLoopBackOff` | `kubectl logs --previous`. `ContainerRestartingFrequently`도 확인 |
| 파드 없음, replicas 0 | 누군가 축소함. 개수는 Git이 선언하므로 ArgoCD Application 확인 |
| 노드 `NotReady` 또는 `ScrapeTargetDown` | 노드·kubelet 문제. 노드는 정상이고 스크레이프만 실패하면 그 노드에 대한 이 경보는 오탐 |

## Kafka

- `KafkaBrokerMissing`만 있음(3개 중 2개): 쿼럼 유지. 더 심각한 브로커 경보가 있으면 이 경보의 통지는 억제된다. PVC를 지우지 않는다. [Kafka 브로커 손실](kafka-broker-loss-ko.md) 참고.
- `KafkaQuorumLost`(2개 미만), `KafkaAllBrokersDown`: 스트림, CDC, sink가 멈춘다. 같은 런북을 보고 `streaming`의
  Strimzi cluster operator도 확인한다. CDC 소비가 멈추면 PostgreSQL 슬롯이 WAL을 쌓는다
  ([CDC 슬롯 WAL 보존](cdc-slot-wal-retention-ko.md)).

## 계획된 중지

점검 시간 동안 Alertmanager에서 경보를 silence한다.
