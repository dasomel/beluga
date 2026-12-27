# Beluga 이미지에 들어 있는 배포판 패키지의 소스

[English](image-sources.md) | 한국어

Beluga는 자체 이미지 세 개에 들어 있는 배포판 패키지 소스의 사본을 GHCR의 이미지와 같은 저장소에 올려 둡니다. 이 문서는
위치, 받는 방법, 포함하지 않는 범위를 설명합니다. 서면 소스 제공 확약(written offer)이 아니고 법률 자문도 아니며, 이것이
GPL, LGPL이나 그 밖의 라이선스 조건을 충족하는지는 평가하지 않았습니다.

## 위치

`ghcr.io/dasomel/beluga-<image>:source-sha256-<hex>`. `<hex>`는 그 소스가 속한 이미지의 index digest입니다
([VERSIONS.md](../VERSIONS.md)의 digest). 레이어 하나(`<image>-sources.tar`)를 가진 OCI artifact입니다.

번들은 [Image Source Mirror](../.github/workflows/image-source-mirror.yml) 워크플로가 `main`에서 해당 digest로 실행된
뒤에만 있습니다. 이 워크플로가 생기기 전에 고정했던 digest나, 게시했지만 고정한 적 없는 digest에는 번들이 없습니다.

## 받는 방법

