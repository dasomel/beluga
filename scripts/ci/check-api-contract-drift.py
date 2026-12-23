#!/usr/bin/env python3
"""Compare response contracts in a bounded OpenAPI JSON profile (Issue #78)."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import contract_tree  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "contracts/apis/mock-rest"
METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}
ANNOTATIONS = {"title", "description", "example", "examples", "deprecated", "default"}
SCHEMA_KEYS = ANNOTATIONS | {"type", "properties", "required", "items", "nullable"}
OPENAPI_REFS = "#/components/schemas/"
REGISTERED_REFS = "#/$defs/"
REGISTERED_MARKER = "json-schema/v1"
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}


def mapping(value, where):
    if not isinstance(value, dict):
        raise ValueError(f"{where}: expected object")
    return value


def nonempty_string(value, where):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: expected non-empty string")
    return value


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load(path):
    return mapping(json.loads(path.read_text(encoding="utf-8"),
                              object_pairs_hook=unique_object), str(path))


def schema(value, doc, where, version, stack=(), refs=OPENAPI_REFS):
    value = mapping(value, where)
    if "$ref" in value:
        ref = value["$ref"]
        # D1: local schema refs only; no network/file reads or recursive expansion.
        # Cost: recursive/external contracts need a reviewed adapter; extend here later.
        if (not isinstance(ref, str) or not ref.startswith(refs)
                or set(value) != {"$ref"} or ref in stack):
            raise ValueError(f"{where}: unsupported/cyclic schema reference {ref!r}")
        target = doc
        try:
            for token in ref[2:].split("/"):
                target = target[token.replace("~1", "/").replace("~0", "~")]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"{where}: unresolved reference {ref}") from exc
        return schema(target, doc, where, version, (*stack, ref), refs)
    unknown = set(value) - SCHEMA_KEYS
    if unknown:
        raise ValueError(f"{where}: unsupported schema keywords: {', '.join(sorted(unknown))}")
    kind = value.get("type")
    kinds = kind if isinstance(kind, list) else [kind]
    if (not kinds or any(not isinstance(k, str) or k not in TYPES for k in kinds)
            or len(set(kinds)) != len(kinds)):
        raise ValueError(f"{where}: explicit valid type required")
    if version.startswith("3.0.") and (isinstance(kind, list) or "null" in kinds):
        raise ValueError(f"{where}: OpenAPI 3.0 requires nullable rather than null types")
    if "nullable" in value:
        if not version.startswith("3.0.") or not isinstance(value["nullable"], bool):
            raise ValueError(f"{where}: nullable is a boolean for OpenAPI 3.0 only")
        if value["nullable"]:
            kinds = [*kinds, "null"]
    props = mapping(value.get("properties", {}), where + "/properties")
    required = value.get("required", [])
    if (not isinstance(required, list) or any(not isinstance(k, str) for k in required)
            or len(set(required)) != len(required) or set(required) - set(props)):
        raise ValueError(f"{where}: required must name distinct declared properties")
    if (props or "required" in value or "properties" in value) and "object" not in kinds:
        raise ValueError(f"{where}: properties/required require object type")
    result = {"type": sorted(kinds), "required": sorted(required), "properties": {}}
    for name, child in sorted(props.items()):
        result["properties"][name] = schema(child, doc, f"{where}/properties/{name}", version, stack, refs)
    if "array" in kinds:
        if "items" not in value:
            raise ValueError(f"{where}: array requires items")
        result["items"] = schema(value["items"], doc, where + "/items", version, stack, refs)
    elif "items" in value:
        raise ValueError(f"{where}: items requires array type")
    return result


def contract_format(doc):
    """Return "openapi" or "registered" (JSON-Schema contract without an OpenAPI document)."""
    if "beluga-contract" in doc:
        if "openapi" in doc:
            raise ValueError("document mixes openapi and beluga-contract markers")
        return "registered"
    return "openapi"


def inventory(doc):
    if contract_format(doc) == "registered":
        return inventory_registered(doc)
    return inventory_openapi(doc)


def contract_info(doc):
    info = mapping(doc.get("info"), "info")
    for key in ("title", "version"):
        nonempty_string(info.get(key), "info/" + key)
    return info


def parse_version(value, where):
    match = SEMVER.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError(f"{where}: contract version must be MAJOR.MINOR.PATCH, got {value!r}")
    return tuple(int(part) for part in match.groups())


def inventory_registered(doc):
    # Registered JSON-Schema contract (no OpenAPI document): the same bounded schema
    # profile, normalized to the inventory shape that compare() understands.
    if doc["beluga-contract"] != REGISTERED_MARKER:
        raise ValueError(f"beluga-contract: unsupported format {doc['beluga-contract']!r}")
    unknown = set(doc) - {"beluga-contract", "info", "x-beluga-source", "operations", "$defs"}
    if unknown:
        raise ValueError(f"unsupported top-level keys: {', '.join(sorted(unknown))}")
    contract_info(doc)
    operations = mapping(doc.get("operations"), "operations")
    result = {}
    for op_id, operation in sorted(operations.items()):
        nonempty_string(op_id, "operations key")
        where = f"OPERATION {op_id}"
        operation = mapping(operation, where)
        extra = set(operation) - {"description", "responses"}
        if extra:
            raise ValueError(f"{where}: unsupported keys: {', '.join(sorted(extra))}")
        responses = mapping(operation.get("responses"), where + "/responses")
        if not responses:
            raise ValueError(f"{where}: responses must not be empty")
        entry = {"operationId": op_id, "responses": {}}
        for status, response in sorted(responses.items()):
            if not re.fullmatch(r"[1-5](?:\d{2}|XX)|default", status):
                raise ValueError(f"{where}: invalid response status {status}")
            loc = f"{where}/responses/{status}"
            response = mapping(response, loc)
            extra = set(response) - {"description", "schema"}
            if extra:
                raise ValueError(f"{loc}: unsupported keys: {', '.join(sorted(extra))}")
            nonempty_string(response.get("description"), loc + "/description")
            media = {}
            if "schema" in response:
                media["application/json"] = schema(response["schema"], doc, loc, "3.1.0",
                                                   refs=REGISTERED_REFS)
            entry["responses"][status] = media
        result[where] = entry
    if not result:
        raise ValueError("operations: at least one operation required")
    return result


def inventory_openapi(doc):
    version = doc.get("openapi")
    if not isinstance(version, str) or not re.fullmatch(r"3\.[01]\.\d+", version):
        raise ValueError("openapi: supported versions are 3.0.x and 3.1.x")
    contract_info(doc)
    paths = mapping(doc.get("paths"), "paths")
    result, ids = {}, set()
    for path, item in sorted(paths.items()):
        if not path.startswith("/"):
            raise ValueError(f"paths/{path}: path must start with /")
        item = mapping(item, path)
        if "$ref" in item:
            raise ValueError(f"{path}: path references unsupported")
        for method in sorted(METHODS & set(item)):
            where = f"{method.upper()} {path}"
            operation = mapping(item[method], where)
            op_id = nonempty_string(operation.get("operationId"), where + "/operationId")
            if op_id in ids:
                raise ValueError(f"{where}: duplicate operationId {op_id}")
            ids.add(op_id)
            responses = mapping(operation.get("responses"), where + "/responses")
            if not responses:
                raise ValueError(f"{where}: responses must not be empty")
            entry = {"operationId": op_id, "responses": {}}
            for status, response in sorted(responses.items()):
                if not re.fullmatch(r"[1-5](?:\d{2}|XX)|default", status):
                    raise ValueError(f"{where}: invalid response status {status}")
                loc = f"{where}/responses/{status}"
                response = mapping(response, loc)
                if "$ref" in response:
                    raise ValueError(f"{loc}: response references unsupported")
                nonempty_string(response.get("description"), loc + "/description")
                content = mapping(response.get("content", {}), loc + "/content")
                media = {}
                for mime, body in sorted(content.items()):
                    body = mapping(body, loc + "/" + mime)
                    media[mime] = schema(body.get("schema"), doc, loc + "/" + mime, version)
                entry["responses"][status] = media
            result[where] = entry
    if not result:
        raise ValueError("paths: at least one operation required")
    return result


def compare_schema(old, new, where, changes):
    def add(level, detail):
        changes.append((level, where, detail))

    if old["type"] != new["type"]:
        add("BREAKING", f"type changed {old['type']} -> {new['type']}")
    a, b = old["properties"], new["properties"]
    for name in sorted(a.keys() - b.keys()):
        changes.append(("BREAKING", where + "/properties/" + name, "field removed"))
    # D2: response-consumer policy: added fields are additive, lost guarantees break.
    # Cost: request compatibility is not checked; add a separate directional policy later.
    for name in sorted(b.keys() - a.keys()):
        changes.append(("NON_BREAKING", where + "/properties/" + name, "field added"))
    for name in sorted(a.keys() & b.keys()):
        compare_schema(a[name], b[name], where + "/properties/" + name, changes)
    for name in sorted(set(old["required"]) ^ set(new["required"])):
        level = "BREAKING" if name in old["required"] else "NON_BREAKING"
        add(level, f"required guarantee {'removed' if level == 'BREAKING' else 'added'}: {name}")
    if "items" in old and "items" in new:
        compare_schema(old["items"], new["items"], where + "/items", changes)


def compare(old, new):
    changes = []
    for operation in sorted(old.keys() - new.keys()):
        changes.append(("BREAKING", operation, "operation removed"))
    for operation in sorted(new.keys() - old.keys()):
        changes.append(("NON_BREAKING", operation, "operation added"))
    for operation in sorted(old.keys() & new.keys()):
        a, b = old[operation], new[operation]
        if a["operationId"] != b["operationId"]:
            changes.append(("BREAKING", operation, "operationId changed"))
        for status in sorted(a["responses"].keys() | b["responses"].keys()):
            where = f"{operation}/responses/{status}"
            if status not in a["responses"]:
                # New error/status alternatives can break consumers; review conservatively.
                changes.append(("BREAKING", where, "response added; review required"))
                continue
            if status not in b["responses"]:
                changes.append(("BREAKING", where, "response removed"))
                continue
            am, bm = a["responses"][status], b["responses"][status]
            for mime in sorted(am.keys() - bm.keys()):
                changes.append(("BREAKING", where + "/" + mime, "media type removed"))
            for mime in sorted(bm.keys() - am.keys()):
                changes.append(("NON_BREAKING", where + "/" + mime, "media type added"))
            for mime in sorted(am.keys() & bm.keys()):
                compare_schema(am[mime], bm[mime], where + "/" + mime, changes)
    return changes


def version_rule(base_doc, new_doc):
    """Breaking changes must raise the contract version; a lower version always fails."""
    if contract_format(base_doc) != contract_format(new_doc):
        raise ValueError("base and current contracts use different formats")
    changes = compare(inventory(base_doc), inventory(new_doc))
    old = parse_version(contract_info(base_doc)["version"], "base info/version")
    new = parse_version(contract_info(new_doc)["version"], "current info/version")
    breaking = any(level == "BREAKING" for level, _, _ in changes)
    shown = (".".join(map(str, old)), ".".join(map(str, new)))
    if new < old:
        return changes, f"contract version decreased {shown[0]} -> {shown[1]}"
    if breaking and new == old:
        return changes, f"breaking change requires a contract version increase (still {shown[1]})"
    return changes, None


CONTRACT_NAMES = ("openapi.json", "contract.json")
CONTRACT_SUFFIXES = {".json", ".yaml", ".yml"}
OBSERVED = re.compile(r"observed-[^/]+\.json")
BASE_CONTRACT = re.compile(r"contracts/apis/[^/]+/(?:openapi|contract)\.json")


def git(root, *args):
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)


def relative_to_root(declared, root):
    try:
        return declared.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError(f"{declared}: contract must live inside the repository root") from exc


def shown_path(path, root):
    try:
        return relative_to_root(path, root)
    except ValueError:
        return str(path)


def check_ref(root, ref):
    if git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode:
        raise ValueError(f"base ref {ref!r} does not resolve to a commit")


def base_document(root, ref, relative):
    shown = git(root, "show", f"{ref}:{relative}")
    if shown.returncode:
        raise ValueError(f"git show {ref}:{relative} failed: {shown.stderr.strip()}")
    return mapping(json.loads(shown.stdout, object_pairs_hook=unique_object), f"{ref}:{relative}")


def load_base(declared, root, ref, base_file):
    """Return the base contract document, or None when the contract is new at the base ref."""
    if base_file:
        return load(base_file)
    relative = relative_to_root(declared, root)
    check_ref(root, ref)
    contract_tree.base_files(root, ref)  # rejects a symlink under contracts/ at the base
    if git(root, "cat-file", "-e", f"{ref}:{relative}").returncode:
        return None
    return base_document(root, ref, relative)


def base_contract_paths(root, ref):
    return sorted(p for p in contract_tree.base_files(root, ref) if BASE_CONTRACT.fullmatch(p))


def fork_point(root, ref):
    """The commit this checkout diverged from ref (git merge-base ref HEAD).

    Renames and removals are what this change did since its fork point. Enumerating base
    contracts at ref directly would make contracts added on ref after a stale branch forked
    look "gone" locally. In PR CI HEAD is the merge ref, whose merge-base with the base ref is
    the base tip, so the result there equals ref. Without a merge base (for example a shallow
    clone) that difference cannot be told apart, so this fails closed.
    """
    merged = git(root, "merge-base", ref, "HEAD")
    if merged.returncode or not merged.stdout.strip():
        raise ValueError(f"cannot determine the merge base: no merge base of {ref} and HEAD; fetch full history")
    return merged.stdout.strip()


def current_titles(root):
    """info.title of every readable contracts/apis/<dir>/ declared contract in the working tree."""
    titles = set()
    kept = contract_tree.files(root)
    for directory in sorted(d for d in (root / "contracts/apis").glob("*/") if d.is_dir()):
        for name in CONTRACT_NAMES:
            if (directory / name).relative_to(root).as_posix() in kept:
                try:
                    titles.add(contract_info(load(directory / name))["title"])
                except (OSError, UnicodeError, ValueError, TypeError):
                    pass  # an unreadable contract already fails discovery; its title counts as gone
    return titles


def predecessor_candidates(declared_doc, relative, root, ref):
    """Base contracts that a contract absent at the base ref may succeed (Issue #78).

    Contracts carry no stable id field, so identity is (path, info.title) and neither is
    trusted alone. Base contracts are read at the fork point (see fork_point). A base contract
    is a candidate predecessor when
      - its info.title equals the new contract's title (a rename/move that kept its title), or
      - its path no longer exists in the working tree, or
      - its info.title no longer appears anywhere in the working tree
    (in the last two cases its identity was lost, so its successor may carry any title,
    including a fresh one or another contract's old title, and may sit at any new path).
    The version rule then runs against EVERY candidate. Matching orphans by title only lets a
    title swap hide a breaking move; checking only the path lets a decoy placed at the old path
    hide it. Residual limit: if one file keeps BOTH the old path and the old title, the base is
    treated as continued there and a retitled copy at a new path is a new contract.
    Returns [(base path, base document, same_title)].
    """
    title = contract_info(declared_doc)["title"]
    base = fork_point(root, ref)
    live = current_titles(root)
    kept = contract_tree.files(root)
    result = []
    for path in base_contract_paths(root, base):
        if path == relative:
            continue
        doc = base_document(root, base, path)
        base_title = contract_info(doc)["title"]
        same_title = base_title == title
        if same_title or path not in kept or base_title not in live:
            result.append((path, doc, same_title))
    return result


def parse_acknowledgements(values):
    """--allow-new-contract / API_CONTRACT_ALLOW_NEW entries are BASE=NEW contract path pairs."""
    pairs = set()
    for value in (v.strip() for v in values):
        if not value:
            continue
        old, sep, new = value.partition("=")
        old, new = old.strip(), new.strip()
        if not sep or not BASE_CONTRACT.fullmatch(old) or not BASE_CONTRACT.fullmatch(new) or old == new:
            raise ValueError(f"acknowledgement {value!r} must be BASE=NEW, two different "
                             "contracts/apis/<dir>/(openapi|contract).json paths: the removed or "
                             "renamed base contract and the new contract it is compared with")
        pairs.add((old, new))
    return pairs


def removed_contracts(root, ref, declared, used):
    """(NOTICE lines, FAIL lines) for base contracts that this change removed (Issue #91).

    A contract is removed when its path (read at the fork point) is no longer in the working tree.
    Its successor is a declared contract at a new path that either satisfies the version rule
    against it or is the NEW side of a matched --allow-new-contract pair naming it. One new
    contract succeeds at most one removed contract. As in check-data-contracts.py, deletion
    itself has no approval record.
    """
    check_ref(root, ref)
    at = fork_point(root, ref)
    base_paths = base_contract_paths(root, at)
    kept = contract_tree.files(root)
    gone = {}
    for path in base_paths:
        if path in kept:
            continue
        try:  # an unreadable base contract cannot be judged: fail closed
            doc = base_document(root, at, path)
            inventory(doc)
            parse_version(contract_info(doc)["version"], "info/version")
        except (ValueError, TypeError) as exc:
            raise ValueError(f"base {at}: {path}: cannot read the removed contract: {exc}") from exc
        gone[path] = doc
    new = {}
    for contract in declared:
        relative = relative_to_root(contract, root)
        if relative not in base_paths:
            new[relative] = load(contract)

    def compatible(old, candidate):
        try:
            return version_rule(old, candidate)[1] is None
        except (ValueError, TypeError):
            return False

    def title(doc):
        return contract_info(doc)["title"]

    taken = {}  # successor path -> removed path (augmenting-path matching, order independent)

    def assign(path, seen):
        for successor, doc in sorted(new.items(), key=lambda kv: (title(kv[1]) != title(gone[path]), kv[0])):
            if successor in seen or not ((path, successor) in used or compatible(gone[path], doc)):
                continue
            seen.add(successor)
            if successor not in taken or assign(taken[successor], seen):
                taken[successor] = path
                return True
        return False

    failures = [f"FAIL: {path}: API contract removed: expected the file to stay, or a compatible "
                f"successor at a new path (version rule against {at}:{path}); actual: no contract at "
                "this path and no compatible successor of its own. Removal is not supported: keep the file"
                for path in sorted(gone) if not assign(path, set())]
    notices = [f"NOTICE: {successor} accepted as the successor of removed {path}, but info.title differs "
               f"({title(gone[path])!r} -> {title(new[successor])!r}); confirm that it replaces it"
               for successor, path in sorted(taken.items()) if title(gone[path]) != title(new[successor])]
    return notices, failures


def discover(root):
    """Return ([(declared, observed, [other observed-*.json])], [errors]) for contracts/apis/.

    The documented layout is flat: contracts/apis/<dir>/{openapi,contract}.json plus
    observed-*.json fixtures. Any file the gate would not read (nested below <dir>/, a JSON file
    directly in contracts/apis/, or an unrecognized JSON name) is an error, never skipped.
    Every problem is collected with its path so one bad contract does not hide the others.
    """
    base = root / "contracts/apis"
    found, errors, titles = [], [], {}
    if not base.is_dir():
        return [], ["contracts/apis: directory not found"]
    kept = contract_tree.files(root)
    for path in sorted(root / r for r in kept if r.startswith("contracts/apis/")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        depth = len(path.relative_to(base).parts)
        if depth > 2:
            errors.append(f"{rel}: nested file below a contract directory; the gate only reads "
                          "contracts/apis/<dir>/(openapi|contract).json and observed-*.json")
        elif path.suffix.lower() in CONTRACT_SUFFIXES and (depth == 1 or not (
                path.name in CONTRACT_NAMES or OBSERVED.fullmatch(path.name))):
            # Case-insensitive .json/.yaml/.yml outside the exact allowed names (for example
            # openapi.yaml, OpenAPI.json, observed-x.JSON) would be skipped, so they fail.
            # Other files (README.md and similar notes) are allowed.
            errors.append(f"{rel}: contract-like file the gate does not read; allowed are "
                          "contracts/apis/<dir>/openapi.json or contract.json and observed-*.json")
    directories = sorted(d for d in base.iterdir()
                         if d.is_dir() and not contract_tree.only_ignored(root, d, kept))
    if not directories:
        errors.append("contracts/apis: no contract directories found")
    for directory in directories:
        rel = directory.relative_to(root).as_posix()
        names = [n for n in CONTRACT_NAMES if f"{rel}/{n}" in kept]
        if not names:
            errors.append(f"{rel}: no declared contract (expected openapi.json or contract.json)")
            continue
        if len(names) > 1:
            errors.append(f"{rel}: both openapi.json and contract.json present; keep exactly one")
            continue
        declared = directory / names[0]
        try:
            title = contract_info(load(declared))["title"]
        except (OSError, UnicodeError, ValueError, TypeError) as exc:
            errors.append(f"{rel}/{names[0]}: invalid declared contract: {exc}")
            continue
        if title in titles:
            errors.append(f"{rel}: info.title {title!r} duplicates {titles[title]}; "
                          "titles identify a contract across renames and must be unique")
            continue
        titles[title] = rel
        additive = directory / "observed-additive.json"
        others = sorted(p for p in directory.glob("observed-*.json")
                        if p != additive and f"{rel}/{p.name}" in kept)
        found.append((declared, additive if f"{rel}/{additive.name}" in kept else declared, others))
    return found, errors


def check_contract(declared, observed, root, base_ref, base_file, require_base, allow_new=frozenset(),
                   used=None):
    """Return (output lines, failed) for one declared/observed pair; ValueError means exit 2.

    allow_new is a set of (base path, new path) acknowledgements; matched pairs are added to used.
    """
    used = set() if used is None else used
    declared_doc, observed_doc = load(declared), load(observed)
    if contract_format(declared_doc) != contract_format(observed_doc):
        raise ValueError("declared and observed contracts use different formats")
    old, new = inventory(declared_doc), inventory(observed_doc)
    changes = compare(old, new)
    version_problem, version_line, extra = None, None, []
    if base_ref or base_file:
        base_doc = load_base(declared, root, base_ref, base_file)
        if base_doc is None and base_ref:
            relative = relative_to_root(declared, root)
            candidates = predecessor_candidates(declared_doc, relative, root, base_ref)
            problems = []
            for path, doc, same_title in candidates:
                if (path, relative) in allow_new:
                    used.add((path, relative))
                    extra.append(f"WARNING: comparison of {relative} against base contract {path} "
                                 f"skipped by acknowledgement {path}={relative}")
                    continue
                if same_title:
                    extra.append(f"WARNING: {relative} matches base contract {path} by info.title; "
                                 "treated as a rename/move and compared against it")
                else:
                    extra.append(f"WARNING: base contract {path} no longer exists and {relative} is new "
                                 "at the base ref; it may be its successor (rename with a changed "
                                 "info.title), so it is compared against it")
                try:
                    _, problem = version_rule(doc, declared_doc)
                except ValueError as exc:
                    problem = f"cannot compare: {exc}"
                if problem:
                    problems.append(f"{problem} ({'renamed' if same_title else 'possible successor'} "
                                    f"from {path}; if the change is accepted, or {relative} is "
                                    f"unrelated to a contract that stays, acknowledge with --allow-new-contract "
                                    f"{path}={relative}, env API_CONTRACT_ALLOW_NEW)")
            version_problem = "; ".join(problems) or None
            if version_problem:
                version_line = f"VERSION: FAIL: {version_problem}"
            elif candidates:
                version_line = ("VERSION: PASS (new path; version rule satisfied against every "
                                "candidate base contract or acknowledged)")
            else:
                version_line = "VERSION: PASS (contract is new at the base ref; nothing to compare)"
        elif base_doc is None:
            version_line = "VERSION: PASS (contract is new at the base ref; nothing to compare)"
        else:
            _, version_problem = version_rule(base_doc, declared_doc)
            version_line = (f"VERSION: FAIL: {version_problem}" if version_problem else
                            "VERSION: PASS (version rule satisfied against base)")
    elif require_base:
        raise ValueError("base contract required (--base-ref/--base-file) but none supplied")
    else:
        version_line = "VERSION: SKIPPED (no base supplied)"
    lines = [*extra, *(f"{level}: {where}: {detail}" for level, where, detail in changes), version_line]
    breaking = sum(level == "BREAKING" for level, _, _ in changes)
    failed = bool(breaking or version_problem)
    lines.append(f"{'FAIL' if failed else 'PASS'}: {breaking} breaking, {len(changes) - breaking} non-breaking changes")
    return lines, failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--declared", type=Path, default=None)
    parser.add_argument("--observed", type=Path, default=None)
    parser.add_argument("--all", action="store_true",
                        help="check every contracts/apis/<dir>/ (declared openapi.json or contract.json "
                             "against observed-additive.json) with the version rule")
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--base-ref", default=os.environ.get("API_CONTRACT_BASE_REF") or None,
                       help="git ref holding the previous contract (env API_CONTRACT_BASE_REF)")
    group.add_argument("--base-file", type=Path,
                       default=Path(os.environ["API_CONTRACT_BASE_FILE"])
                       if os.environ.get("API_CONTRACT_BASE_FILE") else None,
                       help="previous contract copy (env API_CONTRACT_BASE_FILE)")
    parser.add_argument("--require-base", action="store_true",
                        default=os.environ.get("API_CONTRACT_REQUIRE_BASE") == "1",
                        help="fail closed when no base is supplied (CI; env API_CONTRACT_REQUIRE_BASE=1)")
    parser.add_argument("--allow-new-contract", action="append", metavar="BASE=NEW",
                        default=[p for p in os.environ.get("API_CONTRACT_ALLOW_NEW", "").split(",") if p],
                        help="accept the new contract NEW without comparing it with the base contract BASE "
                             "(unrelated, or the break is accepted). If BASE is removed, NEW also counts "
                             "as its successor; one NEW replaces one removed contract (repeatable; env "
                             "API_CONTRACT_ALLOW_NEW, comma separated)")
    args = parser.parse_args()
    if args.all and (args.declared or args.observed or args.base_file):
        parser.error("--all cannot be combined with --declared/--observed/--base-file")
    root = args.root
    status, used = 0, set()
    try:
        acks = parse_acknowledgements(args.allow_new_contract)
        contract_tree.files(root)  # rejects a symlink under contracts/ in every mode
        if args.all:
            jobs, errors = discover(root)
            for error in errors:  # every invalid contract is reported, each with its path
                print(f"ERROR: {error}", file=sys.stderr)
                status = 2
        else:
            declared = args.declared or FIXTURE / "openapi.json"
            jobs = [(declared, args.observed or FIXTURE / "observed-additive.json", [])]
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for declared, observed, negatives in jobs:
        try:
            for other in negatives:  # negative fixtures must stay well-formed
                other_doc = load(other)
                if contract_format(load(declared)) != contract_format(other_doc):
                    raise ValueError(f"{other}: observed fixture uses a different format")
                inventory(other_doc)
            lines, failed = check_contract(declared, observed, root, args.base_ref, args.base_file,
                                           args.require_base, acks, used)
        except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
            print(f"ERROR: {shown_path(declared, root)}: {exc}", file=sys.stderr)
            status = 2
            continue
        if args.all:
            print(f"== {shown_path(declared, root)}")
        print("\n".join(lines))
        if failed and status == 0:
            status = 1
    if args.all and args.base_ref:
        try:
            notices, removed = removed_contracts(root, args.base_ref, [job[0] for job in jobs], used)
            for notice in notices:
                print(notice)
        except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            removed, status = [], 2
        if removed:
            print("\n".join(removed))
            status = status or 1
    for base, new in sorted(acks - used):
        print(f"WARNING: acknowledgement {base}={new} matched no comparison", file=sys.stderr)
    if args.all and status == 0:
        print(f"ALL: {len(jobs)} contract directories checked")
    return status


if __name__ == "__main__":
    sys.exit(main())
