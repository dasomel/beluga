#!/usr/bin/env python3
"""Fail-closed gate for the release verification matrix (Issue #23 slice).

tests/release-verification-matrix.yaml maps requirement categories to verification methods.
This gate checks that the matrix is complete and truthful about the repository; it does not
run any verification and says nothing about live results.

1. Every numbered tests/NN-*.sh has exactly one entry; path ids exist (relative, inside the repo,
   not symlinks); make:<target> ids are Makefile targets; ids are unique.
2. Fields are closed: required fields present, no unknown field, enums respected; `opt_in` is
   required for, and only allowed on, environment live-opt-in; release_critical is a bool.
3. invoked_by matches reality: `run-all.sh` and `make test` exactly when tests/run-all.sh invokes
   the script (parsed like check-run-all-completeness.py); `make validate` exactly when the
   validate recipe runs the path (or `$(MAKE) <target>`); `CI` exactly when `make validate` runs it
   or a .github/workflows file names the path (or `make <target>`).
4. Categories: the QA report's REQUIRED_CATEGORIES are all present; every category has a
   description and a qa_category from REQUIRED_CATEGORIES; entries name known categories; every
   category has an entry or a gaps record, never both.
5. The table between the GENERATED MATRIX markers in docs/release-verification-matrix.md and
   -ko.md equals `--render` output (`--lang ko` for the Korean doc).

Usage: check-release-verification-matrix.py [--render [--lang en|ko]]
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: PyYAML is required; install the pinned CI requirements (see requirements-ci.txt)", file=sys.stderr)
    sys.exit(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
MATRIX = "tests/release-verification-matrix.yaml"
RUN_ALL = "tests/run-all.sh"
QA_REPORT = "scripts/generate_release_qa_report.py"
DOCS = {"en": "docs/release-verification-matrix.md", "ko": "docs/release-verification-matrix-ko.md"}
BEGIN = "<!-- BEGIN GENERATED MATRIX -->"
END = "<!-- END GENERATED MATRIX -->"

TOP_LEVEL = {"categories", "verifications", "gaps"}
CATEGORY_FIELDS = {"qa_category", "description"}
GAP_FIELDS = {"category", "reason"}
REQUIRED = ("id", "category", "scope", "environment", "requirement", "pass_criterion",
            "evidence", "release_critical", "invoked_by")
OPTIONAL = ("opt_in", "note")
SCOPES = ("static", "render", "unit", "integration", "e2e", "security", "resilience", "recovery")
ENVIRONMENTS = ("static", "live", "live-opt-in")
INVOKERS = ("run-all.sh", "make validate", "make test", "manual", "CI")

NUMBERED = re.compile(r"[0-9]{2}-.+\.sh")
INVOCATION = re.compile(r'^\s*bash\s+"\$\{SCRIPT_DIR\}/([^"$]+)"\s*(?:#.*)?$')
TARGET = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*)\s*:(?!=)", re.MULTILINE)
ECHO = re.compile(r"""\b(?:echo|printf)\s+(?:"[^"]*"|'[^']*')""")


class MatrixError(ValueError):
    """Collected violations; str() lists one per line."""

    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


# --- repository facts ------------------------------------------------------------------------

def required_categories(root: Path) -> set[str]:
    """REQUIRED_CATEGORIES literal from the QA report generator (parsed, never imported)."""
    tree = ast.parse((root / QA_REPORT).read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == "REQUIRED_CATEGORIES" for t in node.targets):
            value = ast.literal_eval(node.value)
            if isinstance(value, (set, frozenset, list, tuple)) and all(isinstance(v, str) for v in value):
                return set(value)
    raise ValueError(f"{QA_REPORT}: REQUIRED_CATEGORIES literal not found")


def run_all_invocations(root: Path) -> set[str]:
    """tests/ paths invoked by tests/run-all.sh, parsed like check-run-all-completeness.py."""
    path = root / RUN_ALL
    invoked: set[str] = set()
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if line.lstrip().startswith("#") or "bash" not in line or "SCRIPT_DIR" not in line:
            continue
        match = INVOCATION.fullmatch(line)
        if not match or not NUMBERED.fullmatch(match.group(1)):
            raise ValueError(f"{RUN_ALL}:{number}: unsupported test invocation")
        invoked.add(f"tests/{match.group(1)}")
    return invoked


