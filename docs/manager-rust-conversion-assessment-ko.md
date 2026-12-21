# Beluga Manager의 Rust 전환 검토 (제안)

[English](manager-rust-conversion-assessment.md) | 한국어

> **상태: 검토만 했다. 결정된 것도 구현된 것도 없다.** 이 문서는 TypeScript manager(`manager/`)를 Rust로 전환할지에 대한
> 검토를 기록한다. 코드, 매니페스트, 스크립트, 게이트, `VERSIONS.md` 값을 바꾸지 않았고 프로토타입도 만들지 않았다.
> 저장소 사실은 2026-12-21의 `origin/main` 커밋 `9fd5cb2c`에서 읽었다. 런타임 사실은 같은 날 라이브 Vagrant 클러스터에서
> 읽기 전용 `kubectl top`으로 읽은 한 가지뿐이다. 서술마다 근거 태그를 붙였다: **[repo]** 이 저장소의 파일에서 읽음,
> **[live]** 클러스터에서 측정함, **[local, 미커밋]** 로컬 워크트리에만 있는 미커밋 Rust crate에서 읽음(커밋·원격 브랜치가 없어 다른 사람이 검토할 수 없고, 리뷰 결과·경고에 관한 일부 서술은 파일이 아닌 작업 기록에서 옴), **[general]** 일반적인 엔지니어링 지식으로 **이 저장소에서는 검증하지 않음**.

## 1. 질문과 결과

