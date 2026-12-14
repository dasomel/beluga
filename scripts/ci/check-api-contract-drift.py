#!/usr/bin/env python3
"""Compare response contracts in a bounded OpenAPI JSON profile (Issue #78)."""

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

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


def load_base(declared, root, ref, base_file):
    """Return the base contract document, or None when the contract is new at the base ref."""
    if base_file:
        return load(base_file)
    try:
        relative = declared.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise ValueError(f"{declared}: contract must live inside the repository root") from exc

    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)

    if git("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").returncode:
        raise ValueError(f"base ref {ref!r} does not resolve to a commit")
    if git("cat-file", "-e", f"{ref}:{relative}").returncode:
        return None
    shown = git("show", f"{ref}:{relative}")
    if shown.returncode:
        raise ValueError(f"git show {ref}:{relative} failed: {shown.stderr.strip()}")
    return mapping(json.loads(shown.stdout, object_pairs_hook=unique_object), f"{ref}:{relative}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--declared", type=Path, default=FIXTURE / "openapi.json")
    parser.add_argument("--observed", type=Path, default=FIXTURE / "observed-additive.json")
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
    args = parser.parse_args()
    try:
        declared_doc, observed_doc = load(args.declared), load(args.observed)
        if contract_format(declared_doc) != contract_format(observed_doc):
            raise ValueError("declared and observed contracts use different formats")
        old, new = inventory(declared_doc), inventory(observed_doc)
        changes = compare(old, new)
        version_problem, version_line = None, None
        if args.base_ref or args.base_file:
            base_doc = load_base(args.declared, args.root, args.base_ref, args.base_file)
            if base_doc is None:
                inventory(declared_doc)
                version_line = "VERSION: PASS (contract is new at the base ref; nothing to compare)"
            else:
                _, version_problem = version_rule(base_doc, declared_doc)
                version_line = (f"VERSION: FAIL: {version_problem}" if version_problem else
                                "VERSION: PASS (version rule satisfied against base)")
        elif args.require_base:
            raise ValueError("base contract required (--base-ref/--base-file) but none supplied")
        else:
            version_line = "VERSION: SKIPPED (no base supplied)"
    except (OSError, UnicodeError, ValueError, TypeError, RecursionError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    for level, where, detail in changes:
        print(f"{level}: {where}: {detail}")
    print(version_line)
    breaking = sum(level == "BREAKING" for level, _, _ in changes)
    failed = bool(breaking or version_problem)
    print(f"{'FAIL' if failed else 'PASS'}: {breaking} breaking, {len(changes) - breaking} non-breaking changes")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
