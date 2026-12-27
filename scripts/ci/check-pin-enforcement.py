#!/usr/bin/env python3
"""#103: Helm 차트 버전 + 컨테이너 이미지 고정(pin)을 fail-closed로 강제한다.

1) Helm 차트: scripts/ tests/ demo/ 셸의 원격 차트(`repo/chart`, `oci://`) 설치는 정확한
   버전(`--version X.Y.Z`)이 있어야 한다(없음/latest/범위/변수 모두 FAIL). ArgoCD Application의
   `chart:` 소스는 정확한 targetRevision, Chart.yaml dependencies는 정확한 version이어야 한다.
   `path:` 소스(이 저장소 자신의 차트, targetRevision HEAD)는 GitOps 자기 참조라 의도적으로 제외한다.
2) 이미지: 렌더된 차트/평문 매니페스트/Airflow DAG의 모든 이미지는 명시적 non-latest 태그여야 하며
   (분류는 check-image-tag-immutability.py를 재사용), digest 없는 저장소는 보고하되
   image-digest-baseline.yaml에 있는 것만 허용한다.
3) D-UPS-15: digest로 고정된 배포 이미지는 그 digest가 VERSIONS.md 표의 `repo:tag@sha256:` 고정과 정확히
   같아야 한다(다른 유효 digest로의 치환 = FAIL). 같은 repo:tag에 digest가 둘 이상 기록돼도 FAIL.
4) D-UPS-16: 저장소의 모든 Dockerfile(check-upstream-artifacts.py와 같은 탐색)의 외부 베이스(`FROM`,
   `COPY --from=`, `RUN --mount=...,from=`)는 VERSIONS.md 표 행의 `<Dockerfile 경로> FROM <repo:tag@sha256:>` 기록과
   정확히 같아야 한다(다른 digest·미기록·태그만·해석 불가 ARG = FAIL, 쓰이지 않는 기록도 FAIL). Application의
   spec.sourceHydrator, 원격 `chart:` 소스, path 없는 소스, ApplicationSet처럼 게이트가 렌더하지 않는 형태는 FAIL.
5) D-UPS-17: scripts/·csp/의 부트스트랩 이미지(`--image=`, `*IMAGE*=` 기본값, heredoc `image:`, 오버레이·매니페스트의
   image/env/Secret·ConfigMap *IMAGE* 값)는 VERSIONS.md 표 행의 `<경로> IMAGE <repo:tag@sha256:>` 기록과 같아야 한다(태그만·
   다른 digest·미기록·해석 불가 변수 = FAIL, 쓰이지 않는 기록도 FAIL, 배포 고정과 다른 digest도 FAIL). 잠긴 업스트림
   아티팩트(configs/upstream-artifacts.sha256)마다 bootstrap-upstream-images.yaml에 같은 SHA-256과 이미지 목록이 있어야 한다.
6) D-UPS-18: 저장소 Dockerfile의 ONBUILD는 FAIL. 저장소의 빌드 호출(셸·Makefile의 `--build-arg`, 워크플로
   build-push-action `build-args`, Compose `build.args`)이 FROM이 확장하는 ARG를 넘기면 그 값이 고정된 기본값과 같아야
   한다(다른 값·변수·환경 전달 = FAIL). `BUILDKIT_SYNTAX`, `--build-context`/`build-contexts`/`additional_contexts`,
   `dockerfile_inline`, bake(명령·액션·파일)는 게이트가 따라가지 않으므로 FAIL. D-UPS-17 스캔 루트에 tests/를 더해
   라이브 테스트 프로브 이미지도 같은 `<경로> IMAGE <pin>` 기록과 같아야 한다.
7) D-UPS-19: 내용 기반 Dockerfile 탐지는 `# escape=` 지시문(백틱 이어쓰기), UTF-8이 아닌 파일, 4 MiB 상한 초과 파일
   (첫 명령을 정할 수 없으면 fail closed)도 덮고, 스캔 파일 집합은 Git 목록(추적 + 무시되지 않은 미추적)이다. CI에서
   Git이 저장소를 나열하지 못하면 FAIL.
8) D-UPS-20: 부트스트랩 이미지 잠금의 남은 한계를 닫는다(모두 fail closed). `kubectl patch` 본문(-p, JSON 6902 value,
   Secret/ConfigMap의 *IMAGE* 데이터)을 읽고 읽을 수 없는 본문은 FAIL; *IMAGE* 변수의 환경 변수 재정의(`${X:-기본값}` 등)와
   조건부·사용 뒤 대입은 FAIL; scripts/·csp/의 Python도 같은 규칙으로 스캔; Kustomize 로컬 `resources`/`bases`를 따라가
   스캔하고 JSON 6902 copy/move는 FAIL. 베이스 잠금은 `.gitmodules`·gitlink, 서드파티 `# syntax=` 프런트엔드 파일,
   SHLEX_MAX_CHARS를 넘는 줄(shlex가 이차 시간)도 fail closed.

D3: 환경변수 PIN_BASE_REF(예: origin/main)가 있으면 베이스 ref의 베이스라인/천장 대비 증가를 FAIL한다.
없으면 명시적으로 skip(로컬 실행 보호). CI는 전체 이력을 가져오고 PR 이벤트의
base.sha를 PIN_BASE_REF로 넘겨 이동하는 브랜치 대신 해당 PR 기준 커밋과 비교한다.

D1: 래칫 — 베이스라인 항목 수는 코드의 BASELINE_CEILING과 정확히 같아야 한다. 새 미고정 저장소는
베이스라인 추가(=천장 초과)가 필요해 코드 리뷰에서 드러나고, digest 고정으로 사라진 항목은
stale로 FAIL이라 반드시 삭제(=천장 하향)해야 한다. 탈출구: digest로 고정한 뒤 항목을 지우고 천장을 낮춘다.
"""
from __future__ import annotations

import ast
import base64
import functools
import importlib.util
import json
import os
import re
import shlex
import subprocess
import sys
import tempfile
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: install requirements-ci.txt with --require-hashes for PyYAML", file=sys.stderr)
    sys.exit(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
BASELINE_PATH = Path(__file__).resolve().parent / "image-digest-baseline.yaml"
MIN_SHELL_CHART_REFS, MIN_APPLICATIONS, MIN_CHART_YAMLS = 3, 3, 2  # D2: cilium+metallb+flink; 3 Applications; 2 charts
BASELINE_CEILING = 0  # D-UPS-10: all 18 formerly tag-only chart image repositories are digest-pinned.
SHELL_DIRS = ("scripts", "tests", "demo")
EXACT_VERSION = re.compile(r"v?\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?")
REMOTE_CHART = re.compile(r"(?:[A-Za-z0-9][A-Za-z0-9._-]*/[A-Za-z0-9][A-Za-z0-9._-]*|https?://\S+|oci://\S+)", re.I)
HELM_CMD = re.compile(r"(?:^|[;&|(]\s*|\bthen\s+|\bif\s+!?\s*)(?:sudo\s+)?(?P<h>helm)\s+(?:upgrade|install|pull|template|show|fetch)\b")
BOOL_FLAGS = {"--install", "-i", "--create-namespace", "--wait", "--atomic", "--dry-run", "--devel", "--untar"}


def _load_immutability():
    spec = importlib.util.spec_from_file_location(
        "check_image_tag_immutability", Path(__file__).resolve().parent / "check-image-tag-immutability.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------- helm charts
LOCAL_VAR_PATH = re.compile(r"\$\{?[A-Za-z_]*(?:ROOT|DIR)\}?/")
# D-UPS-9: an upstream chart archive fetched by fetch_verified into the bootstrap's FETCH_DIR; the exact version is
# part of the file name and the archive's SHA-256 is locked in configs/upstream-artifacts.sha256.
VERIFIED_ARCHIVE = re.compile(r"\$\{FETCH_DIR\}/[A-Za-z0-9][A-Za-z0-9._-]*-\d+\.\d+\.\d+(?:-helm)?\.tgz")


def _positionals(tokens: list[str]) -> list[str]:
    out, skip = [], False
    for tok in tokens:
        if skip:
            skip = False
        elif tok.startswith("-"):
            skip = "=" not in tok and tok not in BOOL_FLAGS
        else:
            out.append(tok)
    return out


def check_shell_helm(rel: str, text: str, root: Path = REPO_ROOT) -> tuple[int, list[str]]:
    """Return (remote chart refs seen, errors) for one shell script. Anything unparsable fails closed."""
    seen, errors = 0, []
    joined = re.sub(r"\\\n", " ", text)
    for number, raw in enumerate(joined.splitlines(), 1):
        line = raw.strip()
        match = HELM_CMD.search(line)
        if line.startswith("#") or not match:
            continue
        try:
            tokens = shlex.split(line[match.start('h'):], comments=True)
        except ValueError as exc:
            errors.append(f"{rel}:{number}: unparsable helm command ({exc}) — cannot verify chart pin")
            continue
        version = None
        for i, tok in enumerate(tokens):
            if tok == "--version" and i + 1 < len(tokens):
                version = tokens[i + 1]
            elif tok.startswith("--version="):
                version = tok.split("=", 1)[1]
            elif tok == "--devel":
                errors.append(f"{rel}:{number}: --devel selects pre-release charts (floating)")
        pos = _positionals(tokens[1:])
        idx = 1 if pos[0] in ("pull", "fetch") else 2
        if len(pos) <= idx:
            continue
        chart = pos[idx]
        if VERIFIED_ARCHIVE.fullmatch(chart):
            seen += 1
            continue
        if REMOTE_CHART.fullmatch(chart) and not (root / chart).is_dir():
            seen += 1
            if version is None:
                errors.append(f"{rel}:{number}: helm chart {chart} has no --version (floating)")
            elif not EXACT_VERSION.fullmatch(version):
                errors.append(f"{rel}:{number}: helm chart {chart} version '{version}' is not an exact version")
        elif "$" in chart and not LOCAL_VAR_PATH.match(chart):
            errors.append(f"{rel}:{number}: helm chart '{chart}' is variable-built — cannot verify it is local or pinned")
    return seen, errors


def check_application(rel: str, doc: object) -> tuple[int, list[str]]:
    """Return (chart sources seen, errors) for one ArgoCD Application document."""
    if not isinstance(doc, dict) or doc.get("kind") != "Application":
        return 0, []
    spec = doc.get("spec") or {}
    sources = list(spec.get("sources") or []) + ([spec["source"]] if spec.get("source") else [])
    seen, errors = 0, []
    for src in sources:
        if not isinstance(src, dict) or "chart" not in src:
            continue
        seen += 1
        rev = str(src.get("targetRevision") or "")
        if not EXACT_VERSION.fullmatch(rev):
            errors.append(f"{rel}: chart '{src['chart']}' targetRevision '{rev}' is not an exact version")
    return seen, errors


def check_chart_yaml(rel: str, doc: object) -> tuple[int, list[str]]:
    deps = doc.get("dependencies") if isinstance(doc, dict) else None
    seen, errors = 0, []
    for dep in deps or []:
        seen += 1
        ver = str(dep.get("version") or "")
        if not EXACT_VERSION.fullmatch(ver):
            errors.append(f"{rel}: dependency '{dep.get('name')}' version '{ver}' is not an exact version")
    return seen, errors


def scan_charts(root: Path = REPO_ROOT, mins: tuple[int, int, int] = (MIN_SHELL_CHART_REFS, MIN_APPLICATIONS, MIN_CHART_YAMLS)) -> list[str]:
    errors, shell_refs, apps = [], 0, 0
    for d in SHELL_DIRS:
        for path in sorted((root / d).rglob("*.sh")):
            n, errs = check_shell_helm(str(path.relative_to(root)), path.read_text(encoding="utf-8"), root)
            shell_refs += n
            errors += errs
    app_files = sorted(p for ext in ("*.yaml", "*.yml") for p in (root / "gitops" / "apps").rglob(ext))
    for path in app_files:
        for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
            apps += 1 if isinstance(doc, dict) and doc.get("kind") == "Application" else 0
            errors += check_application(str(path.relative_to(root)), doc)[1]
    charts = sorted(p for ext in ("Chart.yaml", "Chart.yml") for p in (root / "gitops" / "charts").rglob(ext))
    for path in charts:
        errors += check_chart_yaml(str(path.relative_to(root)), yaml.safe_load(path.read_text(encoding="utf-8")))[1]
    # fail closed on silently vanished coverage (D2: minimums are the counts known at #103 landing)
    for label, got, minimum in (("pinned helm chart refs in shell (remote or verified archive)", shell_refs, mins[0]),
                                ("ArgoCD Applications", apps, mins[1]), ("Chart.yaml files", len(charts), mins[2])):
        if got < minimum:
            errors.append(f"only {got} {label} found, expected at least {minimum} — coverage silently vanished")
    print(f"Helm pins: {shell_refs} pinned chart ref(s) in shell, {apps} Application(s), {len(charts)} Chart.yaml")
    return errors


# D4 + D-UPS-16 (#103): Dockerfile base lock. Every external image a Dockerfile builds from (`FROM`, `COPY --from=`,
# `RUN --mount=...,from=`) must be a literal `repo:tag@sha256:<64 hex>` that equals the one VERSIONS.md record for
# that Dockerfile: a backticked `<Dockerfile path> FROM <repo:tag@sha256:...>` token in a table row (the row of the
# image the Dockerfile builds). The record is per Dockerfile because one mutable tag is legitimately pinned to
# different digests in different Dockerfiles (python:3.12-slim); the deployed-image lock above never reads these
# tokens (its pin pattern needs the repository right after the backtick). Stage names and `scratch` are internal.
# Instructions are joined with the BuildKit-faithful parser of dockerfile_verified_downloads.py (D-UPS-14), and its
# character/directive/keyword rules apply, so this gate and BuildKit read the same `FROM` lines. A `FROM` that uses a
# global `ARG` (`$NAME`/`${NAME}`) is accepted only when the ARG's default, declared before the first `FROM`, is a
# literal that resolves to a recorded pin or a stage; any other expansion fails closed. A `--build-arg` override of such
# an ARG in a repository build invocation is checked by scan_build_overrides (D-UPS-18), and ONBUILD fails closed.
def _load_verified_downloads():
    spec = importlib.util.spec_from_file_location(
        "dockerfile_verified_downloads_pin", Path(__file__).resolve().parent / "dockerfile_verified_downloads.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


VD = _load_verified_downloads()
MIN_DOCKERFILES, MIN_EXTERNAL_BASES = 5, 7  # D-UPS-16: 5 Dockerfiles, 7 external FROM lines at landing
IMAGE_PIN = re.compile(r"(?P<repo>[A-Za-z0-9][A-Za-z0-9./_-]*):(?P<tag>[A-Za-z0-9._-]+)@(?P<digest>sha256:[0-9a-f]{64})")
BASE_RECORD = re.compile(r"`(?P<file>[A-Za-z0-9._/-]+) FROM (?P<ref>[^`\s]+)`")
BASE_RECORD_LOOSE = re.compile(r"`[^`]*\bFROM\b[^`]*`")
ARG_REF = re.compile(r"\$(?:\{(?P<b>[A-Za-z_][A-Za-z0-9_]*)\}|(?P<n>[A-Za-z_][A-Za-z0-9_]*))")


# D-UPS-18 (second review fix): discovery is content-based as well as name-based. Any file whose text parses as a
# Dockerfile (its first instruction after comments, blank lines and parser directives is FROM, or one or more ARG
# followed by FROM, with a Dockerfile-shaped FROM: optional --flags, one image word, optional `AS name`) is under the
# base lock whatever its name, so a build of `build.txt` or of a stdin-fed copy saved under another name cannot escape
# it. A `terraform` directory is no longer skipped (D-UPS-16 skipped it).
# D-UPS-19 (review Low notes) closes four detection escapes, each fail closed:
# - file set: the files Git tracks plus untracked files Git does not ignore (`git ls-files --cached --others
#   --exclude-standard`), so only Git-ignored paths are skipped. `.git` is never listed; `.terraform/` (the provider
#   cache), `.claude/` (agent settings and worktrees) and `manager/node_modules/` are skipped only because they are
#   ignored, and a committed file under any of them (`images/node_modules/build.txt`) is scanned. When Git cannot list
#   the repository root under CI (CI or GITHUB_ACTIONS set) the gate fails; outside CI, or for a root that is not a
#   Git work tree (test fixtures, a container that cannot see the worktree's Git directory), it walks the tree and
#   skips the four directory names in LOCAL_FALLBACK_SKIP_PARTS instead, and says so.
# - escape directive: a leading `# escape=` directive (any case or spacing) makes detection also join lines on a
#   backtick, so "# escape=`" + "FROM `" + "  python:3.12-slim" is detected; the base lock then rejects the directive.
# - encoding: a file that is not valid UTF-8 is decoded with surrogateescape for detection (BuildKit does not check
#   the encoding), and if it parses as a Dockerfile the base lock fails it as not valid UTF-8.
# - size: a file over DOCKERFILE_CONTENT_MAX_BYTES is judged by its leading region; when its first non-ARG
#   instruction is not complete within that region it is treated as a Dockerfile (the base lock then reads all of it).
LOCAL_FALLBACK_SKIP_PARTS = {".terraform", "node_modules", ".git", ".claude"}
DOCKERFILE_SKIP_PARTS = LOCAL_FALLBACK_SKIP_PARTS  # name kept for callers; applies to the non-Git fallback only
DOCKERFILE_CONTENT_MAX_BYTES = 4 * 1024 * 1024
FROM_IMAGE_WORD = re.compile(r"[A-Za-z0-9$_{][^\s]*")
ESCAPE_CHARS = ("\\", "`")
# D-UPS-20 (#103, D-UPS-19 Low notes): (a) a file that selects a BuildKit frontend other than the allowed
# `docker/dockerfile:1` (a leading `# syntax=<ref>` or `// syntax=<ref>` comment line, or a JSON object with a "syntax"
# key, read like VD.directive_findings) is Dockerfile-shaped whatever its body, because that frontend, not the
# Dockerfile parser, decides what the body means; the base lock then rejects the directive. (b) shlex is quadratic on
# one long word, so a global ARG line (and a scanned shell line, see the bootstrap image lock) longer than
# SHLEX_MAX_CHARS is not split but fails closed at once (the longest scanned line in the repository is about 4 KiB).
# (c) a `.gitmodules` file or a gitlink (or an untracked nested repository) fails the base lock: Git lists the gitlink
# itself, not the files inside it, so they would not be scanned.
SYNTAX_DIRECTIVE = re.compile(r"^(?P<lead>#|//)[ \t]*syntax[ \t]*=[ \t]*(?P<v>.*?)[ \t]*$", re.I)
SHLEX_MAX_CHARS = 64 * 1024


def _selects_frontend(text: str) -> bool:
    """True when a leading comment line or a JSON "syntax" key selects a frontend other than docker/dockerfile:1."""
    if text.lstrip("﻿ \t\r\n")[:1] == "{":
        try:
            document = json.loads(text)
        except ValueError:
            document = None
        if isinstance(document, dict) and any(str(key).lower() == "syntax" and value != VD.ALLOWED_SYNTAX
                                              for key, value in document.items()):
            return True
    for line in VD.split_lines(text):
        stripped = line.strip(VD.GO_SPACE)
        if not stripped:
            continue
        if not stripped.startswith(("#", "//")):
            return False
        match = SYNTAX_DIRECTIVE.match(stripped)
        if match and (match.group("lead") == "//" or match.group("v") != VD.ALLOWED_SYNTAX):
            return True
    return False


def _dockerfile_shaped_from(args: str) -> bool:
    words = args.split()
    while words and words[0].startswith("--"):
        words.pop(0)
    return bool(words) and bool(FROM_IMAGE_WORD.fullmatch(words[0])) and (
        len(words) == 1 or (len(words) == 3 and words[1].lower() == "as"))


def _has_escape_directive(text: str) -> bool:
    """A `# escape=` line in the leading comment/blank block (scanned like VD.directive_findings, which goes further
    than BuildKit, so it can only find more)."""
    for line in VD.split_lines(text):
        stripped = line.strip(VD.GO_SPACE)
        if not stripped:
            continue
        if not stripped.startswith("#"):
            return False
        match = VD.DIRECTIVE_LINE.match(stripped)
        if match and match.group(1).lower() == "escape":
            return True
    return False


def _instructions(text: str, escape: str):
    """VD.instructions with a chosen line-continuation character (BuildKit `# escape=`, backslash by default); yields
    (complete, KEYWORD, args), where complete is False for a continuation still open at the end of the text."""
    continuation = re.compile(re.escape(escape) + r"[ \t]*$")
    buffer = None
    for line in VD.split_lines(text):
        stripped = line.strip(VD.BLANKS)
        if not stripped or stripped.startswith("#"):
            continue
        part = line.lstrip(VD.BLANKS) if buffer is None else line
        if continuation.search(part):
            buffer = (buffer or "") + continuation.sub("", part)
            continue
        _n, keyword, args = VD._split(0, (buffer or "") + part)
        yield True, keyword, args
        buffer = None
    if buffer is not None:
        _n, keyword, args = VD._split(0, buffer)
        yield False, keyword, args


LEADING_LETTERS = re.compile(r"[A-Za-z]*")


def _may_be_dockerfile_start(keyword: str, args: str) -> bool:
    """For an instruction cut short at the end of the region read: could it still be ARG or FROM?"""
    code = (keyword + (" " + args if args else "")) if keyword else args
    lead = LEADING_LETTERS.match(code).group().upper()
    if len(lead) < len(code):  # the keyword is complete
        return lead in ("ARG", "FROM")
    return "FROM".startswith(lead) or "ARG".startswith(lead)


@functools.lru_cache(maxsize=8192)  # pure: the verdict depends on the text only
def _content_verdict(text: str, truncated: bool = False) -> bool:
    """True when the text parses as a Dockerfile with any applicable escape character; with truncated (only the
    leading region was read) a first instruction that cannot be decided within the region also counts as True."""
    if _selects_frontend(text):
        return True  # D-UPS-20: a third-party frontend reads the body its own way
    escapes = ESCAPE_CHARS if _has_escape_directive(text) else ("\\",)
    for escape in escapes:
        items = list(_instructions(text, escape))
        if truncated and items:
            items[-1] = (False, items[-1][1], items[-1][2])  # the last line may be cut short
        for complete, keyword, args in items:
            if truncated and not complete:
                if _may_be_dockerfile_start(keyword, args):
                    return True  # fail closed: the first non-ARG instruction is not decidable here
                break
            if keyword == "ARG":
                continue
            if keyword == "FROM" and _dockerfile_shaped_from(args):
                return True
            break
        else:
            if truncated:
                return True  # no non-ARG instruction within the region read
    return False


def is_dockerfile_content(text: str) -> bool:
    """True when the text parses as a Dockerfile: its first instruction is FROM, or ARG(s) then FROM."""
    return _content_verdict(text)


def _decode_for_detection(data: bytes) -> str:
    try:
        return VD.decode_dockerfile(data)
    except UnicodeDecodeError:
        text = data.decode("utf-8", errors="surrogateescape")
        return text[1:] if text.startswith("﻿") else text


def file_is_dockerfile_content(path: Path) -> bool:
    with open(path, "rb") as handle:
        data = handle.read(DOCKERFILE_CONTENT_MAX_BYTES + 1)
    truncated = len(data) > DOCKERFILE_CONTENT_MAX_BYTES
    return _content_verdict(_decode_for_detection(data[:DOCKERFILE_CONTENT_MAX_BYTES]), truncated)


def _in_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS"))


def git_listed_files(root: Path) -> list[Path] | None:
    """Tracked plus untracked-not-ignored files under root, or None when root is not the top of a Git work tree."""
    try:
        top = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"], capture_output=True,
                             text=True, timeout=60)
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != Path(root).resolve():
            return None
        listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others",
                                 "--exclude-standard"], capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return None
    if listed.returncode != 0:
        return None
    names = sorted({n for n in listed.stdout.decode("utf-8", "surrogateescape").split("\0") if n})
    # D-UPS-20: a gitlink (mode 160000, a submodule) and an untracked nested repository (listed as `dir/`) stand for
    # files Git does not list; remember them so the base lock can fail closed on them.
    try:
        staged = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--stage"], capture_output=True, timeout=300)
    except (OSError, subprocess.SubprocessError):
        return None
    if staged.returncode != 0:
        return None
    links = {entry.split("\t", 1)[1] for entry in staged.stdout.decode("utf-8", "surrogateescape").split("\0")
             if entry.startswith("160000 ") and "\t" in entry}
    _GITLINKS[str(Path(root).resolve())] = sorted(links | {n.rstrip("/") for n in names if n.endswith("/")})
    return [Path(root) / name for name in names]


_GITLINKS: dict[str, list[str]] = {}


def submodule_errors(root: Path = REPO_ROOT) -> list[str]:
    """D-UPS-20: fail closed on `.gitmodules` and on gitlinks / nested repositories in Git's listing."""
    errors = []
    if (Path(root) / ".gitmodules").exists():
        errors.append(".gitmodules: Git submodules are not scanned (their files are not in the listing) — vendor the "
                      "files or teach the gate (fail closed) (D-UPS-20)")
    repo_files(root)  # fills _GITLINKS for a Git root
    for link in _GITLINKS.get(str(Path(root).resolve()), []):
        errors.append(f"{link}: gitlink (submodule) or nested Git repository — its files are not listed, so the "
                      "content-based base lock cannot scan them (fail closed) (D-UPS-20)")
    return errors


_REPO_FILES_CACHE: dict[str, list[Path]] = {}


def repo_files(root: Path = REPO_ROOT) -> list[Path]:
    """The scanned file set (D-UPS-19): Git's listing, or the local walk fallback (see the comment above)."""
    key = str(Path(root).resolve())
    if key in _REPO_FILES_CACHE:  # only the repository root is cached (fixtures change between scans)
        return _REPO_FILES_CACHE[key]
    listed = git_listed_files(root)
    if listed is None:
        if Path(root).resolve() == REPO_ROOT.resolve() and _in_ci():
            raise SystemExit("FAIL: git cannot list the repository files under CI, so the content-based base lock "
                             "cannot tell ignored from committed paths (fail closed) (D-UPS-19)")
        if Path(root).resolve() == REPO_ROOT.resolve():
            print("note: git cannot list the repository here; content scan falls back to walking the tree and "
                  f"skipping {sorted(LOCAL_FALLBACK_SKIP_PARTS)} (CI uses git) (D-UPS-19)")
        listed = []
        for directory, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in LOCAL_FALLBACK_SKIP_PARTS)
            listed += [Path(directory) / name for name in sorted(files)]
    files = sorted(p for p in listed if p.is_file())
    if key == str(REPO_ROOT.resolve()):
        _REPO_FILES_CACHE[key] = files
    return files


def dockerfile_paths(root: Path = REPO_ROOT) -> list[Path]:
    """Every file the base lock scans: Dockerfile names (check-upstream-artifacts.py discovery) and every other file
    whose content parses as a Dockerfile (D-UPS-18), among repo_files (D-UPS-19)."""
    out = []
    for path in repo_files(root):
        if VD.is_dockerfile_name(path.name):
            out.append(path)
            continue
        try:
            if file_is_dockerfile_content(path):
                out.append(path)
        except OSError:
            continue  # unreadable (a socket or a permission error): nothing a build could read either
    return sorted(out)


def load_base_pins(text: str) -> tuple[dict[str, dict[tuple[str, str], set[str]]], list[str]]:
    """Dockerfile path -> (repository, tag) -> recorded digests, from `<path> FROM <pin>` tokens in table rows."""
    pins: dict[str, dict[tuple[str, str], set[str]]] = {}
    errors = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.startswith("|"):
            continue
        for token in BASE_RECORD_LOOSE.findall(line):
            record = BASE_RECORD.fullmatch(token)
            pin = IMAGE_PIN.fullmatch(record.group("ref")) if record else None
            if not pin:
                errors.append(f"VERSIONS.md:{number}: malformed Dockerfile base record {token} — write "
                              "`<Dockerfile path> FROM <repo:tag@sha256:64 hex>`")
                continue
            pins.setdefault(record.group("file"), {}).setdefault(
                (pin.group("repo"), pin.group("tag")), set()).add(pin.group("digest"))
    return pins, errors


def _expand_from(value: str, global_args: dict[str, str | None]) -> str:
    """Resolve `$NAME`/`${NAME}` with literal global ARG defaults; anything else fails closed."""
    if "$" not in value:
        return value
    if "\\" in value or "$" in ARG_REF.sub("", value):
        raise ValueError(f"expansion form in {value!r} is not resolvable (only $NAME / ${{NAME}} of a global ARG)")

    def sub(match: re.Match) -> str:
        name = match.group("b") or match.group("n")
        default = global_args.get(name)
        if default is None or "$" in default:
            raise ValueError(f"ARG {name} in {value!r} has no literal default declared before the first FROM")
        return default
    return ARG_REF.sub(sub, value)


def dockerfile_bases(rel: str, text: str,
                     from_args: dict[str, str | None] | None = None) -> tuple[list[tuple[int, str, str]], list[str]]:
    """(line, instruction, external image reference) for one Dockerfile, plus parse errors (fail closed).

    from_args, when given, receives every global ARG a FROM expands (name -> its default, None without one): the
    names a build-time `--build-arg` must not override (D-UPS-18). An ONBUILD instruction fails closed (D-UPS-18)."""
    errors = [f"{rel}:{f}" for f in VD.common_findings(text)]
    bases: list[tuple[int, str, str]] = []
    stages: list[str] = []
    global_args: dict[str, str | None] = {}

    def internal(ref: str) -> bool:
        return ref == "scratch" or ref.lower() in stages

    def external(number: int, kind: str, ref: str) -> None:
        if "$" in ref:
            errors.append(f"{rel}:{number}: {kind} {ref!r} uses a variable — cannot verify the image (fail closed)")
        elif not internal(ref) and not (kind != "FROM" and ref.isdigit() and int(ref) < len(stages)):
            bases.append((number, kind, ref))

    for number, keyword, args in VD.instructions(text):
        if keyword == "ARG" and not stages and len(args) > SHLEX_MAX_CHARS:
            errors.append(f"{rel}:{number}: global ARG of {len(args)} characters is longer than {SHLEX_MAX_CHARS} — "
                          "not parsed (fail closed) (D-UPS-20)")
        elif keyword == "ARG" and not stages:
            try:
                for word in shlex.split(args):
                    name, sep, default = word.partition("=")
                    global_args[name] = default if sep else None
            except ValueError as exc:
                errors.append(f"{rel}:{number}: unparsable global ARG ({exc})")
        elif keyword == "FROM":
            words = args.split()
            while words and words[0].startswith("--"):
                if not words[0].startswith("--platform="):
                    errors.append(f"{rel}:{number}: unsupported FROM flag {words[0]!r}")
                words.pop(0)
            if len(words) not in (1, 3) or (len(words) == 3 and words[1].lower() != "as"):
                errors.append(f"{rel}:{number}: unparsable Dockerfile FROM {args!r}")
                continue
            if from_args is not None:
                for ref in ARG_REF.finditer(words[0]):
                    name = ref.group("b") or ref.group("n")
                    from_args[name] = global_args.get(name)
            try:
                image = _expand_from(words[0], global_args)
            except ValueError as exc:
                errors.append(f"{rel}:{number}: FROM {exc} (fail closed)")
            else:
                external(number, "FROM", image)
            stages.append(words[2].lower() if len(words) == 3 else f"#{len(stages)}")
        elif keyword == "ONBUILD":
            errors.append(f"{rel}:{number}: ONBUILD {args!r} — a trigger runs in a later build that uses this image as "
                          "its base, outside this Dockerfile's base lock; not allowed (fail closed) (D-UPS-18)")
        elif keyword == "COPY":
            for word in args.split():
                if not word.startswith("--"):
                    break
                if word.startswith("--from="):
                    external(number, "COPY --from", word.split("=", 1)[1])
        elif keyword == "RUN":
            for word in args.split():
                if not word.startswith("--"):
                    break
                if word.startswith("--mount="):
                    for field_ in word.split("=", 1)[1].split(","):
                        key, _sep, val = field_.partition("=")
                        if key == "from":
                            external(number, "RUN --mount from", val)
    return bases, errors


def evaluate_base_lock(found: dict[str, list[tuple[int, str, str]]],
                       pins: dict[str, dict[tuple[str, str], set[str]]]) -> list[str]:
    """Every external base must equal the one VERSIONS.md record for its Dockerfile; no record may be stale."""
    errors, used = [], set()
    for rel, bases in sorted(found.items()):
        for number, kind, ref in bases:
            match = IMAGE_PIN.fullmatch(ref)
            if not match:
                errors.append(f"{rel}:{number}: {kind} {ref!r} must be a literal repo:tag@sha256:<64 hex> "
                              "(tag-only, digest-only or unparsable base) (D-UPS-16)")
                continue
            key = (match.group("repo"), match.group("tag"))
            recorded = pins.get(rel, {}).get(key)
            used.add((rel, key))
            if not recorded:
                errors.append(f"{rel}:{number}: base {ref} not recorded in VERSIONS.md — add `{rel} FROM {ref}` to "
                              "the row of the image this Dockerfile builds (D-UPS-16)")
            elif len(recorded) > 1:
                errors.append(f"VERSIONS.md: {rel} records {len(recorded)} digests for {key[0]}:{key[1]}; record "
                              "exactly one (D-UPS-16)")
            elif match.group("digest") not in recorded:
                errors.append(f"{rel}:{number}: base digest substitution — VERSIONS.md pins {key[0]}:{key[1]}@"
                              f"{next(iter(recorded))} for this Dockerfile (D-UPS-16)")
    for rel, records in sorted(pins.items()):
        for key in sorted(records):
            if (rel, key) not in used:
                where = "is not a scanned Dockerfile" if rel not in found else "no longer uses it"
                errors.append(f"VERSIONS.md: stale Dockerfile base record `{rel} FROM {key[0]}:{key[1]}@...` — "
                              f"{rel} {where}; delete or correct the record (D-UPS-16)")
    return errors


def scan_dockerfiles(root: Path = REPO_ROOT, versions_text: str | None = None,
                     mins: tuple[int, int] = (MIN_DOCKERFILES, MIN_EXTERNAL_BASES)) -> list[str]:
    if versions_text is None:
        versions_text = (root / "VERSIONS.md").read_text(encoding="utf-8")
    pins, errors = load_base_pins(versions_text)
    errors += submodule_errors(root)
    found: dict[str, list[tuple[int, str, str]]] = {}
    for path in dockerfile_paths(root):
        rel = str(path.relative_to(root))
        try:
            text = VD.read_dockerfile(path)
        except UnicodeDecodeError as exc:
            errors.append(f"{rel}: not valid UTF-8 ({exc})")
            continue
        found[rel], parse_errors = dockerfile_bases(rel, text)
        errors += parse_errors
    errors += evaluate_base_lock(found, pins)
    count = sum(len(v) for v in found.values())
    for label, got, minimum in (("Dockerfiles", len(found), mins[0]), ("external Dockerfile bases", count, mins[1])):
        if got < minimum:
            errors.append(f"only {got} {label} found, expected at least {minimum} — base lock coverage silently vanished")
    print(f"Dockerfile base lock: {count} external base reference(s) in {len(found)} Dockerfile(s) checked against "
          "VERSIONS.md (D-UPS-16)")
    return errors


# D-UPS-18 (#103): build-time overrides of the locked Dockerfile bases. A `FROM ${BASE}` whose global ARG default is
# the recorded pin (D-UPS-16) still builds another image when a build passes `--build-arg BASE=...`, and the base lock
# only protects a build that reads a Dockerfile it scans. Every build invocation in the repository is scanned:
#   shell-like text (*.sh, *.bash, *.tftpl, *.mk, Makefile, *.yaml, *.yml, *.json, *.hcl; workflow `run:` blocks are
#     in the YAML text): `docker|podman|nerdctl [buildx|image|builder] build` and `buildah bud|build` commands, and any
#     `--build-arg NAME=VALUE` / `--build-arg NAME` (value from the environment);
#   YAML: every docker/build-push-action step (`context`, `file`, `build-args`; `${{ matrix.X }}` expanded from the
#     job's matrix lists) and every Compose `services.*.build` (path or mapping: `context`, `dockerfile`, `args`).
# Dockerfile source (review fix): each build's Dockerfile (`-f`/`--file`/`file:`/`dockerfile:`, else
# `<context>/Dockerfile`) must resolve to an existing file the D-UPS-16 base lock scans. Shell paths are tried
# relative to the repository root and to the script's directory; every candidate that exists must be a scanned
# Dockerfile. A Dockerfile or context from stdin (`-`, `-f -`, `-f-`, heredoc or pipe), a remote context (URL,
# git@), a variable or expression path (`$`, `${{ }}` not from a matrix list), no identifiable context, or a path
# that resolves to nothing or to an unscanned file fails closed.
# Build arguments: an ARG a FROM expands in any scanned Dockerfile may only be passed as a literal equal to its default
# in every Dockerfile that expands it (a no-op); a variable, an environment pass-through or another value fails, and so
# does a build argument name that is not a literal. Fail closed, because the gate does not follow them:
# `BUILDKIT_SYNTAX` (it replaces the `# syntax=` frontend image), `--build-arg-file` (podman/buildah: arguments from
# a file), `--build-context`, `build-contexts`, Compose `additional_contexts` (each can replace a FROM image by name),
# Compose `dockerfile_inline` and `x-bake`, `buildx bake`/`docker bake`, docker/bake-action, bake files
# (docker-bake.*, *.bake.hcl/json) and other builders (`buildctl build`, kaniko `executor`, `img build`).
# Limits: Python, JavaScript and other languages are not parsed (none builds an image today); a build run outside the
# repository (a developer's shell) is not seen; ONBUILD triggers inside the locked base images are not inspected
# (repository Dockerfiles may not contain ONBUILD, see dockerfile_bases).
BUILD_SCAN_SKIP_PARTS = DOCKERFILE_SKIP_PARTS
BUILD_SCAN_SUFFIXES = (".sh", ".bash", ".tftpl", ".mk", ".yaml", ".yml", ".json", ".hcl")
BUILD_SCAN_NAMES = ("Makefile", "makefile", "GNUmakefile")
BUILD_YAML_SUFFIXES = (".yaml", ".yml")
BUILD_YAML_TRIGGER = re.compile(r"build-args|build-contexts|build-push-action|bake-action|^\s*build\s*:|"
                                r"^\s*-?\s*uses\s*:|(?i:containerfile|dockerfile)", re.M)
