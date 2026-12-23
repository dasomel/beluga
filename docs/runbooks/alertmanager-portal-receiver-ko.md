# Alertmanager 포털 수신자: Beluga Manager

[English](alertmanager-portal-receiver.md) | 한국어

결정: [ADR-0011 D-ALERT-34](../adr/0011-alerting-vmalert-alertmanager-ko.md)(차트)와
[Manager API 레퍼런스](../../manager/docs/api-reference-ko.md#경보)의 D-MALERT-1..4. 커버리지:
[모니터링·알림](../monitoring-alerting-coverage-ko.md#내부-포털-수신자-beluga-manager-2026-12-03).

Alertmanager는 모든 경보를 Manager 인테이크 `POST /api/v1/alerts/alertmanager`로 보낸다. 콘솔 **플랫폼 경보** 화면이
이를 보여 주며 `Watchdog`은 하트비트로 표시된다. 권위는 계속 Alertmanager다. silence와 상세 확인은 Alertmanager UI에서
한다.

포털 조회(`GET /api/v1/alerts`, `GET /api/v1/alerts/heartbeat`)는 이벤트와 같이 일반 로그인 인증을 쓴다.
로그인한 사용자는 누구나 읽을 수 있으며 새 역할을 추가하거나 권한을 넓히지 않았다.

| 구성 요소 | 위치 |
|---|---|
| 토글 | `gitops/charts/beluga-platform/values.yaml`의 `observability.alertmanager.portal.enabled` |
| Secret | `platform-system/alertmanager-portal-receiver`, 키 `url`·`token`, 부트스트랩이 생성. 토큰은 `beluga-credentials`의 `alertmanager-portal-token`에도 보관 |
| Alertmanager | 두 키를 `/etc/alertmanager-portal/`에 마운트(`url_file`, `credentials_file`), optional |
| Manager | `token`만 `/var/run/secrets/alert-intake/token`에 마운트(`ALERT_INTAKE_TOKEN_FILE`), optional |
| 네트워크 | `alertmanager-egress`(`app=manager-domain-api` TCP 8787), `manager-alert-intake-ingress`(`app=alertmanager`에서 TCP 8787만) |
| 저장 | manager-db 테이블 `alert_occurrence`, `alert_heartbeat`(마이그레이션 `0002_alerts.sql`), 보존 30일(`ALERT_RETENTION_DAYS`) |

## 켜기 (클러스터당 한 번)

Manager 이미지를 인테이크가 든 main `2f3ed0d` 빌드로 고정한 뒤로 차트는 `portal.enabled: true`로 배포한다. 그 고정
이전부터 있던 클러스터에서는 이를 동기화하기 전에:

1. Secret을 만든다(멱등, 비밀 출력 없음. `beluga-credentials`가 필요하므로 전체 부트스트랩 뒤에 실행):

   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/gitops/01-argocd-bootstrap.sh --alert-receiver-secrets-only
   ```

   전체 부트스트랩도 이를 만든다.
2. 고정 PR을 머지하고 동기화한다. Alertmanager(`checksum/config`로 `Recreate`)와 `manager-domain-api`가 한 번 롤링된다.
3. 확인:

   ```bash
   KUBECONFIG=/tmp/beluga-kubeconfig.yaml tests/31-alerting-pipeline.sh
   ```

   `PASS portal receiver: ...`가 나와야 한다. 통지 로그에 이전 전달이 없으면(처음 켤 때)
   Alertmanager는 약 10초 뒤 첫 `Watchdog`을 보낸다. 재시작 뒤에는 최대 약 15분이 걸릴 수 있다. 통지 로그가 PVC에
   남아 `repeat_interval`(10m) 안에 보낸 `Watchdog`은 다시 보내지 않고, flush는 `group_interval`(5m)마다 일어난다.
   이어서 `https://manager.<baseDomain>` -> **플랫폼 경보**에서 하트비트가 `ok`와 마지막 전달 시각을 보이는지 본다.

토글이 동기화될 때 Secret이 없으면 두 파드는 시작하지만(마운트가 optional) 전달은 모두 실패한다. 1단계로 Secret을
만들면 된다. 재시작은 필요 없고 kubelet이 약 1분 안에 마운트 파일을 갱신하며 Alertmanager가 재시도한다.

## 토큰 교체

양쪽 모두 요청마다 토큰 파일을 읽으므로 재시작이 필요 없다:

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml kubectl -n platform-system patch secret beluga-credentials --type json \
  -p '[{"op":"remove","path":"/data/alertmanager-portal-token"}]'
KUBECONFIG=/tmp/beluga-kubeconfig.yaml scripts/gitops/01-argocd-bootstrap.sh --alert-receiver-secrets-only
```

두 파드가 새 파일을 보는 시점이 조금 다르므로 그 사이의 전달은 401로 실패하고 Alertmanager가 재시도한다. 자격증명
변경이므로 공유 클러스터에서는 승인을 받는다.

## 끄기

`portal.enabled: false`로 두고 동기화한다. 렌더는 D-ALERT-34 이전과 바이트 동일하며 Alertmanager와 Manager가 한 번
롤링된다. 저장된 행은 정리될 때까지 manager-db에 남고 Secret은 남겨 둬도 된다.

## 문제 해결

| 증상 | 확인 |
|---|---|
| 하트비트 `never` 또는 `stale` | `tests/31` 출력, Alertmanager 로그 `kubectl -n platform-system logs deploy/alertmanager \| grep manager-portal` |
| Alertmanager 로그 `401` | 토큰 불일치 또는 Manager 파일 미갱신. 값은 출력하지 말고 길이만 비교: `kubectl -n platform-system get secret alertmanager-portal-receiver -o jsonpath='{.data.token}' \| base64 -d \| wc -c`(32 이상) |
| Alertmanager 로그 `503` | Manager health의 `components.alertIntake`가 `configured`이고 `auditStore`가 닿는지(`ALERT_INTAKE_UNCONFIGURED` = 토큰 파일 없음/짧음, `ALERT_STORE_UNAVAILABLE` = manager-db 다운) |
| Alertmanager 로그 `404` | 인테이크가 없는 Manager 이미지(고정 확인) 또는 게이트웨이를 거치는 URL(프록시 헤더는 거부) |
| 연결 타임아웃 | NetworkPolicy `alertmanager-egress`, `manager-alert-intake-ingress`. 둘 다 토글이 켜진 동안만 렌더된다 |
| 경보가 계속 firing으로 보임 | 권위는 Alertmanager. 12시간 재전달되지 않은 firing 행은 미확인으로 표시되고, 놓친 해소는 같은 fingerprint의 다음 전달 때 닫힌다 |