def recipe(makefile: str, target: str) -> str:
    """Executable recipe text of one target (continuations joined; comments and echo text dropped)."""
    out: list[str] = []
    active = False
    for line in re.sub(r"\\\n[ \t]*", " ", makefile).splitlines():
        if line.startswith("\t"):
            if active and not line.strip().startswith("#"):
                out.append(ECHO.sub(" ", line.strip()))
            continue
        if line.strip() and not line.lstrip().startswith("#"):
            match = TARGET.match(line)
            active = bool(match and match.group(1) == target)
    return "\n".join(out)


def mentions(text: str, path: str) -> bool:
    return re.search(rf"(?<![\w/.-]){re.escape(path)}(?![\w.-])", text) is not None


def make_call(text: str, target: str, sub_make: bool) -> bool:
    prefix = r"\$\(MAKE\)(?:\s+-\S+)*" if sub_make else r"(?<![\w$(-])make(?:\s+-\S+)*"
    return re.search(rf"{prefix}\s+{re.escape(target)}(?![\w.-])", text) is not None


def safe_file(root: Path, rel: str) -> bool:
    if os.path.isabs(rel) or ".." in Path(rel).parts:
        return False
    candidate = root / rel
    return candidate.is_file() and not candidate.is_symlink() and \
        candidate.resolve() == Path(os.path.normpath(root.resolve() / rel))


# --- matrix checks ---------------------------------------------------------------------------