BAKE_FILE = re.compile(r"(?:docker-bake(?:\.[A-Za-z0-9_-]+)*|[A-Za-z0-9_.-]+\.bake)\.(?:hcl|json)")
SH_BUILD_ARG = re.compile(r"(?:^|[\s(\[\"',])--build-arg(?:=|\s+)(?P<v>\"[^\"]*\"|'[^']*'|[^\s;|&)\]]+)")
SH_BUILD_ARG_FILE = re.compile(r"(?:^|[\s(\[\"',])--build-arg-file\b")
SH_BUILD_CONTEXT = re.compile(r"(?:^|[\s(\[\"',])--build-context\b")
SH_BAKE = re.compile(r"\b(?:buildx|docker)\b(?:\s+-{1,2}[A-Za-z][\w.-]*(?:[= ]\S+)?)*?\s+bake\b")
SH_OTHER_BUILDER = re.compile(r"(?<![\w.-])(?:buildctl(?:-daemonless\.sh)?\s+(?:-{1,2}\S+\s+)*build|"
                              r"(?:/kaniko/)?executor\s+(?:-{1,2}\S+\s+)*--dockerfile|img\s+build)\b")
# Tool-level options that take a value before the subcommand (docker -H/--host/--context/--config/-l, podman
# --connection/--url/--root/--runroot ...); any other option there is treated as a flag.
TOOL_VALUE_OPTIONS = frozenset({"-H", "--host", "-c", "--context", "--config", "-l", "--log-level", "--connection",
                                "--url", "--root", "--runroot", "--storage-driver", "--namespace", "-n", "--address",
                                "-a"})
# Build options that take no value; every other `-x`/`--x` without `=` consumes the next word (an unknown flag thus
# swallows the context, which then fails closed as "no identifiable context").
BUILD_BOOL_OPTIONS = frozenset({"--push", "--load", "--pull", "--no-cache", "--rm", "--force-rm", "-q", "--quiet",
                                "--squash", "--squash-all", "--compress", "--check", "--layers", "--no-hosts",
                                "--disable-content-trust", "--debug", "-D"})
# Second review fix: the command word of a build may be a path (/usr/bin/docker), docker-buildx, a Makefile or shell
# variable ($(DOCKER), ${DOCKER:-docker}, $ENGINE) resolved from the file's own assignments, or unresolvable (a command
# substitution, an unassigned variable), which is treated as a build tool when a build/bud subcommand follows.
BUILD_TOOLS = frozenset({"docker", "podman", "nerdctl", "buildah", "docker-buildx"})
SH_WRAPPERS = frozenset({"sudo", "doas", "exec", "command", "env", "time", "nice", "nohup", "timeout", "stdbuf"})
SH_DURATION = re.compile(r"[0-9.]+[smhd]?")
SH_ASSIGN_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\+?=")
SH_ASSIGNMENT = re.compile(r"(?:^|[;&(]|&&|\|\|)[ \t]*(?:(?:export|local|readonly|override|declare(?:[ \t]+-\w+)*)[ \t]+)?"
                           r"(?P<n>[A-Za-z_][A-Za-z0-9_]*)[ \t]*(?:\?=|::=|:=|\+=|=)(?P<v>[^\n;&|]*)", re.M)
SH_FIRST_WORD = re.compile(r"[ \t]*(\"[^\"]*\"|'[^']*'|[^\s;&|)]+)")
SH_MAKE_VAR = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_]*)\)")
SH_VAR_WORD = re.compile(r"\$(?:\{(?P<b>[A-Za-z_][A-Za-z0-9_]*)(?::?[-=](?P<d>[^}]*))?\}|(?P<n>[A-Za-z_][A-Za-z0-9_]*))")
MAKE_BUILTIN_COMMANDS = {"MAKE": "make"}
SHORT_COMBINED = re.compile(r"-([A-Za-z]{2,})")
SHORT_BOOL_LETTERS = frozenset({"q"})
# Inline Dockerfiles: a Dockerfile-shaped FROM line (any case, as BuildKit reads keywords) in a scanned shell, Makefile
# or YAML/JSON file (heredoc bodies, block scalars), or an upper-case FROM embedded after a quote, `\n` or `<<<` whose
# image word carries a tag, digest or registry path (`:`, `@`, `/`) or is followed by a literal `\n` (a one-line
# Dockerfile string). SQL `FROM table` inside quoted strings has none of these and is not flagged.
INLINE_FROM_LINE = re.compile(r"^\s*FROM\s+(?:--\S+\s+)*[A-Za-z0-9$_{][^\s]*(?:\s+AS\s+\S+)?\s*$", re.I)
INLINE_FROM_EMBEDDED = re.compile(r"(?:\\n|[\"'`]|<<<\s*)FROM\s+(?:--\S+\s+)*(?:[A-Za-z0-9$_{][^\s'\"`\\]*[:@/]|"
                                  r"[A-Za-z0-9$_{][^\s'\"`\\]*(?:\s+AS\s+\S+)?\\n)")
# GitHub Actions other than docker/build-push-action: a Dockerfile input is resolved like `file:`; a builder action
# without one fails closed.
ACTION_DOCKERFILE_KEYS = frozenset({"containerfiles", "containerfile", "dockerfiles", "dockerfile", "file"})
ACTION_BUILDER = re.compile(r"(?i)buildah|kaniko|podman|img-build|image-build|docker-build|container-build|"
                            r"build-image|buildpack")
BUILD_ARG_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
FORBIDDEN_BUILD_ARGS = frozenset({"BUILDKIT_SYNTAX"})
GH_MATRIX = re.compile(r"\$\{\{\s*matrix\.(?P<k>[A-Za-z0-9_-]+)\s*\}\}")
MIN_BUILD_INVOCATIONS = 8  # D-UPS-18: 6 docker/build-push-action steps (dbt, Flink, Manager: 2 each) + 2 Compose builds


def build_scan_paths(root: Path = REPO_ROOT) -> list[Path]:
    return [p for p in repo_files(root) if p.name.endswith(BUILD_SCAN_SUFFIXES) or p.name in BUILD_SCAN_NAMES]


def _build_arg(where: str, word: str) -> tuple[str, str, str | None]:
    """(where, NAME, VALUE or None for an environment pass-through)."""
    name, sep, value = word.partition("=")
    return where, name, (value if sep else None)


def _unverifiable_path(value: str) -> str | None:
    """Why a Dockerfile/context path cannot be resolved statically, or None."""
    if value == "-":
        return "is read from stdin"
    if "$" in value or "`" in value or "{{" in value:
        return "is a variable or expression"
    if "://" in value or value.startswith("git@"):
        return "is a remote context"
    if os.path.isabs(value):
        return "is an absolute path"
    return None


def _source(where: str, bases: list[str], path: str, what: str,
            sources: list | None, errors: list[str]) -> None:
    """Record the repository-relative candidates of a Dockerfile path, or fail closed when it cannot be resolved."""
    reason = _unverifiable_path(path)
    if reason:
        errors.append(f"{where}: build {what} {path!r} {reason} — the base lock cannot see the Dockerfile it builds "
                      "(fail closed) (D-UPS-18)")
        return
    if sources is not None:
        sources.append((where, sorted({os.path.normpath(os.path.join(base, path)) for base in bases})))


def _shell_build_command(where: str, words: list[str], bases: list[str],
                         sources: list | None, errors: list[str]) -> None:
    """One `build`/`bud` argument list: resolve its Dockerfile (from -f or <context>/Dockerfile)."""
    dockerfile, positionals, i = None, [], 0
    while i < len(words):
        word = words[i]
        combined = SHORT_COMBINED.fullmatch(word)
        if word in ("-f", "--file"):
            dockerfile = words[i + 1] if i + 1 < len(words) else "-"
            i += 2
            continue
        if word.startswith("--file="):
            dockerfile = word.split("=", 1)[1]
        elif word.startswith("-f") and not word.startswith("--"):
            dockerfile = word[2:].lstrip("=")
        elif combined and "f" in combined.group(1):
            letters = combined.group(1)
            if not set(letters[:letters.index("f")]) <= SHORT_BOOL_LETTERS:
                errors.append(f"{where}: combined short options {word!r} with -f cannot be read unambiguously "
                              "(fail closed) (D-UPS-18)")
                return
            rest = letters[letters.index("f") + 1:]
            if rest:
                dockerfile = rest
            else:
                dockerfile = words[i + 1] if i + 1 < len(words) else "-"
                i += 2
                continue
        elif word.startswith("-") and word != "-":
            if "=" not in word and word not in BUILD_BOOL_OPTIONS:
                i += 1  # the option's value
        else:
            positionals.append(word)
        i += 1
    if len(positionals) != 1:
        errors.append(f"{where}: build command without exactly one identifiable context ({positionals!r}) — cannot "
                      "resolve the Dockerfile it builds (fail closed) (D-UPS-18)")
        return
    context = positionals[0]
    reason = _unverifiable_path(context)
    if reason:
        errors.append(f"{where}: build context {context!r} {reason} — the base lock cannot see the Dockerfile it "
                      "builds (fail closed) (D-UPS-18)")
        return
    if dockerfile is None:
        _source(where, bases, os.path.join(context, "Dockerfile"), "Dockerfile", sources, errors)
    else:
        _source(where, bases, dockerfile, "Dockerfile", sources, errors)


def _shell_assignments(text: str) -> dict[str, list[str]]:
    """NAME -> first words of every literal value assigned to it in the file (shell and Makefile forms)."""
    out: dict[str, list[str]] = {}
    for match in SH_ASSIGNMENT.finditer(text):
        first = SH_FIRST_WORD.match(match.group("v"))
        out.setdefault(match.group("n"), []).append(_unquote(first.group(1)) if first else "")
    return out


def _is_build_tool(word: str) -> bool:
    return os.path.basename(word.strip("\"'")).removesuffix(".exe") in BUILD_TOOLS


def _command_kind(word: str, assigns: dict[str, list[str]]) -> str | None:
    """'tool' for a container build tool, 'var' for a command word the gate cannot resolve, None otherwise."""
    word = word.lstrip("@+-") or word  # Makefile recipe prefixes (@ silent, - ignore errors, + always)
    if "$" not in word and "`" not in word:
        return "tool" if _is_build_tool(word) else None
    match = SH_VAR_WORD.fullmatch(word)
    if not match:
        return "var"  # command substitution, concatenation, ...
    name = match.group("b") or match.group("n")
    values = list(assigns.get(name, [])) + ([match.group("d")] if match.group("d") else [])
    if not values and name in MAKE_BUILTIN_COMMANDS:
        values = [MAKE_BUILTIN_COMMANDS[name]]
    if not values or any("$" in v or "`" in v or not v for v in values):
        return "var"
    return "tool" if any(_is_build_tool(v) for v in values) else None


def _lex_words(line: str) -> list[str]:
    """Shell words with operators as separate tokens; `$( ... )` collapsed into one word."""
    return list(_lex_words_cached(line))  # a fresh list: callers may change it


@functools.lru_cache(maxsize=65536)  # pure: the words depend on the line only
def _lex_words_cached(line: str) -> tuple[str, ...]:
    lexer = shlex.shlex(SH_MAKE_VAR.sub(r"${\1}", line), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = line.split()
    out, i = [], 0
    while i < len(tokens):
        if tokens[i] == "$" and i + 1 < len(tokens) and tokens[i + 1].startswith("("):
            depth, j, parts = 0, i + 1, []
            while j < len(tokens):
                depth += tokens[j].count("(") - tokens[j].count(")")
                parts.append(tokens[j])
                j += 1
                if depth <= 0:
                    break
            out.append("$" + " ".join(parts))
            i = j
            continue
        out.append(tokens[i])
        i += 1
    return tuple(out)


def _shell_builds(where: str, line: str, assigns: dict[str, list[str]], bases: list[str],
                  sources: list | None, errors: list[str]) -> None:
    """Every simple command on the line whose command word is (or may be) a build tool and whose subcommand is
    build/bud; an unknown option before the subcommand may take a value and is never a reason to stop looking."""
    command: list[str] = []
    for token in _lex_words(line) + [";"]:
        if token and all(ch in "();<>|&" for ch in token):
            words, command = command, []
            i = 0
            wrapped = False
            while i < len(words) and (SH_ASSIGN_WORD.match(words[i]) or words[i] in SH_WRAPPERS
                                      or (wrapped and (words[i].startswith("-") or SH_DURATION.fullmatch(words[i])))):
                wrapped = wrapped or words[i] in SH_WRAPPERS
                i += 1
            if i >= len(words) or not _command_kind(words[i], assigns):
                continue
            rest, j, pending = words[i + 1:], 0, False
            while j < len(rest):
                word = rest[j]
                if word.startswith("-") and word != "-":
                    if "=" not in word and word in TOOL_VALUE_OPTIONS:
                        j += 2
                        continue
                    pending = "=" not in word  # an unknown option may take the next word as its value
                elif word in ("buildx", "image", "builder"):
                    pending = False
                elif word in ("build", "bud"):
                    _shell_build_command(where, rest[j + 1:], bases, sources, errors)
                    break
                elif pending:
                    pending = False
                else:
                    break  # another subcommand (run, compose, push, ...)
                j += 1
            continue
        command.append(token)


def shell_build_overrides(rel: str, text: str,
                          sources: list | None = None) -> tuple[list[tuple[str, str, str | None]], list[str]]:
    """Build arguments on shell-like lines, fail-closed errors; build commands' Dockerfile candidates into sources."""
    overrides, errors = [], []
    bases = sorted({"", os.path.dirname(rel)})
    assigns = _shell_assignments(text)
    for number, raw in enumerate(text.splitlines(), 1):
        if raw.lstrip().startswith("#"):
            continue
        if INLINE_FROM_LINE.match(raw) or INLINE_FROM_EMBEDDED.search(raw):
            errors.append(f"{rel}:{number}: Dockerfile-shaped FROM line {raw.strip()[:80]!r} — an inline Dockerfile "
                          "(heredoc, string) is outside the base lock; keep Dockerfiles in files (fail closed) "
                          "(D-UPS-18)")
    for number, line in _logical_shell_lines(text):
        where = f"{rel}:{number}"
        if len(line) > SHLEX_MAX_CHARS:
            errors.append(f"{where}: logical line of {len(line)} characters is longer than {SHLEX_MAX_CHARS} — not "
                          "split (fail closed) (D-UPS-20)")
            continue
        for match in SH_BUILD_ARG.finditer(line):
            overrides.append(_build_arg(where, _unquote(match.group("v"))))
        for pattern, message in ((SH_BUILD_ARG_FILE, "--build-arg-file reads build arguments from a file"),
                                 (SH_BUILD_CONTEXT, "--build-context can replace a FROM image by name"),
                                 (SH_BAKE, "buildx bake reads build definitions (args, contexts)"),
                                 (SH_OTHER_BUILDER, "this builder (buildctl, kaniko, img) reads a Dockerfile")):
            if pattern.search(line):
                errors.append(f"{where}: {message} — not followed by the base lock (fail closed) (D-UPS-18)")
        _shell_builds(where, line, assigns, bases, sources, errors)
    return overrides, errors


def _yaml_line(text: str, needle: str) -> int:
    return next((i for i, line in enumerate(text.splitlines(), 1) if needle in line), 0)


def _expand_matrix(value: str, matrix: dict) -> list[str] | None:
    """Every value of a `${{ matrix.X }}` expression over the job's matrix lists; None when it cannot be expanded."""
    combos: list[dict] = [{}]
    includes = matrix.get("include") if isinstance(matrix.get("include"), list) else []
    for key in sorted(set(GH_MATRIX.findall(value))):
        values = matrix.get(key)
        if (key in ("include", "exclude") or not isinstance(values, list) or not values
                or not all(isinstance(v, (str, int, float)) and not isinstance(v, bool) for v in values)
                or any(isinstance(inc, dict) and key in inc for inc in includes)):
            return None
        combos = [dict(combo, **{key: str(v)}) for combo in combos for v in values]
    out = [GH_MATRIX.sub(lambda m, c=combo: c[m.group("k")], value) for combo in combos]
    return None if any("${{" in o for o in out) else out


def yaml_build_overrides(rel: str, text: str,
                         sources: list | None = None) -> tuple[list[tuple[str, str, str | None]], list[str], int]:
    """Build arguments of build-push-action steps and Compose builds in one YAML file, errors, invocation count;
    each build's Dockerfile candidates go into sources."""
    overrides, errors, count = [], [], 0
    try:
        docs = list(yaml.safe_load_all(text))
    except yaml.YAMLError as exc:
        return [], [f"{rel}: unparsable YAML ({exc}) — cannot verify its build arguments (fail closed) (D-UPS-18)"], 0
    compose_dir = os.path.dirname(rel)

    def compose_build(name: str, build: object) -> None:
        where = f"{rel}:{_yaml_line(text, 'build:')} (service {name})"
        if isinstance(build, str):
            build = {"context": build}
        for key in ("additional_contexts", "dockerfile_inline", "x-bake"):
            if key in build:
                errors.append(f"{where}: Compose build `{key}` is not followed by the base lock (fail closed) "
                              "(D-UPS-18)")
        context = str(build.get("context", "."))
        reason = _unverifiable_path(context)
        if reason:
            errors.append(f"{where}: Compose build context {context!r} {reason} (fail closed) (D-UPS-18)")
        elif "dockerfile_inline" not in build:
            _source(where, [os.path.join(compose_dir, context)], str(build.get("dockerfile", "Dockerfile")),
                    "dockerfile", sources, errors)
        args = build.get("args")
        if isinstance(args, dict):
            for arg, value in args.items():
                overrides.append((where, str(arg), None if value is None else str(value)))
        elif isinstance(args, list):
            for item in args:
                overrides.append(_build_arg(where, str(item)))
        elif args is not None:
            errors.append(f"{where}: Compose build args is neither a mapping nor a list (fail closed) (D-UPS-18)")

    def build_push(step: dict, matrix: dict) -> None:
        where = f"{rel}:{_yaml_line(text, str(step.get('name') or step['uses']))}"
        options = step.get("with") if isinstance(step.get("with"), dict) else {}
        context = str(options.get("context", "."))  # default: the Git context of this repository at the ref
        file = options.get("file")
        for label, value in (("context", context), ("file", file)):
            if value is not None and "${{" in str(value) and _expand_matrix(str(value), matrix) is None:
                errors.append(f"{where}: build-push-action {label} {value!r} is an expression the gate cannot expand "
                              "(only ${{ matrix.X }} over a matrix list) (fail closed) (D-UPS-18)")
                return
        for ctx in _expand_matrix(context, matrix) or [context]:
            reason = _unverifiable_path(ctx)
            if reason:
                errors.append(f"{where}: build-push-action context {ctx!r} {reason} (fail closed) (D-UPS-18)")
                continue
            if file is None:
                _source(where, [""], os.path.join(ctx, "Dockerfile"), "file", sources, errors)
        if file is not None:
            for path in _expand_matrix(str(file), matrix) or [str(file)]:
                _source(where, [""], path, "file", sources, errors)

    def other_action(step: dict, uses: str, matrix: dict) -> None:
        nonlocal count
        where = f"{rel}:{_yaml_line(text, uses)}"
        options = step.get("with") if isinstance(step.get("with"), dict) else {}
        keys = [k for k in options if str(k).lower() in ACTION_DOCKERFILE_KEYS]
        if not keys:
            if ACTION_BUILDER.search(uses):
                errors.append(f"{where}: image builder action {uses} without a Dockerfile input the gate can "
                              "resolve (fail closed) (D-UPS-18)")
            return
        count += 1
        for key in keys:
            for path in re.split(r"[\s,]+", str(options[key]).strip()):
                if not path:
                    continue
                expanded = _expand_matrix(path, matrix) if "${{" in path else [path]
                if expanded is None:
                    errors.append(f"{where}: action input {key}: {path!r} is an expression the gate cannot expand "
                                  "(fail closed) (D-UPS-18)")
                    continue
                for item in expanded:
                    _source(where, [""], item, key, sources, errors)

    def walk(node: object, matrix: dict) -> None:
        nonlocal count
        if isinstance(node, list):
            for item in node:
                walk(item, matrix)
            return
        if not isinstance(node, dict):
            return
        if "steps" in node:  # a workflow job: its matrix applies to its steps
            strategy = node.get("strategy") if isinstance(node.get("strategy"), dict) else {}
            matrix = strategy.get("matrix") if isinstance(strategy.get("matrix"), dict) else {}
        uses = node.get("uses")
        if isinstance(uses, str) and "docker/build-push-action" in uses:
            count += 1
            build_push(node, matrix)
        elif isinstance(uses, str) and "docker/bake-action" not in uses:
            other_action(node, uses, matrix)
        if isinstance(uses, str) and "docker/bake-action" in uses:
            errors.append(f"{rel}:{_yaml_line(text, uses)}: docker/bake-action reads build definitions the base lock "
                          "does not follow (fail closed) (D-UPS-18)")
        for key, value in node.items():
            if key == "build-args":
                where = f"{rel}:{_yaml_line(text, 'build-args')}"
                if not isinstance(value, str):
                    errors.append(f"{where}: build-args is not a NAME=VALUE text block (fail closed) (D-UPS-18)")
                    continue
                for line in value.splitlines():
                    line = line.strip()
                    if line and not line.startswith("#"):
                        overrides.append(_build_arg(where, line))
            elif key == "build-contexts" and value:
                errors.append(f"{rel}:{_yaml_line(text, 'build-contexts')}: build-contexts can replace a FROM image "
                              "by name — not followed by the base lock (fail closed) (D-UPS-18)")
        services = node.get("services")
        for name, service in (services.items() if isinstance(services, dict) else ()):
            build = service.get("build") if isinstance(service, dict) else None
            if isinstance(build, (str, dict)) and build:
                count += 1
                compose_build(str(name), build)
            elif build is not None:
                errors.append(f"{rel}: Compose build of service {name} is neither a path nor a mapping (fail closed) "
                              "(D-UPS-18)")
        for value in node.values():
            walk(value, matrix)

    for doc in docs:
        walk(doc, {})
    return overrides, errors, count


def dockerfile_from_args(root: Path = REPO_ROOT) -> dict[str, dict[str, str | None]]:
    """ARG name -> {Dockerfile: default} for every global ARG a FROM expands in a scanned Dockerfile."""
    out: dict[str, dict[str, str | None]] = {}
    for path in dockerfile_paths(root):
        rel = str(path.relative_to(root))
        collected: dict[str, str | None] = {}
        try:
            dockerfile_bases(rel, VD.read_dockerfile(path), collected)
        except UnicodeDecodeError:
            continue  # scan_dockerfiles reports it
        for name, default in collected.items():
            out.setdefault(name, {})[rel] = default
    return out


def evaluate_build_overrides(overrides: list[tuple[str, str, str | None]],
                             from_args: dict[str, dict[str, str | None]]) -> list[str]:
    errors = []
    for where, name, value in overrides:
        if not BUILD_ARG_NAME.fullmatch(name):
            errors.append(f"{where}: build argument {name!r} is not a literal NAME — cannot tell whether it overrides a "
                          "locked base (fail closed) (D-UPS-18)")
        elif name in FORBIDDEN_BUILD_ARGS:
            errors.append(f"{where}: build argument {name} replaces the Dockerfile frontend image — not allowed "
                          "(fail closed) (D-UPS-18)")
        elif name in from_args:
            files = from_args[name]
            if value is None or "$" in value or any(value != default for default in files.values()):
                shown = value if value is not None else "<environment>"
                errors.append(f"{where}: build argument {name}={shown} overrides the ARG that FROM expands in "
                              f"{', '.join(sorted(files))}; only its locked default may be passed "
                              "(base override) (D-UPS-18)")
    return errors


def evaluate_build_sources(sources: list[tuple[str, list[str]]], scanned: set[str], root: Path) -> list[str]:
    """Each build's Dockerfile must exist and be one the base lock scans (every existing candidate)."""
    errors = []
    for where, candidates in sources:
        inside = [c for c in candidates if c != ".." and not c.startswith("../")]
        existing = [c for c in inside if (root / c).is_file()]
        if not existing:
            errors.append(f"{where}: build Dockerfile {' or '.join(candidates)} does not resolve to a file in the "
                          "repository — cannot verify its base (fail closed) (D-UPS-18)")
        elif any(c not in scanned for c in existing):
            errors.append(f"{where}: build Dockerfile {', '.join(c for c in existing if c not in scanned)} is not a "
                          "Dockerfile the base lock scans (name it Dockerfile*/*.Dockerfile/Containerfile*, see "
                          "D-UPS-16) (fail closed) (D-UPS-18)")
    return errors


def scan_build_overrides(root: Path = REPO_ROOT, minimum: int = MIN_BUILD_INVOCATIONS) -> list[str]:
    from_args = dockerfile_from_args(root)
    scanned = {str(p.relative_to(root)) for p in dockerfile_paths(root)}
    overrides: list[tuple[str, str, str | None]] = []
    sources: list[tuple[str, list[str]]] = []
    errors: list[str] = []
    invocations = 0
    for path in build_scan_paths(root):
        rel = str(path.relative_to(root))
        if BAKE_FILE.fullmatch(path.name):
            errors.append(f"{rel}: a bake file defines builds (args, contexts) the base lock does not follow "
                          "(fail closed) (D-UPS-18)")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"{rel}: not valid UTF-8 ({exc}) — cannot verify its build arguments (fail closed) "
                          "(D-UPS-18)")
            continue
        before = len(sources)
        found, errs = shell_build_overrides(rel, text, sources)
        invocations += len(sources) - before
        overrides += found
        errors += errs
        if path.name.endswith(BUILD_YAML_SUFFIXES) and BUILD_YAML_TRIGGER.search(text):
            found, errs, count = yaml_build_overrides(rel, text, sources)
            overrides += found
            errors += errs
            invocations += count
    errors += evaluate_build_overrides(overrides, from_args)
    errors += evaluate_build_sources(sources, scanned, root)
    if invocations < minimum:
        errors.append(f"only {invocations} image build invocation(s) found, expected at least {minimum} — build "
                      "override coverage silently vanished (D-UPS-18)")
    print(f"Build override lock: {len(overrides)} build argument(s) and {len(sources)} Dockerfile source(s) in "
          f"{invocations} build invocation(s) checked; {len(from_args)} ARG(s) feed a FROM (D-UPS-18)")
    return errors


# D-UPS-17 (#103): bootstrap image lock. The bootstrap and cluster scripts run or apply images outside the ArgoCD
# renders: a `kubectl run --image=` probe, an `*IMAGE*=` shell default, overlays and manifests under scripts/ and csp/
# (the CNPG Barman Cloud plugin overlay, including the sidecar reference the plugin reads base64-encoded from a Secret).
# Every such reference must be a literal `repo:tag@sha256:<64 hex>` equal to the one VERSIONS.md record for that file:
# a backticked `<path> IMAGE <repo:tag@sha256:...>` token in a table row (per file, like the D-UPS-16 base records, and
# invisible to the deployed-image lock and the other VERSIONS.md readers, whose patterns need the repository right after
# the backtick). When the same repository and tag (docker.io/ and docker.io/library/ normalised away) also has a
# deployed pin (D-UPS-15), the digests must agree. Shell constructs scanned, per logical line (comments skipped):
#   --image=<ref> / --image <ref>; NAME=<ref> for upper-case NAME containing IMAGE (D-UPS-17 also accepted
#   NAME="${OVERRIDE:-<ref>}"; D-UPS-20 rejects it, see below);
#   `image:`/`imageName:` YAML lines (heredocs) and `"image": "<ref>"` JSON; docker/podman/nerdctl/crictl/ctr
#   run|pull|create lines (their image-shaped literal tokens, or an *IMAGE* variable; neither = fail closed);
#   `kubectl set image` / `kustomize edit set image` name=ref pairs (including `*=ref`).
# A variable in these places must name a checked IMAGE assignment of the same file; anything else fails closed.
# YAML/JSON files: `image`/`imageName` keys, env entries whose name contains IMAGE, and Secret/ConfigMap data and
# stringData keys containing IMAGE (Secret `data` base64-decoded). Kustomizations: each `images:` entry resolved to
# the reference Kustomize writes (newName/name, newTag, digest), inline patches walked, and fields the gate does not
# follow (`replacements`, `helmCharts`, generators/transformers, components, inline legacy patches, remote resources)
# rejected (review fix). D-UPS-18 adds tests/ (live-test probe pods; same rules and record format), resolves an
# `"image":"%s"` printf placeholder to its printf argument, and accepts an image field copied from the same field of
# another object (`spec["imageName"]`), which names no image of its own. D-UPS-20 closes the limits this slice left
# (environment overrides such as FSYNC_TEST_IMAGE, `kubectl patch` values, Python under scripts/, local Kustomize
# resources, JSON 6902 copy/move; see the D-UPS-20 comment below). scripts/ci (the gates and their fixtures) is not
# scanned; other languages than shell, YAML/JSON and Python are not parsed (under scripts/ and csp/ that is Terraform,
# which names VM images, not container images). Images inside SHA-256-locked upstream content (operator
# manifests, Helm chart archives, the k3s binary) are not in the repository text; they are inventoried per lock entry in
# scripts/ci/bootstrap-upstream-images.yaml, which must list every lock entry with its current SHA-256 (fail closed on a
# new, changed or removed lock entry, so a new upstream artifact cannot bring images in unreviewed).
BOOTSTRAP_IMAGE_DIRS = ("scripts", "csp", "tests")  # tests/: live-test probe pods (D-UPS-18)
BOOTSTRAP_IMAGE_SKIP = (("scripts", "ci"),)
BOOTSTRAP_LINE_SUFFIXES = (".sh", ".bash", ".tftpl")
BOOTSTRAP_YAML_SUFFIXES = (".yaml", ".yml", ".json")
# D-UPS-17: dnsmasq probe, fsync harness, Barman plugin, sidecar; D-UPS-18 adds 14 tests/ files: the curl probe in
# tests 08, 09, 12, 16 and 39-47 (39-47 also use it through `--image` and a printf `--overrides` placeholder, which
# resolve to the checked PROBE_IMAGE assignment) and the Flink image in test 13.
MIN_BOOTSTRAP_IMAGE_FILES, MIN_BOOTSTRAP_IMAGES = 18, 18
IMAGE_RECORD = re.compile(r"`(?P<file>[A-Za-z0-9._/-]+) IMAGE (?P<ref>[^`\s]+)`")
IMAGE_RECORD_LOOSE = re.compile(r"`[^`]*\bIMAGE\b[^`]*`")
SH_IMAGE_FLAG = re.compile(r"(?:^|\s)--image(?:=|\s+)(?P<v>\"[^\"]*\"|'[^']*'|[^\s;|&)]+)")
SH_IMAGE_ASSIGN = re.compile(r"(?:^|[\s;&(])(?:(?:export|local|readonly|declare(?:\s+-\w+)*)\s+)?"
                             r"(?P<name>(?:[A-Z_][A-Z0-9_]*)?IMAGE[A-Z0-9_]*)=(?P<v>\"[^\"]*\"|'[^']*'|[^\s;|&)]*)")
SH_IMAGE_KEY = re.compile(r"(?:^\s*-?\s*|\{\s*|,\s*)[\"']?(?P<k>image|imageName)[\"']?\s*:\s*"
                          r"(?P<v>\"[^\"]*\"|'[^']*'|[^\s,}#]+)")
# D-UPS-18: a `printf '<format>' args...` builds JSON (`kubectl run --overrides`); an `"image":"%s"` placeholder takes
# the printf argument at the same position, which is then checked like any other value.
SH_PRINTF = re.compile(r"\bprintf\s+(?P<fmt>'[^']*'|\"(?:[^\"\\]|\\.)*\")"
                       r"(?P<args>(?:\s+(?:\"[^\"]*\"|'[^']*'|[^\s;|&)'\"]+))*)")
