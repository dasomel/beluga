# Debezium Connect 이미지

[English](debezium-connect-image.md) | 한국어

`ghcr.io/dasomel/beluga-debezium-connect`는 PostgreSQL Debezium 커넥터만 담은 Kafka Connect이며
`images/debezium-connect/`에서 빌드합니다(#777). Beluga는 `PostgresConnector`만 실행하고, quay.io는
`quay.io/debezium/connect:3.7.1.Final`이 다시 푸시될 때마다 하루 안팎에 고정한 인덱스를 삭제합니다.

차트는 이 이미지를 digest로 고정합니다(`VERSIONS.md`). 라이브 전환으로 확인한 내용은 아래 "클러스터에서 확인한 것"에 있고, "증명하지 않은 것"은 아직 남아 있습니다.

## 입력

| 입력 | 고정 방식 |
|---|---|
| `apache/kafka:4.3.2`(Strimzi 브로커와 같은 Kafka 버전) | `Dockerfile`과 `VERSIONS.md`의 인덱스 digest |
| `debezium-connector-postgres-3.7.1.Final-plugin.tar.gz`(Maven Central) | `ADD --checksum`으로 SHA-256 확인. LICENSE, COPYRIGHT, 서드파티 파일은 `/kafka/connect`에 유지 |
| `curl`, `libcurl` 8.23.0-r0(liveness 프로브에 curl 필요) | 정확한 Alpine 리비전. 의존 패키지는 고정하지 않으며, 리비전이 삭제되면 빌드가 실패 |

플러그인에 든 JDBC 드라이버는 PostgreSQL(BSD-2-Clause) 하나입니다. Debezium과 Kafka는 Apache-2.0이고, 베이스에는 각자의
라이선스를 가진 Alpine 패키지와 Temurin JRE가 있습니다.

## 라이선스

이미지 라벨 `org.opencontainers.image.licenses="Apache-2.0"`은 Kafka와 Debezium만 설명하며 이미지 전체에는 맞지 않습니다.
아래 목록은 게시된 인덱스 `sha256:74742ba7…`(차트가 이 이미지를 처음 고정한 digest)를 익명 레지스트리 접근으로 읽은
것입니다. SPDX attestation(Alpine 패키지 85개, Java 산출물 120개, JDK)과 계층 안의 라이선스 파일·apk 데이터베이스입니다.
amd64와 arm64의 패키지·jar·라이선스 파일은 같습니다. 이 출처들이 말하는 내용을 적었을 뿐이며 법률 자문이 아니고,
업스트림 소스 코드와 대조하지 않았습니다. 지금 고정한
digest(`sha256:6f5572fe…`)는 두 아키텍처 모두 파일 시스템에서 `/usr/share/licenses/`와 `/var/log/apk.log`만 다르므로
jar, JRE, apk 데이터베이스는 같은 파일입니다.

| 라이선스 | 구성 요소 | 출처 | 읽은 곳 |
|---|---|---|---|
| Apache-2.0 | Apache Kafka 4.3.2, Scala, Jackson, Jetty(SPDX: Apache-2.0과 EPL-2.0), Log4j와 Apache 목록의 나머지 jar | Kafka 베이스 | `/opt/kafka/LICENSE`, SPDX |
| Apache-2.0 | Debezium 3.7.1.Final(jar 7개) | 플러그인 | 플러그인 디렉터리의 `LICENSE.txt`. SPDX에는 없음 |
| EPL-2.0(SPDX: 또는 GPL-2.0 with Classpath Exception) | Jersey(jar 6개. SPDX는 일부에 Apache-2.0, BSD, MIT, CC0, W3C, jQuery 라이선스도 적음), HK2, osgi-resource-locator, aopalliance-repackaged, jakarta.ws.rs-api, jakarta.annotation-api | Kafka 베이스 | `/opt/kafka/LICENSE`, SPDX |
| CDDL 1.1 + GPL-2.0 with Classpath Exception | jaxb-api, javax.activation-api, jakarta.servlet-api, jakarta.activation-api, jakarta.xml.bind-api. SPDX는 다름: servlet-api는 EPL-2.0 또는 GPL-2.0(예외 포함), activation-api와 xml.bind-api는 BSD-3-Clause | Kafka 베이스 | `/opt/kafka/LICENSE`, SPDX |
| 표기가 둘이라 모두 기록: CDDL 1.0(jar와 POM), CDDL 1.1 + GPL-2.0 with Classpath Exception(Kafka, 파일 `licenses/CDDL+GPL-1.1`) | activation 1.1.1 | Kafka 베이스 | jar의 `META-INF/LICENSE.txt`, [POM](https://repo1.maven.org/maven2/javax/activation/activation/1.1.1/activation-1.1.1.pom), `/opt/kafka/LICENSE` |
| Apache-2.0, LGPL-2.1, MPL-1.1(셋 다 표기) | javassist(Kafka는 Apache-2.0으로 분류) | Kafka 베이스 | jar manifest, SPDX |
| MIT | argparse4j, classgraph, jopt-simple, slf4j-api, pcollections | Kafka 베이스 | `/opt/kafka/LICENSE` |
| BSD-2-Clause | zstd-jni, HdrHistogram(SPDX는 CC0도 표기) | Kafka 베이스 | `/opt/kafka/LICENSE` |
| BSD-3-Clause | jline(jar 3개), protobuf-java, jakarta.activation | Kafka 베이스 | `/opt/kafka/LICENSE` |
| Go 라이선스 | re2j | Kafka 베이스 | `/opt/kafka/LICENSE` |
| BSD-2-Clause | PostgreSQL JDBC 드라이버와 자체 라이선스 파일이 있는 OnGres SCRAM·StringPrep 클래스 | 플러그인 | SPDX, jar 안의 `META-INF/` |
| BSD-3-Clause | protobuf-java(두 번째 사본) | 플러그인 | SPDX, `LICENSE-3rd-PARTIES.txt` |
| Apache-2.0 | sketches-java 0.8.2. SPDX 문서에도 이미지 안의 파일에도 표기가 없음 | 플러그인 | Maven Central의 [POM](https://repo1.maven.org/maven2/com/datadoghq/sketches-java/0.8.2/sketches-java-0.8.2.pom) |
| GPL-2.0 with Classpath Exception, 그리고 자체 조건의 서드파티 부분 | Eclipse Temurin JRE 21.0.12.1과 `jrt-fs.jar` | Kafka 베이스 | `/opt/java/openjdk/NOTICE`와 `legal/`. SPDX에는 없음 |
| BSD-3-Clause OR GPL-2.0-or-later | zstd-libs | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| FTL OR GPL-2.0-or-later | freetype | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| GPL-2.0-only | alpine-baselayout, alpine-baselayout-data, apk-tools, busybox, busybox-binsh, libapk, scanelf, ssl_client | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| GPL-2.0-or-later | musl-obstack, pinentry | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| GPL-2.0-or-later AND LGPL-2.1-or-later | libgpg-error, libproc2, procps-ng | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| GPL-2.0-or-later OR LGPL-3.0-or-later | libidn2, libunistring, nettle | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| GPL-3.0-or-later | bash, coreutils, coreutils-env, coreutils-fmt, coreutils-sha512sum, gdbm, gnupg, gnupg-dirmngr, gnupg-gpgconf, gnupg-keyboxd, gnupg-utils, gnupg-wks-client, gpg, gpg-agent, gpg-wks-server, gpgsm, gpgv, readline | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| LGPL-2.1-or-later AND GPL-2.0-or-later | acl-libs, libgcrypt | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| LGPL-3.0-only AND GPL-2.0-only AND GPL-3.0-only | libksba | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| LGPL-3.0-or-later OR GPL-2.0-or-later | gmp | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| MIT AND BSD-2-Clause AND GPL-2.0-or-later | musl-utils | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| LGPL-2.0-or-later | npth | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| LGPL-2.1-or-later | gnutls, libassuan, libattr, libintl, libtasn1 | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| LGPL-3.0-only | musl-locales | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| MPL-2.0 AND MIT | ca-certificates, ca-certificates-bundle | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| Apache-2.0 | libcrypto3, libssl3, openssl | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| BSD-3-Clause | p11-kit, p11-kit-trust | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| BSD-3-Clause-Attribution AND BSD-4-Clause | libsasl | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| Bitstream-Vera | font-dejavu | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| ISC | libucontext, skalibs-libs, utmps-libs | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| Libpng | libpng | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| MIT | alpine-keys, alpine-release, brotli-libs, fontconfig, libexpat, libffi, libfontenc, mkfontscale, musl, musl-locales-lang | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| NCSA | gcompat | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| OLDAP-2.8 | libldap | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| Public Domain | encodings | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| Public-Domain | tzdata | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| X11 | libncursesw, ncurses-terminfo-base | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| Zlib | zlib | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| blessing | sqlite-libs | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| bzip2-1.0.6 | libbz2 | Kafka 베이스: Alpine 패키지 | apk DB (SPDX와 같음) |
| MIT | c-ares, libpsl, nghttp2-libs | Beluga `apk add` 계층 | apk DB (SPDX와 같음) |
| curl | curl, libcurl | Beluga `apk add` 계층 | apk DB (SPDX와 같음) |

SPDX 문서가 라이선스를 비워 둔 항목은 17개입니다. Debezium jar 7개, hash4j, metrics-core, opentelemetry-proto, rocksdbjni,
pcollections, slf4j-api, re2j, sketches-java, `jrt-fs.jar`, JDK입니다. 표에 각각을 명시한 파일이 있으며, sketches-java는 이미지 밖의 POM입니다.
jar 안에 든 네이티브 라이브러리(rocksdbjni, snappy-java, zstd-jni, jline-native)는 따로 분석하지 않았습니다.

이미지 안의 라이선스 원문과 저작권 파일:

- Kafka: `/opt/kafka/LICENSE`, `/opt/kafka/NOTICE`, `/opt/kafka/licenses/`.
- 플러그인: `/kafka/connect/debezium-connector-postgres/`의 `LICENSE.txt`, `COPYRIGHT.txt`, `LICENSE-3rd-PARTIES.txt`(마지막
  파일은 모든 Debezium 커넥터용이라 이 이미지에 없는 것도 적혀 있음)와 PostgreSQL JDBC jar의 `META-INF/`.
- JRE: `/opt/java/openjdk/NOTICE`와 `/opt/java/openjdk/legal/`.
- Alpine 패키지: Kafka 베이스에는 이 패키지들의 **라이선스 원문과 저작권 파일이 없음**.

### Alpine 라이선스 원문과 소스 위치

이미지 빌드는 `images/debezium-connect/licenses/`를 `/usr/share/licenses/beluga/`로 복사하며, 고정한 digest에 이
파일들이 있습니다.

- `spdx/`: apk 데이터베이스의 식별자 26개 각각의 SPDX 일반 원문(license-list-data v3.29.0)과 `SHA256SUMS`.
  `README.md`는 일반 원문에 없는 것을 적습니다. 퍼블릭 도메인 항목(`encodings`, `tzdata`)의 원문과 프로젝트별 저작권
  줄은 없습니다.
- `SOURCES.tsv`: 패키지 85개의 버전, 라이선스 식, origin, `aports` 커밋, APKBUILD URL, 소스 URL(Alpine distfiles, 패치나
  로컬 파일이 있으면 `aports` 디렉터리). URL은 생성할 때 응답을 확인했을 뿐이며, 파일을 내려받아 APKBUILD 체크섬과
  대조하지는 않았습니다.
- `docs/image-sources/debezium-connect.pin`은 고정 이미지 digest를 적습니다. 생성기가 그 이미지에서 매니페스트를
  읽었으면 `read-from`, 로컬 데이터베이스를 읽었으면(`--apk-db`) `pinned`와 `built-db` 체크섬입니다.
  `docs/image-sources/flink.tsv`(Ubuntu 패키지, Launchpad)와 `dbt.tsv`(Debian 패키지와 `Built-Using` 소스,
  snapshot.debian.org)는 Flink와 dbt 이미지에 대한 것입니다. 이 둘은 레포에만 있고 이미지는 바꾸지 않았습니다.

`scripts/generate_image_source_manifests.py`가 `VERSIONS.md`의 digest에서 이 파일들을 만듭니다(네트워크 필요).
`make validate`는 오프라인으로 검사합니다. Debezium 매니페스트의 모든 식별자에 원문이 있고, 체크섬이 맞고, 적힌 digest가
고정값과 같고, 모든 행에 소스 항목이 있어야 합니다. 오프라인에서 Flink와 dbt의 행은 **형식과 digest만** 검사합니다.
틀리거나 빠졌거나 오래된 행도 통과하므로(예: digest 줄만 고친 경우) 고정값이 바뀌면 다시 생성해야 합니다. Debezium 행도
이미지와의 비교는 아래 워크플로만 합니다.

이미지 워크플로는 pull request와 `main` 게시에서 amd64와 arm64의 빌드된 이미지의 apk 데이터베이스와 원문을 커밋된
파일과 비교합니다. pin 워크플로는 고정 digest에 대해 같은 비교를 합니다.

- `main`에서는 digest로 push한 **뒤**, 태그를 붙이기 전에 비교합니다. 실패하면 그 플랫폼의 digest를 내보내지 않고 merge
  잡을 건너뛰므로 `sha-…` 태그, 결합 인덱스, 잡 summary가 생기지 않고 차트 고정값은 영향이 없습니다. 태그 없는 attested
  digest(플랫폼마다 하나씩일 수 있음)는 GHCR에 남습니다. 이 검사는 채택을 막을 뿐 바이트의 게시는 막지 않습니다.
- `curl`과 `libcurl`은 정확히 고정하지만 `c-ares`, `libpsl`, `nghttp2-libs`는 빌드할 때 결정됩니다. Alpine에 새 리비전이
  나오면 이미지 워크플로를 실행하는 모든 pull request에서(PR 빌드 뒤에 바뀌었으면 `main` 게시에서) 실패합니다. 복구하려면
  Docker가 있는 호스트에서 두 플랫폼 이미지를 빌드해 각각 `/lib/apk/db/installed`를 읽고 `--apk-db`로 다시 생성합니다
  (명령은 `scripts/ci/check-image-apk-coverage.py`의 실패 메시지에 있음. CI는 데이터베이스를 업로드하지 않음). 결과를
  커밋하고 `main`이 게시한 뒤 다시 고정합니다.
- 다시 고정하기 전까지는 커밋된 파일이 고정 이미지와 다르므로, pin 워크플로를 실행하는 모든 변경에서 실패합니다.
  `images/debezium-connect/licenses/`의 다른 변경도 마찬가지입니다. 해결 방법은 이전 이미지로 매니페스트를 다시 만드는
  것이 아니라 새로 게시한 이미지를 고정하는 것입니다. 첫 PR에는 pin 워크플로를 실행하지 않는 라이선스 파일과 pin 기록만
  담고 곧이어 다시 고정합니다. 공용 검사 코드와 라이선스 파일을 함께 바꿔야 하는 변경은 다시 고정하기 전에는 pin
  워크플로를 통과할 수 없으므로, PR 본문에 사유를 적고 관리자 머지로 처리할 경우에 해당합니다.

대응 소스: Debezium Connect 이미지에는 이 패키지들의 소스 코드가 없습니다. Beluga는 세 이미지의 배포판 패키지 소스
사본을 GHCR의 각 이미지 옆에 게시합니다(대상과 빠진 범위는 [image-sources-ko.md](image-sources-ko.md)). 서면 제공 약정은
하지 않습니다. 위 URL은 Beluga가 통제하지 않는 서드파티 위치이며 바뀌거나 사라질 수 있습니다. 위치 안내나 사본이
GPL·LGPL 조건을 충족하는지는 평가하지 않았고, 이 문서는 법률 자문이 아닙니다. Temurin 소스는 Eclipse Adoptium이
게시합니다(`/opt/java/openjdk/release` 참고). Kafka 베이스의 Alpine 패키지와 JRE는 `apache/kafka` 이미지에서 그대로
온 것이고, Beluga 계층의 패키지 5개(curl, libcurl, c-ares, libpsl, nghttp2-libs)는 이 레포가 추가합니다.

이 원문, 매니페스트, 소스 사본이 다루지 않는 것: 세 이미지의 jar(안에 든 네이티브 코드 포함), JRE, dbt 이미지의 Python wheel과
CPython, 그 밖에 패키지 데이터베이스 밖에 설치한 모든 것.

## 빌드, 시험, 게시

`.github/workflows/debezium-connect-image.yml`: PR은 amd64와 arm64 네이티브 러너에서 빌드하고
`scripts/ci/smoke-debezium-connect.sh`를 실행합니다(uid 1000, 읽기 전용 루트, 차트의 평문 환경 변수와 log4j 파일, 일회용
단일 노드 브로커). `main`은 provenance와 SBOM을 붙여 게시하며, 잡 summary의 digest를 채택합니다. 새로 게시한 GHCR 패키지는
보통 private이므로 채택 전에 소유자가 한 번 public으로 바꿉니다.

`tests/test_debezium_connect_image.py`(`make validate`)가 entrypoint를 오프라인으로 확인합니다.

`.github/workflows/debezium-connect-pin.yml`은 차트의 고정 digest가 바뀌면 같은 smoke 테스트를 그 digest에 대해 amd64와 arm64에서
실행하고(게시 없음), 그 digest를 커밋된 소스 매니페스트·라이선스 원문과 비교합니다. `main` 게시는 PR에서 시험한 바이트가 아니라 다시 빌드한 것이므로, 채택하는 digest는 이 잡이 확인합니다.

## 로깅

차트는 Log4j 1.x 파일을 `/kafka/config/log4j.properties`에 마운트합니다. Kafka 4는 Log4j 2를 쓰며,
`KAFKA_LOG4J_OPTS`가 `log4j.configuration` properties 파일을 가리키면 `kafka-run-class.sh`가 1.x 호환 모드를 켭니다
(deprecation 안내를 출력). 업스트림도 같은 방식입니다. 로그 디렉터리는 `/kafka/logs`입니다.

## 업스트림과 의도적으로 다른 점

| 업스트림 `debezium/connect` 3.7.1.Final | 이 이미지 |
|---|---|
| 모든 Debezium 커넥터, 컨버터, Jolokia, OTel, scripting | PostgreSQL 커넥터 3.7.1.Final만(업스트림 플러그인 디렉터리와 같은 파일), Kafka의 JSON 컨버터와 `DirectoryConfigProvider` |
| Fedora 41(glibc)의 Kafka 4.3.1, OpenJDK 21 | `apache/kafka` Alpine(musl)의 Kafka 4.3.2, Temurin JRE 21 |
| 이미지 볼륨 `/kafka/config`에 worker 설정을 씀 | `/tmp/connect-distributed.properties`(0600)에 씀 |
| 값이 `sed`와 properties 파서를 거침(`&`, `\`, `@`가 값을 바꿈) | 값을 그대로 씀 |
| 정해진 비밀 이름 목록 외의 값은 출력 | 속성과 변수 이름만 출력 |
| flush 간격, 컨버터, 종료 제한 시간은 기본값이 `CONNECT_*`를 덮어씀 | `CONNECT_*`가 기본값을 덮어씀. 짧은 이름(`BOOTSTRAP_SERVERS`, `GROUP_ID`, `*_STORAGE_TOPIC`, `ADVERTISED_HOST_NAME`)은 여전히 우선 |
| `BOOTSTRAP_SERVERS`, `GROUP_ID`에 대체값 있음 | 필수. config·offset 저장 토픽도 필수 |
| `ADVERTISED_HOST_NAME`을 `ip addr`로 추정 | 주지 않으면 설정하지 않음(Kafka가 호스트 이름 사용) |
| `rest.port`, `rest.host.name` 설정 | 설정하지 않음: Kafka 4는 둘 다 무시하며 REST는 8083에서 수신 |
| `LOG_LEVEL`, `CONNECT_LOG4J_*`, `KEY_CONVERTER`, `VALUE_CONVERTER`, `APICURIO_REGISTRY`, `ENABLE_APICURIO_CONVERTERS`, `ENABLE_DEBEZIUM_SCRIPTING`, `ENABLE_JOLOKIA`, `ENABLE_OTEL`, `ENABLE_JMX_EXPORTER` | 값이 비어 있지 않으면(`false` 포함) 기동 실패 |
| `ENABLE_DEBEZIUM_KC_REST_EXTENSION`, `ENABLE_CHRONICLE_QUEUE`, `OFFSET_FLUSH_INTERVAL_MS`, `OFFSET_FLUSH_TIMEOUT_MS`, `SHUTDOWN_TIMEOUT`, `ADVERTISED_PORT`, `REST_PORT`, `REST_HOST_NAME`, `HOST_NAME`, `SENSITIVE_PROPERTIES`, JMX/JFR 변수 | 아무 안내 없이 무시. 설정은 `CONNECT_*`로 |
| 값의 바이트를 제한하지 않음 | 값의 제어 문자와 비ASCII 문자를 거부 |
| 컨테이너 사용자 `kafka`(1001) | 차트가 지정하는 uid 1000 |
| 이미지 볼륨 `/kafka/*` | 베이스의 사용하지 않는 볼륨 `/etc/kafka/secrets`, `/mnt/shared/config`, `/var/lib/kafka/data`를 상속 |

## 롤백

지금 고정값의 롤백은 이전 GHCR 고정값
`ghcr.io/dasomel/beluga-debezium-connect:sha-537e6a28dcf76b4a9d9ec4fe00c7a65959c0c625@sha256:74742ba7f890627c053f1e15d8eef96fad8ea28823835751781d90778918bf0a`
입니다. jar와 패키지는 같고 라이선스 파일만 없습니다. 차트 줄만이 아니라 재고정 변경 전체를 revert합니다. pin 워크플로가
고정 이미지를 라이선스 파일과 비교하는데 그 이미지에는 없기 때문입니다. 동기화하면 Connect가 한 번 재시작합니다.

그보다 앞의 `quay.io/debezium/connect:3.7.1.Final@sha256:6b01dc39…`로 돌아가는 것은 단순 revert가 아닙니다. quay.io에서
삭제됐기 때문입니다. 그 이미지를 아직 캐시한 노드에서만 동작하므로(2026-12-23에 현재 Vagrant 클러스터의 worker-3으로
보고됐고 여기서 다시 확인하지 않음. 이미지 GC로 사라질 수 있음) 같은 변경에서 Connect 파드를 그런 노드에 고정해야
합니다(`crictl images --digests`로 확인). 아니면 새 업스트림 digest를 고정해야 하는데 하루 안팎에 삭제될 수 있습니다. 이
이미지가 저장 토픽에 쓴 뒤 업스트림 이미지로 돌아가는 것도 확인하지 않았습니다.

## 클러스터에서 확인한 것

2026-12-23 Vagrant 클러스터에서 업스트림 이미지로부터 전환할 때와 첫 재고정 때 확인했습니다(#777).

- Strimzi CA를 쓰는 TLS 위의 SCRAM-SHA-512: 커넥터가 이 설정으로 동작합니다(`tests/48`은 이 이미지가 아니라 다른
  파드에서 리스너를 확인합니다).
- 기존 복제 슬롯에서 등록된 `shop-cdc` 커넥터와 태스크가 RUNNING이고 변경 이벤트가 들어옴(`tests/02`, `tests/29`).
- 업스트림 이미지가 쓴 offset에서 이어받기(첫 전환): 스냅샷을 건너뜀.
- 파드 교체 후 준비 상태가 됨. musl에서 서비스 이름이 해석된다는 것은 Kafka와 PostgreSQL 연결이 동작하는 데서
  추론한 것입니다.

## 증명하지 않은 것

- 업스트림 이미지가 쓴 config·status 토픽의 재사용: 등록 Job이 동기화할 때마다 커넥터 설정을 다시 쓰므로 커넥터가
  RUNNING이라는 사실로는 증명되지 않습니다.
- 장기간의 메모리 사용량, 컨테이너 제자리 재시작, 클러스터에서 liveness 프로브를 통한 복구.
