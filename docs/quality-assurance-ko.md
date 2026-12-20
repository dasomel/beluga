# Beluga 품질 보증 계획

[English](quality-assurance-en.md) | 한국어

이 계획은 요구사항 정의부터 릴리스 이후 후속 조치까지의 품질 검토 절차를 정한다.
저장소의 기존 검증과 근거를 활용하며 CI, 라이브 클러스터 테스트, 보안 검토 또는
릴리스 책임자의 최종 결정을 대체하지 않는다.

0.2.0 라이브 검증 환경과 테스트 조건은 [Colima 단일 노드 안내](colima-single-node-ko.md)를 따른다. Vagrant 4노드 기준 환경의 재검증은 보류했다.

QA 범주별로 어떤 점검이 검증하는지와 그 범위, 환경, 통과 기준, 증거는 [릴리스 검증 매트릭스](release-verification-matrix-ko.md)에 정리했다.

## 목표와 릴리스 기준

| 목표 | 측정 기준 | 릴리스 기준 |
|------|-----------|-------------|
| 요구사항을 검증 가능하게 관리 | 수용 기준마다 담당자와 근거 출처 지정 | 범위 내 모든 요구사항을 승인하거나 예외 기록 |
| 변경사항 검토 | PR 리뷰와 저장소 필수 검증 | 릴리스 대상 커밋에서 필수 CI 모두 통과 |
| 보안·공급망 위험 확인 | SAST, 의존성 무결성, SBOM 및 provenance 근거 | 유효하고 승인자가 명시된 위험 수용이 없는 미해결 critical 항목 0건 |
| 런타임 동작 근거 확보 | 관련 `tests/*.sh` 결과와 실행 환경 | 필수 라이브 검증 통과 또는 누락 근거를 명시한 승인 예외 |
| 결함의 명시적 종결 | 담당자, 심각도, 기한, 종결 근거 | 기록되지 않은 critical 항목을 릴리스에 포함하지 않음 |
| 재현 가능한 릴리스 근거 | 커밋, 검증 결과, 근거 참조가 포함된 생성 보고서 | 검토된 입력 파일에서 생성하고 릴리스 기록과 함께 보관 |

## 단계별 검토와 책임

| 단계 | 검토 시점과 주기 | 근거 담당자 | 검토자 |
|------|------------------|-------------|--------|
| 요구사항과 변경 범위 | 이슈/변경 패키지 승인 시 및 수용 기준 변경 시 | 이슈 또는 변경 책임자 | 제품/플랫폼 책임자 |
| 아키텍처와 보안 | 보안 경계, 런타임/도구체인, 여러 컴포넌트 변경 구현 전 | 설계 책임자 | 플랫폼/보안 검토자 |
| 구현 | 모든 PR에서 코드, 매니페스트, 문서, 회귀 범위 검토 | 작성자 | 저장소 규칙이 허용하는 경우 작성자와 다른 검토자 |
| 검증 | 모든 PR 및 정확한 릴리스 커밋에서 재검증 | 변경 책임자 | 자동 검증은 CI, 라이브 검증은 플랫폼 책임자 |
| 릴리스 준비 | 각 릴리스 또는 인계 전 | 릴리스 책임자 | 담당 보안·플랫폼·데이터 책임자 |
| 열린 품질 이슈 | 매월 및 릴리스 전 | 이슈 담당자 | 품질/릴리스 책임자 |
| 생명주기 효과성 | 분기별 및 중대 장애 이후 | 품질 책임자 | 플랫폼 책임자 |

작성자는 CI 실행 URL, 테스트 산출물, 리뷰 또는 승인 예외와 같은 영구 근거 참조와
해당 근거의 커밋을 기록한다. 정적 검증 통과는 라이브 클러스터 동작의 근거가 아니다.
게이트웨이/인증 변경은 [AGENTS.md](../AGENTS.md)에 따라 서비스 직접 접근과 문서화된
진입 경로를 모두 검증한다.