def load(root: Path) -> dict:
    data = yaml.safe_load((root / MATRIX).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise MatrixError([f"{MATRIX}: top level must be a mapping"])
    return data


def _text(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def check(root: Path = REPO_ROOT, docs: bool = True) -> dict:
    data = load(root)
    errors: list[str] = []
    err = errors.append

    for key in sorted(set(data) - TOP_LEVEL):
        err(f"unknown top-level key: {key}")
    categories = data.get("categories")
    verifications = data.get("verifications")
    gaps = data.get("gaps") or []
    if not isinstance(categories, dict) or not categories:
        raise MatrixError(errors + ["categories must be a non-empty mapping"])
    if not isinstance(verifications, list) or not verifications:
        raise MatrixError(errors + ["verifications must be a non-empty list"])
    if not isinstance(gaps, list):
        raise MatrixError(errors + ["gaps must be a list"])

    qa = required_categories(root)
    for name in sorted(qa - set(categories)):
        err(f"QA report category missing from categories: {name}")
    for name, spec in categories.items():
        if not isinstance(spec, dict):
            err(f"category {name}: must be a mapping with qa_category and description")
            continue
        for field in sorted(set(spec) - CATEGORY_FIELDS):
            err(f"category {name}: unknown field {field}")
        if not _text(spec.get("description")):
            err(f"category {name}: description missing or empty")
        if spec.get("qa_category") not in qa:
            err(f"category {name}: qa_category {spec.get('qa_category')!r} is not a QA report category")

    makefile = (root / "Makefile").read_text(encoding="utf-8")
    targets = set(TARGET.findall(makefile))
    validate = recipe(makefile, "validate")
    test_runs_all = mentions(recipe(makefile, "test"), RUN_ALL)
    run_all = run_all_invocations(root)
    workflows = "\n".join(p.read_text(encoding="utf-8")
                          for p in sorted((root / ".github/workflows").glob("*.y*ml")))
    numbered = {p.relative_to(root).as_posix() for p in (root / "tests").glob("[0-9][0-9]-*.sh")
                if p.is_file()}

    seen: dict[str, int] = {}
    with_entries: set[str] = set()
    for index, entry in enumerate(verifications):
        if not isinstance(entry, dict):
            err(f"verifications[{index}]: must be a mapping")
            continue
        vid = entry.get("id")
        label = vid if _text(vid) else f"verifications[{index}]"
        for field in REQUIRED:
            if field not in entry:
                err(f"{label}: missing field {field}")
        for field in sorted(set(entry) - set(REQUIRED) - set(OPTIONAL)):
            err(f"{label}: unknown field {field}")
        if not _text(vid):
            err(f"{label}: id must be a non-empty string")
            continue
        seen[vid] = seen.get(vid, 0) + 1
        if seen[vid] == 2:
            err(f"{vid}: duplicate entry")

        is_make = vid.startswith("make:")
        if is_make:
            if vid[5:] not in targets:
                err(f"{vid}: Make target does not exist in Makefile")
        elif not safe_file(root, vid):
            err(f"{vid}: referenced file does not exist or is unsafe")

        category = entry.get("category")
        if category not in categories:
            err(f"{vid}: unknown category {category!r}")
        else:
            with_entries.add(category)
        if entry.get("scope") not in SCOPES:
            err(f"{vid}: scope {entry.get('scope')!r} not in {'|'.join(SCOPES)}")
        environment = entry.get("environment")
        if environment not in ENVIRONMENTS:
            err(f"{vid}: environment {environment!r} not in {'|'.join(ENVIRONMENTS)}")
        if environment == "live-opt-in" and not _text(entry.get("opt_in")):
            err(f"{vid}: live-opt-in requires opt_in naming the flag")
        if environment != "live-opt-in" and "opt_in" in entry:
            err(f"{vid}: opt_in is only allowed with environment live-opt-in")
        for field in ("requirement", "pass_criterion", "evidence"):
            if field in entry and not _text(entry[field]):
                err(f"{vid}: {field} must be a non-empty string")
        if "note" in entry and not _text(entry["note"]):
            err(f"{vid}: note must be a non-empty string when present")
        if "release_critical" in entry and not isinstance(entry["release_critical"], bool):
            err(f"{vid}: release_critical must be true or false")

        invoked_by = entry.get("invoked_by")
        if not isinstance(invoked_by, list) or not invoked_by:
            if "invoked_by" in entry:
                err(f"{vid}: invoked_by must be a non-empty list")
            continue
        for item in invoked_by:
            if item not in INVOKERS:
                err(f"{vid}: invoked_by {item!r} not in {', '.join(INVOKERS)}")
        if len(set(map(str, invoked_by))) != len(invoked_by):
            err(f"{vid}: invoked_by has duplicates")
        claims = set(invoked_by)

        if is_make:
            in_run_all = False
            in_validate = make_call(validate, vid[5:], sub_make=True)
            in_workflow = make_call(workflows, vid[5:], sub_make=False)
        else:
            in_run_all = vid in run_all
            in_validate = mentions(validate, vid)
            in_workflow = mentions(workflows, vid)
        facts = {
            "run-all.sh": (in_run_all, "tests/run-all.sh invokes it"),
            "make test": (in_run_all and test_runs_all, "make test runs it through tests/run-all.sh"),
            "make validate": (in_validate, "the make validate recipe runs it"),
            "CI": (in_validate or in_workflow, "make validate or a .github/workflows file runs it"),
        }
        for name, (actual, why) in facts.items():
            if name in claims and not actual:
                err(f"{vid}: invoked_by claims {name!r}, but it is not true that {why}")
            if actual and name not in claims:
                err(f"{vid}: invoked_by omits {name!r}, but {why}")

    for path in sorted(numbered - set(seen)):
        err(f"{path}: numbered test missing from the matrix")

    gap_categories: set[str] = set()
    for index, gap in enumerate(gaps):
        if not isinstance(gap, dict):
            err(f"gaps[{index}]: must be a mapping with category and reason")
            continue
        for field in sorted(set(gap) - GAP_FIELDS):
            err(f"gaps[{index}]: unknown field {field}")
        name = gap.get("category")
        if name not in categories:
            err(f"gaps[{index}]: unknown category {name!r}")
            continue
        if name in gap_categories:
            err(f"gaps: duplicate record for {name}")
        gap_categories.add(name)
        if not _text(gap.get("reason")):
            err(f"gaps {name}: reason missing or empty")
        if name in with_entries:
            err(f"gaps {name}: category also has verification entries")
    for name in categories:
        if name not in with_entries and name not in gap_categories:
            err(f"category {name}: has neither a verification entry nor a gaps record")

    if errors:
        raise MatrixError(errors)

    if docs:
        doc_errors = []
        for lang, rel in DOCS.items():
            path = root / rel
            if not path.is_file():
                doc_errors.append(f"{rel}: missing")
                continue
            text = path.read_text(encoding="utf-8")
            if text.count(BEGIN) != 1 or text.count(END) != 1 or text.index(BEGIN) > text.index(END):
                doc_errors.append(f"{rel}: needs exactly one {BEGIN} ... {END} block")
                continue
            body = text[text.index(BEGIN) + len(BEGIN):text.index(END)].strip("\n")
            if body != render(data, lang).strip("\n"):
                doc_errors.append(f"{rel}: generated matrix is stale; replace the block with "
                                  f"`{Path(__file__).name} --render --lang {lang}` output")
        if doc_errors:
            raise MatrixError(doc_errors)
    return data


# --- rendering -------------------------------------------------------------------------------

LABELS = {
    "en": {
        "title": "Category", "qa": "QA report category", "gaps": "Gaps (no verification)",
        "reason": "Reason", "yes": "yes", "no": "no", "note": "Note",
        "cols": ("ID", "Scope", "Environment", "Release-critical", "Invoked by", "Requirement",
                 "Pass criterion", "Evidence"),
    },
    "ko": {
        "title": "범주", "qa": "QA 보고서 범주", "gaps": "공백 (검증 없음)",
        "reason": "사유", "yes": "예", "no": "아니오", "note": "참고",
        "cols": ("ID", "범위", "환경", "릴리스 필수", "실행 주체", "요구사항", "통과 기준", "증거"),
    },
}


def _cell(value) -> str:
    return " ".join(str(value).split()).replace("|", "\\|")


def render(data: dict, lang: str = "en") -> str:
    labels = LABELS[lang]
    lines: list[str] = []
    gap_reasons = {g["category"]: g["reason"] for g in data.get("gaps") or []}
    for name, spec in data["categories"].items():
        lines.append(f"### {labels['title']}: `{name}`")
        lines.append("")
        lines.append(f"{_cell(spec['description'])} ({labels['qa']}: `{spec['qa_category']}`)")
        lines.append("")
        rows = [e for e in data["verifications"] if e["category"] == name]
        if not rows:
            lines.append(f"{labels['gaps']}: {_cell(gap_reasons.get(name, ''))}")
            lines.append("")
            continue
        lines.append("| " + " | ".join(labels["cols"]) + " |")
        lines.append("|" + "---|" * len(labels["cols"]))
        for entry in rows:
            environment = entry["environment"]
            if environment == "live-opt-in":
                environment = f"live-opt-in (`{entry['opt_in']}`)"
            requirement = entry["requirement"]
            if entry.get("note"):
                requirement = f"{requirement} {labels['note']}: {entry['note']}"
            cells = [
                f"`{entry['id']}`", entry["scope"], environment,
                labels["yes"] if entry["release_critical"] else labels["no"],
                ", ".join(entry["invoked_by"]), requirement, entry["pass_criterion"], entry["evidence"],
            ]
            lines.append("| " + " | ".join(_cell(c) for c in cells) + " |")
        lines.append("")
    if gap_reasons:
        lines.append(f"### {labels['gaps']}")
        lines.append("")
        lines.append(f"| {labels['title']} | {labels['reason']} |")
        lines.append("|---|---|")
        for name, reason in gap_reasons.items():
            lines.append(f"| `{name}` | {_cell(reason)} |")
        lines.append("")
    return "\n".join(lines).rstrip("\n") + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--render", action="store_true", help="print the generated markdown table")
    parser.add_argument("--lang", choices=sorted(LABELS), default="en")
    args = parser.parse_args(argv)
    try:
        data = check(REPO_ROOT, docs=not args.render)
    except MatrixError as error:
        for line in error.errors:
            print(f"Release verification matrix FAIL: {line}", file=sys.stderr)
        return 1
    except (OSError, UnicodeError, ValueError, yaml.YAMLError) as error:
        print(f"Release verification matrix FAIL: {error}", file=sys.stderr)
        return 1
    if args.render:
        sys.stdout.write(render(data, args.lang))
        return 0
    entries = data["verifications"]
    critical = sum(1 for e in entries if e["release_critical"])
    gaps = ", ".join(g["category"] for g in data.get("gaps") or []) or "none"
    print(f"Release verification matrix OK: {len(entries)} entries ({critical} release-critical), "
          f"{len(data['categories'])} categories, gaps: {gaps}; docs in sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