PRINTF_SPEC = re.compile(r"%(?:%|[-+ #0]*\d*(?:\.\d+)?[A-Za-z])")
# D-UPS-18: an image field copied from the same field of another object (`spec["imageName"]` in an embedded Python
# dict, test 34 copying the live source Cluster's digest-pinned imageName into its restore drill) names no new image.
SH_IMAGE_COPY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\[(?P<q>[\"'])[A-Za-z0-9_.-]+(?P=q)\])*"
                           r"\[(?P<q2>[\"'])(?P<f>image|imageName)(?P=q2)\]")
# A container runtime run/pull/create on a literal command name (`ctr images pull`, `docker run`, ...). Its image is the
# image-shaped literal token or an *IMAGE* variable on the line; a line with neither fails closed.
SH_RUNTIME = re.compile(r"\b(?:docker|podman|nerdctl|crictl|ctr)\b(?:\s+-{1,2}[A-Za-z][\w.-]*(?:[= ]\S+)?)*?"
                        r"\s+(?:images?\s+|image\s+)?(?:run|pull|create)\b(?P<rest>.*)$")
IMAGE_SHAPED = re.compile(r"(?:[a-z0-9][a-z0-9.-]*(?::\d+)?/)?[a-z0-9][a-z0-9._-]*(?:/[a-z0-9][a-z0-9._-]*)*"
                          r"(?::[A-Za-z0-9][A-Za-z0-9._-]*)?(?:@sha256:[0-9A-Za-z]+)?")
SH_VAR_ONLY = re.compile(r"\$(?:\{(?P<b>[A-Za-z_][A-Za-z0-9_]*)\}|(?P<n>[A-Za-z_][A-Za-z0-9_]*))")
SH_DEFAULT = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*:?-(?P<d>[^${}]+)\}")
IMAGE_FIELDS = frozenset({"image", "imageName"})
KUSTOMIZE_UNFOLLOWED = ("replacements", "helmCharts", "helmGlobals", "configurations", "transformers", "generators",
                        "components", "vars", "openapi", "crds")
# `kubectl set image <resource> <container>=<ref> ...` and `kustomize edit set image <name>=<ref>` (review fix): every
# name=ref pair (including `*=ref`) is a reference.
SH_SET_IMAGE = re.compile(r"(?:\bkubectl\b.*?\bset\s+image|\bkustomize\b.*?\bedit\s+set\s+image)\b(?P<rest>.*)$")
UPSTREAM_LOCK_PATH = REPO_ROOT / "configs" / "upstream-artifacts.sha256"
UPSTREAM_IMAGES_PATH = Path(__file__).resolve().parent / "bootstrap-upstream-images.yaml"
# D-UPS-20 (#103): follow-ups that close the D-UPS-17 limits, each fail closed.
# - Run-time overrides: an image variable may only take the value of a literal assignment the gate checks.
#   `NAME="${OVERRIDE:-<literal>}"` (accepted by D-UPS-17) and every `${X:-..}`, `${X:=..}`, `${X-..}`, `${X=..}`,
#   `${X:+..}`, `${X+..}` of a name containing IMAGE fail; a `$NAME` use is checked only against an unconditional
#   literal assignment of the same file (a statement of its own, optionally after export/local/readonly/declare; not
#   inside if/while/until/for/select/case or a brace group, not after && or ||, not a `NAME=x cmd` prefix, not in a
#   heredoc) and, for a use outside any function body, on an earlier line. Python `os.environ`/`os.getenv` lookups of
#   a name containing IMAGE fail. The block structure is a heuristic over logical lines (_shell_structure: quoted text,
#   also across lines, trailing comments and heredoc bodies are masked before keywords are read); `eval`, `source`d
#   files and aliases are not followed, and a function that uses the variable and is called before the top-level
#   assignment is not detected.
# - `kubectl patch` (also inside `$( ... )`): the `-p`/`--patch` body is parsed (YAML/JSON); `--type json` op lists are
#   read like JSON 6902 patch files, merge/strategic bodies are walked like manifests, and for a Secret/ConfigMap target
#   `*IMAGE*` data keys are read (Secret data base64-decoded). A body the gate cannot read fails: `--patch-file` (a
#   file or stdin), a variable, a command substitution, `-f`/`-k` targets with such a body, an unknown `--type`, a
#   heredoc. The one exception is the bootstrap's way of passing credentials off argv: a Secret/ConfigMap patch read
#   from stdin that `printf '<literal {...} format>' ...` pipes in on the same logical line, with no `image` anywhere
#   on that line (no heredoc). Keys and values its arguments fill in are not traced (credentials and URLs today), so
#   a printf argument that brings in an `*IMAGE*` key under another spelling is a known limit.
# - Kustomize: local `resources`/`bases` are followed (follow_kustomize_resources); JSON 6902 `copy`/`move` fail closed.
# - Python under scripts/ and csp/ (not scripts/ci/): see python_image_refs.
IMAGE_VAR_NAME = re.compile(r"(?:[A-Z_][A-Z0-9_]*)?IMAGE[A-Z0-9_]*")  # the upper-case names SH_IMAGE_ASSIGN checks
SH_IMAGE_ENV_OVERRIDE = re.compile(r"\$\{(?P<n>[A-Za-z_][A-Za-z0-9_]*)(?P<op>:?[-=+])")
SH_ASSIGN_PREFIX = re.compile(r"\s*(?:(?:export|local|readonly|declare(?:\s+-\w+)*)\s+)?")
SH_HEREDOC_START = re.compile(r"(?<![<\w])<<(?!<)(?P<dash>-?)[ \t]*(?P<q>['\"]?)(?P<w>[A-Za-z_][A-Za-z0-9_]*)(?P=q)")
SH_FUNCTION_HEADER = re.compile(r"\s*(?:function\s+[A-Za-z_][\w:.-]*(?:\s*\(\s*\))?|[A-Za-z_][\w:.-]*\s*\(\s*\))"
                                r"\s*(?P<brace>[{(])?\s*$")
SH_INLINE_FUNCTION = re.compile(r"\s*(?:function\s+[A-Za-z_][\w:.-]*(?:\s*\(\s*\))?|[A-Za-z_][\w:.-]*\s*\(\s*\))\s*\{")
SH_SEGMENT_SPLIT = re.compile(r";;|&&|\|\||[;&|]")
SH_CONTROL_OPEN = frozenset({"if", "while", "until", "for", "select", "case"})
SH_CONTROL_CLOSE = frozenset({"fi", "done", "esac"})
KUBECTL_PATCH_HINT = re.compile(r"\bkubectl\b.*\bpatch\b")
# Review fix (D-UPS-20): only these flags are understood, each with its arity; any other flag on a `kubectl ... patch`
# (before or after the subcommand) fails closed, so a value flag the gate does not know cannot shift the positionals.
KUBECTL_GLOBAL_VALUE_FLAGS = frozenset({
    "-n", "--namespace", "--context", "--kubeconfig", "--cluster", "--user", "-s", "--server", "--token", "--as",
    "--as-group", "--as-uid", "--request-timeout", "--certificate-authority", "--client-certificate", "--client-key",
    "--tls-server-name", "--cache-dir", "-v", "--v", "--username", "--password"})
KUBECTL_GLOBAL_BOOL_FLAGS = frozenset({"--insecure-skip-tls-verify", "--match-server-version", "--warnings-as-errors",
                                       "--disable-compression"})
KUBECTL_PATCH_VALUE_FLAGS = frozenset({"--type", "-p", "--patch", "--patch-file", "-f", "--filename", "-k",
                                       "--kustomize", "--field-manager", "--subresource", "-o", "--output",
                                       "--template"})
KUBECTL_PATCH_BOOL_FLAGS = frozenset({"--local", "--record", "-R", "--recursive", "--allow-missing-template-keys",
                                      "--show-managed-fields"})
KUBECTL_VALUE_FLAGS = KUBECTL_GLOBAL_VALUE_FLAGS | KUBECTL_PATCH_VALUE_FLAGS
# A `patch` word the gate must account for: as a command word after something kubectl-like, or followed by a patch
# body/type flag (an alias, a wrapper function, a variable holding kubectl). Each one must be a parsed invocation.
PATCH_WORD = re.compile(r"(?<![\w./-])patch(?![\w.-])")
KUBECTL_MENTION = re.compile(r"\bkubectl\b|\$\{?[A-Za-z_]*KUBECTL")
PATCH_BODY_FLAG = re.compile(r"(?:^|\s)(?:-p|--patch|--patch-file|--type)(?=[=\s'\"]|$)")
SH_IMAGE_NAME_WORD = re.compile(r"(?<![A-Za-z0-9_])(?:[A-Z_][A-Z0-9_]*)?IMAGE[A-Z0-9_]*(?![A-Za-z0-9_])")
SH_OPAQUE_COMMANDS = frozenset({"eval", "source", "."})
SH_LEAD_WORDS = frozenset({"{", "(", "then", "do", "else", "!", "if", "elif", "while", "until", "command", "builtin",
                           "exec"})
KUBECTL_DATA_KINDS = {"secret": "Secret", "secrets": "Secret", "configmap": "ConfigMap", "configmaps": "ConfigMap",
                      "cm": "ConfigMap"}


def _unquote(value: str) -> str:
    return value[1:-1] if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'" else value


def _logical_shell_lines(text: str):
    """(first line number, joined line) with backslash continuations joined and full-line comments dropped."""
    buf, start = "", 0
    for number, raw in enumerate(text.splitlines(), 1):
        if not buf:
            start = number
            if raw.lstrip().startswith("#"):
                continue
        if raw.endswith("\\"):
            buf += raw[:-1] + " "
            continue
        yield start, buf + raw
        buf = ""
    if buf:
        yield start, buf


def _printf_argument(line: str, position: int) -> str | None:
    """The printf argument that fills the format specifier at `position` of `line`, or None (D-UPS-18)."""
    for match in SH_PRINTF.finditer(line):
        start, end = match.span("fmt")
        if not start < position < end - 1:
            continue
        index = sum(1 for spec in PRINTF_SPEC.findall(line[start + 1:position]) if spec != "%%")
        try:
            args = shlex.split(match.group("args"))
        except ValueError:
            return None
        return args[index] if index < len(args) else None
    return None


@functools.lru_cache(maxsize=131072)  # pure: strings in, strings out
def _mask_shell_quotes(line: str, quote: str | None) -> tuple[str, str | None]:
    """The line with quoted characters replaced by `_` (quote marks kept) and a trailing comment dropped, plus the quote
    still open at its end (a string that continues on the next line); quote is the one open at its start."""
    out, i = [], 0
    while i < len(line):
        c = line[i]
        if c == "\\" and quote != "'" and i + 1 < len(line):
            out.append("__")
            i += 2
            continue
        if quote:
            out.append(c if c == quote else "_")
            quote = None if c == quote else quote
        elif c == "#" and (i == 0 or line[i - 1].isspace()):
            break
        else:
            out.append(c)
            quote = c if c in "'\"" else None
        i += 1
    return "".join(out), quote


@functools.lru_cache(maxsize=4096)  # pure; callers only read the result
def _shell_structure(text: str) -> dict[int, tuple[bool, bool, bool]]:
    """Logical line number -> (inside a heredoc body, conditional, inside a function body) (D-UPS-20).
    A heuristic over logical lines: if/while/until/for/select/case open a conditional block and fi/done/esac close
    it; a `{` word opens a brace group (a function body when the line is a function header, also `name() (`) and
    `}` (`)`) closes it. A line is conditional when it is inside any of these blocks, opens one itself (a one-line
    `if ...; fi` or `f() { ...; }`), or continues a previous line that ends in `&&`, `||` or `|` (review fix: the
    assignment then runs only on one branch, or in a pipeline subshell). Function bodies count as conditional: a
    function may never be called, or be called on one branch only."""
    out: dict[int, tuple[bool, bool, bool]] = {}
    stack: list[str] = []
    heredocs: list[tuple[bool, str]] = []
    pending_function, quote, continued = False, None, False
    for number, raw in _logical_shell_lines(text):
        in_function = any(s.startswith("fn") for s in stack)
        conditional = bool(stack) or continued
        if heredocs:
            out[number] = (True, conditional, in_function)
            dash, word = heredocs[0]
            if (raw.lstrip("\t") if dash else raw) == word:
                heredocs.pop(0)
            continue
        depth = len(stack)
        pushed = False
        line, quote = _mask_shell_quotes(raw, quote)  # keywords inside quotes (also across lines) and comments vanish
        heredocs += [(bool(m.group("dash")), m.group("w")) for m in SH_HEREDOC_START.finditer(raw)
                     if line[m.start():m.start() + 2] == "<<"]
        tail = line.rstrip()
        continued = tail.endswith(("&&", "||", "|")) and not tail.endswith(";;")
        header = SH_FUNCTION_HEADER.match(line)
        if header:
            if header.group("brace"):
                stack.append("fnp" if header.group("brace") == "(" else "fn")
            else:
                pending_function = True
            out[number] = (False, True, True)
            continue
        for segment in SH_SEGMENT_SPLIT.split(line):
            words = segment.split()
            if not words:
                continue
            if pending_function and words[0] in ("{", "("):
                stack.append("fnp" if words[0] == "(" else "fn")
                pushed = True
                words = words[1:]
            pending_function = False
            inline_function = SH_INLINE_FUNCTION.match(segment)
            if inline_function:
                stack.append("fn")
                pushed = True
                words = segment[inline_function.end():].split()
            if words and words[0] == ")" and stack and stack[-1] == "fnp":
                stack.pop()
                words = words[1:]
            elif words and (words[0] in SH_CONTROL_CLOSE or words[0] == "}"):
                if stack:
                    stack.pop()
                words = words[1:]
            if words and words[0] in ("then", "do", "else", "elif"):
                words = words[1:]
            if words and words[0] in SH_CONTROL_OPEN:
                stack.append("ctl")
                pushed = True
            if "{" in words:
                stack.extend("ctl" for word in words if word == "{")
                pushed = True
        out[number] = (False, conditional or pushed or len(stack) > depth, in_function or pushed and "fn" in stack)
    return out


def _is_operator(word: str) -> bool:
    return bool(word) and all(c in "();<>|&" for c in word)


def _stdin_producer(words: list[str], start: int) -> int | None:
    """Index of the command word piped into the command at words[start] (`printf ... | kubectl ...`), or None."""
    j = start - 1
    while j >= 0 and words[j] in SH_WRAPPERS:
        j -= 1
    if j < 0 or words[j] != "|":
        return None
    j -= 1
    while j >= 0 and not _is_operator(words[j]):
        j -= 1
    return j + 1 if j + 1 < start else None


PRINTF_SIMPLE_ESCAPES = {"\\": "\\", "n": "\n", "t": "\t", "r": "\r", '"': '"', "'": "'", "a": "\a", "b": "\b",
                         "f": "\f", "v": "\v", "e": "\x1b", "E": "\x1b"}


def _printf_decoded(fmt: str) -> str | None:
    """The printf format with its backslash escapes applied, or None when it uses an escape that can spell any
    character (\\x, \\u, \\U, octal) or a %b conversion, which expands escapes in its argument (review fix)."""
    if re.search(r"%[-+ #0]*\d*(?:\.\d+)?b", fmt):
        return None
    out, i = [], 0
    while i < len(fmt):
        if fmt[i] == "\\" and i + 1 < len(fmt):
            nxt = fmt[i + 1]
            if nxt not in PRINTF_SIMPLE_ESCAPES:
                return None
            out.append(PRINTF_SIMPLE_ESCAPES[nxt])
            i += 2
            continue
        out.append(fmt[i])
        i += 1
    return "".join(out)


def _kubectl_patch(where: str, line: str, words: list[str], start: int, args: list[str],
                   errors: list[str]) -> list[str]:
    """Image references one `kubectl patch` sets (D-UPS-20); an unreadable body fails closed (see the rule comment)."""
    body = body_flag = None
    patch_type, from_file, positionals, k = "strategic", False, [], 0

    def fail(reason: str) -> list[str]:
        errors.append(f"{where}: kubectl patch {reason} — the gate cannot read the image it may set (fail closed) "
                      "(D-UPS-20)")
        return []
    while k < len(args):
        word = args[k]
        flag, eq, inline = word.partition("=") if word.startswith("-") else (word, "", "")
        if flag in KUBECTL_VALUE_FLAGS:
            value = inline if eq else (args[k + 1] if k + 1 < len(args) else None)
            k += 1 if eq else 2
            if flag in ("-p", "--patch", "--patch-file"):
                if body_flag is not None:
                    return fail(f"with more than one body flag ({body_flag} and {flag})")
                body, body_flag = value, flag
            elif flag == "--type":
                patch_type = value or ""
            elif flag in ("-f", "--filename", "-k", "--kustomize"):
                from_file = True
            continue
        if flag in KUBECTL_GLOBAL_BOOL_FLAGS | KUBECTL_PATCH_BOOL_FLAGS or (flag == "--dry-run" and eq):
            k += 1
            continue
        if word.startswith("-") and word != "-":
            return fail(f"with flag {flag!r} the gate does not know (its arity could shift the arguments)")
        positionals.append(word)
        k += 1
    resource = None if from_file or not positionals else positionals[0].split("/")[0].split(".")[0].lower()
    data_kind = KUBECTL_DATA_KINDS.get(resource or "")

    def unreadable(reason: str) -> list[str]:
        index = _stdin_producer(words, start)
        producer = os.path.basename(words[index]) if index is not None else None
        fmt = words[index + 1] if producer == "printf" and index + 1 < start else ""
        decoded = _printf_decoded(fmt)
        literal_args = [w for w in words[index + 2:start] if not _is_operator(w)] if producer == "printf" else []
        if data_kind and body_flag == "--patch-file" and body in ("/dev/stdin", "-") and producer == "printf" \
                and fmt.startswith("{") and "$" not in fmt and "`" not in fmt \
                and decoded is not None and "\\u" not in decoded.lower() \
                and not any("\\" in w for w in literal_args) \
                and "image" not in line.lower() and "image" not in decoded.lower() \
                and not any(w.startswith("<<") for w in words):
            return []  # a literal printf format piped into a Secret/ConfigMap patch, no image named on the line
        return fail(reason)
    if body is None:
        return unreadable("without a -p/--patch body")
    if body_flag == "--patch-file":
        return unreadable(f"--patch-file {body!r} (a file or stdin)")
    if patch_type not in ("strategic", "merge", "json"):
        return unreadable(f"--type {patch_type!r}")
    if "$(" in body or "`" in body:
        return unreadable("body built by a command substitution")
    try:
        doc = yaml.safe_load(body)
    except yaml.YAMLError:
        return unreadable("body that does not parse as YAML/JSON")
    out: list[str] = []
    if patch_type == "json":
        if not is_json6902(doc):
            return unreadable("--type json body that is not a JSON 6902 op list")
        return json6902_image_refs(where, doc, errors, data_kind)
    if not isinstance(doc, dict):
        return unreadable("body that is not a mapping")
    _walk_bootstrap_yaml({**doc, "kind": data_kind} if data_kind else doc, out, errors, where)
    return out


def _kubectl_patch_refs(rel: str, number: int, line: str, errors: list[str]) -> tuple[list[str], int]:
    """Image references of every `kubectl ... patch` on a logical line, also inside `$( ... )`, and how many patch
    invocations were parsed (shell_image_refs compares that with the `patch` words on the line)."""
    if not KUBECTL_PATCH_HINT.search(line):
        return [], 0
    words, out, parsed = _lex_words(line), [], 0
    for i, word in enumerate(words):
        if word.startswith("$(") and word.endswith(")"):
            inner, count = _kubectl_patch_refs(rel, number, word[2:-1], errors)
            out, parsed = out + inner, parsed + count
            continue
        if os.path.basename(word) != "kubectl":
            continue
        end = i + 1
        while end < len(words) and not _is_operator(words[end]):
            end += 1
        args, k = words[i + 1:end], 0
        while k < len(args) and args[k].startswith("-"):
            flag, eq, _ = args[k].partition("=")
            if flag in KUBECTL_GLOBAL_VALUE_FLAGS:
                k += 1 if eq else 2
            elif flag in KUBECTL_GLOBAL_BOOL_FLAGS:
                k += 1
            else:
                break
        head = i
        while head > 0 and not _is_operator(words[head - 1]):
            head -= 1
        if k < len(args) and args[k] == "patch" and any(os.path.basename(w) == "xargs" for w in words[head:i]):
            parsed += 1  # D-UPS-21 (review L1): xargs substitutes its input into the body (`-I{} ... -p {}`)
            errors.append(f"{rel}:{number}: kubectl patch run by xargs — its input can replace or extend the body "
                          "the gate reads (fail closed) (D-UPS-21)")
        elif k < len(args) and args[k] == "patch":
            parsed += 1
            out += _kubectl_patch(f"{rel}:{number}", line, words, i, args[k + 1:], errors)
        elif k < len(args) and args[k].startswith("-") and "patch" in args[k:]:
            parsed += 1
            errors.append(f"{rel}:{number}: kubectl flag {args[k]!r} before the subcommand is not one the gate knows "
                          "— cannot tell whether it runs a patch (fail closed) (D-UPS-20)")
    return out, parsed


# D-UPS-25 (#103): helm value overrides. A `helm install`, `helm upgrade` or `helm template` (the bootstrap pipes
# `helm template` into `kubectl apply`, so it is not only a render) can replace the images a chart deploys with
# `--set`, `--set-string`, `--set-literal`, `--set-file`, `--set-json`, `-f/--values <file>` or `--post-renderer`, and
# `--reuse-values`/`--reset-then-reuse-values` bring back overrides from the cluster. On every such invocation in the
# scanned shell (heredoc bodies included), Makefile and Python text (Python command lists and wrapper calls are rendered
# as shell lines first; Makefiles anywhere and *.sh under demo/ and scripts/ci/ get only these rules, helm_extra_paths):
#   a key path is image-ish when one of its segments (lower case, `[n]` dropped) is image, images, repository,
#   registry, tag, digest or contains `image` (imageName, imageTag, imageRegistry, imageRepository, image.override,
#   sidecarImage, ...), unless a segment is imagePullPolicy, pullPolicy, imagePullSecrets or pullSecrets;
#   `--set`/`--set-string`/`--set-literal` with an image-ish key (`--set` and `--set-string` split at unescaped commas
#   outside `{}` first): the value must be a literal repo:tag@sha256:<64 hex>, which is then checked by the bootstrap
#   image lock like a `--image=` (a per-file `<path> IMAGE <ref>` record in VERSIONS.md, the same digest as a deployed
#   pin). Tag-only, repository-only, digest-only and split overrides fail:
#   the gate does not render the chart, so it cannot tell which reference the chart builds from split keys (a chart
#   may ignore a digest unless another key enables it); a non-literal key fails;
#   `--set-file` with an image-ish key, `--set-json` whose text is non-literal or names an image-ish word, and
#   `--post-renderer`, `--post-renderer-args`, `--reuse-values`, `--reset-then-reuse-values` fail;
#   `-f/--values` (comma-separated too): a repository file (a relative path read from the repository root, or
#   `${<NAME>ROOT}/...`) is read as YAML and every scalar under an image-ish key path is checked like a `--set`
#   value (one equal to a deployed VERSIONS.md pin needs no per-file record: a chart's own values.yaml re-read by a
#   render); stdin (`-`), a URL, a process substitution, an absolute path, any other variable path, a missing file and
#   unparsable YAML fail;
#   a `"${NAME[@]}"`/`${NAME[*]}` argument is replaced by the words of every `NAME=(...)`/`NAME+=(...)` of the same
#   file (all branches together); a name with no such assignment, bound any other way (`NAME[i]=`, `read -a`, ...),
#   `$@`/`$*` and an opaque Python splice (`*x`) fail, except an opaque splice into a Python `helm template` (the
#   D-UPS-21 render exemption, kept);
#   with more than two positionals (helm accepts a release and a chart), every variable or command-substitution word
#   among them fails (shell lines, Python command lists and wrapper calls; review Lows a/b of 4cda3e6); a word holding
#   an unescaped backtick substitution is such a word too (HELM_BACKTICK_WORD, D-UPS-25 follow-up);
#   helm inside backticks, an `sh|bash|... -c` script or after `eval` is parsed as its own line (review M1); `--set-json`
#   values are JSON-decoded and checked by key path (review M2);
#   a variable `-f` path listed in scripts/ci/helm-values-exceptions.yaml (exact file + logical line + path) passes,
#   and each of its candidate values files is scanned with the rule above; an entry no scan matches fails as stale.
HELM_OVERRIDE_SUBCOMMANDS = frozenset({"install", "upgrade", "template"})
HELM_GLOBAL_VALUE_FLAGS = frozenset({"--namespace", "-n", "--kubeconfig", "--kube-context", "--repository-config",
                                     "--repository-cache", "--registry-config", "--burst-limit", "--qps",
                                     "--color", "--colour", "--content-cache",
                                     "--kube-apiserver", "--kube-as-user", "--kube-as-group", "--kube-ca-file",
                                     "--kube-tls-server-name", "--kube-token"})
# helm v4.3.3 `install`, `upgrade` and `template` flags that take a value (`--dry-run` and `--wait` take one only after
# `=`). #757: v4 added the global `--color`/`--colour`/`--content-cache` (always a value). `--server-side` is left out on
# purpose: a value on `upgrade` but a bool on `install`, so reading it as a value could swallow a following `--set`.
HELM_VALUE_FLAGS = HELM_GLOBAL_VALUE_FLAGS | frozenset({
    "--api-versions", "--ca-file", "--cert-file", "--description", "--history-max", "--key-file", "--keyring",
    "--kube-version", "--labels", "--name-template", "--output", "--output-dir", "--password", "--post-renderer",
    "--post-renderer-args", "--repo", "--set", "--set-file", "--set-json", "--set-literal", "--set-string",
    "--show-only", "--timeout", "--username", "--values", "--version"})
HELM_VALUE_SHORTS = {"a": "--api-versions", "f": "--values", "l": "--labels", "n": "--namespace", "o": "--output",
                     "s": "--show-only"}
HELM_BOOL_SHORTS = frozenset("ghi")
HELM_FAIL_FLAGS = {
    "--post-renderer": "a post-renderer rewrites the rendered manifests, images included",
    "--post-renderer-args": "a post-renderer rewrites the rendered manifests, images included",
    "--reuse-values": "the previous release's values (overrides set outside Git included) are reused",
    "--reset-then-reuse-values": "the previous release's values (overrides set outside Git included) are reused"}
HELM_IMAGE_SEGMENTS = frozenset({"image", "images", "repository", "registry", "tag", "digest"})
HELM_NOT_IMAGE_SEGMENTS = frozenset({"imagepullpolicy", "pullpolicy", "imagepullsecrets", "pullsecrets"})
HELM_IMAGE_WORD = re.compile(r"(?i)image|repositor|registr|tag|digest")
HELM_ROOT_PATH = re.compile(r"\$(?:\{[A-Za-z_]*ROOT\}|[A-Za-z_]*ROOT)/(?P<rest>[^$`]+)")
HELM_ARRAY_WORD = re.compile(r"\$\{(?P<n>[A-Za-z_][A-Za-z0-9_]*)\[[@*]\]\}")
HELM_ALL_ARGS = frozenset({"$@", "${@}", "$*", "${*}"})
HELM_ARRAY_ASSIGN = re.compile(r"(?P<n>[A-Za-z_][A-Za-z0-9_]*)\+?=")
HELM_END_TOKENS = frozenset({"|", "||", "&&", ";", "&", ";;", "|&", ")"})
HELM_MENTION = re.compile(r"\bhelm\b")
HELM_VALUES_KIND = "helm -f "  # the construct of a values-file image reference (evaluate_bootstrap_lock)
PY_SPLICE = "${PYSPLICE[@]}"  # how a Python splice the gate cannot resolve (`*x`) is rendered (D-UPS-25)


HELM_BACKTICK_WORD = "$`...`"  # how a backtick substitution is rendered in a helm word (a variable word, follow-up)


def _helm_backticks(line: str) -> str:
    """`line` with each unescaped backtick substitution outside single quotes replaced by HELM_BACKTICK_WORD, so it
    stays inside its word and the word reads as a variable one, like a `$( ... )` word (D-UPS-25 follow-up). An
    unclosed backtick is left as it is."""
    out: list[str] = []
    quote, i = None, 0
    while i < len(line):
        c = line[i]
        if c == "\\" and quote != "'":
            out.append(line[i:i + 2])
            i += 2
            continue
        if c == "'" and quote in (None, "'"):
            quote = None if quote == "'" else "'"
        elif c == '"' and quote in (None, '"'):
            quote = None if quote == '"' else '"'
        elif c == "`" and quote != "'":
            j = i + 1
            while j < len(line) and line[j] != "`":
                j += 2 if line[j] == "\\" else 1
            if j < len(line):
                out.append(HELM_BACKTICK_WORD)
                i = j + 1
                continue
        out.append(c)
        i += 1
    return "".join(out)


def _helm_words(line: str) -> list[str]:
    """Shell words of one logical line, operators as their own tokens, `$( ... )` and `<( ... )` collapsed into one
    word each, a backtick substitution rendered as HELM_BACKTICK_WORD inside its word; raises ValueError when the line
    does not tokenize (unbalanced quotes)."""
    line = _helm_backticks(line)
    lexer = shlex.shlex(SH_MAKE_VAR.sub(r"${\1}", line), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = list(lexer)
    out, i = [], 0
    while i < len(tokens):
        opens = tokens[i] == "$" and i + 1 < len(tokens) and tokens[i + 1].startswith("(")
        if opens or tokens[i].startswith(("<(", ">(")):
            depth, j, parts = 0, i + 1 if opens else i, []
            while j < len(tokens):
                depth += tokens[j].count("(") - tokens[j].count(")")
                parts.append(tokens[j])
                j += 1
                if depth <= 0:
                    break
            out.append(("$" if opens else "") + " ".join(parts))
            i = j
            continue
        out.append(tokens[i])
        i += 1
    return out


def _helm_arrays(text: str) -> tuple[dict[str, list[str]], set[str], dict[str, list[str]]]:
    """Words of every `NAME=(...)`/`NAME+=(...)` of a shell file (all assignments of a name together, in file order),
    the names that are also bound some other way, and for each word the logical line it came from (whitespace
    collapsed; matched against helm-values-exceptions.yaml) (D-UPS-25)."""
    arrays: dict[str, list[str]] = {}
    origins: dict[str, list[str]] = {}
    codes: list[str] = []
    structure = _shell_structure(text)
    quote = None
    broken: set[str] = set()
    for number, line in _logical_shell_lines(text):
        if structure.get(number, (False,))[0]:
            continue
        masked, quote = _mask_shell_quotes(line, quote)
        code = line[:len(masked)]
        codes.append(code)
        if "=(" not in code:
            continue
        try:
            words = _helm_words(code)
        except ValueError:
            broken.update(re.findall(r"([A-Za-z_][A-Za-z0-9_]*)\+?=\(", code))
            continue
        for i, word in enumerate(words[:-1]):
            match = HELM_ARRAY_ASSIGN.fullmatch(word)
            if not match or words[i + 1] != "(":
                continue
            body, j = [], i + 2
            while j < len(words) and words[j] != ")":
                body.append(words[j])
                j += 1
            arrays.setdefault(match.group("n"), []).extend(body)
            origins.setdefault(match.group("n"), []).extend([" ".join(code.split())] * len(body))
    rebound = set(broken)
    for name in arrays:
        for code in codes:
            for match in re.finditer(rf"(?<![A-Za-z0-9_]){name}(?![A-Za-z0-9_])", code):
                before, after = code[:match.start()], code[match.end():]
                if re.search(r"\$\{?[#!]?$", before) or re.match(r"\+?=\(", after):
                    continue
                rebound.add(name)
    return arrays, rebound, origins


def _helm_key_segments(key: str) -> list[str]:
    """Key path segments as helm's strvals parser reads them: an unescaped `.` splits, and a backslash escapes the next
    character, whatever it is (`ima\\ge` is `image`, review fix N1); list indexes are dropped."""
    parts, current, i = [], [], 0
    while i < len(key):
        if key[i] == "\\" and i + 1 < len(key):
            current.append(key[i + 1])
            i += 2
            continue
        if key[i] == ".":
            parts.append("".join(current))
            current = []
        else:
            current.append(key[i])
        i += 1
    parts.append("".join(current))
    return [re.sub(r"\[[^\]]*\]", "", p).lower() for p in parts]


def _helm_image_key(key: str) -> bool:
    segments = _helm_key_segments(key)
    if any(s in HELM_NOT_IMAGE_SEGMENTS for s in segments):
        return False
    return any(s in HELM_IMAGE_SEGMENTS or "image" in s for s in segments)


def _helm_set_pairs(text: str, literal: bool = False) -> list[tuple[str, str | None]]:
    """(key, value) pairs of one `--set`/`--set-string`/`--set-file` argument: split at commas outside `{...}` and not
    escaped, each at its first unescaped `=`; `--set-literal` is one pair whose value is the rest."""
    if literal:
        key, eq, value = text.partition("=")
        return [(key, value if eq else None)]
    pieces, buf, depth, i = [], "", 0, 0
    while i < len(text):
        c = text[i]
        if c == "\\" and i + 1 < len(text):
            buf += text[i:i + 2]
            i += 2
            continue
        if c == "{":
            depth += 1
        elif c == "}":
            depth = max(depth - 1, 0)
        if c == "," and depth == 0:
            pieces.append(buf)
            buf = ""
        else:
            buf += c
        i += 1
    pieces.append(buf)
    out = []
    for piece in pieces:
        match = re.search(r"(?<!\\)=", piece)
        out.append((piece[:match.start()], piece[match.end():]) if match else (piece, None))
    return out


def _helm_values_scalars(node: object, path: list[str], out: list[tuple[str, object]], keep_first: bool = True) -> None:
    """Scalars of a values tree with their key paths; the first segment is kept as written (a dotted `--set-json` key),
    YAML/JSON keys have their dots escaped."""
    if isinstance(node, dict):
        for key, value in node.items():
            _helm_values_scalars(value, path + [str(key)], out, keep_first)
    elif isinstance(node, list):
        for item in node:
            _helm_values_scalars(item, path, out, keep_first)
    else:
        out.append((".".join(p if i == 0 and keep_first else p.replace(".", "\\.") for i, p in enumerate(path)), node))


HELM_EXCEPTIONS_PATH = Path(__file__).resolve().parent / "helm-values-exceptions.yaml"
HELM_EXCEPTION_KEYS = frozenset({"file", "line", "path", "reason", "candidates", "render_only"})
HELM_EXCEPTIONS_USED: set[tuple[str, str, str]] = set()  # (file, line, path) matched since the last scan started


def helm_values_exceptions(root: Path = REPO_ROOT) -> tuple[dict[tuple[str, str, str], dict], list[str]]:
    """The reviewed variable `-f/--values` exceptions (scripts/ci/helm-values-exceptions.yaml under root, else the
    repository's), keyed by (file, line with whitespace collapsed, path), plus errors for malformed entries
    (D-UPS-25)."""
    path = root / HELM_EXCEPTIONS_PATH.relative_to(REPO_ROOT)
    path = path if path.is_file() else HELM_EXCEPTIONS_PATH
    where = "scripts/ci/helm-values-exceptions.yaml"
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        return {}, [f"{where}: unreadable ({exc.__class__.__name__}) (fail closed) (D-UPS-25)"]
    entries = doc.get("exceptions") if isinstance(doc, dict) and set(doc) == {"exceptions"} else None
    if not isinstance(entries, list):
        return {}, [f"{where}: must be a mapping with one key `exceptions` holding a list (D-UPS-25)"]
    out: dict[tuple[str, str, str], dict] = {}
    errors: list[str] = []
    for index, entry in enumerate(entries):
        label = f"{where}: exception {index + 1}"
        if not isinstance(entry, dict) or set(entry) - HELM_EXCEPTION_KEYS \
                or not all(isinstance(entry.get(k), str) and entry.get(k).strip() for k in ("file", "line", "path", "reason")) \
                or not isinstance(entry.get("candidates"), list) \
                or not all(isinstance(c, str) and c and "$" not in c and not os.path.isabs(c)
                           and not os.path.normpath(c).startswith("..") for c in entry["candidates"]) \
                or not isinstance(entry.get("render_only", False), bool):
            errors.append(f"{label}: needs string file/line/path/reason, a list of literal repository `candidates` "
                          "and an optional boolean render_only, and no other key (D-UPS-25)")
            continue
        if entry.get("render_only") and (not entry["file"].startswith("tests/") or entry["candidates"]):
            errors.append(f"{label}: render_only is allowed only for a file under tests/ with no candidates (D-UPS-25)")
            continue
        if not entry.get("render_only") and not entry["candidates"]:
            errors.append(f"{label}: an entry that is not render_only needs at least one candidate values file — the "
                          "compensating scan reads them (D-UPS-25)")
            continue
        key = (entry["file"], " ".join(entry["line"].split()), entry["path"])
        if key in out:
            errors.append(f"{label}: duplicate entry (D-UPS-25)")
            continue
        out[key] = entry
    return out, errors


def helm_exception_errors(root: Path = REPO_ROOT) -> list[str]:
    """Malformed and stale exceptions after a scan: an entry no scanned line matched fails (D-UPS-25)."""
    entries, errors = helm_values_exceptions(root)
    for key in sorted(set(entries) - HELM_EXCEPTIONS_USED):
        errors.append(f"scripts/ci/helm-values-exceptions.yaml: stale exception {key[0]}: {key[1]!r} (path {key[2]!r}) "
                      "— no scanned line matches it any more; delete or correct the entry (D-UPS-25)")
    return errors


def _helm_values_file(where: str, number: int, value: str, root: Path,
                      refs: list[tuple[int, str, str]], errors: list[str], origin: str = "",
                      sub: str = "", piped: bool = False) -> None:
    for path in value.split(","):
        problem = None
        rel = path
        if path == "-":
            problem = "stdin"
        elif path.startswith(("<(", ">(")):
            problem = "a process substitution"
        elif re.match(r"[A-Za-z][A-Za-z0-9+.-]*://", path):
            problem = "a URL"
        elif "$" in path or "`" in path:
            match = HELM_ROOT_PATH.fullmatch(path)
            if match:
                rel = match.group("rest")
            else:
                problem = "a path the shell or the environment builds"
        if problem is None and (os.path.isabs(rel) or not rel):
            problem = "an absolute path (outside the repository)"
        if problem is None:
            rel = os.path.normpath(rel)
            if rel == ".." or rel.startswith("../"):
                problem = "outside the repository"
            elif not (root / rel).is_file():
                problem = "not a file in the repository"
        if problem == "a path the shell or the environment builds":
            key = (where, " ".join(origin.split()), path)
            entry = helm_values_exceptions(root)[0].get(key)
            if entry is not None:
                HELM_EXCEPTIONS_USED.add(key)
                if entry.get("render_only") and (sub != "template" or piped):
                    errors.append(f"{where}:{number}: render-only helm values exception for {path!r} needs a "
                                  "`helm template` whose output this line does not pipe on (fail closed) (D-UPS-25)")
                for candidate in entry["candidates"]:  # the compensating scan: same rule as a literal -f file
                    _helm_values_file(where, number, candidate, root, refs, errors)
                continue
        if problem:
            errors.append(f"{where}:{number}: helm -f/--values {path!r} is {problem} — cannot read the image values it "
                          "may set (fail closed) (D-UPS-25)")
            continue
        try:
            docs = list(yaml.safe_load_all((root / rel).read_text(encoding="utf-8")))
        except (yaml.YAMLError, UnicodeDecodeError) as exc:
            errors.append(f"{where}:{number}: helm values file {rel} is not readable YAML ({exc.__class__.__name__}) — "
                          "cannot read the image values it may set (fail closed) (D-UPS-25)")
            continue
        scalars: list[tuple[str, object]] = []
        for doc in docs:
            if doc is not None:
                _helm_values_scalars(doc, [], scalars, keep_first=False)
        for key, scalar in scalars:
            if not _helm_image_key(key):
                continue
            if isinstance(scalar, str) and IMAGE_PIN.fullmatch(scalar):
                refs.append((number, f"{HELM_VALUES_KIND}{rel} {key}", scalar))
            else:
                errors.append(f"{where}:{number}: helm values file {rel} sets image field {key} to {scalar!r} — an "
                              "image value override must be a literal repo:tag@sha256:<64 hex> recorded in VERSIONS.md "
                              "(fail closed) (D-UPS-25)")


def _helm_set_json(where: str, number: int, text: str,
                   refs: list[tuple[int, str, str]], errors: list[str]) -> None:
    """`--set-json key=<json>[,key=<json>...]` (review fix M2): each value is decoded with a JSON decoder (so
    `\\u0061`-style escapes cannot hide a key) and every scalar under an image-ish key path is checked like a `--set`
    value; a non-literal text, a non-literal key and anything that does not decode fail closed."""
    def fail(why: str) -> None:
        errors.append(f"{where}:{number}: helm --set-json {text!r} {why} — cannot read the image values it may set "
                      "(fail closed) (D-UPS-25)")
    if "$" in text or "`" in text:
        return fail("is not literal")
    decoder, i = json.JSONDecoder(), 0
    while i < len(text):
        eq = text.find("=", i)
        if eq < 0:
            return fail("has a key without a JSON value")
        key = text[i:eq]
        try:
            value, end = decoder.raw_decode(text, eq + 1)
        except ValueError:
            return fail("does not decode as JSON")
        scalars: list[tuple[str, object]] = []
        _helm_values_scalars(value, [key], scalars)
        for path, scalar in scalars:
            if not _helm_image_key(path):
                continue
            if isinstance(scalar, str) and IMAGE_PIN.fullmatch(scalar):
                refs.append((number, f"helm --set-json {path}", scalar))
            else:
                errors.append(f"{where}:{number}: helm --set-json sets image field {path} to {scalar!r} — an image "
                              "value override must be a literal repo:tag@sha256:<64 hex> (fail closed) (D-UPS-25)")
        if end < len(text) and text[end] != ",":
            return fail("has text after a JSON value")
        i = end + 1


def _helm_set(where: str, number: int, flag: str, text: str,
              refs: list[tuple[int, str, str]], errors: list[str]) -> None:
    if flag == "--set-json":
        _helm_set_json(where, number, text, refs, errors)
        return
    for key, value in _helm_set_pairs(text, literal=flag == "--set-literal"):
        if "$" in key or "`" in key or key.startswith(("<(", ">(")):
            errors.append(f"{where}:{number}: helm {flag} key {key!r} is not literal — it may name an image field "
                          "(fail closed) (D-UPS-25)")
            continue
        if not _helm_image_key(key):
            continue
        if flag == "--set-file":
            errors.append(f"{where}:{number}: helm --set-file {key}=... reads an image field from a file the gate "
                          "does not follow (fail closed) (D-UPS-25)")
            continue
        if value is not None and flag != "--set-literal":
            value = re.sub(r"\\(.)", r"\1", value)
        if value is not None and "$" not in value and "`" not in value and IMAGE_PIN.fullmatch(value):
            refs.append((number, f"helm {flag} {key}", value))
        else:
            errors.append(f"{where}:{number}: helm {flag} {key}={value!r} overrides an image field with something "
                          "other than a literal repo:tag@sha256:<64 hex> (tag-only, digest-only, split or non-literal "
                          "image overrides are not checked against VERSIONS.md) (fail closed) (D-UPS-25)")


HELM_SHELLS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "ash"})