새로 발견된 critical 이슈는 품질 책임자와 담당 플랫폼/보안 책임자에게 즉시 알리고,
영업일 기준 1일 내 릴리스 책임자에게 에스컬레이션한다. 기한을 넘긴 critical 또는
high 이슈는 다음 영업일에 품질 책임자와 담당 플랫폼/보안 책임자에게 에스컬레이션한다.
medium 또는 low 이슈가 달력 기준 30일 넘게 지연되면 프로젝트 책임자에게 올린다.
지정된 위험 소유자만 기한 연장이나 위험 수용을 승인할 수 있으며, 결정과 변경된 날짜를
이슈에 기록한다. 미해결 critical 이슈는 대상 릴리스에 대한 유효한 위험 수용이 없으면
릴리스 준비 상태를 차단한다.

## 품질 이슈와 시정 조치 기록

각 이슈는 GitHub Issue 또는 릴리스 QA 입력 기록에서 추적한다. 고유 ID, 심각도
(`critical`, `high`, `medium`, `low`), 담당자, 기한과 다음 상태 중 하나를 기록한다.

- `open`: 시정 조치가 남아 있다. 다음 조치와 기한을 기록한다.
- `accepted`: 승인자, 사유, 만료일이 있는 명시적 위험 수용 아래 남아 있다. 만료된
  위험 수용은 릴리스 근거가 되지 않는다.
- `closed`: 종결 근거와 종결을 확인한 사람을 기록한다.

책임 있는 위험 소유자가 승인 만료 전에 위험을 명시적으로 수용하지 않으면 미해결
critical 이슈는 릴리스 준비를 차단한다. 위험 수용에는 보고서 이름과 정확한 후보 커밋을
명시해야 하며 생성기는 다른 후보에 대한 승인을 거부한다. 위험 수용으로 필수 검증의
실패를 면제할 수 없다. 종결 근거가 보고서 커밋에 적용되지 않으면 이슈를 다시 연다.

## 릴리스·정기 QA 보고서

후보 커밋에서 실제 실행한 검증을 JSON 근거 파일에 기록한다. 입력 형식과 검증 규칙은
[`scripts/generate_release_qa_report.py`](../scripts/generate_release_qa_report.py)에
구현되어 있다. 이 도구는 검증을 실행하거나 결과를 추정하지 않는다. 각 검증에는 결과,
담당자, 근거 참조가 필요하다. 생성 결과를 다시 만들 수 있도록 입력 파일도 릴리스
기록과 함께 보관한다.

JSON 입력은 `report` 객체(`name`, `type`, 40자리 소문자 `commit`, `report_date`,
`environment`, `owner`), 비어 있지 않은 `checks` 배열(`name`, `category`, `phase`,
`result`, `owner`, `evidence`), 선택적인 `findings` 배열로 구성한다. `type`은
`release` 또는 `periodic`이며, 정기 보고서에는 `period_start`와 `period_end`도 필요하다.
모든 보고서에 functional, security, data-quality, performance, operations 근거가
표시되어야 한다. 적용할 수 없는 범주는 보고서 이름과 커밋에 연결된 승인 `waived` 항목으로
기록한다. 검증 결과는 `pass`, `fail`, `waived`이며, `waived`에는 승인자, 사유, 만료일,
보고서 이름, 정확한 커밋이 필요하다. 각 이슈에는
`id`, `severity`, `status`, `owner`, `due_date`, `summary`가 필요하다. 종결된 이슈는
`closure_evidence`와 `verified_by`, 승인된 이슈는 승인자·사유·만료일을 포함한
`risk_acceptance`와 보고서 이름·정확한 커밋이 필요하다.

```bash
python3 scripts/generate_release_qa_report.py \
  --input path/to/qa-evidence.json \
  --output path/to/qa-report.md
```

보고서에는 기준 커밋, 검증 결과, 이슈 상태, 유효한 위험 수용, 계산된 준비 상태가
기록된다. `NOT READY`는 시정 조치 또는 유효한 위험 수용이 필요하다는 뜻이며, 릴리스
승인이 아니다. 릴리스 책임자는 보고서를 검토하고 최종 결정을 별도로 기록한다.

### 라이브 실행에서 릴리스 인수 보고서 생성

