#!/usr/bin/env python3
"""Fail-closed gate for the security exception register (Issue #50 C18, #125 T-017).

policies/security-exceptions.yaml is the machine-readable source of the register in
docs/security-exceptions.md (and its -ko pair). This gate checks:

1. Schema: closed top-level and entry keys; ids are `SE-NNN`, unique and ascending; required
   fields present and typed; status uses the register vocabulary; kind is na|exception|closed.
2. Per kind: `exception` carries exactly one of `expires_on` (+ `date_confirmed`) or an `expiry`
   marker: `pending-owner-decision` (needs `review_trigger`) or `none-recorded` (no expiry and no
   owner decision recorded; no `review_trigger`); an open exception with owner `unrecorded` needs
   `owner_gap: true`. `na` needs `review_trigger` (expiry optional); `closed` needs `closed_on` and
   evidence and carries no expiry. Status and kind agree (N/A* -> na, closed -> closed, else
   exception); `accepted, gate-pinned` needs gate_source; `pending owner confirmation` forbids a
   true owner_confirmed/date_confirmed. schema_version is the integer 1 (not a bool).
3. Dates are quoted YYYY-MM-DD strings; any `expires_on` before today (``--today`` overrides) fails,
   whether or not it is confirmed (same rule as the Kafka listener gate's review_by). `closed_on`
   may not be in the future. The English summary trigger must show the `expires_on` date.
4. Evidence and gate_source paths are relative, inside the repository, not symlinks and exist; an
   optional #Lx or #Lx-Ly anchor must lie within the file.
5. The Kafka listener entry (gate_source scripts/ci/check-kafka-listener-security.py, SE-014) must
   exist while that gate's BASELINE is non-empty, and its expires_on must equal the gate's single
   review_by (imported, not duplicated).
6. Docs: the table between the security-exceptions-summary markers in both docs equals the table
   rendered from the YAML (``--write`` regenerates it); every id has a `### SE-NNN` heading in both
   docs (English: exactly `### SE-NNN <title>`; Korean: plus an `<a id="se-nnn"></a>` anchor) and
   no heading names an id the YAML lacks. The generated count line lists each expiry marker
   separately and names the open exceptions with no time bound (`none-recorded`) or no owner
   (`owner_gap`) recorded, so the gate never hides them.

It does not decide owners, dates or approvals: `owner_confirmed`/`date_confirmed` only record
whether the repository holds an explicit confirmation.

Usage: check-security-exceptions.py [--write] [--today YYYY-MM-DD]
"""
from __future__ import annotations

import argparse
import datetime
import difflib
import importlib.util
import re
import sys
from pathlib import Path

try:
    import yaml
except ImportError:
    print("error: PyYAML is required; install the pinned CI requirements", file=sys.stderr)
    sys.exit(2)

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTER = "policies/security-exceptions.yaml"
DOC = "docs/security-exceptions.md"
DOC_KO = "docs/security-exceptions-ko.md"
KAFKA_GATE = "scripts/ci/check-kafka-listener-security.py"
START = "<!-- security-exceptions-summary:start -->"
END = "<!-- security-exceptions-summary:end -->"
PENDING = "pending-owner-decision"
NONE_RECORDED = "none-recorded"
MARKERS = (PENDING, NONE_RECORDED)
KINDS = {"na", "exception", "closed"}
STATUSES = {
    "N/A",
    "N/A, review triggered",
    "proposed permanent (CHANGE.md Draft)",
    "accepted, gate-pinned",
    "pending owner confirmation",
    "interim",
    "closed",
}
# Register status vocabulary -> the only kind it may describe.
STATUS_KIND = {
    "N/A": "na",
    "N/A, review triggered": "na",
    "proposed permanent (CHANGE.md Draft)": "exception",
    "accepted, gate-pinned": "exception",
    "pending owner confirmation": "exception",
    "interim": "exception",
    "closed": "closed",
}
ID_RE = re.compile(r"SE-\d{3}")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*")
EVIDENCE_RE = re.compile(r"([^#\s]+)(?:#L(\d+)(?:-L(\d+))?)?")
TOP_KEYS = {"schema_version", "entries"}
COMMON = {"id", "title", "control", "scope", "status", "kind", "owner", "owner_source",
          "owner_confirmed", "rationale", "mitigation", "evidence", "summary"}