HELM_SHELL_LONG_VALUE_OPTIONS = {"--rcfile", "--init-file"}
# A helm install/upgrade/template command written anywhere in a line's text, quoted strings included: `helm` as its own
# word (or the last part of a path), then flag words with an optional value, then the subcommand (review fix N2)
HELM_COMMAND_TEXT = re.compile(r"(?<![\w.\-])helm(?![\w.\-/])(?:\s+-\S+(?:\s+[^\s-]\S*)?)*?\s+['\"]?"
                               r"(?:install|upgrade|template)\b")
# An override flag word: a long override flag, or a single-dash short-flag word whose letters include f (`-f`, a glued
# value `-f/tmp/v.yaml` or `-f-`, a bundle `-if`/`-fi`); `--force` and `-n` do not match (D-UPS-25 follow-up)
HELM_OVERRIDE_TEXT = re.compile(r"(?:^|(?<=[\s'\"`(;|&]))(?:(?:--set(?:-string|-json|-file|-literal)?|--values|"
                                r"--post-renderer(?:-args)?|--reuse-values|--reset-then-reuse-values)"
                                r"(?=[\s=;|&)'\"`]|$)|-[A-Za-z]*f[^\s;|&)'\"`]*)")
# A variable expansion or command substitution used as the command word before install|upgrade|template (`$HELM`,
# `"${HELM}"`, `${HELM:-helm}`, a Makefile `$(HELM)` or `$$(which helm)`, `$(which helm)`, `"$(command -v helm)"`,
# `` `which helm` ``, a positional or special parameter `$1`, `${1}`, `"$@"`, `$*`), optionally followed by global
# flag words and their values (`-n ns`, `--debug`): helm reached through an expansion, which the parser does not read
# as helm, whatever it holds (D-UPS-25 follow-ups)
HELM_VARIABLE_COMMAND = re.compile(r"(?:^|(?<=[\s`(;|&]))(?P<cmd>['\"]?(?:\$\$?(?:\{[A-Za-z_]\w*[^}]*\}|"
                                   r"\((?:[^()]|\([^()]*\))*\)|[A-Za-z_]\w*|\{(?:[0-9]+|[@*])[^}]*\}|[0-9@*])|"
                                   r"`[^`]*`)['\"]?)"
                                   r"(?:\s+-\S+(?:\s+[^\s-]\S*)?)*?\s+['\"]?(?:install|upgrade|template)\b")


def _helm_substitutions(code: str) -> list[str]:
    """The bodies of the `$( ... )`, `<( ... )` and `>( ... )` substitutions of `code` outside single quotes (review fix
    N2; _helm_words collapses each into one word)."""
    out: list[str] = []
    quote, i = None, 0
    while i < len(code):
        c = code[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if c == "'" and quote in (None, "'"):
            quote = None if quote == "'" else "'"
        elif c == '"' and quote in (None, '"'):
            quote = None if quote == '"' else '"'
        elif c in "$<>" and quote != "'" and code[i + 1:i + 2] == "(" and code[i + 2:i + 3] != "(":
            depth, j, inner_quote = 1, i + 2, None
            while j < len(code) and depth:
                d = code[j]
                if d == "\\" and inner_quote != "'":
                    j += 2
                    continue
                if d in "'\"" and inner_quote in (None, d):
                    inner_quote = None if inner_quote == d else d
                elif inner_quote is None:
                    depth += {"(": 1, ")": -1}.get(d, 0)
                j += 1
            out.append(code[i + 2:j - 1] if not depth else code[i + 2:])
            i = j
            continue
        i += 1
    return out


def _helm_nested_scripts(code: str, words: list[str]) -> list[str]:
    """Shell text that runs as its own command line inside `code` and mentions helm (review fixes M1, N2): the body of
    each backtick and `$( ... )` substitution outside single quotes, the script word after `sh|bash|... -c` (option
    words with values such as `-o pipefail`, long options and `--` are skipped), the word after a `<<<` here-string, and
    the words after `eval`."""
    out: list[str] = []
    quote, start, i = None, None, 0
    while i < len(code):
        c = code[i]
        if c == "\\" and quote != "'":
            i += 2
            continue
        if c == "'" and start is None and quote in (None, "'"):
            quote = None if quote == "'" else "'"
        elif c == '"' and quote in (None, '"') and start is None:
            quote = None if quote == '"' else '"'
        elif c == "`" and quote != "'":
            if start is None:
                start = i + 1
            else:
                out.append(code[start:i])
                start = None
        i += 1
    out += _helm_substitutions(code)
    for k, word in enumerate(words):
        name = os.path.basename(word)
        if name in HELM_SHELLS:
            j, script = k + 1, False
            while j < len(words) and not _is_operator(words[j]):
                option = words[j]
                if option == "--":
                    j += 1
                    break
                if option.startswith("--"):
                    j += 2 if option in HELM_SHELL_LONG_VALUE_OPTIONS else 1
                    continue
                if len(option) > 1 and option[0] in "-+":
                    script = script or "c" in option[1:]
                    j += 1 + option[1:].count("o") + option[1:].count("O")
                    continue
                break
            if script and j < len(words) and not _is_operator(words[j]):
                out.append(words[j])
        elif word == "<<<" and k + 1 < len(words):
            out.append(words[k + 1])
        elif word == "eval" and k + 1 < len(words):
            out.append(" ".join(words[k + 1:]))
    return [text for text in out if HELM_MENTION.search(text)]


def helm_value_overrides(where: str, number: int, code: str, root: Path = REPO_ROOT,
                         arrays: tuple | None = None, python: bool = False,
                         command_list: bool = False, depth: int = 0,
                         parsed: list[int] | None = None) -> tuple[list[tuple[int, str, str]], list[str]]:
    """Image references set by the value overrides of every `helm install|upgrade|template` on one logical line,
    plus fail-closed errors (D-UPS-25). `arrays` is _helm_arrays of the file (shell); `python` marks a line rendered
    from Python (an opaque splice into `helm template` keeps the D-UPS-21 render exemption). `parsed` counts the helm
    command words read at any nesting depth, for the unparsed-string backstop (review fix N2)."""
    refs: list[tuple[int, str, str]] = []
    errors: list[str] = []
    if parsed is None and depth == 0 and (not python or command_list):
        commands = list(HELM_VARIABLE_COMMAND.finditer(code))
        if commands and HELM_OVERRIDE_TEXT.search(code):
            errors.append(f"{where}:{number}: helm held in a variable — a variable expansion or command substitution "
                          "is the command word of an install/upgrade/template with a value override flag on the line, "
                          "so its overrides cannot be checked (fail closed) (D-UPS-25)")
        else:
            # Without override text, read each such command as a literal helm one, so its words get the same rules
            # (a variable word among more than two positionals, "$@", array splices) (D-UPS-25 follow-up)
            for match in commands:
                literal = code[:match.start("cmd")] + "helm" + code[match.end("cmd"):]
                errors += helm_value_overrides(where, number, literal, root, arrays, python, command_list, 1, [0])[1]
    if not HELM_MENTION.search(code):
        return refs, errors
    if parsed is None:
        parsed = [0]
        found, errs = helm_value_overrides(where, number, code, root, arrays, python, command_list, depth, parsed)
        refs, errors = list(dict.fromkeys(found)), list(dict.fromkeys(errors + errs))
        # Review fix N2 backstop: a helm mention the parser did not read as a command word (in a quoted string piped
        # to a shell, a here-string, `vagrant ssh -c`, a variable command, a message ...) on a line with override text
        if depth == 0 and (not python or command_list) and HELM_OVERRIDE_TEXT.search(code) \
                and len(HELM_COMMAND_TEXT.findall(code)) > parsed[0]:
            errors.append(f"{where}:{number}: helm override in an unparsed shell string — the line has helm "
                          "install/upgrade/template text and a value override flag, but not every such helm command "
                          "was read as one, so its overrides cannot be checked (fail closed) (D-UPS-25)")
        return refs, errors
    try:
        words = _helm_words(code)
    except ValueError as exc:
        if re.search(r"\bhelm\b.*\b(?:install|upgrade|template)\b", code):
            errors.append(f"{where}:{number}: unparsable helm command ({exc}) — cannot read its value overrides "
                          "(fail closed) (D-UPS-25)")
        return refs, errors
    names, rebound, origins = (tuple(arrays) + ({},))[:3] if arrays else ({}, set(), {})
    here = " ".join(code.split())
    # Review fix M1: a helm command inside backticks, an `sh -c`/`bash -c` script or an `eval` is parsed as its own line
    for inner in _helm_nested_scripts(code, words) if depth < 4 else []:
        found, errs = helm_value_overrides(where, number, inner, root, arrays, python, command_list, depth + 1,
                                           parsed)
        refs += found
        errors += errs
    for start, word in enumerate(words):
        if os.path.basename(word.lstrip("@-+")) != "helm":
            continue
        i = start + 1
        while i < len(words) and words[i].startswith("-"):
            i += 1 if "=" in words[i] or words[i] not in HELM_GLOBAL_VALUE_FLAGS else 2
        if i >= len(words) or words[i] not in HELM_OVERRIDE_SUBCOMMANDS:
            continue
        sub = words[i]
        parsed[0] += 1
        raw: list[str] = []
        j = i + 1
        while j < len(words) and words[j] not in HELM_END_TOKENS:
            if _is_operator(words[j]) and words[j] not in ("(",):  # a redirection and its target
                j += 2
                continue
            raw.append(words[j])
            j += 1
        piped = j < len(words) and words[j] in ("|", "|&")
        args: list[str] = []
        arg_origins: list[str] = []

        def expand(items: list[str], depth: int = 0, item_origins: list[str] | None = None) -> None:
            for index, item in enumerate(items):
                array = HELM_ARRAY_WORD.fullmatch(item)
                if item == PY_SPLICE:
                    if not (python and sub == "template"):
                        errors.append(f"{where}:{number}: helm {sub} splices arguments the gate cannot see (a Python "
                                      "`*x`) — they may override images (fail closed) (D-UPS-25)")
                elif item in HELM_ALL_ARGS:
                    errors.append(f"{where}:{number}: helm {sub} passes {item} — the caller's arguments may override "
                                  "images (fail closed) (D-UPS-25)")
                elif array:
                    name = array.group("n")
                    if name not in names or name in rebound or depth > 4:
                        errors.append(f"{where}:{number}: helm {sub} expands array {name} that is not built only from "
                                      "literal NAME=(...)/NAME+=(...) assignments in this file — its words may "
                                      "override images (fail closed) (D-UPS-25)")
                    else:
                        expand(names[name], depth + 1, origins.get(name))
                else:
                    args.append(item)
                    arg_origins.append(item_origins[index] if item_origins and index < len(item_origins) else here)
        expand(raw)
        positionals: list[str] = []
        k = 0
        while k < len(args):
            arg = args[k]
            if arg == "--":
                positionals += args[k + 1:]
                break
            flag, value = None, None
            if arg.startswith("--"):
                flag, eq, value = arg.partition("=")
                if not eq:
                    value = None
                    if flag in HELM_VALUE_FLAGS and k + 1 < len(args):
                        k += 1
                        value = args[k]
            elif arg.startswith("-") and len(arg) > 1:
                for m, letter in enumerate(arg[1:], 1):
                    if letter in HELM_BOOL_SHORTS:
                        continue
                    if letter in HELM_VALUE_SHORTS:
                        flag = HELM_VALUE_SHORTS[letter]
                        value = arg[m + 1:]
                        value = value[1:] if value.startswith("=") else value
                        if not value and k + 1 < len(args):
                            k += 1
                            value = args[k]
                    break
            else:
                positionals.append(arg)
            origin = arg_origins[k] if k < len(arg_origins) else here
            k += 1
            if flag in HELM_FAIL_FLAGS:
                errors.append(f"{where}:{number}: helm {sub} {flag}: {HELM_FAIL_FLAGS[flag]} — the gate cannot see "
                              "which images are deployed (fail closed) (D-UPS-25)")
            elif flag in ("--set", "--set-string", "--set-literal", "--set-file", "--set-json") and value is not None:
                _helm_set(where, number, flag, value, refs, errors)
            elif flag == "--values" and value is not None:
                _helm_values_file(where, number, value, root, refs, errors, origin, sub, piped)
        if (not python or command_list) and len(positionals) > 2:  # review Lows a/b: any variable word then
            for extra in positionals:
                if extra.startswith("$") or HELM_BACKTICK_WORD in extra:  # a backtick word too (follow-up)
                    errors.append(f"{where}:{number}: helm {sub} has more than a release and a chart, and word "
                                  f"{extra!r} is a variable — it may be a flag supplied at run time that overrides "
                                  "images (fail closed) (D-UPS-25)")
    return refs, errors


def helm_extra_paths(root: Path = REPO_ROOT) -> list[Path]:
    """Makefiles (`Makefile`, `makefile`, `GNUmakefile`, `*.mk`) anywhere and `*.sh` under SHELL_DIRS: the shell-like
    files that can run helm outside the bootstrap image lock's own scan (D-UPS-25)."""
    out = []
    for path in repo_files(root):
        parts = path.relative_to(root).parts
        if path.name in BUILD_SCAN_NAMES or path.name.endswith(".mk") \
                or (path.name.endswith((".sh", ".bash")) and parts and parts[0] in SHELL_DIRS):
            out.append(path)
    return out


def helm_override_refs(rel: str, text: str, root: Path = REPO_ROOT) -> tuple[list[tuple[int, str, str]], list[str]]:
    """Only the helm value-override rules for one shell-like file outside the bootstrap scan roots (Makefiles,
    demo/ and scripts/ci/ shell scripts, the other files check_shell_helm reads) (D-UPS-25)."""
    refs: list[tuple[int, str, str]] = []
    errors: list[str] = []
    if not HELM_MENTION.search(text) and not HELM_VARIABLE_COMMAND.search(text):
        return refs, errors
    arrays = _helm_arrays(text)
    structure = _shell_structure(text)
    quote = None
    for number, line in _logical_shell_lines(text):
        in_heredoc = structure.get(number, (False,))[0]
        masked, quote = (line, quote) if in_heredoc else _mask_shell_quotes(line, quote)
        found, errs = helm_value_overrides(rel, number, line[:len(masked)], root, arrays)
        refs += found
        errors += errs
    return refs, errors


def shell_image_refs(rel: str, text: str, python_strings: bool = False, root: Path = REPO_ROOT,
                     python_commands: set[int] | None = None) -> tuple[list[tuple[int, str, str]], list[str]]:
    """(line, construct, literal reference) for one shell-like file, plus fail-closed errors. With python_strings (the
    string constants of a Python file, D-UPS-20) an unquoted `image:` needs a blank after the colon to count as a YAML
    key, so an identifier such as f"image:{ref}" (a CycloneDX bom-ref) is not read as one."""
    refs: list[tuple[int, str, str]] = []
    errors: list[str] = []
    assigned: dict[str, int] = {}  # name -> line of its first unconditional literal assignment (D-UPS-20)
    rebound: dict[str, int] = {}  # name -> first line that binds it other than by a literal assignment (review fix)
    opaque: list[tuple[int, str, bool]] = []  # eval / source / . statements: they can rebind any variable (review fix)
    uses: list[tuple[int, str, str]] = []
    structure = _shell_structure(text)
    helm_arrays = _helm_arrays(text) if not python_strings and (HELM_MENTION.search(text)  # D-UPS-25
                                                               or HELM_VARIABLE_COMMAND.search(text)) else None
    quote = None
    for number, line in _logical_shell_lines(text):
        in_heredoc, conditional, in_function = structure.get(number, (False, False, False))
        if len(line) > SHLEX_MAX_CHARS:
            errors.append(f"{rel}:{number}: logical line of {len(line)} characters is longer than {SHLEX_MAX_CHARS} — "
                          "not scanned (fail closed) (D-UPS-20)")
            continue
        masked, quote = (line, quote) if in_heredoc else _mask_shell_quotes(line, quote)
        code = line if in_heredoc else line[:len(masked)]  # without a trailing comment
        for match in SH_IMAGE_ENV_OVERRIDE.finditer(line):
            if IMAGE_VAR_NAME.fullmatch(match.group("n")):  # the upper-case *IMAGE* names SH_IMAGE_ASSIGN checks
                errors.append(f"{rel}:{number}: ${{{match.group('n')}{match.group('op')}...}} lets the environment "
                              "supply or replace an image variable — assign a literal instead (fail closed) (D-UPS-20)")
        assignment_starts: set[int] = set()
        for match in SH_IMAGE_ASSIGN.finditer(line):
            value, name = _unquote(match.group("v")), match.group("name")
            assignment_starts.add(match.start("name"))
            flags = "".join(re.findall(r"\s-(\w+)", line[match.start():match.start("name")]))
            if set(flags) - set("xrg"):
                rebound.setdefault(name, number)  # declare -l/-u/-n/-a ... transforms or redirects the value
            if not value or "$" in value or "`" in value:
                errors.append(f"{rel}:{number}: {name}={match.group('v')} is not a literal image reference — cannot "
                              "verify it, and an environment override such as ${X:-<literal>} is not accepted "
                              "(fail closed) (D-UPS-17, D-UPS-20)")
                continue
            refs.append((number, f"{name}=", value))
            rest = line[match.end():].lstrip()
            statement = not rest or rest.startswith((";", "&&", "||", "#")) or SH_ASSIGN_WORD.match(rest)
            if not in_heredoc and not conditional and statement \
                    and SH_ASSIGN_PREFIX.fullmatch(line[:match.start("name")]):
                assigned.setdefault(name, number)
        # Review fix (H1): an *IMAGE* name may appear only as a literal assignment (above) or as an expansion ($NAME,
        # ${NAME}, ${#NAME}, ${!NAME}); any other appearance (read, printf -v, for/select, mapfile/readarray, getopts,
        # unset, export/declare/local/typeset without a value, NAME+=, inside an eval string, ...) rebinds it.
        for match in SH_IMAGE_NAME_WORD.finditer(code):
            before = code[:match.start()]
            if match.start() in assignment_starts or re.search(r"\$\{?[#!]?$", before):
                continue
            rebound.setdefault(match.group(0), number)
        if not in_heredoc:
            for segment in SH_SEGMENT_SPLIT.split(masked):
                words = segment.split()
                while words and words[0] in SH_LEAD_WORDS:
                    words = words[1:]
                if words and words[0] in SH_OPAQUE_COMMANDS:
                    opaque.append((number, words[0], in_function))
        for match in SH_IMAGE_FLAG.finditer(line):
            uses.append((number, "--image", _unquote(match.group("v"))))
        for match in SH_IMAGE_KEY.finditer(line):
            if python_strings and line[match.start("k") - 1:match.start("k")] not in ("'", '"') \
                    and not re.search(r":\s", line[match.end("k"):match.start("v") + 1]):
                continue  # `image:x` is not a YAML key
            value = _unquote(match.group("v"))
            copy = SH_IMAGE_COPY.fullmatch(value)
            if copy and copy.group("f") == match.group("k"):
                continue  # the same field of another object: no new image named here (D-UPS-18)
            if PRINTF_SPEC.fullmatch(value) and value != "%%":
                value = _printf_argument(line, match.start("v") + (len(match.group("v")) - len(value)) // 2)
                if value is None:
                    errors.append(f"{rel}:{number}: image: placeholder {match.group('v')} has no printf argument the "
                                  "gate can resolve — cannot verify the image (fail closed) (D-UPS-18)")
                    continue
            uses.append((number, "image:", value))
        set_image = SH_SET_IMAGE.search(line)
        if set_image:
            pairs = [t.strip("\"'") for t in set_image.group("rest").split()]
            pairs = [t.split("=", 1)[1] for t in pairs if "=" in t and not t.startswith("-")]
            if not pairs:
                errors.append(f"{rel}:{number}: set image without a literal name=image pair — cannot "
                              "verify it (fail closed) (D-UPS-17)")
            uses += [(number, "set image", ref) for ref in pairs]
        runtime = SH_RUNTIME.search(line)
        if runtime:
            images = []
            for token in runtime.group("rest").split():
                token = token.strip("\"'()")
                if token.startswith("-") or "=" in token or "://" in token:
                    continue
                var = SH_VAR_ONLY.fullmatch(token)
                if var and "IMAGE" in (var.group("b") or var.group("n")):
                    images.append(token)
                elif "$" not in token and IMAGE_SHAPED.fullmatch(token) and (":" in token or "@" in token):
                    images.append(token)
            if not images:
                errors.append(f"{rel}:{number}: container runtime command without an identifiable image (a literal "
                              "repo:tag@sha256 or an *IMAGE* variable) — cannot verify it (fail closed) (D-UPS-17)")
            uses += [(number, "runtime", image) for image in images]
        patch_refs, parsed = _kubectl_patch_refs(rel, number, line, errors)
        uses += [(number, "kubectl patch", ref) for ref in patch_refs]
        # D-UPS-25: helm value overrides (also in a heredoc body: one fed to a shell runs it)
        helm_refs, helm_errors = helm_value_overrides(rel, number, code, root, helm_arrays, python_strings,
                                                      number in (python_commands or ()))
        refs += helm_refs
        errors += helm_errors
        # Review fix (M2): every `patch` command word next to something kubectl-like (also `$KUBECTL`, a backtick or
        # `sh -c` string) or followed by a patch body/type flag (an alias, a wrapper function) must be an invocation
        # parsed above.
        if not in_heredoc and PATCH_WORD.search(code):
            mentions = len(PATCH_WORD.findall(code)) if KUBECTL_MENTION.search(code) else len(
                [m for m in PATCH_WORD.finditer(code) if PATCH_BODY_FLAG.search(code[m.end():])])
            if mentions > parsed:
                errors.append(f"{rel}:{number}: kubectl patch the gate does not parse (backticks, sh -c, a variable, "
                              "alias or wrapper function as the command) — cannot read the image it may set "
                              "(fail closed) (D-UPS-20)")
    used_names: set[str] = set()
    for number, kind, value in uses:
        if "$" not in value:
            refs.append((number, kind, value))
            continue
        var = SH_VAR_ONLY.fullmatch(value)
        name = var and (var.group("b") or var.group("n"))
        if name:
            used_names.add(name)
        if not name or name not in assigned:
            errors.append(f"{rel}:{number}: {kind} {value!r} is not a literal and not a checked *IMAGE* assignment "
                          "of this file (an unconditional top-level literal assignment: not inside if/while/case, a "
                          "function body or a brace group, not after &&/||/|, not a command prefix, not in a "
                          "heredoc; otherwise the environment can supply the value) — cannot verify the image "
                          "(fail closed) (D-UPS-17, D-UPS-20)")
        elif assigned[name] > number:
            errors.append(f"{rel}:{number}: {kind} {value!r} is used before its assignment on line {assigned[name]} — "
                          "until then the environment supplies the value (fail closed) (D-UPS-20)")
    for name in sorted((set(assigned) | used_names) & set(rebound)):
        errors.append(f"{rel}:{rebound[name]}: {name} is rebound other than by a literal assignment (read, printf -v, "
                      "for, mapfile, getopts, unset, declare/export/local without a value, +=, eval, ...) — the "
                      "checked literal no longer decides the image (fail closed) (D-UPS-20)")
    first = min(assigned.values(), default=None)
    for number, command, in_function in opaque:
        if first is not None and (in_function or number > first):  # one before every assignment is overridden by it
            errors.append(f"{rel}:{number}: `{command}` can rebind the checked image variable(s) "
                          f"{', '.join(sorted(assigned))} — not followed (fail closed) (D-UPS-20)")
    return refs, errors


def _walk_bootstrap_yaml(node: object, out: list[str], errors: list[str], where: str) -> None:
    if isinstance(node, dict):
        kind = node.get("kind")
        if kind in ("Secret", "ConfigMap"):
            for section in ("data", "stringData", "binaryData"):
                for key, value in (node.get(section) or {}).items():
                    if "IMAGE" not in str(key).upper():
                        continue
                    if section == "stringData" or (kind == "ConfigMap" and section == "data"):
                        out.append(str(value))
                        continue
                    try:
                        out.append(base64.b64decode("".join(str(value).split()), validate=True).decode("utf-8"))
                    except (ValueError, UnicodeDecodeError) as exc:
                        errors.append(f"{where}: {kind} {section}.{key} is not base64 UTF-8 ({exc}) (fail closed)")
        if "IMAGE" in str(node.get("name", "")).upper() and isinstance(node.get("value"), str):
            out.append(node["value"])
        for key, value in node.items():
            if key in {"image", "imageName"} and isinstance(value, str):
                out.append(value)
            elif not (kind in ("Secret", "ConfigMap") and key in ("data", "stringData", "binaryData")):
                _walk_bootstrap_yaml(value, out, errors, where)
    elif isinstance(node, list):
        for item in node:
            _walk_bootstrap_yaml(item, out, errors, where)


def json6902_image_refs(rel: str, ops: list, errors: list[str], data_kind: str | None = None) -> list[str]:
    """Image references a JSON 6902 operation list sets (inline Kustomize patch, a patch file, or a `kubectl patch
    --type json` body; review fix). An op whose path ends in an image field (image, imageName) must carry a string
    reference; an add/replace on such a path without one fails closed; any other op's value is walked like a manifest.
    `copy` and `move` fail closed whatever their paths (D-UPS-20): they duplicate or relocate whatever the target holds
    at `from` (a whole container, an image), which is not in the patch. With data_kind (a `kubectl patch` of a Secret or
    ConfigMap) the value is placed at its path under that kind, so `*IMAGE*` data keys are read (D-UPS-20)."""
    out: list[str] = []
    for op in ops:
        if not isinstance(op, dict):
            continue
        if op.get("op") in ("copy", "move"):
            errors.append(f"{rel}: JSON patch op {op.get('op')!r} from {op.get('from')!r} to {op.get('path')!r} can "
                          "copy or move a container or image that is not in the patch (fail closed) (D-UPS-20)")
            continue
        path = str(op.get("path", ""))
        last = path.rstrip("/").rsplit("/", 1)[-1]
        segments = [s for s in path.split("/") if s]
        if len(segments) >= 3 and segments[-3] == "env" and op.get("op") in ("add", "replace") \
                and (segments[-1] in ("value", "valueFrom")
                     or (segments[-1] == "name" and "IMAGE" in str(op.get("value", "")).upper())):
            # Review fix (L1): an env entry addressed by index; its name (or its value) is not in the patch, so an
            # *IMAGE* variable cannot be told from any other.
            errors.append(f"{rel}: JSON patch op {op.get('op')!r} on {op.get('path')!r} sets an env entry by index "
                          "whose name or value the gate cannot see (fail closed) (D-UPS-20)")
            continue
        if last in IMAGE_FIELDS:
            value = op.get("value")
            if isinstance(value, str):
                out.append(value)
            elif op.get("op") in ("add", "replace"):
                errors.append(f"{rel}: JSON patch op {op.get('op')!r} on {op.get('path')!r} sets an image this gate "
                              "cannot read (fail closed) (D-UPS-17)")
        elif data_kind and op.get("op") in ("add", "replace"):
            node = op.get("value")
            for segment in reversed([s for s in path.split("/") if s]):
                node = {segment.replace("~1", "/").replace("~0", "~"): node}
            _walk_bootstrap_yaml({**node, "kind": data_kind} if isinstance(node, dict) else node, out, errors, rel)
        else:
            _walk_bootstrap_yaml(op.get("value"), out, errors, rel)
    return out


def is_json6902(doc: object) -> bool:
    return isinstance(doc, list) and bool(doc) and all(isinstance(op, dict) and "op" in op and "path" in op
                                                         for op in doc)


def kustomization_image_refs(rel: str, doc: object, errors: list[str], patch_paths: list[str] | None = None,
                             resource_paths: list[tuple[str, str]] | None = None) -> list[str]:
    """Image references a Kustomization sets itself (review fix): each `images:` entry is resolved to the reference
    Kustomize would write (newName or name, newTag, digest) and checked like any other reference, so an override that
    is not a recorded repo:tag@sha256 fails. Inline patches are walked (strategic merge) or read as JSON 6902 ops whose
    path names an image (a `path:` patch is a file of the same directory, scanned on its own). Fields that can set or
    bring in images in ways this gate does not follow fail closed: `replacements`, `helmCharts`, `helmGlobals`,
    `configurations`, `transformers`, `generators`, `components`, `vars`, `openapi`, `crds`, inline
    `patchesStrategicMerge`/`patchesJson6902` and a remote `resources` entry. D-UPS-20: every local `resources` and
    (legacy) `bases` entry is collected into resource_paths and followed by scan_bootstrap_images."""
    if not isinstance(doc, dict):
        return []
    out: list[str] = []
    for key in KUSTOMIZE_UNFOLLOWED:
        if key in doc:
            errors.append(f"{rel}: Kustomization `{key}` can set or bring in images the bootstrap image lock does not "
                          "follow — remove it or teach the gate (fail closed) (D-UPS-17)")
    for key in ("resources", "bases"):
        for res in doc.get(key) or []:
            if "://" in str(res) or str(res).startswith(("github.com/", "git@")):
                errors.append(f"{rel}: remote Kustomize resource {res!r} is not scanned (fail closed) (D-UPS-17)")
            elif resource_paths is not None:
                resource_paths.append((rel, str(res)))
    for entry in doc.get("images") or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            errors.append(f"{rel}: malformed Kustomize images entry {entry!r} (fail closed) (D-UPS-17)")
            continue
        unknown = set(entry) - {"name", "newName", "newTag", "digest"}
        if unknown:
            errors.append(f"{rel}: Kustomize images entry {entry['name']!r} has unknown key(s) {sorted(unknown)} "
                          "(fail closed) (D-UPS-17)")
        ref = str(entry.get("newName") or entry["name"])
        if entry.get("newTag") is not None:
            ref += f":{entry['newTag']}"
        if entry.get("digest") is not None:
            ref += f"@{entry['digest']}"
        out.append(ref)
    for patch in doc.get("patches") or []:
        body = patch.get("patch") if isinstance(patch, dict) else None
        if body is None:
            continue  # a `path:` patch is a file in this directory and is scanned on its own
        try:
            loaded = list(yaml.safe_load_all(str(body)))
        except yaml.YAMLError as exc:
            errors.append(f"{rel}: unparsable inline patch ({exc}) (fail closed) (D-UPS-17)")
            continue
        for item in loaded:
            if isinstance(item, list):  # JSON 6902 operations
                out += json6902_image_refs(rel, item, errors)
            else:
                _walk_bootstrap_yaml(item, out, errors, rel)
    for key in ("patches", "patchesStrategicMerge", "patchesJson6902"):
        for patch in doc.get(key) or []:
            target = patch.get("path") if isinstance(patch, dict) and "patch" not in patch else (
                patch if isinstance(patch, str) and "\n" not in patch else None)
            if isinstance(target, str) and patch_paths is not None:
                patch_paths.append(os.path.normpath(os.path.join(os.path.dirname(rel), target)))
            if key == "patches":
                continue
            if not (isinstance(patch, str) and "\n" not in patch and not patch.lstrip().startswith(("{", "["))) \
                    and not (isinstance(patch, dict) and "path" in patch and "patch" not in patch):
                errors.append(f"{rel}: inline `{key}` entry is not scanned — use a `patches: - path:` file "
                              "(fail closed) (D-UPS-17)")
    return out


def yaml_image_refs(rel: str, text: str, patch_paths: list[str] | None = None,
                    resource_paths: list[tuple[str, str]] | None = None) -> tuple[list[tuple[int, str, str]], list[str]]:
    refs, errors = [], []
    try:
        docs = list(yaml.safe_load_all(text))
    except yaml.YAMLError as exc:
        return [], [f"{rel}: unparsable YAML/JSON ({exc}) — cannot verify its images (fail closed) (D-UPS-17)"]
    is_kustomization = Path(rel).name in KUSTOMIZATION_NAMES
    for doc in docs:
        found: list[str] = []
        if is_json6902(doc):  # a JSON 6902 patch file (`patches: - path:` target)
            found += json6902_image_refs(rel, doc, errors)
        else:
            _walk_bootstrap_yaml(doc, found, errors, rel)
        if is_kustomization or (isinstance(doc, dict) and doc.get("kind") in ("Kustomization", "Component")):
            found += kustomization_image_refs(rel, doc, errors, patch_paths, resource_paths)
        for ref in found:
            number = next((i for i, line in enumerate(text.splitlines(), 1) if ref in line), 0)
            if "$" in ref or "{{" in ref:
                errors.append(f"{rel}:{number}: image {ref!r} is templated — cannot verify it (fail closed) (D-UPS-17)")
            else:
                refs.append((number, "manifest", ref))
    return refs, errors


def bootstrap_image_paths(root: Path = REPO_ROOT) -> list[Path]:
    out = []
    for directory in BOOTSTRAP_IMAGE_DIRS:
        for path in sorted((root / directory).rglob("*")):
            parts = path.relative_to(root).parts
            if not path.is_file() or any(parts[:len(skip)] == skip for skip in BOOTSTRAP_IMAGE_SKIP):
                continue
            if path.name.endswith(BOOTSTRAP_LINE_SUFFIXES + BOOTSTRAP_YAML_SUFFIXES) or path.name in KUSTOMIZATION_NAMES \
                    or (path.name.endswith(".py") and directory in BOOTSTRAP_PY_DIRS):
                out.append(path)
    return out


# D-UPS-20 (#103): Python under scripts/ and csp/ (not scripts/ci/, the gates; not tests/, whose Python files are the
# gate tests and their fixtures) is scanned with the shell rules plus a few Python forms, from its syntax tree:
#   every string constant except docstrings (an f-string with `$PYEXPR` for each hole) is scanned like shell text (a
#   `kubectl run --image=`, an embedded manifest's `image:` line, a JSON `"image": "..."`, a runtime command line,
#   a `kubectl patch` string); a list or tuple whose first item names a command (kubectl, docker, podman, nerdctl,
#   crictl, ctr, kustomize, k3s, helm, sudo) is joined into one shell line, a name as `${name}` and any other
#   expression as `$PYEXPR`, so `["kubectl", "run", "p", "--image", image]` needs a checked constant;
#   an assignment to an upper-case name containing IMAGE: a string constant is a reference and the name a checked
#   constant (usable as `${NAME}` above, or as a dict/keyword value); a computed string (f-string, concatenation,
#   another name, an environment lookup) fails; other values (a compiled regex) are not images;
#   a dict key `image`/`imageName` and a keyword argument `image=`/`imageName=`: a string constant is a reference, a
#   checked constant or the same field copied from another object (`c["image"]`) passes, anything else fails (for a
#   dict key only when the dict is container-shaped: it also has command/args/env/ports/resources/... keys, so report
#   rows such as the asset inventory's {"image": image, "component": ...} do not count; since D-UPS-21 also a dict with
#   both `name` and `image` keys and one reached through a variable, `**` or a `containers` append, _py_container_dicts);
#   `os.environ.get`, `os.getenv`, `os.environ[...]`, `os.environ.setdefault`/`pop` of a name containing IMAGE fail.
# Not seen: an image assembled by code paths these forms do not show (a container dict built by dict(...), a
# comprehension or a function and later applied, a value read from a file or an API at run time). Command lists built
# step by step: D-UPS-21, _PyLists. Calls of a function that splices its parameter into a command list: D-UPS-22,
# _py_wrappers.
BOOTSTRAP_PY_DIRS = ("scripts", "csp")
PY_COMMANDS = frozenset({"kubectl", "docker", "podman", "nerdctl", "crictl", "ctr", "kustomize", "k3s", "helm", "sudo",
                         "env", "exec", "nsenter", "xargs", "timeout", "nice", "nohup", "doas"})
PY_REGEX_FACTORIES = frozenset({"compile"})  # `X_IMAGE_RE = re.compile("<literal>")` names a pattern, not an image
PY_CONTAINER_KEYS = frozenset({"command", "args", "imagePullPolicy", "env", "envFrom", "ports", "resources",
                               "securityContext", "volumeMounts", "workingDir", "livenessProbe", "readinessProbe"})
PY_LINE_REF = re.compile(r"^(?P<rel>[^:]+):(?P<n>\d+):")


def _py_env_lookup(node: ast.AST) -> str | None:
    """The constant key of an os.environ/os.getenv lookup, or None."""
    key = _py_env_key(node)
    return key.value if isinstance(key, ast.Constant) and isinstance(key.value, str) else None


def _py_is_environ(value: ast.AST) -> bool:
    """os.environ, environ (from os import environ) or getattr(os, "environ")."""
    if isinstance(value, ast.Call) and isinstance(value.func, ast.Name) and value.func.id == "getattr" \
            and len(value.args) >= 2 and isinstance(value.args[1], ast.Constant) and value.args[1].value == "environ":
        return True
    return (isinstance(value, ast.Attribute) and value.attr == "environ") \
        or (isinstance(value, ast.Name) and value.id == "environ")


def _py_env_key(node: ast.AST) -> ast.AST | None:
    """The key expression of an os.environ/os.getenv lookup, or None when the node is no such lookup."""
    is_environ = _py_is_environ
    key = None
    if isinstance(node, ast.Call) and node.args:
        func = node.func
        if (isinstance(func, ast.Attribute) and func.attr == "getenv") or (isinstance(func, ast.Name) and func.id == "getenv") \
                or (isinstance(func, ast.Attribute) and func.attr in ("get", "setdefault", "pop") and is_environ(func.value)):
            key = node.args[0]
    elif isinstance(node, ast.Subscript) and is_environ(node.value):
        key = node.slice
    return key


def _py_image_key(node: ast.AST) -> str | None:
    """An upper-case *IMAGE* variable name used as a subscript key or the key of .get/.pop/.setdefault on any mapping
    (review fix, M4: `env = dict(os.environ); env["X_IMAGE"]`), or None."""
    key = None
    if isinstance(node, ast.Subscript):
        key = node.slice
    elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.args \
            and node.func.attr in ("get", "pop", "setdefault"):
        key = node.args[0]
    if isinstance(key, ast.Constant) and isinstance(key.value, str) and IMAGE_VAR_NAME.fullmatch(key.value):
        return key.value
    return None


def _py_text(node: ast.AST) -> str | None:
    """A string expression as shell-like text: constants verbatim, a name as ${name}, any other hole as $PYEXPR."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Constant) and isinstance(node.value, bytes):
        return node.value.decode("utf-8", "replace")
    if isinstance(node, ast.Name):
        return "${" + node.id + "}"
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Mod) and _py_text(node.left) is not None:
        return PRINTF_SPEC.sub(lambda m: "%" if m.group(0) == "%%" else "$PYEXPR", _py_text(node.left))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" \
            and isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str):
        return re.sub(r"\{[^{}]*\}", "$PYEXPR", node.func.value.value)
    if isinstance(node, ast.JoinedStr):
        return "".join(_py_text(v.value if isinstance(v, ast.FormattedValue) else v) or "$PYEXPR" for v in node.values)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _py_text(node.left), _py_text(node.right)
        return (left or "$PYEXPR") + (right or "$PYEXPR")
    return None


def _py_word(node: ast.AST) -> str:
    if isinstance(node, ast.Starred):
        return PY_SPLICE  # a splice the gate did not resolve: any number of words (D-UPS-25)
    text = _py_text(node)
    if text is None:
        return "$PYEXPR"
    if isinstance(node, ast.Constant):
        return shlex.quote(text)
    return text if text and not re.search(r"[\s'\"\\;&|<>()`]", text) else '"' + re.sub(r'(["\\`])', r"\\\1", text) + '"'


def _py_is_string_expr(node: ast.AST) -> bool:
    """A `+`/`%` expression or a "...".format(...) call built on a str/bytes literal or an f-string (M4)."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        return any(isinstance(n, ast.JoinedStr) or (isinstance(n, ast.Constant) and isinstance(n.value, (str, bytes)))
                   for n in (node.left, node.right)) or any(_py_is_string_expr(n) for n in (node.left, node.right))
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format" \
        and isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str)


def _py_string_parts(node: ast.AST) -> list[ast.AST]:
    """The literal operands _py_text already folded into a string expression's text (they are not scanned again)."""
    if isinstance(node, ast.BinOp):
        out = []
        for side in (node.left, node.right):
            if isinstance(side, ast.JoinedStr) or (isinstance(side, ast.Constant) and isinstance(side.value, (str, bytes))):
                out.append(side)
            elif isinstance(side, ast.BinOp):
                out += [side] + _py_string_parts(side)
        return out
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        return [node.func.value]
    return []


def _py_command_name(node: ast.AST, strings: dict[str, str]) -> str | None:
    """The first item of a command list: a string literal, or a module-level string constant by name (M4)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return strings.get(node.id)
    return None


def _py_same_field_copy(node: ast.AST, field: str) -> bool:
    return isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Constant) and node.slice.value == field


def _py_target_names(target: ast.AST) -> list[ast.Name]:
    if isinstance(target, ast.Name):
        return [target]
    if isinstance(target, ast.Starred):
        return _py_target_names(target.value)
    if isinstance(target, (ast.Tuple, ast.List)):
        return [n for elt in target.elts for n in _py_target_names(elt)]
    return []


def _py_image_constants(rel: str, tree: ast.Module, errors: list[str]) -> dict[str, tuple[int, str]]:
    """Checked *IMAGE* constants: name -> (line, literal) (review fix, H1). A name counts only when every binding of it
    in the file is a module-level `NAME = "<literal>"` (or annotated) statement with the same literal. Any other
    binding of an upper-case *IMAGE* name fails: a computed value (BoolOp, IfExp, call, f-string, ...), unpacking, `+=`,
    a for/with/comprehension/walrus/except target, a function parameter, `global`/`nonlocal`, an import, `del`, or a
    literal assignment nested under if/try/for/while/with or inside a function. `NAME = re.compile("<literal>")` at
    module level names a pattern and is neither an error nor a constant."""
    top = {id(stmt) for stmt in tree.body}
    literals: dict[str, list[tuple[int, str]]] = {}
    bad: list[tuple[int, str, str]] = []

    def is_image(name: str) -> bool:
        return bool(IMAGE_VAR_NAME.fullmatch(name))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                for name in _py_target_names(target):
                    if not is_image(name.id):
                        continue
                    value = node.value
                    if not isinstance(target, ast.Name):
                        bad.append((node.lineno, name.id, "unpacking"))
                    elif isinstance(value, ast.Constant) and isinstance(value.value, str):
                        if id(node) in top:
                            literals.setdefault(name.id, []).append((node.lineno, value.value))
                        else:
                            bad.append((node.lineno, name.id, "a literal assignment that is not a module-level "
                                                              "statement (inside if/try/for/while/with or a function)"))
                    elif id(node) in top and isinstance(value, ast.Call) and isinstance(value.func, ast.Attribute) \
                            and value.func.attr in PY_REGEX_FACTORIES and value.args \
                            and isinstance(value.args[0], ast.Constant):
                        continue
                    else:
                        bad.append((node.lineno, name.id, "a value that is not a string literal"))
        elif isinstance(node, ast.AugAssign):
            bad += [(node.lineno, n.id, "an augmented assignment") for n in _py_target_names(node.target) if is_image(n.id)]
        elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
            bad += [(getattr(node, "lineno", getattr(node.target, "lineno", 0)), n.id, "a for target")
                    for n in _py_target_names(node.target) if is_image(n.id)]
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            bad += [(node.lineno, n.id, "a with target") for item in node.items if item.optional_vars is not None
                    for n in _py_target_names(item.optional_vars) if is_image(n.id)]
        elif isinstance(node, ast.NamedExpr):
            bad += [(node.lineno, n.id, "an assignment expression") for n in _py_target_names(node.target)
                    if is_image(n.id)]
        elif isinstance(node, ast.arguments):
            for arg in node.posonlyargs + node.args + node.kwonlyargs + [a for a in (node.vararg, node.kwarg) if a]:
                if is_image(arg.arg):
                    bad.append((arg.lineno, arg.arg, "a function parameter"))
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            bad += [(node.lineno, name, "a global/nonlocal rebinding") for name in node.names if is_image(name)]
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            bad += [(node.lineno, a.asname or a.name.split(".")[0], "an import") for a in node.names
                    if is_image(a.asname or a.name.split(".")[0])]
        elif isinstance(node, ast.Delete):
            bad += [(node.lineno, n.id, "del") for t in node.targets for n in _py_target_names(t) if is_image(n.id)]
        elif isinstance(node, ast.ExceptHandler) and node.name and is_image(node.name):
            bad.append((node.lineno, node.name, "an except target"))
    for name, found in literals.items():
        if len({value for _line, value in found}) > 1:
            bad.append((found[1][0], name, "a second, different literal"))
    for line, name, how in bad:
        errors.append(f"{rel}:{line}: {name} is bound by {how} — only one module-level string literal can name an "
                      "image (fail closed) (D-UPS-20)")
    failed = {name for _line, name, _how in bad}
    return {name: found[0] for name, found in literals.items() if name not in failed}


# D-UPS-21 (#103): a command list built step by step. A name bound to a list/tuple literal (any literal, also an empty
# one) is followed through the statements of the same block that come after the binding: `x += [<literals>]`,
# `x = x + [...]`, `x.append(e)`, `x.extend([...])` and `x.insert(<int>, e)` are folded onto it in order, and the folded
# list is scanned as one command line (the partial literal is not scanned on its own). Every other change of such a
# name is unfoldable: `+=`/`.extend` of a non-literal, a slice or item assignment, `del x[...]`, any other list method,
# a change inside a nested block (if/for/while/try/with) or another function, an alias (`y = x`, `x.copy()`,
# `list(x)`), or a splice (`["kubectl"] + x`, `["kubectl", *x]`) of a name bound more than once or changed unfoldably.
# An unfoldable change fails closed when the list's known strings (its literals and the literals of every change) hold
# an image flag (`--image`, `--image=...`) or a command name, unless every binding of the name starts with a head in
# PY_IMAGE_FREE_HEADS (`helm template`, `kubectl get`, ...: optional arguments appended to a render or a read) and
# every unfoldable change is a pure append (`+=`, `.append`, `.extend`, `.insert(<int >= 2>, e)`); an item or slice
# assignment, `del`, another method, an alias, a splice or a rebinding to a non-literal in the same function revokes
# the exemption (review of 5d34191). A walrus, a chained assignment, tuple unpacking and an attribute target
# (`self.cmd = [...]`) bind a list whose changes are attributed but never folded; a change that hands an image flag
# to a list the gate does not track (a parameter, an attribute) fails. A splice of a name bound once and folded
# cleanly (also as `x[:]`, `list(x)`, `x.copy()`) is replaced by its folded items. A command list whose last item is
# a bare `--image` fails (its value comes from somewhere the gate does not see).
PY_LIST_MUTATORS = frozenset({"append", "extend", "insert", "pop", "remove", "clear", "reverse", "sort",
                              "__setitem__", "__delitem__", "__iadd__", "__imul__"})
PY_IMAGE_FREE_HEADS = frozenset({("helm", "template"), ("helm", "version"), ("kubectl", "get"),
                                 ("kubectl", "kustomize")})
PY_CONTAINER_LIST_KEYS = frozenset({"containers", "initContainers", "ephemeralContainers", "init_containers",
                                    "ephemeral_containers"})


def _py_is_image_flag(text: str) -> bool:
    return text == "--image" or text.startswith("--image=")


def _py_plain_seq(node: ast.AST) -> bool:
    """A list/tuple literal without a starred item."""
    return isinstance(node, (ast.List, ast.Tuple)) and not any(isinstance(e, ast.Starred) for e in node.elts)


def _py_literal_items(node: ast.AST) -> list[ast.AST] | None:
    """The items of a list/tuple literal, also wrapped in `list(...)`/`tuple(...)` or an identity comprehension
    (`(w for w in [...])`, `[w for w in [...]]`), recursively (D-UPS-24); None for anything else."""
    while True:
        if isinstance(node, (ast.List, ast.Tuple)):
            return list(node.elts)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("list", "tuple") \
                and not node.keywords and len(node.args) == 1 and not isinstance(node.args[0], ast.Starred):
            node = node.args[0]
        elif isinstance(node, (ast.GeneratorExp, ast.ListComp)) and len(node.generators) == 1 \
                and not node.generators[0].ifs and not node.generators[0].is_async \
                and isinstance(node.generators[0].target, ast.Name) and isinstance(node.elt, ast.Name) \
                and node.elt.id == node.generators[0].target.id:
            node = node.generators[0].iter
        else:
            return None


def _py_inline_starred(elts: list[ast.AST]) -> list[ast.AST]:
    """Items with each starred list/tuple literal (`*['run', x]`, `*('a',)`) replaced by its own items, recursively
    (D-UPS-23), also when the literal is wrapped in `list()`/`tuple()` or an identity comprehension (D-UPS-24); any
    other starred item stays as it is."""
    out: list[ast.AST] = []
    for e in elts:
        items = _py_literal_items(e.value) if isinstance(e, ast.Starred) else None
        if items is not None:
            out += _py_inline_starred(items)
        else:
            out.append(e)
    return out


def _py_add_operands(node: ast.AST) -> list[ast.AST]:
    """The operands of a `+` chain, left to right (a single node when it is no `+`)."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _py_add_operands(node.left) + _py_add_operands(node.right)
    return [node]


def _py_single_binding(node: ast.AST) -> tuple[str | None, ast.AST | None]:
    """(name, value) of `name = value` or `name: T = value`, else (None, None)."""
    if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
        return node.targets[0].id, node.value
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
        return node.target.id, node.value
    return None, None


def _py_list_key(node: ast.AST) -> str | None:
    """The key a list is held under: a name, or an attribute path such as `self.cmd` (review of 5d34191)."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return ast.unparse(node)
    return None


def _py_spliced_key(node: ast.AST) -> str | None:
    """The key of a list spliced as itself or as a whole copy: `x`, `x[:]`, `list(x)`, `tuple(x)`, `x.copy()`."""
    if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice) \
            and node.slice.lower is None and node.slice.upper is None and node.slice.step is None:
        return _py_list_key(node.value)
    if isinstance(node, ast.Call) and not node.keywords:
        if isinstance(node.func, ast.Name) and node.func.id in ("list", "tuple") and len(node.args) == 1:
            return _py_list_key(node.args[0])
        if isinstance(node.func, ast.Attribute) and node.func.attr == "copy" and not node.args:
            return _py_list_key(node.func.value)
    return _py_list_key(node)


def _py_other_bindings(node: ast.AST) -> list[tuple[str, ast.AST]]:
    """(key, list literal) bindings _py_single_binding does not fold (review of 5d34191): a walrus, a chained
    assignment, tuple unpacking and an attribute target. Their changes are attributed but never folded."""
    out: list[tuple[str, ast.AST]] = []
    if isinstance(node, ast.NamedExpr):
        out.append((node.target.id, node.value))
    elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if isinstance(target, ast.Attribute) or (isinstance(target, ast.Name) and len(targets) > 1):
                out.append((_py_list_key(target), node.value))
            elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(node.value, (ast.Tuple, ast.List)) \
                    and len(target.elts) == len(node.value.elts):
                out += [(_py_list_key(t), v) for t, v in zip(target.elts, node.value.elts)
                        if _py_list_key(t) is not None]
    return [(k, v) for k, v in out if k is not None and isinstance(v, (ast.List, ast.Tuple))]


def _py_blocks(tree: ast.Module):
    for node in ast.walk(tree):
        for field in ("body", "orelse", "finalbody"):
            block = getattr(node, field, None)
            if isinstance(block, list) and block and isinstance(block[0], ast.stmt):
                yield block


def _py_scopes(tree: ast.Module) -> dict[int, int]:
    """id(node) -> id of the module, function, lambda or class whose own body holds it."""
    out: dict[int, int] = {}
    owners = [tree] + [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda,
                                                                   ast.ClassDef))]
    for owner in owners:
        stack = list(ast.iter_child_nodes(owner))
        while stack:
            node = stack.pop()
            out[id(node)] = id(owner)
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
                stack += ast.iter_child_nodes(node)
    return out


def _py_pure_append(node: ast.AST, key: str) -> bool:
    """A change that only adds items after the first two (`+=`, `.append`, `.extend`, `.insert(<int >= 2>, e)`): the
    one kind an exempt `helm template`/`kubectl get` head keeps its exemption under (review of 5d34191)."""
    if isinstance(node, ast.AugAssign):
        return isinstance(node.op, ast.Add) and _py_list_key(node.target) == key
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _py_list_key(node.func.value) == key:
        if node.func.attr in ("append", "extend"):
            return True
        if node.func.attr == "insert" and node.args:
            index = node.args[0]
            return isinstance(index, ast.Constant) and type(index.value) is int and index.value >= 2
    return False


class _PyLists:
    """The list/tuple literals bound to names in one Python file and how they change (D-UPS-21, see above)."""

    def __init__(self, rel: str, tree: ast.Module, strings: dict[str, str], errors: list[str]):
        self.strings = strings
        self.bindings: dict[str, list[ast.AST]] = {}
        self.folded: dict[int, list[ast.AST]] = {}  # id(literal) -> items, for a literal with a folded change
        consumed: set[int] = set()
        for node in ast.walk(tree):
            name, value = _py_single_binding(node)
            if name is not None and isinstance(value, (ast.List, ast.Tuple)):
                self.bindings.setdefault(name, []).append(value)
            for key, literal in _py_other_bindings(node):
                self.bindings.setdefault(key, []).append(literal)
        for block in _py_blocks(tree):
            self._fold(block, consumed)
        scope = _py_scopes(tree)
        list_scopes: dict[str, set[int]] = {}
        for node in ast.walk(tree):
            name, value = _py_single_binding(node)
            pairs = ([(name, value)] if name is not None else []) + _py_other_bindings(node)
            for key, literal in pairs:
                if isinstance(literal, (ast.List, ast.Tuple)):
                    list_scopes.setdefault(key, set()).add(scope.get(id(node)))
        unfoldable: dict[str, list[ast.AST]] = {}
        rebinds: set[int] = set()
        for node in ast.walk(tree):
            for name, rebind in self._changes(node):
                if rebind:  # a rebinding matters only in a scope that binds the same name to a list literal
                    if scope.get(id(node)) not in list_scopes.get(name, set()):
                        continue
                    rebinds.add(id(node))
                if name in self.bindings and id(node) not in consumed:
                    unfoldable.setdefault(name, []).append(node)
                elif name not in self.bindings and any(isinstance(n, ast.Constant) and isinstance(n.value, str)
                                                       and _py_is_image_flag(n.value) for n in ast.walk(node)):
                    errors.append(f"{rel}:{node.lineno}: list {name!r} the gate does not track is given an image "
                                  "flag — cannot verify the image it may run (fail closed) (D-UPS-21)")
        self.resolved = {name: self.items(lits[0]) for name, lits in self.bindings.items()
                         if len(lits) == 1 and name not in unfoldable}
        for node in ast.walk(tree):
            for name in self._splices(node):
                if name not in self.resolved:
                    unfoldable.setdefault(name, []).append(node)
        for name, nodes in sorted(unfoldable.items()):
            known = [self.word(e) for lit in self.bindings[name] for e in self.items(lit)]
            known += [n.value for c in nodes if id(c) not in rebinds for n in ast.walk(c)
                      if isinstance(n, ast.Constant) and isinstance(n.value, str)]
            heads = [tuple(os.path.basename(self.word(e) or "") if i == 0 else self.word(e)
                           for i, e in enumerate(self.items(lit)[:2])) for lit in self.bindings[name]]
            flag = any(_py_is_image_flag(w) for w in known if w)
            command = any(os.path.basename(w) in PY_COMMANDS for w in known if w)
            exempt = all(h in PY_IMAGE_FREE_HEADS for h in heads) and all(_py_pure_append(n, name) for n in nodes)
            if flag or (command and not exempt):
                line = min(getattr(n, "lineno", 0) for n in nodes)
                errors.append(f"{rel}:{line}: list {name!r} names a command or an image flag and is changed or "
                              "spliced in a way the gate cannot fold — cannot verify the image it may run (fail "
                              "closed) (D-UPS-21)")

    def word(self, node: ast.AST) -> str | None:
        return _py_command_name(node, self.strings)

    def items(self, literal: ast.AST) -> list[ast.AST]:
        return self.folded.get(id(literal), _py_inline_starred(literal.elts))

    def _fold(self, block: list[ast.stmt], consumed: set[int]) -> None:
        live: dict[str, tuple[ast.AST, list[ast.AST]]] = {}

        def fold(name: str, node: ast.AST, extra: list[ast.AST], at: int | None = None) -> None:
            literal, items = live[name]
            if at is None:
                items.extend(extra)
            else:
                items.insert(at, extra[0])
            self.folded[id(literal)] = items
            consumed.add(id(node))
        for stmt in block:
            name, value = _py_single_binding(stmt)
            if name is not None:
                ops = _py_add_operands(value)
                if isinstance(value, (ast.List, ast.Tuple)):  # a starred item stays one opaque item, unless a
                    live[name] = (value, _py_inline_starred(value.elts))  # list/tuple literal (D-UPS-23)
                elif name in live and len(ops) > 1 and isinstance(ops[0], ast.Name) and ops[0].id == name \
                        and all(_py_plain_seq(o) for o in ops[1:]):
                    fold(name, stmt, [e for o in ops[1:] for e in o.elts])
                else:
                    live.pop(name, None)
            elif isinstance(stmt, ast.AugAssign) and isinstance(stmt.target, ast.Name) and stmt.target.id in live:
                if isinstance(stmt.op, ast.Add) and _py_plain_seq(stmt.value):
                    fold(stmt.target.id, stmt, list(stmt.value.elts))
                else:
                    live.pop(stmt.target.id)
            elif isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Call) \
                    and isinstance(stmt.value.func, ast.Attribute) and isinstance(stmt.value.func.value, ast.Name) \
                    and stmt.value.func.value.id in live:
                call, name = stmt.value, stmt.value.func.value.id
                args, attr = call.args, call.func.attr
                plain = not call.keywords and not any(isinstance(a, ast.Starred) for a in args)
                if plain and attr == "append" and len(args) == 1:
                    fold(name, call, args)
                elif plain and attr == "extend" and len(args) == 1 and _py_plain_seq(args[0]):
                    fold(name, call, list(args[0].elts))
                elif plain and attr == "insert" and len(args) == 2 and isinstance(args[0], ast.Constant) \
                        and type(args[0].value) is int:
                    fold(name, call, [args[1]], args[0].value)
                elif attr in PY_LIST_MUTATORS:
                    live.pop(name)

    @staticmethod
    def _changes(node: ast.AST) -> list[tuple[str, bool]]:
        """(key, is a rebinding) for each key a statement or call changes, aliases or rebinds to something other than
        a list literal."""
        out: list[str] = []
        rebound: list[str] = []
        if isinstance(node, ast.AugAssign) and _py_list_key(node.target):
            out.append(_py_list_key(node.target))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and _py_list_key(node.func.value) \
                and node.func.attr in PY_LIST_MUTATORS | {"copy"}:
            out.append(_py_list_key(node.func.value))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("list", "tuple") \
                and len(node.args) == 1 and _py_list_key(node.args[0]):
            out.append(_py_list_key(node.args[0]))
        targets = list(node.targets) if isinstance(node, (ast.Assign, ast.Delete)) else \
            [node.target] if isinstance(node, (ast.AugAssign, ast.AnnAssign, ast.NamedExpr, ast.For, ast.AsyncFor,
                                               ast.comprehension)) else \
            [i.optional_vars for i in node.items if i.optional_vars is not None] \
            if isinstance(node, (ast.With, ast.AsyncWith)) else []
        flat: list[ast.AST] = []
        while targets:
            target = targets.pop()
            if isinstance(target, (ast.Tuple, ast.List)):
                targets += list(target.elts)
            elif isinstance(target, ast.Starred):
                targets.append(target.value)
            else:
                flat.append(target)
        value = getattr(node, "value", None) if isinstance(node, (ast.Assign, ast.AnnAssign, ast.NamedExpr)) else None
        for target in flat:
            if isinstance(target, ast.Subscript) and _py_list_key(target.value):
                out.append(_py_list_key(target.value))  # item/slice assignment or del
            elif _py_list_key(target) and not isinstance(node, (ast.AugAssign, ast.Delete)) \
                    and not isinstance(value, (ast.List, ast.Tuple)):
                rebound.append(_py_list_key(target))  # rebinding to something other than a list literal
        if isinstance(node, ast.Assign) and _py_spliced_key(node.value) and not isinstance(node.value, ast.Attribute):
            out.append(_py_spliced_key(node.value))  # an alias or a whole copy: y = x, x[:], list(x), x.copy()
        return [(k, False) for k in out] + [(k, True) for k in rebound]

    def _splices(self, node: ast.AST) -> list[str]:
        """Keys of bound lists spliced into a list by `+` or `*x` (also as `x[:]`, `list(x)`, `x.copy()`)."""
        out = []
        if isinstance(node, (ast.List, ast.Tuple)):
            out += [_py_spliced_key(e.value) for e in node.elts if isinstance(e, ast.Starred)
                    and _py_spliced_key(e.value) in self.bindings]
        ops = _py_add_operands(node)
        if len(ops) > 1 and any(isinstance(o, (ast.List, ast.Tuple)) or _py_spliced_key(o) in self.bindings for o in ops):
            out += [_py_spliced_key(o) for o in ops if _py_spliced_key(o) in self.bindings]
        return out

    def expand(self, node: ast.AST, keep=None) -> list[ast.AST] | None:
        """The items of a list construct (a literal, or a `+` chain of literals and bound names), with resolved
        splices replaced by their folded items, or None when the node builds no list. A splice for which `keep`
        returns true stays as it is (a wrapper's own parameter, whatever the file binds to that name elsewhere)."""
        def kept(n: ast.AST) -> bool:
            return keep is not None and keep(n)

        def seq(elts: list[ast.AST]) -> list[ast.AST]:
            out = []
            for e in _py_inline_starred(elts):
                if isinstance(e, ast.Starred) and not kept(e.value) and _py_spliced_key(e.value) in self.resolved:
                    out += self.resolved[_py_spliced_key(e.value)]
                else:
                    out.append(e)
            return out
        if isinstance(node, (ast.List, ast.Tuple)):
            return seq(node.elts)
        ops = _py_add_operands(node)
        if len(ops) < 2 or any(isinstance(o, ast.JoinedStr) or (isinstance(o, ast.Constant)
                                                                and isinstance(o.value, (str, bytes))) for o in ops):
            return None
        if not any(isinstance(o, (ast.List, ast.Tuple)) or _py_spliced_key(o) in self.bindings for o in ops):
            return None
        out = []
        for o in ops:
            if isinstance(o, (ast.List, ast.Tuple)):
                out += seq(o.elts)
            elif not kept(o) and _py_spliced_key(o) in self.resolved:
                out += self.resolved[_py_spliced_key(o)]
            else:
                out.append(o)
        return out


def _py_container_dicts(tree: ast.Module) -> tuple[set[int], set[str]]:
    """Dict literals that are containers whatever their keys (D-UPS-20 review M4, D-UPS-21): a dict listed under a
    containers/initContainers/ephemeralContainers key or keyword (also `init_containers=`), appended/inserted/extended
    into `x["containers"]` or `x.containers`, unpacked with `**` into a call, or bound to a name that is used in one
    of those places (`c = {...}` then `{"containers": [c]}`, `containers=[c]`, `spec["containers"].append(c)`,
    `V1Container(**c)`). Returns (ids of those dicts, the names)."""
    dicts: set[int] = set()
    names: set[str] = set()

    def add(nodes: list[ast.AST]) -> None:
        for n in nodes:
            if isinstance(n, ast.Dict):
                dicts.add(id(n))
            elif isinstance(n, ast.Name):
                names.add(n.id)
            elif isinstance(n, ast.Starred):
                add([n.value])

    def items(value: ast.AST) -> list[ast.AST]:
        return list(value.elts) if isinstance(value, (ast.List, ast.Tuple)) else [value]
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            add([v for k, v in zip(node.keys, node.values) if k is None])  # {**c}
            for k, v in zip(node.keys, node.values):
                if isinstance(k, ast.Constant) and k.value in PY_CONTAINER_LIST_KEYS:
                    add(items(v))
        elif isinstance(node, ast.Call):
            for kw in node.keywords:
                if kw.arg is None:
                    add([kw.value])  # f(**{...}) / f(**c)
                elif kw.arg in PY_CONTAINER_LIST_KEYS:
                    add(items(kw.value))
            func = node.func
            if isinstance(func, ast.Attribute) and func.attr in ("append", "insert", "extend") and (
                    (isinstance(func.value, ast.Subscript) and isinstance(func.value.slice, ast.Constant)
                     and func.value.slice.value in PY_CONTAINER_LIST_KEYS)
                    or (isinstance(func.value, ast.Attribute) and func.value.attr in PY_CONTAINER_LIST_KEYS)):
                add([a for arg in node.args for a in items(arg)])
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                if (isinstance(t, ast.Subscript) and isinstance(t.slice, ast.Constant)
                        and t.slice.value in PY_CONTAINER_LIST_KEYS) \
                        or (isinstance(t, ast.Attribute) and t.attr in PY_CONTAINER_LIST_KEYS):
                    add(items(node.value))
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Dict):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id in names for t in targets):
                dicts.add(id(node.value))
    return dicts, names