질문은 manager를 Rust로 전환할지였다. 검토 결과 **지금 전체를 전환할 만한 동기는 충분하지 않다.** 합격 기준이 분명하고
비용이 낮은 쪽은 `policy-compiler` 하나뿐이다. `domain-api`는 동기를 먼저 명시해야 비용을 들일 가치가 있고, `web`은
TypeScript로 둔다. 이것은 소유자에게 하는 권고이지 결정이 아니다([7절](#7-소유자-결정-미결정) 참고).

## 2. 현재 상태 [repo]

| 패키지 | 규모(테스트 제외 소스) | 비고 |
|---|---|---|
| `domain-api` | 약 10,600줄 | Hono + `@hono/zod-openapi`(ADR-0002); `createRoute` 정의 26개(라우트 파일 14개); `zod`를 쓰는 비테스트 파일 39개; 테스트 파일 55개; 직접 의존성 9개(`hono`, `@hono/node-server`, `@hono/swagger-ui`, `@hono/zod-openapi`, `diff`, `jose`, `pg`, `yaml`, `zod`); `node:http(s)` 기반 91줄 Kubernetes 클라이언트 |
| `policy-compiler` | 약 1,700줄 | CLI(`policyctl`); 테스트 파일 12개; 직접 의존성 2개(`yaml`, `zod`) |
| `web` | 약 10,000줄, 테스트 약 6,600줄 | React SPA; 테스트 파일 50개(axe 접근성 smoke 포함) |

어떤 이식이든 제약이 되는 결합:

- **web이 domain-api의 타입을 가져온다.** web은 `@beluga-manager/domain-api/schema`에서 44곳에서 가져오므로, zod 스키마는 두
  패키지가 공유하는 계약이다 [repo].
- **정책 컴파일러가 생성기를 거쳐 API에 연결된다.** `manager/scripts/generate-overview-policy.ts`가 `policy-compiler`의
  `compileAll`·`declarationSchema`와 `domain-api`의 `PolicyProjection` 타입을 가져와 `domain-api` 안에
  `overviewPolicy.generated.ts`를 쓴다. 따라서 컴파일러는 API와 독립이 아니다 [repo]. 생성기는 전부 읽지 않았다.
- **플랫폼 게이트가 컴파일러를 호출한다.** `tests/14-policy-compiler-seam.sh`가 `npm run policyctl`을 실행해 결과를 커밋된
  생성 파일(`trino.rego`, `db-roles.sql`의 생성 구간)과 바이트 단위로 비교한다. CI 밖에서는 `manager/`나 npm이 없으면 라이브
  재컴파일을 건너뛴다 [repo].
- **OpenAPI 문서에는 고유한 의미가 있다.** `domain-api/src/app.ts`의 주석은 `app.doc()`이 3.0 방식 `nullable: true`
  스키마를 낸다고 기록하고, 코드는 `app.doc31()`로 이를 우회한다. 생성기가 바뀌면 계약이 미묘하게 달라질 수 있다 [repo].

측정한 자원 사용 [live]: 2026-12-21의 `kubectl top`에서 `manager-domain-api`는 CPU 1m, 43 MiB, `manager-web`은 4 MiB였다.
비교하면 Kafka 브로커는 각각 약 1.1~1.2 GiB, `cert-manager`는 20~50 MiB, Alertmanager는 14 MiB였다. 부하가 낮은 개발
클러스터의 한 번 측정한 값이라 부하 상황의 동작은 알 수 없다.

## 3. 전환의 강점

- **런타임 이미지와 공격 표면이 줄어든다.** 정적 바이너리로 바꾸면 런타임 이미지에서 Node, npm, shell이 빠지고 에어갭 원칙에도
  맞는다 [general]. 크기 이득은 측정하지 않았다.
- **타입이 도메인 모델과 맞는다.** 완전 일치(`match`)를 강제하는 enum과 엄격한 역직렬화는 health, outcome, degraded 상태
  어휘에 잘 맞는다. #44와 #77용으로 쓴 Rust crate는 알 수 없는 필드와 중복 키 거부를 거의 공짜로 얻었다. TS 코드는 zod 스키마마다
  같은 엄격함을 직접 요구해야 한다 [local, 미커밋].
- **API의 Node 메이저 승급이 사라진다.** v0.3.0 갱신의 Node 22→26 이전이 반복되는 비용의 예다 [repo].
- **컴파일러에는 바이트 단위 합격 기준이 이미 있다.** 커밋된 생성 파일과 test 14가 이식 결과의 재현 여부를 바로 알려 준다
  [repo].
- **게이트가 컴파일러의 npm 의존을 버릴 수 있다.** seam 검사를 Node와 npm 없이 돌릴 수 있다 [general, 위 항목에서 따라 나옴].

## 4. 전환의 약점

- **자원 이득이 작다.** API가 이미 43 MiB이고, 브로커 하나가 1 GiB를 넘는 클러스터에서 줄어드는 양은 수십 MiB 정도일 것이다
  [live; 절감량 자체는 측정이 아닌 추정].
- **언어가 하나 늘고 기존 도구도 남는다.** web은 어차피 Node와 npm이 필요하므로 npm 게이트(`audit`, 라이선스, quarantine)는
  남고, 그 위에 Rust toolchain과 게이트가 더해진다. 플랫폼은 이미 Bash, Helm, Python, TypeScript를 섞어 쓴다 [repo].
- **Cargo 쪽 게이트가 npm보다 약하다.** `scripts/ci/check-quarantine.py`가 지원하는 생태계는 `upstream-artifact`,
  `oci-image`, `pypi`, `npm`, `github-action`이고 cargo는 없다. npm에는 취약점 검사(`check-dependency-vulnerabilities.mjs`)와
  라이선스 검사가 있다. 커밋되지 않은 #77 워크트리의 Rust crate는 라이선스 허용 목록 테스트와 Dependabot 항목을 더하지만
  취약점·quarantine 게이트는 없다. Trivy가 `Cargo.lock`을 스캔하는지는 검증하지 못했다 [repo].
- **재작성 범위가 크다.** 라우트 정의 26개, zod를 쓰는 파일 39개, 테스트 파일 55개, JWT·RBAC 코드, 모든 업스트림 어댑터가
  대상이다. web의 타입 import 44곳은 `/api/v1/openapi.json`에서 생성하는 단계가 새로 필요하고, OpenAPI 문서는 전후 대조
  테스트가 필요하다 [repo].
- **Kubernetes 클라이언트가 깔끔하게 옮겨지지 않는다.** 지금은 91줄이다. Rust에서는 직접 다시 쓰거나 `kube-rs` 같은 큰
  의존성으로 바꿔야 한다 [현재 크기는 repo, 대안은 일반 지식].
- **의존성 수가 줄지 않을 수 있다.** `datagokr` crate 하나만으로도 HTTP 클라이언트와 XML 파서에 55개 패키지가 잠긴다.
  TLS가 있는 웹 서버, DB 드라이버, JWT를 합치면 `domain-api`의 직접 의존성 9개가 시사하는 것보다 많이 잠길 수 있다
  [55는 local, 미커밋; 나머지는 일반 지식]. 프로토타입에서 `cargo tree`로만 답할 수 있다.
- **업그레이드 부담은 사라지지 않고 옮겨간다.** 진행 중인 Rust crate에서 이미 의존성이 요구하는 최소 Rust 버전 1.88, 숨겨야
  했던 `ring` deprecation 경고, 새로 잠근 `Cargo.lock`의 쿨링 규칙 위반이 나왔다 [local, 미커밋].
- **Rust가 논리·개인정보 버그를 없애 주지는 않는다.** `access-log-chain` crate의 첫 리뷰는 오류 메시지가 입력값을 그대로
  반복해서 FAIL이었다. 메모리 안전과 타입은 도움이 되지만 독립 리뷰는 여전히 필요하다 [local, 미커밋].
- **소유자의 숙련도를 알 수 없다.** 장기 유지보수 비용이 여기에 달렸는데 저장소에는 그에 관한 정보가 없다.

## 5. 선택지

| 선택지 | 의미 | 주된 선행 조건 | 평가 |
|---|---|---|---|
| A. TypeScript 유지 | 스택을 유지하고 계속 올린다 | 없음 | 기본값. 바꿀 동기를 찾지 못했다 |
| B. `policy-compiler`만 포팅 | 생성 파일을 바이트 단위로 재현하는 Rust `policyctl` | overview-policy 생성기 처리 방식 결정(TS 생성기가 읽을 JSON을 내보내거나 생성기도 포팅) | 소유자가 게이트에 Rust를 원한다면 가장 싸고 검증이 잘 되는 첫 단계 |
| C. `domain-api`를 단계적으로 포팅 | ADR-0002를 대체하는 새 ADR, 이후 같은 OpenAPI 문서 뒤에서 어댑터나 라우트 그룹 단위로 하나씩 | 명시된 동기, 측정한 프로토타입, OpenAPI 대조 테스트, web용 타입 생성 단계 | 구체적인 동기가 있을 때만 |
| D. 전체 포팅 | 세 패키지 모두 | C의 모든 조건과 web에 대한 결정 | 권장하지 않는다. web은 얻는 것이 없다 |

## 6. 판단 방법(수행하지 않음)

프로토타입은 만들지 않았다. 소유자가 근거를 원한다면 가장 작은 유용한 실험은 `domain-api`의 수직 슬라이스다. health 라우트와
Keycloak JWT 검증을 저장소 밖의 임시 디렉터리에서 만들고 TypeScript 버전과 다음 항목을 비교한다.

1. 잠긴 패키지 수(`cargo tree`)와 같은 라우트의 npm 클로저
2. 같은 요청 부하에서의 런타임 이미지 크기와 상주 메모리
3. 전체 빌드 시간과 증분 빌드 시간
4. 해당 라우트의 OpenAPI 문서가 현재와 같은지
5. 바뀌지 않은 web이 생성된 타입을 어떻게 쓰는지

숫자가 소유자가 밝힌 동기(이미지 축소, 공급망, 단일 언어)를 뒷받침하지 않으면 선택지 A를 유지한다.

## 7. 소유자 결정(미결정)

| ID | 결정 | 비고 |
|---|---|---|
| OD-RUST-1 | 전환할 구체적인 동기가 있는가(이미지 크기, 공급망, 언어 통일, 그 밖)? | 없으면 선택지 A |
| OD-RUST-2 | 소유자의 장기 계획에 Rust 유지보수가 받아들여지는가? | 숙련도를 알 수 없다 |
| OD-RUST-3 | 선택지 B를 승인하는가? | 플랫폼 게이트가 호출하는 컴파일러를 대체한다. [2절](#2-현재-상태-repo)의 생성기 결합에 대한 결정이 필요하다 |
| OD-RUST-4 | 선택지 C를 위해 ADR-0002를 대체하는 새 ADR을 승인하는가? | 백엔드 기술과 공개 API 변경은 설계 변경이다(`manager/AGENTS.md`) |
| OD-RUST-5 | 어떤 Cargo 게이트를 먼저 요구하는가? | 취약점 스캔, quarantine 생태계 `cargo`, `Cargo.lock`의 SBOM·라이선스 적용 범위 |
| OD-RUST-6 | 시기 | 검토는 v0.3.0 갱신을 TypeScript로 먼저 마치기를 권한다 |

## 8. 이 검토가 하지 않은 것

라우트 핸들러, 어댑터, 테스트는 파일 수 외에는 읽지 않았고 overview-policy 생성기도 전부 읽지 않았다. 아무것도 빌드하지
않았고 `kubectl top` 한 번 외에는 측정하지 않았으며, 언급한 Rust 대안들의 crate 버전도 확인하지 않았다. **[general]**
태그가 붙은 서술은 이 저장소의 결과가 아니라 일반적인 엔지니어링 지식이다.
