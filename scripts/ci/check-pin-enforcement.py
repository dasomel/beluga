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

D3: 환경변수 PIN_BASE_REF(예: origin/main)가 있으면 베이스 ref의 베이스라인/천장 대비 증가를 FAIL한다.
없으면 명시적으로 skip(로컬 실행 보호). CI는 전체 이력을 가져오고 PR 이벤트의
base.sha를 PIN_BASE_REF로 넘겨 이동하는 브랜치 대신 해당 PR 기준 커밋과 비교한다.

D1: 래칫 — 베이스라인 항목 수는 코드의 BASELINE_CEILING과 정확히 같아야 한다. 새 미고정 저장소는
베이스라인 추가(=천장 초과)가 필요해 코드 리뷰에서 드러나고, digest 고정으로 사라진 항목은
stale로 FAIL이라 반드시 삭제(=천장 하향)해야 한다. 탈출구: digest로 고정한 뒤 항목을 지우고 천장을 낮춘다.
"""
from __future__ import annotations

import importlib.util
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


# D4: Enforce digest pins on literal Dockerfile base images, including Flink.
# This costs a local file scan; named stages remain valid, dynamic FROM needs review.
def check_dockerfile(rel: str, text: str) -> list[str]:
    errors, stages = [], set()
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"^\s*FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*(?:#.*)?$", line, re.I)
        if not match:
            if re.match(r"^\s*FROM\b", line, re.I):
                errors.append(f"{rel}:{number}: unparsable Dockerfile FROM")
            continue
        image, stage = match.groups()
        if image.lower() not in stages and image != "scratch":
            if not re.fullmatch(r"[^\s@$]+:[^\s/@$]+@sha256:[a-f0-9]{64}", image):
                errors.append(f"{rel}:{number}: Dockerfile base must use literal tag@sha256 digest")
        if stage:
            stages.add(stage.lower())
    return errors


def scan_dockerfiles(root: Path = REPO_ROOT) -> list[str]:
    errors = []
    for directory in ("images", "demo", "manager/packages"):
        for path in sorted((root / directory).rglob("Dockerfile")):
            errors += check_dockerfile(str(path.relative_to(root)), path.read_text(encoding="utf-8"))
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
#   - a remote chart (`chart:`) is a Helm pin, checked by scan_charts.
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
        docs = [d for d in kustomize(entry) if d.get("kind") == "Application"
                and ((d.get("metadata") or {}).get("labels") or {}).get("beluga.internal/app-role") == "root"]
        if len(docs) != 1:
            raise ValueError(f"{entry}: expected exactly one root-labeled Application, found {len(docs)}")
        return docs
    docs = [d for d in yaml.safe_load_all(entry.read_text(encoding="utf-8")) if isinstance(d, dict)]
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
    spec = app.get("spec") or {}
    sources = spec.get("sources") or ([spec["source"]] if spec.get("source") else [])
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
        spec = app.get("spec") or {}
        for src in spec.get("sources") or ([spec["source"]] if spec.get("source") else []):
            if src.get("chart"):
                continue  # remote Helm chart: exact version enforced by scan_charts/check_application
            path = str(src.get("path") or "")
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
            if set(src) - {"repoURL", "targetRevision", "path", "directory"}:
                raise ValueError(f"{label}>{name}: unsupported source option(s) "
                                 f"{sorted(set(src) - {'repoURL', 'targetRevision', 'path', 'directory'})} for {path}")
            has_kustomization = any((directory / n).is_file() for n in KUSTOMIZATION_NAMES)
            if "directory" in src or not has_kustomization:
                files, skipped = directory_files(directory, src.get("directory") or {})
                docs = load_manifests(files)
                excluded.setdefault(directory, set()).update(skipped)
            else:
                files = kustomize_read_files(directory)
                docs = kustomize(directory)
            read.setdefault(directory, set()).update(files)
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

    pin = "x:1@sha256:" + "a" * 64
    expect(not check_dockerfile("Dockerfile", f"FROM {pin} AS build\nFROM build\n"), "pinned base and named stage pass")
    for bad in ("x:1", "x", "${BASE}", "x:1@sha256:bad"):
        expect(check_dockerfile("Dockerfile", f"FROM {bad}\n"), "unpinned/dynamic base fails")
    with tempfile.TemporaryDirectory(prefix="docker-pin-selftest-") as tmp:
        root = Path(tmp)
        path = root / "images/flink/Dockerfile"
        path.parent.mkdir(parents=True)
        path.write_text("FROM flink:1.20.0\n")
        expect(scan_dockerfiles(root), "new images directory is covered")
        path.write_text(f"FROM {pin}\n")
        expect(not scan_dockerfiles(root), "pinned images directory passes")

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
        remote = {"kind": "Application", "spec": {"source": {"chart": "x", "repoURL": "https://r", "targetRevision": "1.0.0"}}}
        expect(application_render_args(remote, "t", root, root) == [], "remote chart source is not a local render")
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
        errors = scan_charts() + scan_dockerfiles()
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