# D-UPS-22 (#103): command wrappers. A function (module-level, nested or a method) whose body splices one of its own
# parameters into a command list is a wrapper, and each call of it is scanned as one command line: the wrapper's
# literal head (the items before the splice), the call's arguments for that parameter, then the wrapper's tail.
#   Shapes, per splice: (cmd) `[<head>, *p, <tail>]`, `[<head>] + p + [...]` (also `list(p)`, `tuple(p)`, `p[:]`,
#   `p.copy()`), `x += p`/`x.extend(p)` onto a list bound once (its literal items are the head; D-UPS-21 already fails
#   that change when the list names a command), and a `*args` vararg used any other way (`subprocess.run(args)`, a
#   loop: the call's arguments are the whole command, head empty). A head whose first item is a string that names no
#   PY_COMMANDS command (`["git", *args]`) is no wrapper. (opaque) a parameter spliced into another call
#   (`kubectl("-n", ns, *args)`: a pass-through to another wrapper or any function) or after a non-literal first item
#   (`[exe, *args]`): the gate does not model it, and a call of such a wrapper fails when any argument is an image
#   flag (`--image`, `--image=...`, also inside a list argument).
#   Calls resolved: a bare name defined in the same file, `self.name(...)`/`cls.name(...)` for a method of the same
#   file, and across the scanned Python files (scripts/ and csp/, not scripts/ci/): `from M import name [as a]`,
#   `import M [as a]` then `a.name(...)`, `from P import M` then `M.name(...)`, and relative imports. A module name
#   matches every scanned file whose dotted path ends with it (`live_checks`, `common.live_checks`, `pkg/__init__.py`
#   as `pkg`), since the scripts put their own directories on sys.path.
#   Call arguments: for a vararg, the positional arguments after the named positional parameters; for a list
#   parameter, its positional or keyword argument, read as a list literal or a list name D-UPS-21 resolved. A `*x`
#   argument whose list the gate resolved is replaced by its items; any other (`*sys.argv[1:]`, an unresolved name as
#   a list parameter) is opaque: the call fails closed when the known words before a `--` hold an image flag or an
#   image-running subcommand (PY_IMAGE_SUBCOMMANDS) of a known command, and otherwise passes (a fully opaque command
#   line is a documented limit). A call whose last word is a bare `--image` fails.
# D-UPS-23: a starred list/tuple literal (`*["run", x]`) is its items everywhere a starred item is read
# (_py_inline_starred); a parameter spliced into a call whose function name is a PY_COMMANDS command with no literal
# `--` before it (`kubectl("-n", ns, *a)`) is a "cmd" shape headed by that name and the call's arguments; inside a
# wrapper `list(p)`, `tuple(p)`, `p.copy()`, any slice `p[i:j]` and a name bound once to one of those are `p`.
# D-UPS-24: a starred `list(<literal>)`, `tuple(<literal>)` or identity comprehension (`*(w for w in [...])`) is inlined
# like a starred literal (_py_literal_items); inside a wrapper `[*p]` and `(*p,)` are also `p`, and a list literal
# resolves a starred name bound once to a list (`['kubectl', *rest]`) as a `+` chain does (_PyLists.expand), except a
# name that is the function's own parameter or its alias, whatever the file binds to that name elsewhere.
# Not seen: a wrapper reached through another name (`run = kubectl`, `functools.partial`, `getattr`), a lambda, a
# wrapper whose module is not a scanned file, `from M import *`, a call through an instance attribute other than
# self/cls.
PY_IMAGE_SUBCOMMANDS = frozenset({"run", "create", "debug", "set", "patch", "pull"})
_PY_OPAQUE = object()  # a call argument whose items the gate cannot see


def _py_wrapper_word(node: ast.AST, strings: dict[str, str], first: bool = False) -> str:
    """A head/tail item of a wrapper's command list as a shell word, rendered in the wrapper's own file: a string
    literal or a module-level string constant by name verbatim, anything else as _py_word does."""
    value = _py_command_name(node, strings)
    if value is not None:
        return shlex.quote(value) if not first else value
    return _py_word(node)


