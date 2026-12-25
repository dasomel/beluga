#!/usr/bin/env python3
"""Fail-closed gate for the release verification matrix (Issue #23 slice).

tests/release-verification-matrix.yaml maps requirement categories to verification methods.
This gate checks that the matrix is complete and truthful about the repository; it does not
run any verification and says nothing about live results.

1. Every numbered tests/NN-*.sh has exactly one entry; path ids exist (relative, inside the repo,
   not symlinks); make:<target> ids are Makefile targets; ids are unique.
2. Fields are closed: required fields present, no unknown field, enums respected; `opt_in` is
   required for, and only allowed on, environment live-opt-in; release_critical is a bool.
3. invoked_by matches real execution: `run-all.sh` and `make test` exactly when tests/run-all.sh
   invokes the script (parsed like check-run-all-completeness.py); `make validate` exactly when a
   command line of the validate recipe (or of a target it runs through prerequisites or
   `$(MAKE) <target>`) executes the path or target; `CI` exactly when a `run:` script of a
   .github/workflows step executes it, directly or through `make <target>`. Only executing command
   lines count: echo/printf lines, Make lines with a leading `-`, lines ending in `|| true`,
   comments, workflow `paths:` filters and step names do not. A path is executed when it is the
   command, the script of bash/sh/python3, or a `python3 -m unittest` argument.
4. release_critical follows one definition: true exactly when the entry is executed on the
   default release path and is not live-opt-in. The release path is every target and path that
   a release.yml `run:` script executes (lint, validate, release-evidence, release-evidence-verify)
   plus the documented manual live steps RELEASE_STEPS (release-preflight, and test, which runs
   tests/run-all.sh).
5. Categories: the QA report's REQUIRED_CATEGORIES are all present; every category has a
   description and a qa_category from REQUIRED_CATEGORIES; entries name known categories; every
   category has an entry or a gaps record, never both.
6. The table between the GENERATED MATRIX markers in docs/release-verification-matrix.md and
   -ko.md equals `--render` output (`--lang ko` for the Korean doc).

Usage: check-release-verification-matrix.py [--render [--lang en|ko]]
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import shlex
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
# A rule line `name: deps` or `name:: deps`; never an assignment `name := v` or `name ::= v`.
RULE = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9_.-]*)[ \t]*:(?!:?=):?(.*)$", re.MULTILINE)
RELEASE_WORKFLOW = "release.yml"
# Documented manual live release steps (docs/release-verification-matrix.md "How release readiness
# is decided today"); release.yml does not run them, so they are named here.
RELEASE_STEPS = ("release-preflight", "test")
INTERPRETERS = {"bash", "sh", "python3", "python"}
LEADING_WORDS = {"do", "then", "else", "exec", "time", "command", "{", "("}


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


def targets_of(makefile: str) -> set[str]:
    return {m.group(1) for m in RULE.finditer(makefile)}


def _tokens(segment: str) -> list[str]:
    try:
        return shlex.split(segment, comments=False, posix=True)
    except ValueError:
        return segment.split()


PARALLEL_RUNNER = "scripts/ci/run-validate-parallel.py"


def executed(lines: list[str], make_prefix: bool) -> tuple[set[str], set[str]]:
    """(paths, make targets) that these command lines execute; see rule 3 of the module doc."""
    paths: set[str] = set()
    makes: set[str] = set()
    for raw in lines:
        line = raw.strip()
        if make_prefix:
            prefix = re.match(r"[@+-]*", line).group(0)
            if "-" in prefix:
                continue
            line = line[len(prefix):].strip()
        if not line or line.startswith("#") or re.search(r"\|\|\s*true\s*$", line):
            continue
        first = _tokens(line)[:1]
        if first and first[0] in ("echo", "printf"):
            continue
        for segment in re.split(r"&&|\|\||;|\|", line):
            words = _tokens(segment)
            while words and (words[0] in LEADING_WORDS or re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", words[0])):
                words = words[1:]
            if not words:
                continue
            head = words[0]
            if head in ("make", "$(MAKE)"):
                makes.update(w for w in words[1:] if not w.startswith("-") and "=" not in w)
            elif head in INTERPRETERS:
                rest = words[1:]
                if rest[:2] == ["-m", "unittest"]:
                    paths.update(w for w in rest[2:] if not w.startswith("-"))
                elif "-m" not in rest and "-c" not in rest:
                    script = [w for w in rest if not w.startswith("-")][:1]
                    paths.update(script)
                    if script == [PARALLEL_RUNNER]:  # its arguments are the make command whose recipe it runs
                        inner = rest[rest.index(PARALLEL_RUNNER) + 1:]
                        if inner[:1] in (["make"], ["$(MAKE)"]):
                            makes.update(w for w in inner[1:] if not w.startswith("-") and "=" not in w)
            else:
                paths.add(head)
    return paths, makes


def recipe_lines(makefile: str, target: str) -> tuple[list[str], list[str]]:
    """(recipe command lines, prerequisites) of one target, continuations joined."""
    lines: list[str] = []
    deps: list[str] = []
    active = False
    for line in re.sub(r"\\\n[ \t]*", " ", makefile).splitlines():
        if line.startswith("\t"):
            if active:
                lines.append(line)
            continue
        if line.strip() and not line.lstrip().startswith("#"):
            match = RULE.match(line)
            active = bool(match and match.group(1) == target)
            if active:
                deps += [d for d in match.group(2).split("#")[0].split() if d != "|"]
    return lines, deps


def closure(makefile: str, targets, seen: set[str] | None = None) -> tuple[set[str], set[str]]:
    """Paths and targets executed when `make <target>` runs (prerequisites and sub-makes followed)."""
    seen = set() if seen is None else seen
    paths: set[str] = set()
    reached: set[str] = set()
    for target in targets:
        if target in seen:
            continue
        seen.add(target)
        lines, deps = recipe_lines(makefile, target)
        found, makes = executed(lines, make_prefix=True)
        paths |= found
        for sub in [*deps, *makes]:
            reached.add(sub)
            sub_paths, sub_reached = closure(makefile, [sub], seen)
            paths |= sub_paths
            reached |= sub_reached
    return paths, reached


def workflow_runs(path: Path) -> list[str]:
    """Command lines of every step `run:` script (comment lines dropped)."""
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    lines: list[str] = []
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    for job in (jobs.values() if isinstance(jobs, dict) else []):
        for step in (job.get("steps") if isinstance(job, dict) else None) or []:
            run = step.get("run") if isinstance(step, dict) else None
            if isinstance(run, str):
                for line in re.sub(r"\\\n[ \t]*", " ", run).splitlines():
                    lines.append(re.sub(r"(?:^|\s)#.*$", "", line))
    return lines


class Execution:
    """What actually executes each path/target: make validate, make test, CI, the release path."""

    def __init__(self, root: Path, makefile: str, run_all: set[str]):
        self.run_all = run_all
        self.validate_paths, self.validate_targets = closure(makefile, ["validate"])
        test_paths, _ = closure(makefile, ["test"])
        self.test_runs_all = RUN_ALL in test_paths
        ci_paths: set[str] = set()
        ci_targets: set[str] = set()
        release_paths: set[str] = set()
        release_targets: set[str] = set(RELEASE_STEPS)
        for path in sorted((root / ".github/workflows").glob("*.y*ml")):
            paths, makes = executed(workflow_runs(path), make_prefix=False)
            ci_paths |= paths
            ci_targets |= makes
            if path.name == RELEASE_WORKFLOW:
                release_paths |= paths
                release_targets |= makes
        sub_paths, sub_targets = closure(makefile, sorted(ci_targets))
        self.ci_paths, self.ci_targets = ci_paths | sub_paths, ci_targets | sub_targets
        sub_paths, sub_targets = closure(makefile, sorted(release_targets))
        self.release_targets = release_targets | sub_targets
        self.release_paths = release_paths | sub_paths
        if RUN_ALL in self.release_paths:
            self.release_paths |= run_all

    def facts(self, vid: str) -> dict[str, bool]:
        if vid.startswith("make:"):
            target = vid[5:]
            return {"run-all.sh": False, "make test": False,
                    "make validate": target in self.validate_targets,
                    "CI": target in self.ci_targets, "release": target in self.release_targets}
        in_run_all = vid in self.run_all
        return {"run-all.sh": in_run_all, "make test": in_run_all and self.test_runs_all,
                "make validate": vid in self.validate_paths,
                "CI": vid in self.ci_paths, "release": vid in self.release_paths}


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
    targets = targets_of(makefile)
    execution = Execution(root, makefile, run_all_invocations(root))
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

        fact = execution.facts(vid)
        facts = {
            "run-all.sh": (fact["run-all.sh"], "tests/run-all.sh invokes it"),
            "make test": (fact["make test"], "make test runs it through tests/run-all.sh"),
            "make validate": (fact["make validate"], "a make validate command line executes it"),
            "CI": (fact["CI"], "a .github/workflows run: script executes it (directly or via make)"),
        }
        critical = entry.get("release_critical")
        if isinstance(critical, bool):
            expected = fact["release"] and environment != "live-opt-in"
            if critical and environment == "live-opt-in":
                err(f"{vid}: release_critical must be false for a live-opt-in entry (it SKIPs by default)")
            elif critical != expected:
                why = "it is executed on the default release path" if expected else \
                    "it is not executed on the default release path (release.yml or RELEASE_STEPS)"
                err(f"{vid}: release_critical must be {str(expected).lower()}: {why}")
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