OPTIONAL = {"review_trigger", "gate_source", "owner_gap"}
KIND_KEYS = {
    "na": {"expires_on", "date_confirmed"},
    "exception": {"expires_on", "date_confirmed", "expiry"},
    "closed": {"closed_on"},
}
SUMMARY_KEYS = {"trigger", "status_note", "ko"}
SUMMARY_KO_KEYS = {"control", "scope", "trigger", "status_note"}
HEADERS = {
    "en": ("| ID | Control / requirement | Scope | Status | Expiry or review trigger |",
           "|---|---|---|---|---|"),
    "ko": ("| ID | 통제 / 요구사항 | 범위 | 상태 | 만료 또는 재검토 트리거 |",
           "|---|---|---|---|---|"),
}


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# Reuse the evidence-map gate's path-safety rule (relative, inside the repo, regular file, no symlink).
safe_file = _load_module("control_evidence_map", REPO_ROOT / "scripts/ci/check-control-evidence-map.py").safe_file


def kafka_review_by(root: Path = REPO_ROOT) -> set[str]:
    """The review_by dates of the Kafka listener gate's BASELINE (empty set when the debt is cleared)."""
    module = _load_module("kafka_listener_security", root / KAFKA_GATE)
    return {str(entry.get("review_by")) for entry in module.BASELINE.values()}


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys (the last one would silently win)."""


def _construct_mapping(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise ValueError(f"duplicate key {key!r} (line {key_node.start_mark.line + 1})")
        seen.add(key)
    return yaml.SafeLoader.construct_mapping(loader, node, deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)


def load(root: Path = REPO_ROOT) -> dict:
    path = root / REGISTER
    try:
        data = yaml.load(path.read_text(encoding="utf-8"), Loader=_StrictLoader)  # noqa: S506 - SafeLoader subclass
    except yaml.YAMLError as error:
        raise ValueError(f"{REGISTER}: invalid YAML: {error}") from error
    except ValueError as error:
        raise ValueError(f"{REGISTER}: {error}") from error
    if not isinstance(data, dict):
        raise ValueError(f"{REGISTER}: top level must be a mapping")
    return data


def parse_date(value: object, where: str) -> datetime.date:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        raise ValueError(f"{where} must be a quoted YYYY-MM-DD string, got {value!r}")
    try:
        return datetime.date.fromisoformat(value)
    except ValueError as error:
        raise ValueError(f"{where} is not a valid date: {value!r}") from error


def _text(entry: dict, key: str, where: str) -> str:
    value = entry.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: {key} must be a non-empty string")
    return value


def _cell(value: str, where: str) -> str:
    if "|" in value or "\n" in value:
        raise ValueError(f"{where}: table cell must not contain '|' or a newline")
    return value


def check_evidence_path(root: Path, ref: object, where: str) -> None:
    if not isinstance(ref, str):
        raise ValueError(f"{where}: evidence path must be a string, got {ref!r}")
    match = EVIDENCE_RE.fullmatch(ref)
    if not match:
        raise ValueError(f"{where}: malformed evidence reference {ref!r} (path[#Lx[-Ly]])")
    rel, first, last = match.groups()
    if not safe_file(root, rel):
        raise ValueError(f"{where}: evidence file does not exist or is unsafe: {rel}")
    if first:
        lines = len((root / rel).read_text(encoding="utf-8").splitlines())
        lo, hi = int(first), int(last or first)
        if not 1 <= lo <= hi <= lines:
            raise ValueError(f"{where}: anchor #L{first}{'-L' + last if last else ''} is outside {rel} ({lines} lines)")


def check_entry(root: Path, entry: object, today: datetime.date) -> dict:
    if not isinstance(entry, dict):
        raise ValueError(f"{REGISTER}: every entry must be a mapping")
    eid = entry.get("id")
    if not isinstance(eid, str) or not ID_RE.fullmatch(eid):
        raise ValueError(f"{REGISTER}: malformed id {eid!r} (want SE-NNN)")
    kind = entry.get("kind")
    if kind not in KINDS:
        raise ValueError(f"{eid}: kind must be one of {sorted(KINDS)}, got {kind!r}")
    allowed = COMMON | OPTIONAL | KIND_KEYS[kind]
    unknown = sorted(set(entry) - allowed)
    if unknown:
        raise ValueError(f"{eid}: unknown or kind-disallowed field(s) for kind {kind}: {', '.join(unknown)}")
    missing = sorted(key for key in COMMON if key not in entry)
    if missing:
        raise ValueError(f"{eid}: missing required field(s): {', '.join(missing)}")
    for key in ("title", "control", "scope", "rationale", "mitigation", "owner_source"):
        _text(entry, key, eid)
    for key in ("title", "control", "scope"):
        _cell(entry[key], f"{eid} {key}")
    if entry["status"] not in STATUSES:
        raise ValueError(f"{eid}: status {entry['status']!r} is not in the register vocabulary")
    if STATUS_KIND[entry["status"]] != kind:
        raise ValueError(f"{eid}: status {entry['status']!r} requires kind {STATUS_KIND[entry['status']]}, got {kind}")
    if entry["status"] == "accepted, gate-pinned" and "gate_source" not in entry:
        raise ValueError(f"{eid}: status 'accepted, gate-pinned' needs gate_source")
    if entry["status"] == "pending owner confirmation" and (
            entry.get("owner_confirmed") is True or entry.get("date_confirmed") is True):
        raise ValueError(f"{eid}: status 'pending owner confirmation' contradicts owner_confirmed/date_confirmed true")
    owner = entry["owner"]
    if not isinstance(owner, str) or not OWNER_RE.fullmatch(owner):
        raise ValueError(f"{eid}: owner must be a login or 'unrecorded', got {owner!r}")
    if not isinstance(entry["owner_confirmed"], bool):
        raise ValueError(f"{eid}: owner_confirmed must be a boolean")
    if owner == "unrecorded" and entry["owner_confirmed"]:
        raise ValueError(f"{eid}: an unrecorded owner cannot be confirmed")
    if "owner_gap" in entry:
        if entry["owner_gap"] is not True or owner != "unrecorded" or kind != "exception":
            raise ValueError(f"{eid}: owner_gap may only be true, on an open exception whose owner is 'unrecorded'")
    elif owner == "unrecorded" and kind == "exception":
        raise ValueError(f"{eid}: an open exception with owner 'unrecorded' needs owner_gap: true")
    if "review_trigger" in entry:
        _text(entry, "review_trigger", eid)
    evidence = entry["evidence"]
    if not isinstance(evidence, list) or not evidence:
        raise ValueError(f"{eid}: evidence must be a non-empty list of repository paths")
    for ref in evidence:
        check_evidence_path(root, ref, eid)
    if "gate_source" in entry:
        if not isinstance(entry["gate_source"], str) or not safe_file(root, entry["gate_source"]):
            raise ValueError(f"{eid}: gate_source does not exist or is unsafe: {entry['gate_source']!r}")

    summary = entry["summary"]
    if not isinstance(summary, dict) or set(summary) - SUMMARY_KEYS or "trigger" not in summary or "ko" not in summary:
        raise ValueError(f"{eid}: summary needs trigger and ko (optional status_note), nothing else")
    ko = summary["ko"]
    if not isinstance(ko, dict) or set(ko) - SUMMARY_KO_KEYS or not {"control", "scope", "trigger"} <= set(ko):
        raise ValueError(f"{eid}: summary.ko needs control, scope and trigger (optional status_note), nothing else")
    for label, block, keys in (("summary", summary, ("trigger", "status_note")),
                               ("summary.ko", ko, ("control", "scope", "trigger", "status_note"))):
        for key in keys:
            if key in block:
                _cell(_text(block, key, f"{eid} {label}"), f"{eid} {label}.{key}")

    if "date_confirmed" in entry and "expires_on" not in entry:
        raise ValueError(f"{eid}: date_confirmed without expires_on")
    if "expires_on" in entry:
        expires = parse_date(entry["expires_on"], f"{eid}: expires_on")
        if not isinstance(entry.get("date_confirmed"), bool):
            raise ValueError(f"{eid}: expires_on needs date_confirmed (true/false)")
        if expires < today:
            state = "confirmed" if entry["date_confirmed"] else "unconfirmed"
            raise ValueError(f"{eid}: expires_on {expires} ({state}) has passed (today {today}); "
                             f"close the entry or record a reviewed re-approval")
        if entry["expires_on"] not in summary["trigger"]:
            raise ValueError(f"{eid}: summary trigger must show expires_on {entry['expires_on']}")
    if kind == "exception":
        has_date, has_marker = "expires_on" in entry, "expiry" in entry
        if has_date == has_marker:
            raise ValueError(f"{eid}: an exception needs exactly one of expires_on or expiry: {'|'.join(MARKERS)}")
        if has_marker and entry["expiry"] not in MARKERS:
            raise ValueError(f"{eid}: expiry must be one of {MARKERS}, got {entry['expiry']!r}")
        if entry.get("expiry") == PENDING and "review_trigger" not in entry:
            raise ValueError(f"{eid}: expiry {PENDING} needs the review_trigger the register records")
        if entry.get("expiry") == NONE_RECORDED and "review_trigger" in entry:
            raise ValueError(f"{eid}: expiry {NONE_RECORDED} contradicts a recorded review_trigger")
    elif kind == "na":
        if "review_trigger" not in entry:
            raise ValueError(f"{eid}: an N/A entry needs review_trigger")
    else:
        if "closed_on" not in entry:
            raise ValueError(f"{eid}: a closed entry needs closed_on")
        closed = parse_date(entry["closed_on"], f"{eid}: closed_on")
        if closed > today:
            raise ValueError(f"{eid}: closed_on {closed} is in the future (today {today})")
    return entry


def check_register(root: Path, data: dict, today: datetime.date) -> list[dict]:
    unknown = sorted(set(data) - TOP_KEYS)
    if unknown:
        raise ValueError(f"{REGISTER}: unknown top-level key(s): {', '.join(unknown)}")
    version = data.get("schema_version")
    if type(version) is not int or version != 1:  # bool is an int subclass; reject it explicitly
        raise ValueError(f"{REGISTER}: schema_version must be 1")
    entries = data.get("entries")
    if not isinstance(entries, list) or not entries:
        raise ValueError(f"{REGISTER}: entries must be a non-empty list")
    checked = [check_entry(root, entry, today) for entry in entries]
    ids = [entry["id"] for entry in checked]
    duplicates = sorted({eid for eid in ids if ids.count(eid) > 1})
    if duplicates:
        raise ValueError(f"{REGISTER}: duplicate id(s): {', '.join(duplicates)}")
    if ids != sorted(ids):
        raise ValueError(f"{REGISTER}: entries must be in ascending id order")
    return checked


def check_kafka(entries: list[dict], review_by: set[str]) -> None:
    kafka = [e for e in entries if e.get("gate_source") == KAFKA_GATE]
    if not review_by:
        if any(e["kind"] != "closed" for e in kafka):
            raise ValueError(f"{KAFKA_GATE} BASELINE is empty; close the Kafka listener entry")
        return
    if len(review_by) != 1:
        raise ValueError(f"{KAFKA_GATE} BASELINE has differing review_by dates {sorted(review_by)}; "
                         f"the register holds one SE-014 date")
    open_kafka = [e for e in kafka if e["kind"] != "closed"]
    if len(open_kafka) != 1:
        raise ValueError(f"exactly one open entry must have gate_source {KAFKA_GATE} "
                         f"while its BASELINE is non-empty (found {len(open_kafka)})")
    (date,) = review_by
    if open_kafka[0].get("expires_on") != date:
        raise ValueError(f"{open_kafka[0]['id']}: expires_on {open_kafka[0].get('expires_on')!r} differs from "
                         f"review_by {date} in {KAFKA_GATE}")


def slug(heading: str) -> str:
    """GitHub heading anchor: lower-case, drop punctuation except '-' and '_', spaces to '-'."""
    return re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")


def _status_cell(status: str, note: str | None) -> str:
    cell = f"`{status}`"
    if note:
        cell += note if note.startswith(",") else f" {note}"
    return cell


def render_summary(entries: list[dict], lang: str) -> str:
    lines = list(HEADERS[lang])
    for e in entries:
        s = e["summary"]
        if lang == "en":
            link = f"[{e['id']}](#{slug(e['id'] + ' ' + e['title'])})"
            row = (link, e["control"], e["scope"], _status_cell(e["status"], s.get("status_note")), s["trigger"])
        else:
            ko = s["ko"]
            link = f"[{e['id']}](#{e['id'].lower()})"
            row = (link, ko["control"], ko["scope"], _status_cell(e["status"], ko.get("status_note")), ko["trigger"])
        lines.append("| " + " | ".join(row) + " |")
    kinds = {k: [e for e in entries if e["kind"] == k] for k in ("na", "exception", "closed")}
    dated = [e for e in kinds["exception"] if "expires_on" in e]
    pending = [e for e in kinds["exception"] if e.get("expiry") == PENDING]
    unbounded = ", ".join(e["id"] for e in kinds["exception"] if e.get("expiry") == NONE_RECORDED) or None
    owner_gap = ", ".join(e["id"] for e in kinds["exception"] if e.get("owner_gap")) or None
    dated_ok = sum(1 for e in dated if e["date_confirmed"])
    owners_ok = sum(1 for e in entries if e["owner_confirmed"])
    if lang == "en":
        lines += ["", (f"{len(entries)} entries by kind: {len(kinds['na'])} `na`, {len(kinds['exception'])} "
                       f"`exception` ({len(dated)} with an `expires_on` date, {dated_ok} of them confirmed; "
                       f"{len(pending)} with `expiry: {PENDING}`; "
                       f"{len(kinds['exception']) - len(dated) - len(pending)} with `expiry: {NONE_RECORDED}`), "
                       f"{len(kinds['closed'])} `closed`. "
                       f"Open exceptions with no time bound recorded: {unbounded or 'none'}. "
                       f"Open exceptions with no owner recorded (`owner_gap`): {owner_gap or 'none'}. "
                       f"Owner confirmed: {owners_ok} of {len(entries)}. Generated from "
                       f"[`{REGISTER}`](../{REGISTER}).")]
    else:
        lines += ["", (f"종류별 항목 {len(entries)}개: `na` {len(kinds['na'])}, `exception` "
                       f"{len(kinds['exception'])}(`expires_on` 날짜 있음 {len(dated)}, 그중 확인됨 {dated_ok}; "
                       f"`expiry: {PENDING}` {len(pending)}; "
                       f"`expiry: {NONE_RECORDED}` {len(kinds['exception']) - len(dated) - len(pending)}), "
                       f"`closed` {len(kinds['closed'])}. "
                       f"시간 제한이 기록되지 않은 열린 예외: {unbounded or '없음'}. "
                       f"소유자가 기록되지 않은 열린 예외(`owner_gap`): {owner_gap or '없음'}. "
                       f"소유자 확인: {len(entries)}개 중 {owners_ok}. "
                       f"[`{REGISTER}`](../{REGISTER})에서 생성.")]
    return "\n".join(lines)


def _split(text: str, rel: str) -> tuple[str, str, str]:
    if text.count(START) != 1 or text.count(END) != 1 or text.index(START) > text.index(END):
        raise ValueError(f"{rel}: needs exactly one {START} ... {END} pair")
    head, rest = text.split(START, 1)
    body, tail = rest.split(END, 1)
    return head, body, tail


def check_doc(root: Path, rel: str, entries: list[dict], lang: str) -> list[str]:
    text = (root / rel).read_text(encoding="utf-8")
    errors = []
    _head, body, _tail = _split(text, rel)
    expected = render_summary(entries, lang)
    if body.strip("\n") != expected:
        diff = difflib.unified_diff(body.strip("\n").splitlines(), expected.splitlines(),
                                    fromfile=rel, tofile=f"rendered-{lang}", lineterm="")
        errors.append(f"{rel}: Summary table is stale; run check-security-exceptions.py --write\n"
                      + "\n".join(list(diff)[:20]))
    headings = re.findall(r"^### (SE-\d{3})\b(.*)$", text, re.MULTILINE)
    seen = [h[0] for h in headings]
    ids = [e["id"] for e in entries]
    for eid in sorted(set(seen) - set(ids)):
        errors.append(f"{rel}: heading ### {eid} has no entry in {REGISTER}")
    for eid in sorted({x for x in seen if seen.count(x) > 1}):
        errors.append(f"{rel}: duplicate heading ### {eid}")
    for e in entries:
        if e["id"] not in seen:
            errors.append(f"{rel}: missing heading ### {e['id']}")
            continue
        if lang == "en":
            title = next(t for i, t in headings if i == e["id"]).strip()
            if title != e["title"]:
                errors.append(f"{rel}: heading ### {e['id']} {title!r} differs from title {e['title']!r}")
        elif f'<a id="{e["id"].lower()}"></a>' not in text:
            errors.append(f"{rel}: missing anchor <a id=\"{e['id'].lower()}\"></a>")
    return errors


def check(root: Path = REPO_ROOT, today: datetime.date | None = None,
          review_by: set[str] | None = None) -> list[dict]:
    today = today or datetime.date.today()
    entries = check_register(root, load(root), today)
    check_kafka(entries, kafka_review_by(root) if review_by is None else review_by)
    errors = check_doc(root, DOC, entries, "en") + check_doc(root, DOC_KO, entries, "ko")
    if errors:
        raise ValueError("\n".join(errors))
    return entries


def write(root: Path = REPO_ROOT, today: datetime.date | None = None) -> None:
    today = today or datetime.date.today()
    entries = check_register(root, load(root), today)
    for rel, lang in ((DOC, "en"), (DOC_KO, "ko")):
        path = root / rel
        head, _body, tail = _split(path.read_text(encoding="utf-8"), rel)
        path.write_text(f"{head}{START}\n{render_summary(entries, lang)}\n{END}{tail}", encoding="utf-8")
        print(f"Wrote Summary table: {rel}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--write", action="store_true", help="regenerate the Summary tables in both docs")
    parser.add_argument("--today", help="override today's date (YYYY-MM-DD) for the expiry check")
    args = parser.parse_args(argv)
    try:
        today = parse_date(args.today, "--today") if args.today else None
        if args.write:
            write(today=today)
        entries = check(today=today)
    except (OSError, UnicodeError, ValueError) as error:
        print(f"Security exception register FAIL: {error}", file=sys.stderr)
        return 1
    counts = {k: sum(1 for e in entries if e["kind"] == k) for k in sorted(KINDS)}
    print(f"Security exception register OK: {len(entries)} entries {counts}; Summary tables in sync")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