def _py_wrappers(tree: ast.Module, strings: dict[str, str], lists: "_PyLists") -> dict[str, dict]:
    """name -> {"params": positional parameter names, "vararg": name or None, "shapes": [...]} for every function
    of one file that splices a parameter (D-UPS-22, see above). A shape is ("cmd", param, head words, tail words) or
    ("opaque", param, None, None). Functions of the same name merge their shapes (conservative)."""
    out: dict[str, dict] = {}
    for func in ast.walk(tree):
        if not isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        params = [a.arg for a in func.args.posonlyargs + func.args.args]
        vararg = func.args.vararg.arg if func.args.vararg else None
        pset = set(params + [a.arg for a in func.args.kwonlyargs]) | ({vararg} if vararg else set())
        shapes: list[tuple] = []
        consumed: set[int] = set()

        def consume(node: ast.AST) -> None:
            consumed.update(id(n) for n in ast.walk(node) if isinstance(n, ast.Name))

        def classify(param: str, head: list[ast.AST], tail: list[ast.AST]) -> None:
            if head and _py_command_name(head[0], strings) is None:
                shapes.append(("opaque", param, None, None))
            elif not head or os.path.basename(_py_command_name(head[0], strings) or "") in PY_COMMANDS:
                words = [_py_wrapper_word(e, strings, i == 0) for i, e in enumerate(head)]
                shapes.append(("cmd", param, words, [_py_wrapper_word(e, strings) for e in tail]))
        nodes = [n for stmt in func.body for n in ast.walk(stmt)]
        stores: dict[str, int] = {}
        for n in nodes:
            if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store):
                stores[n.id] = stores.get(n.id, 0) + 1
        aliases: dict[str, str] = {}  # D-UPS-23: `rest = list(args)` (also tuple(), a copy or any slice), bound once

        def pkey(node: ast.AST) -> str | None:
            """The parameter a spliced node is: the parameter itself, a whole copy, any slice of it (`args[1:]`), or a
            name bound once to one of those (D-UPS-23); a copy is also `[*p]` or `(*p,)` (D-UPS-24)."""
            while True:
                if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) == 1 \
                        and isinstance(node.elts[0], ast.Starred):
                    node = node.elts[0].value
                elif isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
                    node = node.value
                elif isinstance(node, ast.Call) and not node.keywords and isinstance(node.func, ast.Name) \
                        and node.func.id in ("list", "tuple") and len(node.args) == 1:
                    node = node.args[0]
                elif isinstance(node, ast.Call) and not node.keywords and not node.args \
                        and isinstance(node.func, ast.Attribute) and node.func.attr == "copy":
                    node = node.func.value
                else:
                    break
            if isinstance(node, ast.Name):
                return node.id if node.id in pset else aliases.get(node.id)
            return None
        for n in nodes:
            name, value = _py_single_binding(n)
            if name is not None and name not in pset and stores.get(name) == 1 and pkey(value) is not None:
                aliases[name] = pkey(value)
        inner: set[int] = set()
        for node in nodes:  # `+` chain roots first, so their operands are not read again on their own
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and id(node) not in inner:
                inner.update(id(o) for o in _py_add_operands(node))
                stack = [node.left, node.right]
                while stack:  # the chain's own `+` nodes, not a `+` nested inside one of its items
                    part = stack.pop()
                    if isinstance(part, ast.BinOp) and isinstance(part.op, ast.Add):
                        inner.add(id(part))
                        stack += [part.left, part.right]
        for node in nodes:
            is_chain = isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add) and id(node) not in inner
            is_seq = isinstance(node, (ast.List, ast.Tuple)) and id(node) not in inner
            if is_chain or is_seq:
                # D-UPS-24: a literal resolves bound names as a `+` chain does, except the function's own
                # parameters and their aliases (`resolved` is file-wide, keyed by bare name)
                items = lists.expand(node, keep=lambda n: pkey(n) is not None)
                if not items:
                    continue
                operands = {id(o) for o in _py_add_operands(node)} if is_chain else set()
                for i, item in enumerate(items):
                    target = item.value if isinstance(item, ast.Starred) else item
                    if pkey(target) is not None and (isinstance(item, ast.Starred) or id(item) in operands):
                        consume(target)
                        classify(pkey(target), items[:i], items[i + 1:])
            elif isinstance(node, ast.Call):
                args = _py_inline_starred(node.args)
                callee = node.func.id if isinstance(node.func, ast.Name) else \
                    node.func.attr if isinstance(node.func, ast.Attribute) else ""
                for i, arg in enumerate(args):
                    if isinstance(arg, ast.Starred) and pkey(arg.value) is not None:
                        consume(arg.value)
                        if callee in PY_COMMANDS and "--" not in [_py_text(a) for a in args[:i]]:
                            # D-UPS-23: passed on to a call named after a command (`kubectl("-n", ns, *a)`, another
                            # wrapper): scanned as that command with the call's own arguments as head and tail
                            classify(pkey(arg.value), [ast.Constant(callee)] + args[:i], args[i + 1:])
                        else:
                            shapes.append(("opaque", pkey(arg.value), None, None))
                func_node = node.func
                if isinstance(func_node, ast.Attribute) and func_node.attr == "extend" and len(node.args) == 1 \
                        and pkey(node.args[0]) is not None and isinstance(func_node.value, ast.Name):
                    consume(node.args[0])
                    bound = lists.bindings.get(func_node.value.id, [])
                    if len(bound) == 1:
                        classify(pkey(node.args[0]), lists.items(bound[0]), [])
            elif isinstance(node, ast.AugAssign) and isinstance(node.op, ast.Add) \
                    and pkey(node.value) is not None and isinstance(node.target, ast.Name):
                consume(node.value)
                bound = lists.bindings.get(node.target.id, [])
                if len(bound) == 1:
                    classify(pkey(node.value), lists.items(bound[0]), [])
        if vararg and any(isinstance(n, ast.Name) and n.id == vararg and isinstance(n.ctx, ast.Load)
                          and id(n) not in consumed for n in nodes):
            shapes.append(("cmd", vararg, [], []))  # the vararg used as a whole: the call's arguments are the command
        if shapes:
            entry = out.setdefault(func.name, {"params": params, "vararg": vararg, "shapes": []})
            entry["shapes"] += [s for s in shapes if s not in entry["shapes"]]
    return out


def _py_module_names(rel: str) -> list[str]:
    """The dotted module names a scanned file can be imported as (every suffix of its path)."""
    parts = rel[:-3].split("/") if rel.endswith(".py") else rel.split("/")
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return [".".join(parts[i:]) for i in range(len(parts))]


@functools.lru_cache(maxsize=1024)  # pure in (rel, text); callers only read the result
def python_wrappers(rel: str, text: str) -> dict[str, dict]:
    """The command wrappers one Python file defines (D-UPS-22); an unparsable file defines none (it fails anyway)."""
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return {}
    strings = {t.id: s.value.value for s in tree.body if isinstance(s, ast.Assign) and isinstance(s.value, ast.Constant)
               and isinstance(s.value.value, str) for t in s.targets if isinstance(t, ast.Name)}
    return _py_wrappers(tree, strings, _PyLists(rel, tree, strings, []))


def _py_wrapper_calls(rel: str, tree: ast.Module, own: dict[str, dict],
                      wrappers: dict[str, dict[str, dict]]) -> list[tuple[ast.Call, str, dict, bool]]:
    """(call, wrapper name, wrapper, called as a method) for each call of a known wrapper in one file (D-UPS-22)."""
    index: dict[str, list[str]] = {}
    for other in wrappers:
        for name in _py_module_names(other):
            index.setdefault(name, []).append(other)

    def resolve(module: str, level: int) -> list[str]:
        if level:
            base = rel.split("/")[:-1]
            base = base[:len(base) - (level - 1)] if level > 1 else base
            path = "/".join(base + (module.split(".") if module else []))
            return [r for r in (path + ".py", path + "/__init__.py") if r in wrappers]
        return index.get(module, [])
    names: dict[str, list[tuple[str, str]]] = {}  # local name -> (file, wrapper name)
    modules: dict[str, list[str]] = {}  # local dotted name -> files
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                local = alias.asname or alias.name
                names.setdefault(local, []).extend((r, alias.name) for r in resolve(node.module or "", node.level))
                sub = f"{node.module}.{alias.name}" if node.module else alias.name
                modules.setdefault(local, []).extend(resolve(sub, node.level))
        elif isinstance(node, ast.Import):
            for alias in node.names:
                modules.setdefault(alias.asname or alias.name, []).extend(resolve(alias.name, 0))
    out = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        targets: list[tuple[str, str, bool]] = []
        func = node.func
        if isinstance(func, ast.Name):
            if func.id in own:
                targets.append((rel, func.id, False))
            targets += [(r, n, False) for r, n in names.get(func.id, [])]
        elif isinstance(func, ast.Attribute):
            dotted = ast.unparse(func.value)
            targets += [(r, func.attr, False) for r in modules.get(dotted, [])]
            if isinstance(func.value, ast.Name) and func.value.id in ("self", "cls") and func.attr in own:
                targets.append((rel, func.attr, True))
        seen = set()
        for target_rel, name, method in targets:
            wrapper = own.get(name) if target_rel == rel else wrappers.get(target_rel, {}).get(name)
            if wrapper is not None and (target_rel, name) not in seen:
                seen.add((target_rel, name))
                out.append((node, name, wrapper, method))
    return out


def _py_call_items(call: ast.Call, wrapper: dict, param: str, method: bool, lists: "_PyLists") -> list | None:
    """The call's items for one spliced parameter (_PY_OPAQUE for an item list the gate cannot see), or None when
    the call does not pass that parameter (D-UPS-22)."""
    params = wrapper["params"][1:] if method and wrapper["params"][:1] in (["self"], ["cls"]) else wrapper["params"]
    args = _py_inline_starred(call.args)  # a starred list/tuple literal is its items (D-UPS-23)
    starred = next((i for i, a in enumerate(args) if isinstance(a, ast.Starred)), None)

    def spread(nodes: list[ast.AST]) -> list:
        out: list = []
        for node in _py_inline_starred(nodes):
            if isinstance(node, ast.Starred):
                key = _py_spliced_key(node.value)
                out += lists.resolved[key] if key in lists.resolved else [_PY_OPAQUE]
            else:
                out.append(node)
        return out
    if param == wrapper["vararg"]:
        start = len(params) if starred is None else min(len(params), starred)
        return spread(args[start:])
    if param in params:
        position = params.index(param)
        if starred is not None and starred <= position:
            return spread(args[starred:])
        node = args[position] if position < len(args) else \
            next((k.value for k in call.keywords if k.arg == param), None)
    else:
        node = next((k.value for k in call.keywords if k.arg == param), None)
    if node is None:
        return None
    if isinstance(node, (ast.List, ast.Tuple)) or isinstance(node, ast.BinOp):
        items = lists.expand(node)
        return spread(items) if items is not None else [_PY_OPAQUE]
    key = _py_spliced_key(node)
    return list(lists.resolved[key]) if key in lists.resolved else [_PY_OPAQUE]


def _py_flag_texts(nodes: list[ast.AST]) -> bool:
    """Whether any argument (or an item of a list/tuple argument) is an image flag literal or starts with one."""
    for node in nodes:
        node = node.value if isinstance(node, (ast.Starred, ast.keyword)) else node
        for n in (node.elts if isinstance(node, (ast.List, ast.Tuple)) else [node]):
            text = _py_text(n)
            if text is not None and (text == "--image" or text.startswith("--image=")):
                return True
    return False


def python_image_refs(rel: str, text: str, wrappers: dict[str, dict[str, dict]] | None = None,
                      root: Path = REPO_ROOT) -> tuple[list[tuple[int, str, str]], list[str]]:
    """(line, construct, literal reference) for one Python file, plus fail-closed errors (D-UPS-20). `wrappers` maps
    each scanned Python file to its command wrappers (D-UPS-22) so that imported wrappers are resolved; without it
    only the file's own wrappers are."""
    known = tuple((other, repr(found), found) for other, found in (wrappers or {}).items())
    pure_refs, pure_errors, shell, mapping, command_lines = _python_shell_text(rel, text, _WrapperKey(known))
    refs, errors = list(pure_refs), list(pure_errors)
    if shell is None:
        return refs, errors
    shell_refs, shell_errors = shell_image_refs(rel, shell, python_strings=True, root=root,
                                                python_commands=set(command_lines))

    def where(n: int) -> int:
        return mapping[n - 1] if 0 < n <= len(mapping) else n
    refs += [(where(n), kind, ref) for n, kind, ref in shell_refs]
    for error in shell_errors:
        match = PY_LINE_REF.match(error)
        errors.append(f"{rel}:{where(int(match.group('n')))}:{error[match.end():]}" if match and match.group("rel") == rel
                      else error)
    return sorted(refs), errors


class _WrapperKey:
    """The wrappers of every scanned file as a cache key: equal when the files and the full wrapper contents are."""

    def __init__(self, known: tuple[tuple[str, str, dict], ...]):
        self.key = tuple((rel, content) for rel, content, _ in known)
        self.wrappers = {rel: found for rel, _, found in known}

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _WrapperKey) and self.key == other.key

    def __hash__(self) -> int:
        return hash(self.key)


@functools.lru_cache(maxsize=1024)
def _python_shell_text(rel: str, text: str, known: _WrapperKey) -> tuple:
    """The part of python_image_refs that depends on its arguments only (it reads no file): references and errors found
    in the syntax tree, then the shell-like text of the file (None when it does not parse), the Python line of each of
    its lines and the lines that are command lists. The caller scans that text, which may read values files under root."""
    wrappers = known.wrappers
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError) as exc:
        return (), (f"{rel}: unparsable Python ({exc}) — cannot verify its images (fail closed) (D-UPS-20)",), None, (), frozenset()
    refs: list[tuple[int, str, str]] = []
    errors: list[str] = []
    skip: set[int] = set()
    for node in ast.walk(tree):
        body = getattr(node, "body", None)
        if isinstance(body, list) and body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                and isinstance(body[0].value.value, str):
            skip.add(id(body[0].value))  # a docstring runs nothing
        if isinstance(node, ast.JoinedStr):
            skip.update(id(v) for v in node.values)
    constants = _py_image_constants(rel, tree, errors)
    # (Python line, shell-like line); the checked constants first, as unconditional literal assignments
    lines = sorted((number, f"{name}={shlex.quote(value)}") for name, (number, value) in constants.items())
    # Review fix (M4): module-level `NAME = "<literal>"` strings (a command name held in a constant such as
    # KUBECTL = "kubectl"), and the dicts listed under a containers key (container-shaped whatever their other keys).
    strings = {t.id: s.value.value for s in tree.body if isinstance(s, ast.Assign) and isinstance(s.value, ast.Constant)
               and isinstance(s.value.value, str) for t in s.targets if isinstance(t, ast.Name)}
    container_dicts, _names = _py_container_dicts(tree)
    lists = _PyLists(rel, tree, strings, errors)
    fragments: list[tuple[int, str]] = []
    command_fragments: set[int] = set()  # indexes of fragments that are command lists (D-UPS-25 review Low b)

    def command_line(items: list[ast.AST], number: int) -> str | None:
        """One shell line for a command list whose first item names a command, or None (D-UPS-21: a last item
        that is a bare --image fails closed)."""
        if not items or os.path.basename(_py_command_name(items[0], strings) or "") not in PY_COMMANDS:
            return None
        last = items[-1]
        if isinstance(last, ast.Constant) and last.value == "--image":
            errors.append(f"{rel}:{number}: command list ends with a bare --image — its value is added where the "
                          "gate does not see it (fail closed) (D-UPS-21)")
        return " ".join([shlex.quote(_py_command_name(items[0], strings) or "")] + [_py_word(e) for e in items[1:]])
    for literal_id, items in lists.folded.items():
        literal = next(lit for lits in lists.bindings.values() for lit in lits if id(lit) == literal_id)
        skip.add(literal_id)  # the folded list is scanned instead of the partial literal (D-UPS-21)
        line = command_line(items, literal.lineno)
        if line is not None:
            fragments.append((literal.lineno, line))
            command_fragments.add(len(fragments) - 1)
    own = _py_wrappers(tree, strings, lists)
    for call, name, wrapper, method in _py_wrapper_calls(rel, tree, own, wrappers or {}):  # D-UPS-22
        for kind, param, head, tail in wrapper["shapes"]:
            if kind == "opaque":
                if _py_flag_texts(call.args + call.keywords):
                    errors.append(f"{rel}:{call.lineno}: call of {name!r}, which passes its arguments on in a way the "
                                  "gate does not model, has an image flag — cannot verify the image (fail closed) "
                                  "(D-UPS-22)")
                continue
            items = _py_call_items(call, wrapper, param, method, lists)
            if items is None:
                continue
            words = [PY_SPLICE if i is _PY_OPAQUE else _py_word(i) for i in items]
            if head:
                command = head[0]
            else:
                command = _py_command_name(items[0], strings) if items and items[0] is not _PY_OPAQUE else None
                words = words[1:] if command is not None else words
            known = command is not None and os.path.basename(command) in PY_COMMANDS
            texts = [_unquote(w) for w in head[1:]] + [_py_text(i) or "" for i in items if i is not _PY_OPAQUE] \
                + [_unquote(w) for w in tail]
            if any(i is _PY_OPAQUE for i in items):
                options = texts[:texts.index("--")] if "--" in texts else texts
                if any(_py_is_image_flag(t) for t in texts) or (known and PY_IMAGE_SUBCOMMANDS & set(options)):
                    errors.append(f"{rel}:{call.lineno}: call of command wrapper {name!r} splices arguments the gate "
                                  "cannot see into a command that names an image flag or an image-running subcommand "
                                  "— cannot verify the image (fail closed) (D-UPS-22)")
            if not known:
                continue
            last = tail[-1] if tail else (items[-1] if items else (head[-1] if len(head) > 1 else None))
            if (_unquote(last) if isinstance(last, str) else _py_text(last) if isinstance(last, ast.AST) else None) \
                    == "--image":
                errors.append(f"{rel}:{call.lineno}: call of command wrapper {name!r} ends with a bare --image — its "
                              "value is added where the gate does not see it (fail closed) (D-UPS-22)")
            fragments.append((call.lineno, " ".join([shlex.quote(command)] + head[1:] + words + tail)))
            command_fragments.add(len(fragments) - 1)
    for node in ast.walk(tree):
        if id(node) in skip:
            continue
        if _py_is_string_expr(node):  # one folded fragment; its parts are not scanned again on their own (M4)
            fragments.append((node.lineno, _py_text(node) or "$PYEXPR"))
            skip.update(id(n) for n in _py_string_parts(node))
            continue
        key_node = _py_env_key(node) if isinstance(node, (ast.Call, ast.Subscript)) else None
        key = key_node.value if isinstance(key_node, ast.Constant) and isinstance(key_node.value, str) else None
        if key is not None and "IMAGE" in key.upper():
            errors.append(f"{rel}:{node.lineno}: environment lookup of {key!r} lets the environment supply an image "
                          "(fail closed) (D-UPS-20)")
        elif key_node is not None and key is None:
            errors.append(f"{rel}:{node.lineno}: environment lookup with a computed key — it may name an image "
                          "variable (fail closed) (D-UPS-20)")
        elif key_node is None and _py_image_key(node):
            errors.append(f"{rel}:{node.lineno}: lookup of the image variable name {_py_image_key(node)!r} (a copy "
                          "of the environment, or a mapping the gate cannot follow) (fail closed) (D-UPS-20)")
        elts = lists.expand(node)
        if isinstance(node, ast.Constant) and isinstance(node.value, (str, bytes)):
            fragments.append((node.lineno, _py_text(node) or ""))
        elif isinstance(node, ast.JoinedStr):
            fragments.append((node.lineno, _py_text(node) or ""))
        elif elts and (command := command_line(elts, node.lineno)) is not None:
            fragments.append((node.lineno, command))
            command_fragments.add(len(fragments) - 1)
            if isinstance(node, ast.BinOp):
                skip.update(id(n) for n in ast.walk(node) if isinstance(n, (ast.List, ast.Tuple, ast.BinOp)))
        pairs: list[tuple[str, ast.AST, bool]] = []
        if isinstance(node, ast.Dict):
            keys = {k.value for k in node.keys if isinstance(k, ast.Constant)}
            shaped = bool(keys & PY_CONTAINER_KEYS) or id(node) in container_dicts or {"name", "image"} <= keys
            pairs = [(k.value, v, shaped or k.value == "imageName")
                     for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant) and k.value in IMAGE_FIELDS]
        elif isinstance(node, ast.Call):
            pairs = [(kw.arg, kw.value, True) for kw in node.keywords if kw.arg in IMAGE_FIELDS]
            func = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", "")
            if func == "V1Container" and len(node.args) >= 2:  # V1Container(name, image, ...) (M4)
                pairs.append(("image", node.args[1], True))
        elif isinstance(node, ast.Assign):  # c["image"] = ... (M4)
            pairs = [(t.slice.value, node.value, True) for t in node.targets if isinstance(t, ast.Subscript)
                     and isinstance(t.slice, ast.Constant) and t.slice.value in IMAGE_FIELDS]
        for field, value, strict in pairs:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                refs.append((value.lineno, f"python {field}", value.value))
            elif (isinstance(value, ast.Name) and value.id in constants) or _py_same_field_copy(value, field):
                continue
            elif strict:
                errors.append(f"{rel}:{value.lineno}: {field} is not a string literal or a checked *IMAGE* constant — "
                              "cannot verify the image (fail closed) (D-UPS-20)")
    mapping: list[int] = []
    shell: list[str] = []
    command_lines: set[int] = set()
    for index, (number, fragment) in enumerate(lines + fragments):
        if index - len(lines) in command_fragments and "\n" not in fragment:
            command_lines.add(len(shell) + 1)
        for offset, piece in enumerate(fragment.split("\n")):
            shell.append(piece + " " if piece.endswith("\\") else piece)
            mapping.append(number + offset)
    return tuple(refs), tuple(errors), "\n".join(shell) + "\n", tuple(mapping), frozenset(command_lines)


def fetched_upstream_resources(root: Path = REPO_ROOT) -> set[tuple[str, str]]:
    """(overlay directory, file name) of each upstream artifact the bootstrap fetches next to a repository overlay
    (`overridden_by` + `fetched_as` in bootstrap-upstream-images.yaml) (D-UPS-20)."""
    path = root / UPSTREAM_IMAGES_PATH.relative_to(REPO_ROOT)
    inventory = yaml.safe_load((path if path.is_file() else UPSTREAM_IMAGES_PATH).read_text(encoding="utf-8"))
    entries = inventory.get("artifacts") or [] if isinstance(inventory, dict) else []
    return {(str(e["overridden_by"]).rstrip("/"), str(e["fetched_as"])) for e in entries
            if isinstance(e, dict) and e.get("overridden_by") and e.get("fetched_as")}


def follow_kustomize_resources(root: Path, queue: list[tuple[str, str]], scanned: set[str],
                               found: dict[str, list[tuple[int, str, str]]], patch_paths: list[str]) -> list[str]:
    """D-UPS-20: follow every local Kustomize `resources`/`bases` entry. A file or a directory's kustomization under
    the scan roots is already scanned; one elsewhere in the repository is scanned now with the YAML rules (its images
    need `<path> IMAGE <pin>` records like any other) and its own resources are followed in turn (its patch files join
    patch_paths and, as before, must be scanned files under the scan roots). An entry outside the repository, a missing
    one (except the recorded fetched upstream artifact of an overlay), a directory without a kustomization and a file
    with an extension the gate does not read fail closed."""
    errors: list[str] = []
    fetched = fetched_upstream_resources(root)
    while queue:
        owner, entry = queue.pop(0)
        base = os.path.dirname(owner)
        target = os.path.normpath(os.path.join(base, entry))
        if os.path.isabs(entry) or target == ".." or target.startswith("../"):
            errors.append(f"{owner}: Kustomize resource {entry!r} is outside the repository — not scanned "
                          "(fail closed) (D-UPS-20)")
            continue
        path = root / target
        if not path.exists():
            if (base, entry) not in fetched:
                errors.append(f"{owner}: Kustomize resource {entry!r} does not exist in the repository and is not the "
                              "recorded upstream artifact of this overlay (`fetched_as` in "
                              "scripts/ci/bootstrap-upstream-images.yaml) — cannot verify its images (fail closed) "
                              "(D-UPS-20)")
            continue
        if path.is_dir():
            names = [name for name in KUSTOMIZATION_NAMES if (path / name).is_file()]
            if not names:
                errors.append(f"{owner}: Kustomize resource {entry!r} is a directory without a kustomization "
                              "(fail closed) (D-UPS-20)")
                continue
            target = os.path.join(target, names[0])
        if target in scanned:
            continue
        if not is_bootstrap_yaml(os.path.basename(target)):
            errors.append(f"{owner}: Kustomize resource {entry!r} has an extension the gate does not read — cannot "
                          "verify its images (fail closed) (D-UPS-20)")
            continue
        scanned.add(target)
        try:
            text = (root / target).read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"{target}: not valid UTF-8 ({exc}) (fail closed) (D-UPS-20)")
            continue
        refs, errs = yaml_image_refs(target, text, patch_paths, queue)
        errors += errs
        if refs:
            found[target] = refs
    return errors


def is_bootstrap_yaml(name: str) -> bool:
    return name.endswith(BOOTSTRAP_YAML_SUFFIXES) or name in KUSTOMIZATION_NAMES


def load_image_records(text: str) -> tuple[dict[str, dict[tuple[str, str], set[str]]], list[str]]:
    """File path -> (repository, tag) -> recorded digests, from `<path> IMAGE <pin>` tokens in table rows."""
    records: dict[str, dict[tuple[str, str], set[str]]] = {}
    errors = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.startswith("|"):
            continue
        for token in IMAGE_RECORD_LOOSE.findall(line):
            record = IMAGE_RECORD.fullmatch(token)
            pin = IMAGE_PIN.fullmatch(record.group("ref")) if record else None
            if not pin:
                errors.append(f"VERSIONS.md:{number}: malformed bootstrap image record {token} — write "
                              "`<path> IMAGE <repo:tag@sha256:64 hex>` (D-UPS-17)")
                continue
            records.setdefault(record.group("file"), {}).setdefault(
                (pin.group("repo"), pin.group("tag")), set()).add(pin.group("digest"))
    return records, errors


def normalise_repo(repo: str) -> str:
    for prefix in ("docker.io/library/", "index.docker.io/library/", "docker.io/", "index.docker.io/"):
        if repo.startswith(prefix):
            return repo[len(prefix):]
    return repo


def evaluate_bootstrap_lock(found: dict[str, list[tuple[int, str, str]]],
                            records: dict[str, dict[tuple[str, str], set[str]]],
                            deployed: dict[tuple[str, str], set[str]]) -> list[str]:
    errors, used = [], set()
    for rel, refs in sorted(found.items()):
        for number, kind, ref in refs:
            match = IMAGE_PIN.fullmatch(ref)
            if not match:
                errors.append(f"{rel}:{number}: {kind} {ref!r} must be a literal repo:tag@sha256:<64 hex> (tag-only, "
                              "digest-only or unparsable image reference) (D-UPS-17)")
                continue
            key, digest = (match.group("repo"), match.group("tag")), match.group("digest")
            pinned = deployed.get((normalise_repo(key[0]), key[1]))
            if kind.startswith(HELM_VALUES_KIND) and pinned and digest in pinned and not records.get(rel, {}).get(key):
                continue  # D-UPS-25: a values file's image equal to its deployed VERSIONS.md pin needs no record
            used.add((rel, key))
            recorded = records.get(rel, {}).get(key)
            if not recorded:
                errors.append(f"{rel}:{number}: image {ref} not recorded in VERSIONS.md — add `{rel} IMAGE {ref}` to a "
                              "table row once the digest is reviewed (D-UPS-17)")
            elif len(recorded) > 1:
                errors.append(f"VERSIONS.md: {rel} records {len(recorded)} digests for {key[0]}:{key[1]}; record "
                              "exactly one (D-UPS-17)")
            elif digest not in recorded:
                errors.append(f"{rel}:{number}: bootstrap image digest substitution — VERSIONS.md pins {key[0]}:{key[1]}@"
                              f"{next(iter(recorded))} for this file (D-UPS-17)")
            if pinned and digest not in pinned:
                errors.append(f"{rel}:{number}: image {ref} differs from the deployed VERSIONS.md pin "
                              f"{normalise_repo(key[0])}:{key[1]}@{', '.join(sorted(pinned))} (D-UPS-17)")
    for rel, keys in sorted(records.items()):
        for key in sorted(keys):
            if (rel, key) not in used:
                where = "is not a scanned file" if rel not in found else "no longer uses it"
                errors.append(f"VERSIONS.md: stale bootstrap image record `{rel} IMAGE {key[0]}:{key[1]}@...` — {rel} "
                              f"{where}; delete or correct the record (D-UPS-17)")
    return errors


def scan_bootstrap_images(root: Path = REPO_ROOT, versions_text: str | None = None,
                          mins: tuple[int, int] = (MIN_BOOTSTRAP_IMAGE_FILES, MIN_BOOTSTRAP_IMAGES)) -> list[str]:
    if versions_text is None:
        versions_text = (root / "VERSIONS.md").read_text(encoding="utf-8")
    records, errors = load_image_records(versions_text)
    deployed = load_versions_pins(versions_text)
    HELM_EXCEPTIONS_USED.clear()  # D-UPS-25: stale exceptions are those this scan does not match
    found: dict[str, list[tuple[int, str, str]]] = {}
    patch_paths: list[str] = []
    resource_paths: list[tuple[str, str]] = []
    scanned: set[str] = set()
    paths = bootstrap_image_paths(root)
    wrappers: dict[str, dict[str, dict]] = {}  # D-UPS-22: command wrappers of every scanned Python file
    for path in paths:
        if path.name.endswith(".py"):
            try:
                wrappers[str(path.relative_to(root))] = python_wrappers(str(path.relative_to(root)),
                                                                        path.read_text(encoding="utf-8"))
            except UnicodeDecodeError:
                pass  # reported below
    for path in paths:
        rel = str(path.relative_to(root))
        scanned.add(rel)
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError as exc:
            errors.append(f"{rel}: not valid UTF-8 ({exc}) (fail closed) (D-UPS-17)")
            continue
        if is_bootstrap_yaml(path.name):
            refs, errs = yaml_image_refs(rel, text, patch_paths, resource_paths)
        elif path.name.endswith(".py"):
            refs, errs = python_image_refs(rel, text, wrappers, root)
        else:
            refs, errs = shell_image_refs(rel, text, root=root)
        errors += errs
        if refs:
            found[rel] = refs
    for path in helm_extra_paths(root):  # D-UPS-25: helm value overrides in the other files check_shell_helm reads
        rel = str(path.relative_to(root))
        if rel in scanned:
            continue
        scanned.add(rel)
        try:
            refs, errs = helm_override_refs(rel, path.read_text(encoding="utf-8"), root)
        except UnicodeDecodeError as exc:
            errors.append(f"{rel}: not valid UTF-8 ({exc}) (fail closed) (D-UPS-25)")
            continue
        errors += errs
        if refs:
            found[rel] = refs
    errors += follow_kustomize_resources(root, resource_paths, scanned, found, patch_paths)
    errors += helm_exception_errors(root)
    for target in sorted(set(patch_paths)):
        if target not in scanned or not is_bootstrap_yaml(Path(target).name):
            errors.append(f"{target}: Kustomize patch file is not a scanned YAML/JSON file under scripts/, csp/ or tests/ "
                          "(missing, outside, or an extension the gate does not read) — cannot verify its images "
                          "(fail closed) (D-UPS-17)")
    errors += evaluate_bootstrap_lock(found, records, deployed)
    # D-UPS-25: values-file images (a chart's own values.yaml re-read by a render) do not count toward the coverage
    # minimums, which track the references the bootstrap text itself names
    own = {rel: [r for r in refs if not r[1].startswith(HELM_VALUES_KIND)] for rel, refs in found.items()}
    own = {rel: refs for rel, refs in own.items() if refs}
    count = sum(len(v) for v in own.values())
    for label, got, minimum in (("files with bootstrap images", len(own), mins[0]),
                                ("bootstrap image references", count, mins[1])):
        if got < minimum:
            errors.append(f"only {got} {label} found, expected at least {minimum} — bootstrap image lock coverage "
                          "silently vanished (D-UPS-17)")
    helm_values = sum(len(v) for v in found.values()) - count
    print(f"Bootstrap image lock: {count} image reference(s) in {len(own)} file(s) under scripts/, csp/ and tests/ checked "
          f"against VERSIONS.md (D-UPS-17); {helm_values} helm values-file image reference(s) (D-UPS-25)")
    return errors


def load_upstream_lock(text: str) -> dict[str, str]:
    lock = {}
    for line in text.splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            sha, url = line.split()
            lock[url] = sha
    return lock


def evaluate_upstream_images(lock: dict[str, str], inventory: object) -> list[str]:
    """Every SHA-256-locked upstream artifact has one inventory entry with the same SHA-256 and its image list."""
    entries = inventory.get("artifacts") if isinstance(inventory, dict) else None
    if not isinstance(entries, list):
        return ["bootstrap-upstream-images.yaml: must contain an artifacts list (D-UPS-17)"]
    errors, seen = [], set()
    for entry in entries:
        url = entry.get("url") if isinstance(entry, dict) else None
        images = entry.get("images") if isinstance(entry, dict) else None
        if not url or not isinstance(images, list) or not all(isinstance(i, str) and i for i in images) \
                or not str(entry.get("note") or "").strip():
            errors.append(f"bootstrap-upstream-images.yaml: entry {url!r} needs url, sha256, images (list, may be "
                          "empty) and a non-empty note (D-UPS-17)")
            continue
        overridden = entry.get("overridden_by")
        if overridden is not None and not (isinstance(overridden, str) and (REPO_ROOT / overridden).is_dir()):
            errors.append(f"bootstrap-upstream-images.yaml: {url} overridden_by {overridden!r} is not a repository "
                          "directory (D-UPS-17)")
        fetched_as = entry.get("fetched_as")
        if fetched_as is not None and not (overridden and isinstance(fetched_as, str)
                                           and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*\.ya?ml", fetched_as)
                                           and not (REPO_ROOT / str(overridden) / fetched_as).exists()):
            errors.append(f"bootstrap-upstream-images.yaml: {url} fetched_as {fetched_as!r} must be a plain YAML file "
                          "name, with overridden_by, that is not in the repository (the bootstrap fetches it next to "
                          "the overlay) (D-UPS-20)")
        if url in seen:
            errors.append(f"bootstrap-upstream-images.yaml: duplicate entry {url} (D-UPS-17)")
        seen.add(url)
        if url not in lock:
            errors.append(f"bootstrap-upstream-images.yaml: stale entry {url} is not in configs/upstream-artifacts.sha256 "
                          "— delete it (D-UPS-17)")
        elif entry.get("sha256") != lock[url]:
            errors.append(f"bootstrap-upstream-images.yaml: {url} inventories SHA-256 {entry.get('sha256')} but the lock "
                          f"pins {lock[url]} — re-inventory the images of the new content, then update sha256 (D-UPS-17)")
    for url in sorted(set(lock) - seen):
        errors.append(f"configs/upstream-artifacts.sha256: {url} has no entry in scripts/ci/bootstrap-upstream-images.yaml"
                      " — list the images this artifact brings in (empty list if none) (D-UPS-17)")
    return errors


def scan_upstream_images(lock_path: Path = UPSTREAM_LOCK_PATH, inventory_path: Path = UPSTREAM_IMAGES_PATH) -> list[str]:
    lock = load_upstream_lock(lock_path.read_text(encoding="utf-8"))
    inventory = yaml.safe_load(inventory_path.read_text(encoding="utf-8"))
    errors = evaluate_upstream_images(lock, inventory)
    entries = inventory.get("artifacts") or [] if isinstance(inventory, dict) else []
    images = {i for e in entries if isinstance(e, dict) for i in (e.get("images") or []) if isinstance(i, str)}
    tag_only = sorted(i for i in images if "@sha256:" not in i)
    overridden = {i for e in entries if isinstance(e, dict) and e.get("overridden_by")
                  for i in (e.get("images") or []) if isinstance(i, str)}
    deployed = sorted(set(tag_only) - overridden)
    print(f"Upstream image inventory: {len(lock)} locked artifact(s), {len(images)} image reference(s) inside them, "
          f"{len(tag_only)} tag-only, of which {len(tag_only) - len(deployed)} replaced by a repository overlay and "
          f"{len(deployed)} deployed tag-only (owner decision D9, D-UPS-17)")
    return errors