`make acceptance-report`(이슈 #23)는 한 커밋에 대해 라이브 run-all 검증을 실행하고 JSON 기록을
대신 채운다.

```bash
KUBECONFIG=/tmp/beluga-kubeconfig.yaml make acceptance-report RELEASE_REV=<40자리 sha> \
  ACCEPTANCE_OWNER=<이름> ACCEPTANCE_ENV="<클러스터 설명>" \
  PREFLIGHT_META=dist/preflight/drift-<sha12>-<UTC>.json.meta.json   # 선택(아래 참고)
```

`PREFLIGHT_META`는 생략할 수 있지만, 그러면 실행은 항상 exit 1로 끝난다. `make:release-preflight`는
릴리스 필수 항목이라 실행되지 않음으로 기록되고, 테스트 결과와 상관없이 `fail` 점검으로 계산된다.

`RELEASE_REV`에서 깨끗하게 체크아웃된 트리가 필요하며, 아니면 exit 2로 끝난다. `tests/run-all.sh`가
호출하는 매트릭스 항목을 하나씩 실행하고 결과를 기록한다. exit 0은 통과, 0이 아닌 종료 코드나
타임아웃은 실패다(테스트당 `ACCEPTANCE_TIMEOUT`초, 기본 1800). 플래그가 없는 opt-in 항목은
`not-run`으로 기록하고 점검으로 넣지 않는다. 실행되지 않은 릴리스 필수 항목(현재는
`PREFLIGHT_META`가 없을 때의 `make:release-preflight`뿐)은 이유를 적은 증거와 함께 `fail` 점검이
된다. 테스트별 로그, `results.json`, `qa-input.json`(실행한 항목마다 점검 하나, phase
`release-acceptance`, evidence = `<로그> sha256:<hex>`, 로그에 SKIP 줄이 있으면 매트릭스 통과 기준과
대조하라는 메모 추가), `qa-report.md`를 `dist/acceptance/<sha12>-<UTC>/`에 쓴다. 보고서는 위 생성기가 렌더링하므로 준비 여부도 생성기가
판정한다. 실행기는 면제, 승인, 이슈를 쓰지 않는다. 실행한 점검이 없는 범주(현재 `performance`)가
있으면 보고서는 `NOT READY`다. 릴리스 책임자가 결정하면 승인된 `waived` 점검이나 이슈를
`qa-input.json`에 추가하고 생성기를 다시 실행한다. 스크립트 자신의 종료 코드는 릴리스 필수 항목이
모두 실행되고 통과하면 0, 하나라도 실패하거나 실행되지 않으면 1, 실행을 검증할 수 없으면 2다.
`make`를 거치면 실패는 모두 make의 exit 2가 되고, 스크립트의 코드는 `ACCEPTANCE ... (exit N)` 줄과
make의 `Error N`에 출력된다. 기록된 실행에서 클러스터 없이
`qa-input.json`과 `qa-report.md`를 다시 만들려면:

```bash
python3 scripts/release/acceptance_run.py --from-results dist/acceptance/<run>/results.json
```

`results.json`의 스키마는 `beluga-acceptance-results/v2`다. preflight meta 파일의 경로와 sha256,
그리고 드리프트 보고서 파일이 있었다면 그 sha256을 기록한다. `--from-results`는 드리프트 보고서
해시가 없는 v1 기록도 읽고, 그 밖의 스키마는 exit 2로 거부한다. 기록된 meta 파일이 아직 있으면
sha256이 일치해야 하고, 저장된 필드가 파일 내용과 같아야 하며, 라이브 실행과 같은 규칙으로 파일에서
판정을 다시 도출한다. 기록된 드리프트 보고서 해시는 그 파일이 있으면 다시 확인하고, 없으면 증거에
`[drift report not available, not re-checked]`라고 표시한다. 하나라도 어긋나거나, 기록된 경로가
있지만 일반 파일이 아니면(디렉터리, FIFO, 장치) exit 2다. meta 파일이 없으면 저장된 필드만 확인하고, 출력과 preflight 점검의 증거에
`preflight verified from stored fields only (meta file not available)`라고 표시한다.

보고서 생성기 회귀 검증:

```bash
make test-qa-report
```