[ORAS](https://oras.land) 사용:

```bash
digest=sha256:<hex>   # VERSIONS.md의 이미지 index digest
oras pull "ghcr.io/dasomel/beluga-dbt:source-${digest/:/-}"
mkdir sources && tar -xf dbt-sources.tar -C sources
(cd sources && sha256sum -c SHA256SUMS)
```

`curl`과 `jq`만 사용:

```bash
digest=sha256:<hex>   # VERSIONS.md의 이미지 index digest
repo=dasomel/beluga-dbt
token=$(curl -fsS "https://ghcr.io/token?scope=repository:$repo:pull" | jq -r .token)
layer=$(curl -fsS -H "Authorization: Bearer $token" -H 'Accept: application/vnd.oci.image.manifest.v1+json' \
  "https://ghcr.io/v2/$repo/manifests/source-${digest/:/-}" | jq -r '.layers[0].digest')
curl -fsSL -H "Authorization: Bearer $token" -o dbt-sources.tar "https://ghcr.io/v2/$repo/blobs/$layer"
```

내용: `INDEX.tsv`(디렉터리, 파일, 크기, sha256, 업스트림 URL, 바이너리 패키지, 플랫폼), `SHA256SUMS`,
`sources/<소스 패키지>_<버전>[_<aports 커밋>]/`.

## 포함 범위

| 이미지 | 선택 기준 | 소스별 파일 | 검증 기준 | 측정한 번들 크기 |
|---|---|---|---|---|
| `beluga-debezium-connect` (Alpine) | apk 라이선스 표현식에 GPL, LGPL, AGPL 식별자가 있는 패키지, 이중 라이선스 포함 (소스 30개) | 기록된 커밋의 `aports` 디렉터리와 APKBUILD `sha512sums`의 모든 파일 (distfiles.alpinelinux.org) | git blob id, APKBUILD SHA-512 | 81,100,800 바이트 |
| `beluga-flink` (Ubuntu) | 목록의 **모든** 소스 패키지 (93개) | `.dsc`와 Launchpad가 해당 게시물에 나열한 모든 파일 | Launchpad SHA-256, `.dsc` | 383,354,880 바이트 |
| `beluga-dbt` (Debian) | 목록의 **모든** 소스 패키지, `Built-Using` 소스 포함 (126개) | `.dsc`와 그것이 지정한 모든 파일 (snapshot.debian.org) | `.dsc` SHA-256 | 408,893,440 바이트 |

크기는 2026-12-27에 당시 커밋된 목록으로 로컬에서 빌드한 값입니다.

dpkg 데이터베이스에는 패키지별 라이선스 정보가 없으므로, Ubuntu와 Debian 번들은 추측하지 않고 모든 소스를 담습니다.
`aports` 디렉터리의 심볼릭 링크는 대상 파일의 사본으로 저장합니다.

## 포함하지 않는 것

- 배포판 패키지가 아닌 모든 것: Flink와 Debezium Connect 이미지의 Java 런타임(Temurin, GPL-2.0 with Classpath
  Exception), Java 라이브러리(jar)와 그 안의 네이티브 라이브러리, dbt 이미지의 Python 인터프리터와 Python wheel, 업스트림
  베이스 이미지에 복사된 그 밖의 파일.
- `beluga-manager-web`, `beluga-manager-domain-api`, 플랫폼이 가져오는 모든 서드파티 이미지.
- 라이선스 표현식에 GPL 계열 식별자가 없는 Alpine 패키지.

다른 곳의 문장 하나가 낡았습니다. Debezium Connect 이미지의 `/usr/share/licenses/beluga/README.md`
([레포의 사본](../images/debezium-connect/licenses/README.md))는 아직 Beluga가 "ships and mirrors no source code"
(소스 코드를 제공하거나 미러링하지 않음)라고 적고 있습니다. 지금은 이 문서의 소스를 미러링합니다. 이 파일은 고정 이미지와
바이트 단위로 비교되므로, 다음 Debezium Connect 이미지 변경 때 재고정과 함께 고칩니다.
- PGP 서명은 **검증하지 않습니다**. `.dsc`가 지정한 `.asc` 파일은 데이터로만 포함합니다. 체크섬은 파일과 같은 업스트림
  서비스에서 TLS로 받은 값입니다.

## 만드는 방법

`scripts/ci/image_source_bundle.py` (표준 라이브러리만 사용):

```bash
python3 -I scripts/ci/image_source_bundle.py select --image dbt        # 오프라인
python3 -I scripts/ci/image_source_bundle.py check-image --image dbt   # 목록과 고정 이미지 비교 (네트워크)
python3 -I scripts/ci/image_source_bundle.py build --image dbt --out /tmp/sources
```

`debezium-connect`는 GitHub API의 익명 호출 제한을 피하려면 `GITHUB_TOKEN`을 설정하세요.

- 파일 누락, `GAP:` 항목, 체크섬이나 크기 불일치, 총합 2 GiB 초과는 실행 실패이며 아무것도 게시하지 않습니다.
- tar는 결정적(이름 정렬, 타임스탬프 0)이고 manifest에도 타임스탬프가 없어, 같은 목록은 같은 artifact가 됩니다. 같은
  artifact가 이미 있으면 아무것도 하지 않습니다.
- 다른 내용이 있는 태그는 **덮어쓰지 않고** 실패합니다. 이미 번들이 있는 이미지 digest에 대해 목록이나 스크립트 변경이
  번들 내용을 바꾸면 발생합니다. 이때는 관리자가 GHCR에서 해당 패키지 버전을 삭제하고 워크플로를 다시 실행해야 합니다. 한 이미지 digest의 목록을
  바꾸는 커밋 두 개가 연달아 들어가도 같으며, 먼저 게시한 실행의 내용이 남습니다.
- 게시 전에 `check-image`가 목록을 고정 이미지의 패키지 데이터베이스(amd64, arm64)와 비교합니다. Debezium Connect
  매니페스트를 새 빌드용으로 다시 생성한 뒤(`--apk-db`)에는 차트가 그 빌드를 고정할 때까지 실패합니다.
- PR은 목록을 오프라인으로만 검사합니다. 게시는 `main`에서만 합니다. 읽기 전용 잡이 번들을 만들고, `packages: write`를
  가진 유일한 두 번째 잡이 체크섬을 검증한 뒤 게시합니다. 게시는 이미지와 이미지 digest별로 직렬화합니다.

번들을 처음 게시하기 전에 업스트림이 파일을 삭제하면 실행이 실패하며 다른 곳에서 소스를 찾아야 합니다. 게시한 뒤의 사본은
업스트림에 의존하지 않습니다. 해당 digest의 이미지를 배포하는 동안에는 오래된 `source-*` 버전을 삭제하지 마세요.