# --------------------------------------------------------------------- images
def load_baseline(path: Path = BASELINE_PATH) -> dict[str, str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    entries = data.get("images") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise ValueError("baseline must contain an images list")
    out: dict[str, str] = {}
    for e in entries:
        if not isinstance(e, dict) or not e.get("repository") or not str(e.get("reason") or "").strip():
            raise ValueError("each baseline image needs repository and non-empty reason")
        if e["repository"] in out:
            raise ValueError(f"duplicate baseline repository: {e['repository']}")
        out[e["repository"]] = e["reason"]
    return out


def evaluate_images(refs: set[str], baseline: dict[str, str], ceiling: int, imm) -> list[str]:
    errors = []
    undigested: set[str] = set()
    for ref in sorted(refs):
        repo, tag, digest = imm.parse_ref(ref)
        status, why = imm.classify(ref)
        if status == "FAIL" and (why.startswith("malformed digest") or ref not in imm.KNOWN_MUTABLE_BASELINE):
            errors.append(f"image {ref}: {why}")
        if not digest:
            undigested.add(repo)
    for repo in sorted(undigested - baseline.keys()):
        errors.append(f"image {repo}: no digest and not in image-digest-baseline.yaml (new unpinned image)")
    for repo in sorted(baseline.keys() - undigested):
        errors.append(f"baseline {repo}: stale (now digest-pinned or gone) — delete it and lower BASELINE_CEILING")
    if len(baseline) != ceiling:
        errors.append(f"baseline has {len(baseline)} entries but BASELINE_CEILING is {ceiling}: "
                      "the baseline may only shrink (lower the ceiling in the same change)")
    return errors


# D-UPS-15 (#103): the deployed digest must be the one recorded in the single source of truth. A digest present in a
# chart value, template or DAG is not enough: a substituted digest (a different, well-formed sha256) would otherwise
# pass every gate. VERSIONS.md records `repo:tag@sha256:<64 hex>` in a table row; the deployed (tag, digest) must be
# exactly one recorded pin. The runtime (containerd) verifies the pulled bytes against the digest; this gate binds
# the digest to the reviewed source so a substitution is a visible VERSIONS.md change, not a values-only edit.
VERSIONS_PATH = REPO_ROOT / "VERSIONS.md"
VERSIONS_PIN = re.compile(r"`([A-Za-z0-9][A-Za-z0-9./_-]*):([A-Za-z0-9._-]+)@(sha256:[0-9a-f]{64})`")


def load_versions_pins(text: str) -> dict[tuple[str, str], set[str]]:
    """(repository, tag) -> recorded digests, from every backticked tag@digest pin in VERSIONS.md table rows."""
    pins: dict[tuple[str, str], set[str]] = {}
    for line in text.splitlines():
        if line.startswith("|"):
            for repo, tag, digest in VERSIONS_PIN.findall(line):
                pins.setdefault((repo, tag), set()).add(digest)
    if not pins:
        raise ValueError("VERSIONS.md: no repo:tag@sha256 pin found — digest lock coverage silently vanished")
    return pins


def evaluate_digest_lock(refs: set[str], pins: dict[tuple[str, str], set[str]], imm) -> list[str]:
    """Every digest-pinned deployed reference must equal the one VERSIONS.md pin for its repo:tag."""
    errors = [f"VERSIONS.md: {repo}:{tag} has {len(digests)} different digests ({', '.join(sorted(digests))}); "
              "record exactly one" for (repo, tag), digests in sorted(pins.items()) if len(digests) > 1]
    for ref in sorted(refs):
        repo, tag, digest = imm.parse_ref(ref)
        if not digest:
            continue  # tag-only references are the baseline ratchet's job (evaluate_images)
        recorded = pins.get((repo, tag or ""))
        if not recorded:
            errors.append(f"image {ref}: digest not recorded in VERSIONS.md — the image column must read "
                          f"`{repo}:{tag}@{digest}` once the digest is reviewed (D-UPS-15)")
        elif digest not in recorded:
            errors.append(f"image {ref}: digest substitution — VERSIONS.md pins {repo}:{tag}@"
                          f"{', '.join(sorted(recorded))} (D-UPS-15)")
    return errors


def check_base_growth(base_repos: set[str] | None, base_ceiling: int | None, cur_repos: set[str], cur_ceiling: int) -> list[str]:
    """Pure: baseline entries/ceiling must not grow relative to the base ref."""
    if base_repos is None or base_ceiling is None:
        return []
    errors = [f"baseline entry {r} was added relative to base ref (baseline may only shrink)" for r in sorted(cur_repos - base_repos)]
    if cur_ceiling > base_ceiling:
        errors.append(f"BASELINE_CEILING grew from {base_ceiling} to {cur_ceiling} relative to base ref")
    return errors


def base_growth_errors(ref: str | None) -> list[str]:
    if not ref:
        print("Baseline growth vs base ref: SKIPPED (PIN_BASE_REF not set)")
        return []
    def show(path: str) -> str | None:
        r = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=REPO_ROOT, capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else None
    base_yaml, base_py = show("scripts/ci/image-digest-baseline.yaml"), show("scripts/ci/check-pin-enforcement.py")
    if base_yaml is None or base_py is None:
        if subprocess.run(["git", "rev-parse", "--verify", "-q", f"{ref}^{{commit}}"], cwd=REPO_ROOT, capture_output=True).returncode != 0:
            return [f"PIN_BASE_REF '{ref}' is not a valid ref — cannot verify the ratchet"]
        print(f"Baseline growth vs base ref: SKIPPED (gate not present at {ref}; first introduction)")
        return []
    m = re.search(r"^BASELINE_CEILING = (\d+)", base_py, re.M)
    if not m:
        return [f"cannot read BASELINE_CEILING at {ref}"]
    base_repos = {e["repository"] for e in yaml.safe_load(base_yaml).get("images", [])}
    print(f"Baseline growth vs base ref {ref}: checked ({len(base_repos)} base entries)")
    return check_base_growth(base_repos, int(m.group(1)), set(load_baseline()), BASELINE_CEILING)


# D-UPS-15 review: render what the real root Applications deploy, the way ArgoCD reads it. The roots are the
# app-of-apps entries the bootstrap applies (`DEFAULT_APP_OF_APPS` in scripts/, `BELUGA_APP_OF_APPS` handed over by
# the CSP up scripts); a directory entry is rendered with `kubectl kustomize` and its root-labeled Application taken,
# a file entry is applied as is (01-argocd-bootstrap.sh). From each Application every source is followed:
#   - a path under gitops/charts/<chart>: helm render with that source's own valueFiles/parameters/values/valuesObject;
#   - any other path in this repository: an explicit `directory:` block, or no kustomization file, means ArgoCD
#     directory semantics (*.yaml/*.yml/*.json, `recurse`, `include`/`exclude` globs); otherwise `kubectl kustomize`.
#     Applications found there are followed in turn; other documents are scanned for images.
#   - any other source form (sourceHydrator, a remote `chart:`, a source without `path`, plugin/kustomize options)
#     and ApplicationSets fail closed (application_sources, reject_unrendered_kinds; D-UPS-16).
# Fail closed: an unparsable or missing root entry, a path source in another repository, an unsupported helm or
# directory option, a valueFile outside the overlay set (gitops/values/**, the chart's own values*.yaml), an overlay
# no Application loads, a manifest file under a read directory that no source reads and no directory source excludes.
ROOT_ENTRY = re.compile(r"\b(?:DEFAULT_APP_OF_APPS|BELUGA_APP_OF_APPS)=[\"']?\$\{?(?:BELUGA_ROOT|REMOTE_SRC)\}?/"
                        r"(?P<path>[A-Za-z0-9._/-]+?)[\"']?(?=[\s\\\"']|$)")
ROOT_ENTRY_SCRIPTS = ("scripts", "csp")
MIN_ROOT_ENTRIES = 3  # Vagrant default, Vagrant full profile, Kakao
REPO_URL = re.compile(r"https://github\.com/dasomel/beluga(?:\.git)?/?")
CHART_SOURCE = re.compile(r"gitops/charts/(?P<chart>[A-Za-z0-9][A-Za-z0-9._-]*)/?")
HELM_KEYS = {"valueFiles", "parameters", "values", "valuesObject"}
DIRECTORY_KEYS = {"recurse", "include", "exclude"}
MANIFEST_SUFFIXES = (".yaml", ".yml", ".json", ".jsonnet")  # what an ArgoCD directory source reads
SELF_REVISION = "HEAD"  # every path source in this repository tracks HEAD (inventory row 19); a pinned or other
# revision would deploy content this gate never rendered
KUSTOMIZATION_NAMES = ("kustomization.yaml", "kustomization.yml", "Kustomization")
MIN_APPLICATION_RENDERS = 6  # Vagrant default, Vagrant full profile, Kakao: beluga-platform + beluga-data each
# D-UPS-16: the only Application source forms the gate renders. Anything else ArgoCD would deploy without this gate
# seeing it fails closed: spec.sourceHydrator (hydrated manifests from another branch/path), both or neither of
# spec.source/spec.sources, a remote `chart:` source (its images are not rendered here), a source without `path`
# (ref-only, OCI), and plugin/kustomize/directory/ref/name options on a chart path or plugin/kustomize/helm/ref/name
# options on a manifest path. An ApplicationSet (generates Applications the gate cannot follow) also fails.
CHART_PATH_SOURCE_KEYS = frozenset({"repoURL", "targetRevision", "path", "helm"})
MANIFEST_PATH_SOURCE_KEYS = frozenset({"repoURL", "targetRevision", "path", "directory"})
UNRENDERED_KINDS = frozenset({"ApplicationSet"})


def application_sources(app: dict, label: str) -> list[dict]:
    """The sources of one Application in a form the digest lock renders; any other form fails closed."""
    spec = app.get("spec")
    if not isinstance(spec, dict):
        raise ValueError(f"{label}: Application without a spec mapping")
    if "sourceHydrator" in spec:
        raise ValueError(f"{label}: spec.sourceHydrator is not rendered by the digest lock (ArgoCD would deploy "
                         "hydrated manifests the gate never sees) — use spec.source or spec.sources")
    if ("source" in spec) == ("sources" in spec):
        raise ValueError(f"{label}: an Application must set exactly one of spec.source and spec.sources")
    sources = [spec["source"]] if "source" in spec else spec["sources"]
    if not isinstance(sources, list) or not sources or not all(isinstance(s, dict) for s in sources):
        raise ValueError(f"{label}: spec.source/spec.sources must be one or more source mappings")
    for src in sources:
        if "chart" in src:
            raise ValueError(f"{label}: remote Helm chart source {src.get('chart')!r} is not rendered by the digest "
                             "lock — vendor it under gitops/charts or teach the gate to render it")
        path = src.get("path")
        if not isinstance(path, str) or not path:
            raise ValueError(f"{label}: source without a path (ref-only, OCI or plugin) is not rendered by the digest "
                             f"lock: {sorted(src)}")
        allowed = CHART_PATH_SOURCE_KEYS if CHART_SOURCE.fullmatch(path) else MANIFEST_PATH_SOURCE_KEYS
        if set(src) - allowed:
            raise ValueError(f"{label}: unsupported source option(s) {sorted(set(src) - allowed)} for {path} — the "
                             "digest lock does not render them")
    return sources


def reject_unrendered_kinds(docs: list[dict], where: str) -> None:
    for doc in docs:
        if doc.get("kind") in UNRENDERED_KINDS:
            raise ValueError(f"{where}: {doc.get('kind')} {(doc.get('metadata') or {}).get('name')!r} generates "
                             "Applications the digest lock cannot follow — use plain Applications")


def root_entries(root: Path = REPO_ROOT) -> list[Path]:
    entries: set[Path] = set()
    for directory in ROOT_ENTRY_SCRIPTS:
        for script in sorted((root / directory).rglob("*.sh")):
            for match in ROOT_ENTRY.finditer(script.read_text(encoding="utf-8")):
                path = root / match.group("path")
                if not path.exists():
                    raise ValueError(f"{script.relative_to(root)}: root entry {match.group('path')} does not exist")
                entries.add(path)
    if len(entries) < MIN_ROOT_ENTRIES:
        raise RuntimeError(f"found {len(entries)} app-of-apps root entries in the bootstrap scripts, expected at least "
                           f"{MIN_ROOT_ENTRIES} — digest lock coverage silently vanished")
    return sorted(entries)


def kustomize(path: Path) -> list[dict]:
    result = subprocess.run(["kubectl", "kustomize", str(path)], capture_output=True, text=True,
                            env={**os.environ, "KUBECONFIG": os.devnull})
    if result.returncode != 0:
        raise RuntimeError(f"kubectl kustomize {path} failed: {result.stderr.strip()}")
    return [d for d in yaml.safe_load_all(result.stdout) if isinstance(d, dict)]


def root_applications(entry: Path) -> list[dict]:
    """The Applications the bootstrap applies for one root entry (01-argocd-bootstrap.sh)."""
    if entry.is_dir():
        rendered = kustomize(entry)
        reject_unrendered_kinds(rendered, str(entry))
        docs = [d for d in rendered if d.get("kind") == "Application"
                and ((d.get("metadata") or {}).get("labels") or {}).get("beluga.internal/app-role") == "root"]
        if len(docs) != 1:
            raise ValueError(f"{entry}: expected exactly one root-labeled Application, found {len(docs)}")
        return docs
    docs = [d for d in yaml.safe_load_all(entry.read_text(encoding="utf-8")) if isinstance(d, dict)]
    reject_unrendered_kinds(docs, str(entry))
    apps = [d for d in docs if d.get("kind") == "Application"]
    if not apps:
        raise ValueError(f"{entry}: root entry holds no Application")
    return apps


def expand_braces(pattern: str) -> list[str]:
    match = re.search(r"\{([^{}]*)\}", pattern)
    if not match:
        return [pattern]
    return [expanded for option in match.group(1).split(",")
            for expanded in expand_braces(pattern[:match.start()] + option + pattern[match.end():])]


def glob_match(pattern: str, rel: str) -> bool:
    import fnmatch
    return any(fnmatch.fnmatchcase(rel, p) for p in expand_braces(pattern))


def kustomize_read_files(directory: Path, seen: set[Path] | None = None) -> set[Path]:
    """Files a kustomization reads as resources (recursively through directory resources)."""
    seen = seen if seen is not None else set()
    directory = directory.resolve()
    if directory in seen:
        return set()
    seen.add(directory)
    names = [directory / n for n in KUSTOMIZATION_NAMES if (directory / n).is_file()]
    if not names:
        raise ValueError(f"{directory}: kustomize resource directory without a kustomization")
    read = {names[0]}
    doc = yaml.safe_load(names[0].read_text(encoding="utf-8")) or {}
    for res in doc.get("resources") or []:
        path = (directory / str(res)).resolve()
        if path.is_dir():
            read |= kustomize_read_files(path, seen)
        elif path.is_file():
            read.add(path)
    return read


def directory_files(directory: Path, src_dir: dict) -> tuple[set[Path], set[Path]]:
    """(read, excluded) manifest files of an ArgoCD directory source."""
    unknown = set(src_dir) - DIRECTORY_KEYS
    if unknown:
        raise ValueError(f"{directory}: unsupported directory option(s) {sorted(unknown)}")
    recurse = bool(src_dir.get("recurse"))
    include, exclude = str(src_dir.get("include") or ""), str(src_dir.get("exclude") or "")
    read, excluded = set(), set()
    candidates = directory.rglob("*") if recurse else directory.glob("*")
    for path in sorted(candidates):
        if not path.is_file() or path.suffix not in MANIFEST_SUFFIXES:
            continue
        rel = str(path.relative_to(directory))
        if (include and not glob_match(include, rel)) or (exclude and glob_match(exclude, rel)):
            excluded.add(path.resolve())
        elif path.suffix == ".jsonnet":
            raise ValueError(f"{path}: a directory source would evaluate this Jsonnet file; the digest lock does not "
                             "evaluate Jsonnet — exclude it or convert it to YAML")
        else:
            read.add(path.resolve())
    return read, excluded


def load_manifests(paths: set[Path]) -> list[dict]:
    docs = []
    for path in sorted(paths):
        loaded = yaml.safe_load_all(path.read_text(encoding="utf-8"))
        for doc in loaded:
            if isinstance(doc, list):
                docs.extend(d for d in doc if isinstance(d, dict))
            elif isinstance(doc, dict):
                docs.append(doc)
    return docs


def allowed_overlays(root: Path, chart: str) -> set[Path]:
    values = {p.resolve() for p in (root / "gitops" / "values").rglob("*") if p.suffix in (".yaml", ".yml")}
    own = {p.resolve() for p in (root / "gitops" / "charts" / chart).glob("values*.y*ml")}
    return values | own


def application_render_args(app: dict, label: str, root: Path, tmp: Path) -> list[tuple[str, str, list[str], set[Path]]]:
    """(label, chart, helm args, value files used) for each in-repo chart source of one Application. Fails closed on
    a missing values file, a values file outside the overlay set or an unsupported helm option."""
    sources = application_sources(app, label)
    out = []
    for index, src in enumerate(sources):
        match = CHART_SOURCE.fullmatch(str(src.get("path") or ""))
        if not match:
            continue  # remote chart (Helm pins are checked above) or a directory of manifests
        chart = match.group("chart")
        chart_dir = root / "gitops" / "charts" / chart
        helm = src.get("helm") or {}
        unknown = set(helm) - HELM_KEYS
        if unknown:
            raise ValueError(f"{label}: unsupported helm option(s) {sorted(unknown)} — teach the digest lock to render them")
        args, used = [], set()
        overlays = allowed_overlays(root, chart)
        for vf in helm.get("valueFiles") or []:
            path = (chart_dir / str(vf)).resolve()
            if not path.is_file():
                raise ValueError(f"{label}: valueFiles entry {vf!r} is not a file in the repository")
            if path not in overlays:
                raise ValueError(f"{label}: valueFiles entry {vf!r} is outside the overlay set (gitops/values/**, "
                                 f"gitops/charts/{chart}/values*.yaml)")
            args += ["-f", str(path)]
            used.add(path)
        for key in ("values", "valuesObject"):
            if key in helm:
                inline = tmp / f"{re.sub(r'[^A-Za-z0-9._-]', '_', label)}-{index}-{key}.yaml"
                body = helm[key] if isinstance(helm[key], str) else yaml.safe_dump(helm[key])
                inline.write_text(body, encoding="utf-8")
                args += ["-f", str(inline)]
        for param in helm.get("parameters") or []:
            flag = "--set-string" if param.get("forceString") else "--set"
            args += [flag, f"{param['name']}={param['value']}"]
        out.append((f"{label}/{chart}", chart, args, used))
    return out


def discover_applications(root: Path = REPO_ROOT) -> tuple[list[tuple[str, dict]], list[dict]]:
    """(label, Application) for every Application the roots deploy, and the other documents their directory or
    Kustomize sources deploy. Also enforces the read-or-excluded rule on every directory read."""
    apps: list[tuple[str, dict]] = []
    others: list[dict] = []
    read: dict[Path, set[Path]] = {}
    excluded: dict[Path, set[Path]] = {}
    seen: set[tuple[str, str]] = set()  # per root entry: stops a self-managing root (it lists itself) from looping
    queue = [(f"root:{entry.relative_to(root)}", app) for entry in root_entries(root) for app in root_applications(entry)]
    while queue:
        label, app = queue.pop(0)
        key = (label.split(">", 1)[0], yaml.safe_dump(app, sort_keys=True))
        if key in seen:
            continue
        seen.add(key)
        name = (app.get("metadata") or {}).get("name")
        apps.append((f"{label}>{name}", app))
        for src in application_sources(app, f"{label}>{name}"):
            path = src["path"]
            if not REPO_URL.fullmatch(str(src.get("repoURL") or "")):
                raise ValueError(f"{label}>{name}: path source {path!r} in another repository {src.get('repoURL')!r}")
            if src.get("targetRevision") != SELF_REVISION:
                raise ValueError(f"{label}>{name}: path source {path!r} has targetRevision "
                                 f"{src.get('targetRevision')!r}; this repository's sources must track "
                                 f"{SELF_REVISION} (the digest lock renders the checked-out tree only)")
            if CHART_SOURCE.fullmatch(path):
                continue  # rendered by application_render_args
            directory = (root / path).resolve()
            if not directory.is_dir() or not directory.is_relative_to(root.resolve()):
                raise ValueError(f"{label}>{name}: source path {path!r} is not a directory in the repository")
            has_kustomization = any((directory / n).is_file() for n in KUSTOMIZATION_NAMES)
            if "directory" in src or not has_kustomization:
                files, skipped = directory_files(directory, src.get("directory") or {})
                docs = load_manifests(files)
                excluded.setdefault(directory, set()).update(skipped)
            else:
                files = kustomize_read_files(directory)
                docs = kustomize(directory)
            read.setdefault(directory, set()).update(files)
            reject_unrendered_kinds(docs, f"{label}>{name}:{path}")
            for doc in docs:
                if doc.get("kind") == "Application":
                    queue.append((f"{label}>{name}:{path}", doc))
                else:
                    others.append(doc)
    for directory, files in sorted(read.items()):
        for path in sorted(directory.rglob("*")):
            if path.is_file() and path.suffix in MANIFEST_SUFFIXES:
                p = path.resolve()
                if p not in files and p not in excluded.get(directory, set()):
                    raise ValueError(f"{path.relative_to(root.resolve())}: manifest under an Application source "
                                     f"directory that no source reads and none excludes — reference or exclude it")
    return apps, others


def application_refs(imm, root: Path = REPO_ROOT) -> tuple[set[str], int]:
    """Images of every chart render the deployed Applications produce with their own values layering, plus images
    in other documents their sources deploy. Every values overlay must be loaded by at least one Application."""
    refs: set[str] = set()
    used: set[Path] = set()
    renders = 0
    cache: dict[tuple, list[str]] = {}
    apps, others = discover_applications(root)
    for doc in others:
        refs.update(imm.extract_images_from_yaml(yaml.safe_dump(doc)))
    with tempfile.TemporaryDirectory(prefix="digest-lock-apps-") as tmp:
        for label, app in apps:
            for name, chart, args, files in application_render_args(app, label, root, Path(tmp)):
                key = (chart, tuple(args))
                if key not in cache:
                    result = subprocess.run(["helm", "template", chart, str(root / "gitops" / "charts" / chart), *args],
                                            capture_output=True, text=True, check=True,
                                            env={**os.environ, "KUBECONFIG": os.devnull})
                    cache[key] = imm.extract_images_from_yaml(result.stdout)
                if not cache[key]:
                    raise RuntimeError(f"{name}: rendered zero images — coverage silently vanished")
                refs.update(cache[key])
                used |= files
                renders += 1
    if renders < MIN_APPLICATION_RENDERS:
        raise RuntimeError(f"only {renders} Application chart render(s), expected at least {MIN_APPLICATION_RENDERS}")
    overlays = {p.resolve() for p in (root / "gitops" / "values").rglob("*") if p.suffix in (".yaml", ".yml")}
    overlays |= {p.resolve() for p in (root / "gitops" / "charts").glob("*/values*.y*ml") if p.name != "values.yaml"}
    for path in sorted(overlays - used):
        raise ValueError(f"values file {path.relative_to(root.resolve())} is not used by any Application, so the "
                         "digest lock does not render it — reference it from an Application or delete it")
    return refs, renders


def collect_refs(imm, root: Path = REPO_ROOT) -> set[str]:
    refs: set[str] = set()
    for _label, chart, overrides in imm.RENDER_COMBOS:
        found = imm.extract_images_from_yaml(imm.render(chart, overrides))
        if not found:
            raise RuntimeError(f"{chart}: rendered zero images — coverage silently vanished")
        refs.update(found)
    app_refs, renders = application_refs(imm, root)
    print(f"Digest lock: {renders} Application chart render(s) with their own valueFiles (D-UPS-15)")
    refs.update(app_refs)
    for path in imm.plain_manifest_paths():
        refs.update(imm.extract_images_from_yaml(path.read_text(encoding="utf-8")))
    for py in imm.dag_paths():
        for f in imm.scan_dag_images(py):
            if f.kind == "ref":
                refs.add(f.value)
            elif f.value not in imm.KNOWN_UNVERIFIABLE_BASELINE:
                raise RuntimeError(f"unverifiable DAG image reference {f.value}")
    return refs


# ------------------------------------------------------------------ self-test
def self_test(imm) -> int:
    def expect(cond: bool, msg: str) -> None:
        if not cond:
            raise ValueError(f"self-test failed: {msg}")

    cnpg_refs = set(imm.extract_images_from_yaml("spec:\n  imageName: postgres:16\n"))
    expect(cnpg_refs == {"postgres:16"}, "CNPG imageName must be scanned")
    expect(any("new unpinned" in e for e in evaluate_images(cnpg_refs, {}, 0, imm)),
           "tag-only CNPG imageName must fail pin enforcement")
    malformed = "repo/app:latest@sha256:notreal"
    expect(any("malformed digest" in e for e in evaluate_images({malformed}, {}, 0, imm)),
           "malformed digest must fail pin enforcement")
    expect(any("malformed digest" in e for e in evaluate_images(
        {malformed}, {"repo/app": "must never exempt malformed digest"}, 1, imm)),
        "malformed digest must fail even if its repository is baselined")

    pinned = 'helm upgrade --install x repo/chart \\\n  --namespace ns \\\n  --version 1.2.3 \\\n  --set a=b\n'
    expect(check_shell_helm("t.sh", pinned) == (1, []), "pinned chart should pass")
    for label, script in {
        "missing version": 'helm upgrade --install x repo/chart --namespace ns\n',
        "latest": 'helm install x repo/chart --version latest\n',
        "range": 'helm install x repo/chart --version "^1.2.0"\n',
        "wildcard": 'helm install x repo/chart --version 1.*\n',
        "variable": 'helm install x repo/chart --version "${V}"\n',
        "oci unpinned": 'helm install x oci://ghcr.io/o/chart\n',
        "https URL unpinned": 'helm install x https://example.com/chart-1.2.3.tgz\n',
        "http URL unpinned": 'helm upgrade --install x http://example.com/chart.tgz\n',
        "devel": 'helm install x repo/chart --version 1.2.3 --devel\n',
    }.items():
        expect(check_shell_helm("t.sh", script)[1], f"helm {label} must fail")
    expect(check_shell_helm("t.sh", 'helm install x repo/chart --version=1.2.3\n') == (1, []), "--version= exact should pass")
    expect(check_shell_helm("t.sh", 'helm install x repo/chart --version=latest\n')[1], "--version=latest must fail")
    expect(check_shell_helm("t.sh", "helm install x repo/chart --version '1.2.3\n")[1], "unparsable line must fail closed")
    expect(check_shell_helm("t.sh", 'helm install x "$CHART" --version 1.2.3\n')[1], "variable chart must fail")
    expect(check_shell_helm("t.sh", 'helm install x "${REPO}/c" --version 1.2.3\n')[1], "non-ROOT variable path must fail")
    expect(check_shell_helm("t.sh", 'helm pull repo/chart\n')[1], "helm pull unpinned must fail")
    expect(check_shell_helm("t.sh", 'helm template x ./local -f values/a.yaml\n') == (0, []), "local chart ignored")
    expect(check_shell_helm("t.sh", 'helm upgrade --install x "${FETCH_DIR}/chart-1.2.3.tgz" -n ns\n') == (1, []),
           "verified archive counts as a pinned ref")
    expect(check_shell_helm("t.sh", 'helm upgrade --install x "${FETCH_DIR}/chart.tgz" -n ns\n')[0] == 0,
           "archive without an exact version in its name is not counted")
    expect(check_shell_helm("t.sh", 'helm template x "${ROOT}/charts/y" -f values/a.yaml\n') == (0, []), "var path ignored")
    # D-UPS-25: helm value overrides of image fields
    helm_up = "helm upgrade --install x repo/c --version 1.2.3 "
    for label, tail in (("tag-only --set", "--set image.tag=v2"), ("digest-only --set", "--set image.digest=sha256:" + "1" * 64),
                        ("post-renderer", "--post-renderer ./p.sh"), ("stdin values", "-f -"),
                        ("unresolved array", '"${EXTRA[@]}"'), ("--set-file image", "--set-file image=i.txt")):
        expect(helm_value_overrides("t.sh", 1, helm_up + tail)[1], f"helm {label} must fail closed (D-UPS-25)")
    expect(helm_value_overrides("t.sh", 1, helm_up + "--set webhook.create=false --set image.pullPolicy=Always") == ([], []),
           "helm non-image --set should pass (D-UPS-25)")
    pinned_ref = "busybox:1.36@sha256:" + "7" * 64
    expect(helm_value_overrides("t.sh", 1, helm_up + f"--set image={pinned_ref}") == ([(1, "helm --set image", pinned_ref)], []),
           "helm pinned --set should be a checked reference (D-UPS-25)")
    for label, line in (("escaped image key", helm_up + "--set 'controller.ima\\ge=evil:1'"),
                        ("bash -o pipefail -c", f"bash -o pipefail -c '{helm_up}--set image.tag=v2'"),
                        ("helm in $( )", f'x="$({helm_up}--set image.tag=v2)"'),
                        ("here-string", f"bash <<< '{helm_up}--set image.tag=v2'"),
                        ("string piped to bash", f"echo '{helm_up}--set image.tag=v2' | bash")):
        expect(helm_value_overrides("t.sh", 1, line)[1], f"helm {label} must fail closed (D-UPS-25 re-review N1/N2)")
    for label, line in (("glued -f in a piped string", f"echo '{helm_up}-f/tmp/v.yaml' | bash"),
                        ("-if bundle in a piped string", f"echo '{helm_up}-if v.yaml' | bash"),
                        ("--reset-then-reuse-values in a piped string", f"echo '{helm_up}--reset-then-reuse-values' | bash"),
                        ("--post-renderer-args in a piped string", f"echo '{helm_up}--post-renderer-args x' | bash"),
                        ("$HELM command word", "$HELM upgrade x repo/c --set image.tag=v2"),
                        ("${HELM:-helm} command word", '"${HELM:-helm}" template x c -f v.yaml')):
        expect(helm_value_overrides("t.sh", 1, line)[1], f"helm {label} must fail closed (D-UPS-25 follow-up)")
    for label, line in (("$(which helm) command word", "$(which helm) upgrade x c --set image.tag=v2"),
                        ("backtick which helm command word", "`which helm` upgrade x c --set image.tag=v2"),
                        ("$HELM then ${SETS}", "$HELM upgrade x c ${SETS}"),
                        ("$HELM -n ns before the subcommand", "$HELM -n ns upgrade x c --set image.tag=v2")):
        expect(helm_value_overrides("t.sh", 1, line)[1], f"helm {label} must fail closed (D-UPS-25 follow-up)")
    for label, line in (("backtick word after the chart", "helm upgrade x c `printf -- '--%s image.tag=v2' set`"),
                        ("$(which helm) then a backtick word", "$(which helm) upgrade x c `printf -- '--%s image.tag=v2' set`"),
                        ("$1 command word", '"$1" upgrade x c --set image.tag=v2'),
                        ("${1} command word", "${1} upgrade x c --set image.tag=v2")):
        expect(helm_value_overrides("t.sh", 1, line)[1], f"helm {label} must fail closed (D-UPS-25 follow-up)")
    expect(helm_value_overrides("t.sh", 1, "helm upgrade `echo x` c --wait") == ([], []),
           "a backtick release with a chart and no third positional should pass (D-UPS-25 follow-up)")
    expect(helm_value_overrides("t.sh", 1, "$(which helm) --debug upgrade --install x repo/c -n ns --wait") == ([], []),
           "a substituted helm with global flags and no overrides should pass (D-UPS-25 follow-up)")
    expect(helm_value_overrides("t.sh", 1, f"echo '{helm_up}--force -n ns' | bash") == ([], []),
           "--force and -n in a piped helm string should pass (D-UPS-25 follow-up)")
    expect(helm_value_overrides("t.sh", 1, 'echo "helm value overrides (--set, -f) are checked"') == ([], []),
           "a message that only mentions helm and flags should pass (D-UPS-25)")

    app = lambda rev: {"kind": "Application", "spec": {"source": {"chart": "c", "repoURL": "https://r", "targetRevision": rev}}}
    expect(check_application("a.yaml", app("1.2.3"))[1] == [], "pinned Application chart should pass")
    for rev in ("", "HEAD", "*", "1.x", ">=1.0.0", "latest"):
        expect(check_application("a.yaml", app(rev))[1], f"Application targetRevision '{rev}' must fail")
    git_src = {"kind": "Application", "spec": {"source": {"path": "p", "targetRevision": "HEAD"}}}
    expect(check_application("a.yaml", git_src) == (0, []), "self-repo path source exempt")
    expect(check_chart_yaml("C.yaml", {"dependencies": [{"name": "d", "version": "~1.2.0"}]})[1], "dep range must fail")
    expect(check_chart_yaml("C.yaml", {"dependencies": [{"name": "d", "version": "1.2.0"}]})[1] == [], "dep exact ok")

    with tempfile.TemporaryDirectory(prefix="pin-selftest-") as tmp:
        t = Path(tmp)
        (t / "scripts").mkdir()
        (t / "scripts" / "ok.sh").write_text("helm install x repo/chart --version 1.2.3\n")
        nested = t / "gitops" / "apps" / "deep" / "er"
        nested.mkdir(parents=True)
        (nested / "bad.yml").write_text("kind: Application\nspec:\n  source:\n    chart: c\n    targetRevision: '*'\n")
        sub = t / "gitops" / "charts" / "a" / "charts" / "b"
        sub.mkdir(parents=True)
        (sub / "Chart.yaml").write_text("dependencies:\n- name: d\n  version: '^1.0.0'\n")
        errs = scan_charts(t, (1, 1, 1))
        expect(any("bad.yml" in e for e in errs), "nested .yml Application must be scanned")
        expect(any("Chart.yaml" in e for e in errs), "nested Chart.yaml must be scanned")
        expect(any("coverage silently vanished" in e for e in scan_charts(t, (2, 1, 1))), "min count above found must fail")
        good = t / "baseline.yaml"
        good.write_text("images:\n- repository: a/b\n  reason: why\n")
        expect(load_baseline(good) == {"a/b": "why"}, "baseline loads")
        good.write_text("images: []\n")
        expect(load_baseline(good) == {}, "empty baseline loads")
        for label, body in {"no reason": "images:\n- repository: a/b\n", "dup": "images:\n- {repository: a, reason: r}\n- {repository: a, reason: r}\n",
                            "not list": "images: x\n"}.items():
            good.write_text(body)
            try:
                load_baseline(good)
            except ValueError:
                continue
            raise ValueError(f"self-test failed: baseline {label} must be rejected")
    expect(check_base_growth({"a"}, 1, {"a"}, 1) == [], "unchanged vs base ok")
    expect(check_base_growth({"a", "b"}, 2, {"a"}, 1) == [], "shrink vs base ok")
    expect(check_base_growth({"a"}, 1, {"a", "n"}, 1), "new entry vs base must fail")
    expect(check_base_growth({"a"}, 1, {"a"}, 2), "ceiling growth vs base must fail")
    expect(check_base_growth(None, None, {"a"}, 9) == [], "no base: skipped")

    pin, other = "x:1@sha256:" + "a" * 64, "x:1@sha256:" + "b" * 64
    record = {"D": {("x", "1"): {"sha256:" + "a" * 64}}}

    def base_errors(text: str, records=record) -> list[str]:
        bases, errs = dockerfile_bases("D", text)
        return errs + evaluate_base_lock({"D": bases}, records)
    expect(base_errors(f"FROM {pin} AS Build\nFROM build\nCOPY --from=build /a /b\nCOPY --from=0 /a /b\n") == [],
           "recorded base, named stage (case-insensitive) and stage index pass")
    expect(base_errors(f"FROM scratch\nFROM {pin}\n") == [], "scratch is internal")
    expect(base_errors(f"ARG BASE={pin}\nFROM ${{BASE}}\n") == [], "ARG default resolving to the recorded pin passes")
    expect(base_errors(f"FROM {pin} AS b\nARG X=b\nFROM {pin}\n") == [], "stage ARG after FROM is ignored")
    for label, text in {
        "different digest": f"FROM {other}\n",
        "tag-only": "FROM x:1\n",
        "untagged": "FROM x\n",
        "digest-only": "FROM x@sha256:" + "a" * 64 + "\n",
        "malformed digest": "FROM x:1@sha256:bad\n",
        "unrecorded repository": "FROM y:1@sha256:" + "a" * 64 + "\n",
        "ARG without default": "ARG BASE\nFROM $BASE\n",
        "ARG default not recorded": f"ARG BASE={other}\nFROM ${{BASE}}\n",
        "ARG default with a nested variable": "ARG A=x\nARG BASE=$A:1\nFROM $BASE\n",
        "ARG declared after the first FROM": f"FROM {pin}\nARG BASE={pin}\nFROM $BASE\n",
        "other expansion form": f"ARG BASE={pin}\nFROM ${{BASE:-{pin}}}\n",
        "undeclared variable": "FROM ${BASE}\n",
        "COPY --from image": f"FROM {pin}\nCOPY --from={other} /a /b\n",
        "COPY --from variable": f"FROM {pin}\nCOPY --from=$X /a /b\n",
        "RUN --mount from image": f"FROM {pin}\nRUN --mount=type=bind,from=busybox:1.36,target=/b true\n",
        "stage referenced before it exists": f"FROM later\nFROM {pin} AS later\n",
        "unknown FROM flag": f"FROM --foo=1 {pin}\n",
        "unparsable FROM": f"FROM {pin} build\n",
        "escape directive": f"# escape=`\nFROM {pin}\n",
        "continuation joins the base": "FROM x:\\\n1\n",
    }.items():
        expect(base_errors(text), f"Dockerfile base lock: {label} must fail")
    expect(any("stale" in e for e in base_errors("FROM scratch\n")), "an unused record must fail as stale")
    expect(any("stale" in e for e in evaluate_base_lock({}, record)), "a record for a missing Dockerfile must fail")
    expect(any("exactly one" in e for e in base_errors(
        f"FROM {pin}\n", {"D": {("x", "1"): {"sha256:" + "a" * 64, "sha256:" + "b" * 64}}})), "ambiguous record fails")
    loaded, errs = load_base_pins(f"| A | 1 | `img:1@sha256:{'c' * 64}` | MIT | `d/Dockerfile FROM {pin}` |\n"
                                  f"text `e/Dockerfile FROM {pin}` outside a table\n")
    expect(loaded == {"d/Dockerfile": record["D"]} and not errs, f"base records come from table rows only: {loaded}")
    expect(load_base_pins("| A | `d/Dockerfile FROM x:1` |\n")[1], "a tag-only base record is malformed")
    expect(load_versions_pins(f"| A | `x:2@sha256:{'c' * 64}` | `d/Dockerfile FROM {pin}` |\n")
           == {("x", "2"): {"sha256:" + "c" * 64}}, "the deployed-image lock does not read base records")
    with tempfile.TemporaryDirectory(prefix="docker-pin-selftest-") as tmp:
        root = Path(tmp)
        path = root / "anywhere/sub/app.Dockerfile"
        path.parent.mkdir(parents=True)
        path.write_text("FROM flink:1.20.0\n")
        (root / "node_modules/x").mkdir(parents=True)
        (root / "node_modules/x/Dockerfile").write_text("FROM y:1\n")
        rel = "anywhere/sub/app.Dockerfile"
        expect(any(rel in e and "must be a literal" in e for e in scan_dockerfiles(root, "", (1, 1))),
               "a Dockerfile anywhere in the repository is covered")
        expect(not any("node_modules" in e for e in scan_dockerfiles(root, "", (1, 1))), "node_modules is skipped")
        path.write_text(f"FROM {pin}\n")
        expect(scan_dockerfiles(root, f"| A | `{rel} FROM {pin}` |\n", (1, 1)) == [], "recorded base passes")
        expect(any("coverage silently vanished" in e
                   for e in scan_dockerfiles(root, f"| A | `{rel} FROM {pin}` |\n", (2, 1))), "minimum count fails")

    # D-UPS-17 bootstrap image lock
    bpin, bother = "x:1@sha256:" + "a" * 64, "x:1@sha256:" + "b" * 64
    brec = {"s.sh": {("x", "1"): {"sha256:" + "a" * 64}}}

    def boot_errors(text: str, records=brec, deployed=None, rel="s.sh") -> list[str]:
        scanner = yaml_image_refs if is_bootstrap_yaml(Path(rel).name) else shell_image_refs
        refs, errs = scanner(rel, text)
        return errs + evaluate_bootstrap_lock({rel: refs} if refs else {}, records, deployed or {})
    for label, text in {
        "--image=": f"kubectl run p --image={bpin} --restart=Never\n",
        "--image space quoted": f"kubectl run p \\\n  --image \"{bpin}\" -- true\n",
        "IMAGE literal used by ctr": f'IMAGE="{bpin}"\nctr run "${{IMAGE}}" c\n',
        "kubectl patch JSON value recorded": "kubectl patch deploy d --type=json -p '[{\"op\":\"replace\",\"path\":"
                                             f"\"/spec/template/spec/containers/0/image\",\"value\":\"{bpin}\"}}]'\n",
        "IMAGE literal used by --image": f"PROBE_IMAGE='{bpin}'\nkubectl run p --image=\"${{PROBE_IMAGE}}\"\n",
        "heredoc image:": f"cat <<EOF | kubectl apply -f -\n    - image: {bpin}\nEOF\n",
        "ctr pull of the IMAGE variable": f'IMAGE={bpin}\ndie "pull it (k3s ctr -n k8s.io images pull ${{IMAGE}})"\n',
        "docker run literal": f"docker run --rm {bpin} true\n",
        "kubectl set image recorded": f"kubectl -n ns set image deployment/d c={bpin}\n",
        "kustomize edit set image recorded": f"kustomize edit set image x={bpin}\n",
    }.items():
        expect(boot_errors(text) == [], f"bootstrap image lock: {label} with the recorded pin passes")
    for label, text in {
        "tag-only --image": "kubectl run p --image=x:1 --restart=Never\n",
        "different digest": f"kubectl run p --image={bother}\n",
        "untagged": "kubectl run p --image=x\n",
        "digest-only": "kubectl run p --image=x@sha256:" + "a" * 64 + "\n",
        "unrecorded repository": "kubectl run p --image=y:1@sha256:" + "a" * 64 + "\n",
        "tag-only IMAGE default": 'IMAGE="${OVERRIDE:-x:1}"\n',
        "IMAGE environment override (D-UPS-20)": f'IMAGE="${{OVERRIDE_IMAGE:-{bpin}}}"\nctr run "${{IMAGE}}" c\n',
        "IMAGE assigned in an if (D-UPS-20)": f'if x; then\n  IMAGE="{bpin}"\nfi\nctr run "${{IMAGE}}" c\n',
        "IMAGE used before its assignment (D-UPS-20)": f'ctr run "${{IMAGE}}" c\nIMAGE="{bpin}"\n',
        "kubectl patch JSON value tag-only (D-UPS-20)": "kubectl patch deploy d --type=json -p '[{\"op\":\"replace\","
                                                        "\"path\":\"/spec/containers/0/image\",\"value\":\"x:1\"}]'\n",
        "kubectl patch from a file (D-UPS-20)": "kubectl patch deploy d --patch-file p.yaml\n",
        "kubectl patch ConfigMap image data (D-UPS-20)": "kubectl patch cm c -p '{\"data\":{\"X_IMAGE\":\"x:1\"}}'\n",
        "IMAGE from a command": 'IMAGE="$(get_image)"\n',
        "IMAGE from another variable": 'IMAGE="${OTHER}"\n',
        "--image of an unchecked variable": 'kubectl run p --image="${img}"\n',
        "--image of an expression": f'PROBE_IMAGE={bpin}\nkubectl run p --image="${{PROBE_IMAGE}}-x"\n',
        "heredoc tag-only": "cat <<EOF\n  image: x:1\nEOF\n",
        "JSON override": 'kubectl run p --overrides=\'{"spec":{"containers":[{"name":"p","image":"x:1"}]}}\'\n',
        "continuation": "kubectl run p \\\n  --image=x:1\n",
        "docker run tag-only": "docker run --rm x:1 true\n",
        "ctr pull tag-only": "k3s ctr -n k8s.io images pull docker.io/library/x:1\n",
        "runtime without an image": "docker run --rm \"$NAME\"\n",
        "runtime with an unchecked variable": "nerdctl pull \"${OTHER_IMAGE}\"\n",
        "kubectl set image tag-only": "kubectl -n ns set image deployment/d c=x:1\n",
        "kubectl set image second pair": f"kubectl set image deploy/d a={bpin} b=x:1\n",
        "kubectl set image wildcard": "kubectl set image deploy/d '*=x:1'\n",
        "kubectl set image without a pair": "kubectl set image deploy/d \"$PAIRS\"\n",
        "kustomize edit set image tag-only": "kustomize edit set image x=x:2\n",
    }.items():
        expect([e for e in boot_errors(text) if "stale" not in e], f"bootstrap image lock: {label} must fail")
    expect(boot_errors("# kubectl run p --image=x:1\n  # image: x:1\n", {}) == [], "a comment line is not an image reference")
    expect(any("stale" in e for e in boot_errors("echo hi\n")), "an unused bootstrap image record is stale")
    expect(any("deployed VERSIONS.md pin" in e for e in boot_errors(
        f"kubectl run p --image=docker.io/library/{bpin}\n", {"s.sh": {("docker.io/library/x", "1"): {"sha256:" + "a" * 64}}},
        {("x", "1"): {"sha256:" + "c" * 64}})), "a bootstrap digest other than the deployed pin fails")
    expect(boot_errors(f"kubectl run p --image=docker.io/{bpin}\n", {"s.sh": {("docker.io/x", "1"): {"sha256:" + "a" * 64}}},
                       {("x", "1"): {"sha256:" + "a" * 64}}) == [], "docker.io/ is normalised for the deployed pin")
    secret = base64.b64encode(bpin.encode()).decode()
    yrec = {"o.yaml": brec["s.sh"]}
    expect(boot_errors(f"kind: Secret\ndata:\n  SIDECAR_IMAGE: |\n    {secret[:20]}\n    {secret[20:]}\n", yrec, rel="o.yaml")
           == [], "a base64 Secret *IMAGE* value (folded) is decoded and checked")
    for label, text in {
        "Secret tag-only": "kind: Secret\ndata:\n  SIDECAR_IMAGE: " + base64.b64encode(b"x:1").decode() + "\n",
        "Secret not base64": "kind: Secret\ndata:\n  SIDECAR_IMAGE: '!!'\n",
        "ConfigMap tag-only": "kind: ConfigMap\ndata:\n  OPERATOR_IMAGE: x:1\n",
        "env tag-only": "spec:\n  containers:\n  - env:\n    - name: RELATED_IMAGE_X\n      value: x:1\n",
        "container tag-only": "spec:\n  containers:\n  - image: x:1\n",
        "templated": "spec:\n  containers:\n  - image: '{{ .Values.image }}'\n",
        "unparsable": "a: [\n",
    }.items():
        expect([e for e in boot_errors(text, yrec, rel="o.yaml") if "stale" not in e], f"bootstrap image lock (YAML): {label} must fail")
    krec = {"kustomization.yaml": brec["s.sh"]}
    expect(boot_errors("resources: [m.yaml]\nimages:\n- name: x\n  newTag: '1'\n  digest: sha256:" + "a" * 64 + "\n",
                       krec, rel="kustomization.yaml") == [], "a Kustomize images entry resolving to the recorded pin passes")
    for label, text in {
        "images newTag only": "images:\n- name: x\n  newTag: '1'\n",
        "images other digest": "images:\n- name: x\n  newTag: '1'\n  digest: sha256:" + "b" * 64 + "\n",
        "images newName unrecorded": "images:\n- name: x\n  newName: y\n  newTag: '1'\n  digest: sha256:" + "a" * 64 + "\n",
        "images unknown key": "images:\n- name: x\n  newTag: '1'\n  digest: sha256:" + "a" * 64 + "\n  tagSuffix: z\n",
        "replacements": "replacements:\n- source: {kind: ConfigMap}\n",
        "helmCharts": "helmCharts:\n- name: c\n",
        "remote resource": "resources:\n- https://example.invalid/m.yaml\n",
        "inline strategic patch": "patches:\n- patch: |\n    kind: Deployment\n    spec: {template: {spec: {containers: [{name: c, image: 'x:1'}]}}}\n",
        "inline JSON 6902 patch": "patches:\n- patch: |\n    - op: replace\n      path: /spec/template/spec/containers/0/image\n      value: x:1\n",
        "inline legacy patch": "patchesStrategicMerge:\n- |\n  kind: Deployment\n",
    }.items():
        expect([e for e in boot_errors(text, krec, rel="kustomization.yaml") if "stale" not in e],
               f"bootstrap image lock (Kustomization): {label} must fail")
    expect([e for e in boot_errors("images:\n- name: x\n  newTag: '1'\n", krec, rel="Kustomization") if "stale" not in e],
           "an extensionless Kustomization file is read as a kustomization")
    jop = "- op: replace\n  path: /spec/template/spec/containers/0/image\n  value: {}\n"
    expect(boot_errors(jop.format(bpin), yrec, rel="o.yaml") == [], "a JSON 6902 op-list file with the recorded pin passes")
    for label, text in {
        "op-list tag-only": jop.format("x:1"),
        "op-list imageName tag-only": "- op: add\n  path: /spec/imageName\n  value: x:1\n",
        "op-list non-string image": "- op: replace\n  path: /spec/template/spec/containers/0/image\n  value: {a: b}\n",
        "op-list nested container value": "- op: add\n  path: /spec/template/spec/containers/-\n  value: {name: c, image: 'x:1'}\n",
        "JSON op-list": '[{"op": "replace", "path": "/spec/containers/0/image", "value": "x:1"}]',
        "op-list copy (D-UPS-20)": "- op: copy\n  from: /spec/containers/0\n  path: /spec/containers/1\n",
    }.items():
        expect([e for e in boot_errors(text, yrec, rel="o.yaml") if "stale" not in e], f"bootstrap image lock (JSON 6902 file): {label} must fail")
    ppaths: list[str] = []
    yaml_image_refs("d/kustomization.yaml", "patches:\n- path: p.patch\n- path: ../e/q.yaml\npatchesStrategicMerge:\n- s.yaml\n"
                    "patchesJson6902:\n- path: j.json\n  target: {kind: Deployment, name: x}\n", ppaths)
    expect(sorted(ppaths) == ["d/j.json", "d/p.patch", "d/s.yaml", "e/q.yaml"],
           f"kustomization patch files are resolved against the kustomization directory: {ppaths}")
    brecords, berrs = load_image_records(f"| A | `s.sh IMAGE {bpin}` | `d/Dockerfile FROM {bpin}` |\ntext `t.sh IMAGE {bpin}`\n")
    expect(brecords == brec and not berrs, f"bootstrap image records come from table rows only: {brecords}")
    expect(load_image_records("| A | `s.sh IMAGE x:1` |\n")[1], "a tag-only bootstrap image record is malformed")
    expect(load_base_pins(f"| A | `s.sh IMAGE {bpin}` |\n") == ({}, []) and load_versions_pins(
        f"| A | `x:2@sha256:{'c' * 64}` | `s.sh IMAGE {bpin}` |\n") == {("x", "2"): {"sha256:" + "c" * 64}},
        "the base lock and the deployed-image lock do not read bootstrap image records")
    ulock = {"https://u/a.yaml": "1" * 64, "https://u/b.tgz": "2" * 64}
    uinv = {"artifacts": [{"url": "https://u/a.yaml", "sha256": "1" * 64, "images": ["x:1"], "note": "n"},
                          {"url": "https://u/b.tgz", "sha256": "2" * 64, "images": [], "note": "n"}]}
    expect(evaluate_upstream_images(ulock, uinv) == [], "a complete upstream image inventory passes")
    for label, (lk, inv) in {
        "new lock entry": ({**ulock, "https://u/c.yaml": "3" * 64}, uinv),
        "changed sha256": ({**ulock, "https://u/a.yaml": "9" * 64}, uinv),
        "stale entry": ({"https://u/a.yaml": "1" * 64}, uinv),
        "missing images": (ulock, {"artifacts": [{**uinv["artifacts"][0], "images": None}, uinv["artifacts"][1]]}),
        "missing note": (ulock, {"artifacts": [{**uinv["artifacts"][0], "note": ""}, uinv["artifacts"][1]]}),
        "duplicate": (ulock, {"artifacts": uinv["artifacts"] + [uinv["artifacts"][1]]}),
        "not a list": (ulock, {"artifacts": {}}),
    }.items():
        expect(evaluate_upstream_images(lk, inv), f"upstream image inventory: {label} must fail")

    d_ok, d_bad = "sha256:" + "1" * 64, "sha256:" + "2" * 64
    lock = load_versions_pins(f"| X | 1 | `x.io/a:1@{d_ok}` | MIT | n |\n")
    expect(evaluate_digest_lock({f"x.io/a:1@{d_ok}", "x.io/t:1"}, lock, imm) == [], "recorded digest passes")
    expect(any("digest substitution" in e for e in evaluate_digest_lock({f"x.io/a:1@{d_bad}"}, lock, imm)),
           "substituted digest must fail")
    expect(any("not recorded" in e for e in evaluate_digest_lock({f"x.io/a:2@{d_ok}"}, lock, imm)),
           "same digest under another tag must fail")
    expect(any("not recorded" in e for e in evaluate_digest_lock({f"x.io/z:1@{d_ok}"}, lock, imm)),
           "digest of a repository without a VERSIONS.md pin must fail")
    two = load_versions_pins(f"| X | 1 | `x.io/a:1@{d_ok}` | MIT | `x.io/a:1@{d_bad}` |\n")
    expect(any("different digests" in e for e in evaluate_digest_lock({f"x.io/a:1@{d_ok}"}, two, imm)),
           "two recorded digests for one repo:tag must fail")
    expect(load_versions_pins(f"text `x.io/a:1@{d_ok}` outside a table\n| r | `x.io/b:1@{d_ok}` |\n")
           == {("x.io/b", "1"): {d_ok}}, "only table rows are pins")
    try:
        load_versions_pins("| no pins |\n")
    except ValueError:
        pass
    else:
        raise ValueError("self-test failed: a VERSIONS.md without pins must fail closed")

    with tempfile.TemporaryDirectory(prefix="app-args-selftest-") as tmp:
        root = Path(tmp)
        (root / "gitops/charts/c").mkdir(parents=True)
        (root / "gitops/values").mkdir()
        (root / "gitops/values/v.yaml").write_text("a: 1\n")
        app = lambda helm: {"kind": "Application", "spec": {"source": {"path": "gitops/charts/c", "helm": helm}}}
        [(_n, chart, args, used)] = application_render_args(
            app({"valueFiles": ["../../values/v.yaml"], "parameters": [{"name": "x", "value": "1"}],
                 "valuesObject": {"y": 2}}), "t", root, root)
        expect(chart == "c" and args[:2] == ["-f", str((root / "gitops/values/v.yaml").resolve())]
               and "--set" in args and "x=1" in args and len(used) == 1, f"application args: {args}")
        (root / "gitops/charts/c/ci").mkdir()
        (root / "gitops/charts/c/ci/digest.yaml").write_text("a: 2\n")
        for bad in ({"valueFiles": ["../../values/missing.yaml"]}, {"valueFiles": ["../../../../../etc/hosts"]},
                    {"valueFiles": ["ci/digest.yaml"]}, {"fileParameters": []}, {"ignoreMissingValueFiles": True}):
            try:
                application_render_args(app(bad), "t", root, root)
            except ValueError:
                continue
            raise ValueError(f"self-test failed: Application helm {bad} must fail closed")
        chart_src = {"repoURL": "https://r", "targetRevision": "HEAD", "path": "gitops/charts/c"}
        for label, spec in {
            "sourceHydrator": {"sourceHydrator": {"drySource": chart_src, "syncSource": {"path": "p"}}},
            "sourceHydrator beside source": {"source": chart_src, "sourceHydrator": {}},
            "no source": {},
            "source and sources": {"source": chart_src, "sources": [chart_src]},
            "empty sources": {"sources": []},
            "remote chart": {"source": {"chart": "x", "repoURL": "https://r", "targetRevision": "1.0.0"}},
            "ref-only source": {"sources": [chart_src, {"repoURL": "https://r", "targetRevision": "HEAD", "ref": "v"}]},
            "plugin on a chart path": {"source": {**chart_src, "plugin": {"name": "p"}}},
            "kustomize on a chart path": {"source": {**chart_src, "kustomize": {}}},
            "directory on a chart path": {"source": {**chart_src, "directory": {}}},
            "plugin on a manifest path": {"source": {**chart_src, "path": "gitops/apps", "plugin": {}}},
            "helm on a manifest path": {"source": {**chart_src, "path": "gitops/apps", "helm": {}}},
        }.items():
            try:
                application_sources({"kind": "Application", "spec": spec}, "t")
            except ValueError:
                continue
            raise ValueError(f"self-test failed: Application {label} must fail closed")
        expect(application_sources({"spec": {"sources": [chart_src, {**chart_src, "path": "gitops/apps",
                                                                     "directory": {"recurse": True}}]}}, "t"),
               "chart path and manifest directory sources are rendered forms")
        try:
            reject_unrendered_kinds([{"kind": "ApplicationSet", "metadata": {"name": "x"}}], "t")
        except ValueError:
            pass
        else:
            raise ValueError("self-test failed: an ApplicationSet must fail closed")
        apps_dir = root / "apps"
        (apps_dir / "sub").mkdir(parents=True)
        for name in ("a.yaml", "b.yml", "c.json", "skip.yaml", "Kustomization", "sub/d.yaml"):
            (apps_dir / name).write_text("{}\n")
        read, excluded = directory_files(apps_dir, {"exclude": "{skip.yaml,x.yaml}"})
        expect({p.name for p in read} == {"a.yaml", "b.yml", "c.json"} and {p.name for p in excluded} == {"skip.yaml"},
               f"directory source semantics: {read} {excluded}")
        read, _ = directory_files(apps_dir, {"recurse": True, "include": "*.json"})
        expect({p.name for p in read} == {"c.json"}, "include glob limits the directory source")
        expect(len(directory_files(apps_dir, {"recurse": True})[0]) == 5, "recurse reads subdirectories")
        (apps_dir / "x.jsonnet").write_text("{}\n")
        try:
            directory_files(apps_dir, {})
        except ValueError:
            pass
        else:
            raise ValueError("self-test failed: a Jsonnet file a directory source reads must fail closed")
        expect("x.jsonnet" not in {p.name for p in directory_files(apps_dir, {"exclude": "*.jsonnet"})[0]},
               "an excluded Jsonnet file is not read")
        try:
            directory_files(apps_dir, {"jsonnet": {}})
        except ValueError:
            pass
        else:
            raise ValueError("self-test failed: an unsupported directory option must fail closed")

    # D-UPS-18: ONBUILD, build-time overrides, test probe printf placeholders and copied image fields
    for text in (f"FROM {pin}\nONBUILD RUN true\n", f"FROM {pin}\nonbuild COPY --from={other} /a /b\n"):
        expect(any("ONBUILD" in e for e in base_errors(text)), "an ONBUILD instruction must fail")
    collected: dict = {}
    dockerfile_bases("D", f"ARG BASE={pin}\nARG VCS_REF=x\nFROM ${{BASE}} AS b\nFROM b\n", collected)
    expect(collected == {"BASE": pin}, f"only the ARGs a FROM expands are collected: {collected}")
    fargs = {"BASE": {"D": pin}}
    expect(evaluate_build_overrides([("w", "BASE", pin), ("w", "VCS_REF", "${{ github.sha }}"),
                                     ("w", "VCS_REF", None)], fargs) == [],
           "the locked default and unrelated build arguments pass")
    for label, item in {
        "another value": ("w", "BASE", other),
        "a variable": ("w", "BASE", "${BASE_IMAGE}"),
        "an environment pass-through": ("w", "BASE", None),
        "a non-literal name": ("w", "$NAME", "x"),
        "the frontend override": ("w", "BUILDKIT_SYNTAX", "docker/dockerfile:1"),
    }.items():
        expect(evaluate_build_overrides([item], fargs), f"build override lock: {label} must fail")
    expect(evaluate_build_overrides([("w", "BASE", pin)], {"BASE": {"D": pin, "E": other}}),
           "a value that is not the default in every Dockerfile expanding the ARG must fail")
    shell = ("docker build --build-arg BASE=a -f D .\ndocker buildx build --build-arg=BASE=b \\\n  --build-arg \"C=c\" .\n"
             "args+=(--build-arg 'D')\n# docker build --build-arg E=e\n")
    found_args, errs = shell_build_overrides("s.sh", shell)
    expect([(n, v) for _w, n, v in found_args] == [("BASE", "a"), ("BASE", "b"), ("C", "c"), ("D", None)] and not errs,
           f"--build-arg forms are read and comments skipped: {found_args} {errs}")
    for line in ("docker buildx build --build-context base=docker-image://x:1 .\n", "docker buildx bake\n",
                 "docker bake --set '*.args.BASE=x'\n"):
        expect(shell_build_overrides("s.sh", line)[1], f"not followed by the gate, must fail: {line.strip()}")
    workflow = ("jobs:\n  b:\n    steps:\n      - uses: docker/build-push-action@x\n        with:\n"
                "          build-args: |\n            BASE=a\n            VCS_REF=r\n")
    found_args, errs, count = yaml_build_overrides("w.yml", workflow)
    expect(count == 1 and [(n, v) for _w, n, v in found_args] == [("BASE", "a"), ("VCS_REF", "r")] and not errs,
           f"build-push-action build-args are read: {found_args} {errs} {count}")
    compose = ("services:\n  a:\n    build:\n      context: .\n      args:\n        BASE: a\n        ENV_ONLY:\n"
               "  b:\n    build:\n      context: .\n      args: [BASE=b, ENV_ONLY]\n  c:\n    build: ./c\n")
    found_args, errs, count = yaml_build_overrides("compose.yaml", compose)
    expect(count == 3 and [(n, v) for _w, n, v in found_args]
           == [("BASE", "a"), ("ENV_ONLY", None), ("BASE", "b"), ("ENV_ONLY", None)] and not errs,
           f"Compose build args are read: {found_args} {errs} {count}")
    for label, text in {
        "build-contexts": "steps:\n  - uses: docker/build-push-action@x\n    with:\n      build-contexts: base=docker-image://x\n",
        "bake-action": "steps:\n  - uses: docker/bake-action@x\n",
        "additional_contexts": "services:\n  a:\n    build:\n      context: .\n      additional_contexts: {base: x}\n",
        "dockerfile_inline": "services:\n  a:\n    build:\n      context: .\n      dockerfile_inline: FROM x:1\n",
        "build-args not text": "with:\n  build-args: [BASE=a]\n",
        "unparsable": "build-args: [\n",
    }.items():
        expect(yaml_build_overrides("w.yml", text)[1], f"build override lock: {label} must fail closed")
    # D-UPS-18 review fix: each build's Dockerfile source must resolve to a scanned Dockerfile
    for line in ("docker build -t x - <<EOF\n", "docker build -f - .\n", "docker buildx build -f- .\n",
                 "podman build --file - ctx\n", "cat Dockerfile | docker build -t x -\n", "docker build -t x\n",
                 "docker build -f \"$DOCKERFILE\" .\n", "docker build https://example.invalid/repo.git\n",
                 "buildah bud --build-arg-file=args.conf .\n", "buildctl build --frontend dockerfile.v0\n",
                 "docker build -f /abs/Dockerfile .\n"):
        expect(shell_build_overrides("s.sh", line, [])[1], f"unresolvable build source must fail: {line.strip()}")
    found_sources: list = []
    errs = shell_build_overrides("d/s.sh", "docker --context c buildx build -t x --push -f img/Dockerfile ctx\n"
                                 "sudo podman build sub\ndocker compose build\n", found_sources)[1]
    expect(not errs and [c for _w, c in found_sources] == [["d/img/Dockerfile", "img/Dockerfile"],
                                                           ["d/sub/Dockerfile", "sub/Dockerfile"]],
           f"build sources are resolved from -f or <context>/Dockerfile: {found_sources} {errs}")
    expect(_expand_matrix("p/${{ matrix.image }}/Dockerfile", {"image": ["a", "b"]})
           == ["p/a/Dockerfile", "p/b/Dockerfile"], "a matrix list expands")
    for matrix in ({}, {"image": [{"x": 1}]}, {"image": ["a"], "include": [{"image": "c"}]}):
        expect(_expand_matrix("p/${{ matrix.image }}", matrix) is None, f"unexpandable matrix fails: {matrix}")
    found_sources = []
    wf = ("jobs:\n  b:\n    strategy:\n      matrix:\n        image: [a, b]\n    steps:\n"
          "      - uses: docker/build-push-action@x\n        with:\n          context: m\n"
          "          file: m/${{ matrix.image }}/Dockerfile\n      - uses: docker/build-push-action@x\n"
          "        with:\n          context: n\n")
    errs = yaml_build_overrides("w.yml", wf, found_sources)[1]
    expect(not errs and [c for _w, c in found_sources] == [["m/a/Dockerfile"], ["m/b/Dockerfile"], ["n/Dockerfile"]],
           f"build-push-action sources: {found_sources} {errs}")
    expect(yaml_build_overrides("w.yml", wf.replace("matrix.image", "inputs.image"), [])[1],
           "a non-matrix expression in file must fail closed")
    with tempfile.TemporaryDirectory(prefix="build-source-selftest-") as tmp:
        root = Path(tmp)
        (root / "d").mkdir()
        (root / "d/Dockerfile").write_text("FROM x\n")
        (root / "d/build.txt").write_text("FROM x\n")
        scanned = {"d/Dockerfile"}
        expect(evaluate_build_sources([("w", ["d/Dockerfile"])], scanned, root) == [], "a scanned Dockerfile passes")
        for candidates in (["d/build.txt"], ["d/missing"], ["../d/Dockerfile"], ["d/Dockerfile", "d/build.txt"]):
            expect(evaluate_build_sources([("w", candidates)], scanned, root), f"build source {candidates} must fail")
    # D-UPS-18 second review fix: content-based discovery, command words, inline Dockerfiles, other build actions
    for text in ("FROM x:1\n", "# syntax=docker/dockerfile:1\nARG B=x\nFROM $B AS b\n", "from x:1 as b\nRUN true\n",
                 "\n# c\nFROM --platform=$P x:1\n"):
        expect(is_dockerfile_content(text), f"Dockerfile content must be detected: {text!r}")
    for text in ("from __future__ import annotations\n", "from x import (a,\n", "# FROM x\nRUN y\n", "RUN x\n",
                 "SELECT *\nFROM t\n", "ARG x\n", "---\nFROM: x\n", '"""FROM x"""\n'):
        expect(not is_dockerfile_content(text), f"non-Dockerfile content must not be detected: {text!r}")
    # D-UPS-19: escape directive, encoding, size cap
    for text in ("# escape=`\nFROM `\n  python:3.12-slim\nRUN true\n", "  #  ESCAPE = `\r\nFR`\r\nOM x:1\r\n",
                 "# escape=\\\nFR\\\nOM x:1\n"):
        expect(is_dockerfile_content(text), f"escape-directive Dockerfile must be detected: {text!r}")
    expect(not is_dockerfile_content("# escape=`\nRUN `\n  true\n"), "an escape file without FROM is not a Dockerfile")
    expect(_content_verdict(_decode_for_detection(b"FROM x:1\n# caf\xe9\n")), "non-UTF-8 Dockerfile must be detected")
    for region, verdict in (("FROM x:1\nRUN a\n", True), ("# c\n" * 3, True), ("ARG A=1\nFRO", True),
                            ("FROM x:1 \\\n", True), ("RUN a\n# c\n", False), ("hello world\n", False),
                            ("\x89PNG\x00\x01", False)):
        expect(_content_verdict(region, truncated=True) is verdict, f"truncated region {region!r} -> {verdict}")
    assigns = _shell_assignments("DOCKER ?= docker\nENGINE=podman; X=echo\nE=\nexport D2=\"/usr/bin/nerdctl\"\n")
    for word, kind in (("docker", "tool"), ("/usr/bin/docker", "tool"), ("docker-buildx", "tool"), ("@docker", "tool"),
                       ("${DOCKER}", "tool"), ("$ENGINE", "tool"), ("$D2", "tool"), ("${UNSET:-docker}", "tool"),
                       ("$X", None), ("${MAKE}", None), ("$UNSET", "var"), ("$E", "var"), ("$(which docker)", "var"),
                       ("npm", None), ("dockerd", None)):
        expect(_command_kind(word, assigns) == kind, f"command word {word!r} must be {kind}")
    for line in ("docker --tlscacert ca.pem build -f d/build.txt .\n", "podman --cgroup-manager x build -f d/build.txt .\n",
                 "$(DOCKER) build -f d/build.txt .\n", "docker build -qf d/build.txt .\n",
                 "sudo -E timeout 60 docker-buildx build -f d/build.txt .\n"):
        got: list = []
        shell_build_overrides("s.sh", line, got)
        expect([c for _w, c in got] == [["d/build.txt"]], f"build command must resolve its Dockerfile: {line.strip()}")
    for line in ("docker run --rm img npm run build\n", "docker compose build\n", "npm run build\n", "go build ./...\n"):
        got = []
        expect(shell_build_overrides("s.sh", line, got)[1] == [] and got == [], f"not a build: {line.strip()}")
    expect(shell_build_overrides("s.sh", "docker build -tf x d/Dockerfile .\n", [])[1], "-tf fails closed")
    for text in ("cat <<EOF > D\nFROM busybox\nEOF\n", "printf 'FROM busybox:1.36\\nRUN x' > D\n",
                 "script: |\n  from alpine AS b\n", 'x: "FROM ghcr.io/x/y:1"\n'):
        expect(any("Dockerfile-shaped" in e for e in shell_build_overrides("s.sh", text, [])[1]),
               f"inline Dockerfile must fail closed: {text!r}")
    for text in ("q = 'SELECT a FROM t WHERE x'\n", 'echo "copy FROM here"\n', "from x import y\n"):
        expect(not shell_build_overrides("s.sh", text, [])[1], f"not an inline Dockerfile: {text!r}")
    got = []
    errs = yaml_build_overrides("w.yml", "steps:\n  - uses: redhat-actions/buildah-build@v2\n    with:\n"
                                "      containerfiles: |\n        a/Containerfile\n        b/build.txt\n", got)[1]
    expect(not errs and [c for _w, c in got] == [["a/Containerfile"], ["b/build.txt"]], f"action inputs: {got} {errs}")
    expect(yaml_build_overrides("w.yml", "steps:\n  - uses: redhat-actions/buildah-build@v2\n    with:\n"
                                "      base-image: python:3.12\n", [])[1], "a builder action without a Dockerfile fails")
    expect(BAKE_FILE.fullmatch("docker-bake.hcl") and BAKE_FILE.fullmatch("docker-bake.override.json")
           and BAKE_FILE.fullmatch("release.bake.hcl") and not BAKE_FILE.fullmatch("main.hcl"), "bake file names")
    printf = (f"PROBE_IMAGE=\"{bpin}\"\nkubectl run p --image=\"${{PROBE_IMAGE}}\" --overrides=\"$(printf "
              "'{\"spec\":{\"containers\":[{\"name\":\"%s\",\"image\":\"%s\"}]}}' \"${n}\" \"${PROBE_IMAGE}\")\"\n")
    expect(boot_errors(printf) == [], "a printf placeholder resolved to the checked PROBE_IMAGE passes")
    for label, text in {
        "placeholder argument is a tag-only literal":
            "kubectl run p --overrides=\"$(printf '{\"image\":\"%s\"}' 'x:1')\"\n",
        "placeholder argument is an unchecked variable":
            "kubectl run p --overrides=\"$(printf '{\"image\":\"%s\"}' \"${OTHER}\")\"\n",
        "placeholder without an argument": "kubectl run p --overrides=\"$(printf '{\"image\":\"%s\"}')\"\n",
        "placeholder outside a printf": "echo '{\"image\":\"%s\"}'\n",
        "copy of another field": "d = {\"imageName\": spec[\"image\"]}\n",
        "copy expression with a call": "d = {\"imageName\": pick(spec)[\"imageName\"]}\n",
    }.items():
        expect(boot_errors(text), f"bootstrap image lock: {label} must fail")
    expect(boot_errors("d = {\"imageName\": spec[\"spec\"][\"imageName\"],\n", {}) == [],
           "a field copied from the same field of another object names no image")

    base = {"docker.io/a/b": "r"}
    ok = {"docker.io/a/b:1.0", "docker.io/c/d:2@sha256:" + "0" * 64}
    expect(evaluate_images({"docker.io/c/d:2@sha256:" + "0" * 64}, {}, 0, imm) == [],
           "empty baseline with all images digest-pinned should pass")
    expect(evaluate_images(ok, base, 1, imm) == [], "baselined + digest image should pass")
    expect(any("latest" in e for e in evaluate_images(ok | {"x.io/f:latest"}, base | {"x.io/f": "r"}, 2, imm)), "latest must fail even if baselined")
    expect(any("no tag" in e or "missing tag" in e for e in evaluate_images(ok | {"x.io/g"}, base | {"x.io/g": "r"}, 2, imm)), "tagless must fail")
    expect(any("new unpinned" in e for e in evaluate_images(ok | {"x.io/n:1"}, base, 1, imm)), "new undigested repo must fail")
    expect(any("BASELINE_CEILING" in e for e in evaluate_images(ok | {"x.io/n:1"}, base | {"x.io/n": "r"}, 1, imm)),
           "baseline growth must fail against ceiling")
    expect(any("stale" in e for e in evaluate_images({"docker.io/a/b:1@sha256:" + "0" * 64}, base, 1, imm)), "stale entry must fail")
    expect(any("BASELINE_CEILING" in e for e in evaluate_images({"docker.io/a/b:1"}, base, 5, imm)), "ceiling must equal baseline size")
    return 0


def main() -> int:
    imm = _load_immutability()
    try:
        self_test(imm)
        print("Pin enforcement self-test OK", file=sys.stderr)
        errors = scan_charts() + scan_dockerfiles(REPO_ROOT, VERSIONS_PATH.read_text(encoding="utf-8"))
        errors += scan_build_overrides(REPO_ROOT)
        errors += scan_bootstrap_images(REPO_ROOT, VERSIONS_PATH.read_text(encoding="utf-8")) + scan_upstream_images()
        refs = collect_refs(imm)
        baseline = load_baseline()
        errors += evaluate_images(refs, baseline, BASELINE_CEILING, imm)
        errors += evaluate_digest_lock(refs, load_versions_pins(VERSIONS_PATH.read_text(encoding="utf-8")), imm)
        errors += base_growth_errors(os.environ.get("PIN_BASE_REF"))
    except (ValueError, RuntimeError, OSError, yaml.YAMLError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as exc:
        print(f"FAIL: helm template exited {exc.returncode}\n{exc.stderr}", file=sys.stderr)
        return 1
    undigested = sorted({imm.parse_ref(r)[0] for r in refs if not imm.parse_ref(r)[2]})
    print(f"Images: {len(refs)} reference(s), {len(refs) - sum(1 for r in refs if not imm.parse_ref(r)[2])} digest-pinned, "
          f"{len(undigested)} repositories without digest (baselined ratchet):")
    for repo in undigested:
        print(f"  - {repo}")
    if errors:
        print("\nPin enforcement FAIL:")
        print("\n".join(f"- {e}" for e in errors))
        return 1
    print(f"Digest lock: {sum(1 for r in refs if imm.parse_ref(r)[2])} digest-pinned reference(s) match VERSIONS.md (D-UPS-15)")
    print("Pin enforcement OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
