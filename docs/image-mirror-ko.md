# 업스트림 이미지 미러

[English](image-mirror.md) | 한국어

## 이유

`quay.io/debezium/connect:3.7.1.Final`은 거의 매일(00:50 UTC 무렵) 다시 푸시되고 quay.io는 이전 인덱스를 삭제하므로,
digest 고정은 하루 안에 404가 됩니다. 이미지 캐시가 없는 노드는 `ImagePullBackOff`가 되고 CDC가 멈춥니다(#777).
`.github/workflows/mirror-upstream-images.yml`은 인덱스를 **변경 없이** GHCR로 복사합니다. 다시 빌드하지 않으므로 미러의
digest는 업스트림 digest와 같고, 이후 업스트림이 다시 푸시해도 사라지지 않습니다.

아직 미러에서 배포하는 것은 없습니다. 차트는 여전히 `quay.io`를 고정하며, 교체는 별도 PR입니다.

## 동작

- 목록은 `configs/mirror-images.json`입니다. `name`, `source`(quay.io만), `tag`,
  `target`(`ghcr.io/dasomel/beluga-mirror-*`만).
- `scripts/ci/mirror_images.py`는 태그를 digest로 한 번만 해석하고, `linux/amd64`와 `linux/arm64`가 있는 multi-arch
  인덱스인지 확인한 뒤 digest로 `<target>:<tag>-<digest 앞 12자리>`에 복사합니다.
- `docker buildx imagetools create`는 인덱스 소스가 하나면 바이트 그대로 내보내지만, referrers에서 추가 attestation을
  찾으면 다시 쓸 수 있습니다
  ([소스, v0.39.1](https://github.com/docker/buildx/blob/v0.39.1/util/imagetools/create.go)). 그래서 푸시 전에
  `--dry-run` 출력의 해시가 원본 digest와 같아야 하고, 푸시 뒤에는 대상을 다시 읽어 확인합니다.
- 대상 태그가 이미 같은 digest면 아무것도 하지 않습니다. 다른 digest이거나 대상을 읽을 수 없으면 실패하며 덮어쓰지 않습니다.
- 게시는 `main`에서만 실행됩니다(목록이나 워크플로를 바꾼 푸시, 또는 수동 실행). PR에서는 푸시 없이 해석과 dry-run
  확인만 합니다. 예약 실행은 없습니다.

## 새 업스트림 digest 채택

1. `main`에서 `Mirror Upstream Images` 워크플로를 실행합니다(Actions, "Run workflow"). 태그가 지금 가리키는 것을 미러합니다.
2. 잡 summary의 `digest`와 `target` 줄을 가져옵니다.
3. 아래 방법으로 익명 pull을 확인한 뒤, 차트와 `VERSIONS.md`의 이미지 참조를
   `ghcr.io/dasomel/beluga-mirror-...:<tag>-<12자리>@<digest>`로 바꾸는 PR을 엽니다.

새 버전이나 새 이미지는 목록을 바꾸는 리뷰된 변경이 필요하며, 머지하면 워크플로가 실행됩니다.

## 출처 확인

미러 digest는 manifest 바이트의 SHA-256이므로 업스트림과 같은 내용을 가리킵니다.

```bash
docker buildx imagetools inspect --raw ghcr.io/dasomel/beluga-mirror-debezium-connect:<tag>-<12자리> | shasum -a 256
```

결과는 잡 summary의 digest와 같아야 합니다. quay.io에 해당 digest가 남아 있는 동안에는
`quay.io/debezium/connect@sha256:<digest>`에 같은 명령을 실행해도 같은 해시가 나옵니다. quay.io가 삭제한 뒤에는 미러를
실행한 잡 로그가 업스트림 태그 해석 기록입니다. 업스트림의 attestation manifest는 인덱스의 일부라 함께 복사됩니다.
미러는 자체 서명을 추가하지 않습니다.

## GHCR 공개 설정(소유자, 한 번)

새로 게시한 GHCR 패키지는 보통 private이며
([GitHub 문서](https://docs.github.com/en/packages/learn-github-packages/configuring-a-packages-access-control-and-visibility)),
저장소가 public이어도 바뀌지 않습니다. 첫 게시 뒤 소유자가 패키지 visibility를 public으로 바꿉니다(패키지 페이지,
Package settings, Change visibility). 그 다음 로그아웃한 클라이언트에서 익명 pull을 확인합니다.

```bash
docker logout ghcr.io
docker buildx imagetools inspect ghcr.io/dasomel/beluga-mirror-debezium-connect:<tag>-<12자리>
```

## 재배포하는 것의 라이선스

2026-12-23에 `sha256:ffae9ffc...`의 `linux/amd64` 이미지를 확인했습니다. 목록일 뿐 법률 자문이 아닙니다.

| 구성 요소 | 라이선스 |
|---|---|
| Debezium, Apache Kafka, Apicurio 컨버터, Jolokia | Apache-2.0 ([Debezium 이미지](https://github.com/debezium/container-images)) |
| 베이스 `fedora-minimal:41`과 `java-21-openjdk` ([Dockerfile](https://github.com/debezium/container-images/blob/main/base/3.7/Dockerfile)) | Fedora 패키지별 라이선스(OpenJDK: GPLv2 with Classpath Exception) |
| Oracle `ojdbc11`, `orai18n` 23.26.1.0.0 | [Oracle Free Distribution, Hosting, and Use Terms](https://www.oracle.com/downloads/licenses/oracle-free-license.html): 라이선스를 포함하고(jar 안에 있음) 추가 요금이 없으면 수정 없는 재배포 허용 |
| MySQL Connector/J 26.10.0 | GPLv2 with Universal FOSS Exception ([소스](https://github.com/mysql/mysql-connector-j)) |
| MariaDB Connector/J 3.5.11 | LGPL-2.1 ([소스](https://github.com/mariadb-corporation/mariadb-connector-j)) |
| IBM JTOpen `jt400` 21.0.4 | IBM Public License 1.0 ([소스](https://github.com/IBM/JTOpen)) |
| PostgreSQL JDBC 42.7.13 | BSD-2-Clause |
| Microsoft `mssql-jdbc` 12.4.2 | MIT |

IBM Db2 `jcc`와 Informix JDBC 드라이버 jar는 발견되지 않았습니다. 복사본을 배포하면 Beluga는 GPL·LGPL 구성 요소의
배포자가 됩니다. 위 소스 링크는 업스트림 소스입니다. 이미지를 통째로 복사하므로, 다른 이미지를 빌드하지 않고는 구성 요소를
뺄 수 없습니다.
