#!/usr/bin/env python3
"""Reject breaking changes to the /api/v1 OpenAPI snapshot (Issue #251, manager ADR-0010).

Unlike check-api-contract-drift.py this checks both directions: a request must keep accepting what it
accepted, a response must stay within what it promised. A keyword without a rule here fails closed.
Behaviour or meaning changes behind an unchanged schema, and undocumented endpoints, are not visible.
"""

import argparse
import importlib.util
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = "manager/packages/domain-api/openapi.v1.json"
_spec = importlib.util.spec_from_file_location(
    "api_contract_drift", Path(__file__).resolve().parent / "check-api-contract-drift.py")
drift = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(drift)

ANNOTATIONS = {"title", "description", "example", "examples", "summary", "tags", "deprecated",
               "externalDocs", "$comment"}
LOWER = ("minLength", "minimum", "exclusiveMinimum", "minItems")
UPPER = ("maxLength", "maximum", "exclusiveMaximum", "maxItems")
UNIONS = ("oneOf", "anyOf")
SCHEMA_RULES = ANNOTATIONS | {*LOWER, *UPPER, *UNIONS, "type", "format", "const", "enum", "pattern",
                              "properties", "required", "items", "additionalProperties", "allOf",
                              "discriminator"}
UNRECOGNISED = "unrecognised schema change"


def pointer(base, *tokens):
    return base + "".join("/" + str(t).replace("~", "~0").replace("/", "~1") for t in tokens)


def canonical(value):
    return json.dumps(value, sort_keys=True)


def deref(value, doc, where):
    """Follow local $ref; return (object, pointer). Keywords beside a $ref stay in force."""
    beside, seen = {}, set()
    while isinstance(value, dict) and "$ref" in value:
        ref = value["$ref"]
        if not isinstance(ref, str) or not ref.startswith("#/") or ref in seen:
            raise ValueError(f"{where}: unsupported or circular reference {ref!r}")
        seen.add(ref)
        for key, sibling in value.items():
            if key != "$ref":
                beside.setdefault(key, sibling)
        target = doc
        try:
            for token in ref[2:].split("/"):
                target = target[token.replace("~1", "/").replace("~0", "~")]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"{where}: unresolved reference {ref}") from exc
        value, where = target, ref
    if beside:
        value = drift.mapping(value, where)
        clash = {f"$ref sibling {k}": v for k, v in beside.items()
                 if k in value and canonical(value[k]) != canonical(v) and k not in ANNOTATIONS}
        value = {**beside, **value, **clash}
    return value, where


def expand(value, doc, seen=()):
    """value with every $ref inlined, to compare parts that have no rule of their own."""
    if isinstance(value, list):
        return [expand(v, doc, seen) for v in value]
    if not isinstance(value, dict):
        return value
    ref = value.get("$ref")
    if isinstance(ref, str):
        if ref in seen:
            return {"recursion": seen.index(ref)}
        value, seen = deref(value, doc, ref)[0], (*seen, ref)
    # A dict under an annotation name is a property of that name, so it stays.
    return {k: expand(v, doc, seen) for k, v in value.items()
            if k not in ANNOTATIONS or isinstance(v, dict)}


def listed(value):
    return value if isinstance(value, list) else [value]


def null_marker(member):
    """{"type": [X, "null"]} inside allOf is how the generator makes a referenced schema nullable."""
    return (isinstance(member, dict) and member.keys() - ANNOTATIONS == {"type"}
            and isinstance(member["type"], list) and len(member["type"]) == 2 and "null" in member["type"])


def unwrap(value):
    """Drop an allOf around one real member; the rest only annotate it or mark it nullable."""
    while isinstance(value, dict) and value.keys() - ANNOTATIONS == {"allOf"}:
        real = [m for m in value["allOf"]
                if not (isinstance(m, dict) and m.keys() <= ANNOTATIONS or null_marker(m))]
        if len(real) != 1:
            break
        value = real[0]
    return value


def allows_null(value, doc, values_too, seen=()):
    """Whether the schema admits null by its types; with values_too, its enum and const must as well."""
    if not isinstance(value, dict):
        return value is True
    if "$ref" in value:
        if value["$ref"] in seen:
            return False
        seen = (*seen, value["$ref"])
        value = deref(value, doc, "schema")[0]
    if any(map(null_marker, value.get("allOf", []))):
        return True
    if "type" in value and "null" not in listed(value["type"]):
        return False
    if values_too and (None not in value.get("enum", [None]) or value.get("const") is not None):
        return False
    return (all(any(allows_null(b, doc, values_too, seen) for b in value[k]) for k in UNIONS if k in value)
            and all(allows_null(m, doc, values_too, seen) for m in value.get("allOf", [])))


class Comparison:
    def __init__(self, old, new):
        self.old, self.new = old, new
        self.found = {}  # (pointer, message) -> operation that first reached it
        self.seen = set()
        self.context = "document"

    def add(self, where, message):
        self.found.setdefault((where, message), self.context)

    def others(self, old, new, known, where, label=UNRECOGNISED):
        """Fail closed: every key without its own rule must be unchanged, references included."""
        for key in sorted((old.keys() | new.keys()) - known - ANNOTATIONS):
            if ((key in old) != (key in new)
                    or canonical(expand(old.get(key), self.old)) != canonical(expand(new.get(key), self.new))):
                self.add(pointer(where, key), f"{label}: {key}")

    def document(self):
        old, new = self.old, self.new
        self.others(old, new, {"info", "paths", "components", "security"}, "#")
        old_schemes = old.get("components", {}).get("securitySchemes", {})
        new_schemes = new.get("components", {}).get("securitySchemes", {})
        for name, scheme in sorted(old_schemes.items()):
            if canonical(expand(scheme, old)) != canonical(expand(new_schemes.get(name), new)):
                self.add(pointer("#/components/securitySchemes", name), "security requirements changed: scheme")
        old_paths = drift.mapping(old.get("paths"), "base paths")
        new_paths = drift.mapping(new.get("paths"), "paths")
        for path, item in sorted(old_paths.items()):
            where = pointer("#/paths", path)
            if path not in new_paths:
                self.add(where, "path removed")
                continue
            other = new_paths[path]
            self.others(item, other, drift.METHODS | {"parameters"}, where)
            for method in sorted(drift.METHODS & item.keys()):
                self.context = f"{method.upper()} {path}"
                if method not in other:
                    self.add(pointer(where, method), "method removed")
                else:
                    self.operation(item, other, method, pointer(where, method))
        return [(where, message, context) for (where, message), context in self.found.items()]

    def operation(self, old_item, new_item, method, where):
        old, new = old_item[method], new_item[method]
        self.others(old, new, {"operationId", "security", "parameters", "requestBody", "responses"}, where)
        if old.get("operationId") != new.get("operationId"):
            self.add(pointer(where, "operationId"), "operationId changed")

        def security(operation, doc):
            return sorted(canonical({k: sorted(v) for k, v in entry.items()})
                          for entry in operation.get("security", doc.get("security", [])))

        if security(old, self.old) != security(new, self.new):
            self.add(pointer(where, "security"), "security requirements changed")
        self.parameters(old_item, new_item, old, new, where)
        self.request_body(old, new, pointer(where, "requestBody"))
        responses = new.get("responses", {})
        for status, response in sorted(old.get("responses", {}).items()):
            at = pointer(where, "responses", status)
            if status not in responses:
                self.add(at, "response status removed")
                continue
            self.context = f"{self.context.split(' response ')[0]} response {status}"
            before, _ = deref(response, self.old, at)
            after, at = deref(responses[status], self.new, at)
            self.others(before, after, {"content"}, at)
            self.content(before, after, at, "response")

    def parameters(self, old_item, new_item, old, new, where):
        def collect(item, operation, doc):
            result = {}
            for raw in [*item.get("parameters", []), *operation.get("parameters", [])]:
                value, _ = deref(raw, doc, where)
                name = value["name"].lower() if value["in"] == "header" else value["name"]
                result[value["in"], name] = value
            return result

        before, after = collect(old_item, old, self.old), collect(new_item, new, self.new)
        at = pointer(where, "parameters")
        for place, name in sorted(before.keys() | after.keys()):
            label, key = f"{place} parameter '{name}'", (place, name)
            if key not in after:
                self.add(at, f"parameter removed: {label}")
                continue
            now = after[key]
            if now.get("required") and not before.get(key, {}).get("required"):
                self.add(at, f"{'optional parameter made required' if key in before else 'new required parameter'}: {label}")
            if key not in before:
                continue
            self.others(before[key], now, {"name", "in", "required", "schema"}, pointer(at, name))
            self.media_schema(before[key], now, pointer(at, name, "schema"), "request")

    def request_body(self, old, new, where):
        before = deref(old["requestBody"], self.old, where)[0] if "requestBody" in old else None
        after = deref(new["requestBody"], self.new, where)[0] if "requestBody" in new else None
        if after is not None and after.get("required") and not (before or {}).get("required"):
            self.add(where, "new required request body" if before is None else "optional request body made required")
        if before is None:
            return
        if after is None:
            self.add(where, "request body removed")
            return
        self.others(before, after, {"content", "required"}, where)
        self.content(before, after, where, "request")

    def content(self, old, new, where, direction):
        after = new.get("content", {})
        for mime, media in sorted(old.get("content", {}).items()):
            at = pointer(where, "content", mime)
            if mime not in after:
                self.add(at, f"media type removed from a {direction}")
                continue
            self.others(media, after[mime], {"schema"}, at)
            self.media_schema(media, after[mime], pointer(at, "schema"), direction)

    def media_schema(self, old, new, where, direction):
        if ("schema" in old) != ("schema" in new):
            self.add(where, f"{UNRECOGNISED}: schema added or removed")
        elif "schema" in old:
            self.schema(old["schema"], new["schema"], where, direction)

    def strip(self, value, doc, where):
        """Resolve a schema to its form without null, which allows_null judges separately: unwrap annotation
        allOf, drop null-only union branches (and a union of one), and remove "null" from the type list."""
        for _ in range(100):
            value, where = deref(value, doc, where)
            if unwrap(value) is not value:
                value = unwrap(value)
                continue
            if not isinstance(value, dict):
                return value, where
            union = next((k for k in UNIONS if k in value), None)
            if union:
                rest = [b for b in value[union]
                        if listed(deref(unwrap(b), doc, where)[0].get("type")) != ["null"]]
                if len(rest) == 1 and value.keys() - ANNOTATIONS == {union}:
                    value = rest[0]
                    continue
                value = {**value, union: rest}
                if not rest:
                    del value[union]
                    value["type"] = []
            if "type" in value:
                kinds = sorted(k for k in listed(value["type"]) if k != "null")
                value = {**value, "type": kinds[0] if len(kinds) == 1 else kinds}
            return value, where
        raise ValueError(f"{where}: schema wraps itself")

    def schema(self, old, new, where, direction, in_union=False):
        # A union branch is not judged for null on its own: the union around it already was.
        nulls = [] if in_union else [(allows_null(old, self.old, strict), allows_null(new, self.new, strict))
                                     for strict in (False, True)]
        if direction == "response" and any(now and not was for was, now in nulls):
            self.add(where, "null newly allowed in a response")
        if direction == "request" and any(was and not now for was, now in nulls):
            self.add(where, "null no longer allowed in a request")
        old, _ = self.strip(old, self.old, where)
        new, where = self.strip(new, self.new, where)
        # Once per location and direction. A $ref resets the location, which ends recursion.
        key = (where, canonical(old), canonical(new), direction)
        if key in self.seen:
            return
        self.seen.add(key)
        if not isinstance(old, dict) or not isinstance(new, dict):
            if canonical(old) != canonical(new):
                self.add(where, UNRECOGNISED)
            return

        def types(schema):  # None = any type; an empty set = null only
            return set(listed(schema["type"])) if "type" in schema else None

        def values(schema):
            if "enum" not in schema and "const" not in schema:
                return None
            return {canonical(v) for v in schema.get("enum", [schema.get("const")]) if v is not None}

        unions = [next((k for k in UNIONS if k in s), None) for s in (old, new)]
        if any(unions):
            structural = SCHEMA_RULES - ANNOTATIONS - {*UNIONS, "discriminator"}
            if all(unions):
                if unions[0] != unions[1]:
                    self.add(where, f"{UNRECOGNISED}: {unions[0]} -> {unions[1]}")
            else:  # a plain schema on one side is a union with one branch
                union = old if unions[0] else new
                if union.keys() & structural:
                    self.add(where, f"{UNRECOGNISED}: union with sibling keywords added or removed")
            self.branches(old[unions[0]] if unions[0] else [old], new[unions[1]] if unions[1] else [new],
                          old, new, where, direction)
            if not all(unions):
                return

        old_types, new_types = types(old), types(new)
        if old_types != new_types:
            shown = ["any" if t is None else sorted(t) for t in (old_types, new_types)]
            self.add(where, f"type changed in a {direction}: {shown[0]} -> {shown[1]}")
        if old.get("format") != new.get("format"):
            self.add(where, f"format changed in a {direction}: {old.get('format')} -> {new.get('format')}")
        self.allowed_values(values(old), values(new), where, direction)
        self.constraints(old, new, where, direction)

        before, after = old.get("properties", {}), new.get("properties", {})
        for name in sorted(before):
            if name not in after:
                self.add(pointer(where, "properties", name), f"property removed from a {direction}")
            else:
                self.schema(before[name], after[name], pointer(where, "properties", name), direction)
        was, now = set(old.get("required", [])), set(new.get("required", []))
        if direction == "response":
            for name in sorted(was - now):
                if name not in before or name in after:
                    self.add(where, f"required response property made optional: {name}")
        else:
            for name in sorted(now - was):
                kind = "optional request property made required" if name in before else "new required request property"
                self.add(where, f"{kind}: {name}")
        self.additional(old.get("additionalProperties", True), new.get("additionalProperties", True),
                        pointer(where, "additionalProperties"), direction)
        if ("items" in old) != ("items" in new):
            self.add(where, f"{UNRECOGNISED}: items added or removed")
        elif "items" in old:
            self.schema(old["items"], new["items"], pointer(where, "items"), direction)
        first, second = old.get("allOf", []), new.get("allOf", [])
        if len(first) != len(second):
            self.add(where, f"{UNRECOGNISED}: allOf")
        for index, (a, b) in enumerate(zip(first, second)):
            self.schema(a, b, pointer(where, "allOf", index), direction)
        if not any(unions) and canonical(old.get("discriminator")) != canonical(new.get("discriminator")):
            self.add(where, f"{UNRECOGNISED}: discriminator")
        self.others(old, new, SCHEMA_RULES, where)

    def allowed_values(self, was, now, where, direction):
        """const and enum (null apart). A new enum value is compatible; one fixed value is a const, which the
        generator writes as a one-value enum."""
        if was == now:
            return
        fixed = was is not None and len(was) == 1
        if direction == "request":
            if now is None:
                return
            if was is None:
                self.add(where, "enum or const constraint added to a request")
            elif fixed and not was <= now:
                self.add(where, "const changed in a request")
            else:
                for value in sorted(was - now):
                    self.add(where, f"enum value removed from a request: {value}")
        elif now is None:
            self.add(where, "const changed in a response: removed" if fixed
                     else f"{UNRECOGNISED}: response enum removed")
        elif was and not was & now:
            self.add(where, "const changed in a response" if fixed
                     else "every enum value replaced in a response")

    def constraints(self, old, new, where, direction):
        for key in (*LOWER, *UPPER, "pattern"):
            a, b = old.get(key), new.get(key)
            if a == b:
                continue
            if key == "pattern":  # two patterns cannot be ordered
                tightened, loosened = b is not None, a is not None
            else:
                tightened = a is None or (b is not None and (b > a if key in LOWER else b < a))
                loosened = not tightened
            if direction == "request" and tightened:
                self.add(where, f"request constraint added or tightened: {key} {a} -> {b}")
            if direction == "response" and loosened:
                self.add(where, f"{UNRECOGNISED}: response constraint loosened: {key} {a} -> {b}")

    def additional(self, old, new, where, direction):
        """True or absent = open, False = closed, otherwise the schema of the extra values."""
        if canonical(old) == canonical(new):
            return
        if isinstance(old, dict) and isinstance(new, dict):
            self.schema(old, new, where, direction)
            return
        rank = {True: 2, False: 0}
        was, now = (rank[v] if isinstance(v, bool) else 1 for v in (old, new))
        if direction == "request" and now < was:
            added = "additionalProperties false added" if new is False else "additionalProperties constraint added"
            self.add(where, f"request constraint added or tightened: {added}")
        if direction == "response" and now > was:
            self.add(where, f"{UNRECOGNISED}: response additionalProperties loosened")

    def branches(self, old, new, old_union, new_union, where, direction):
        def split(branches, doc):
            plain, others = [], []
            for index, raw in enumerate(branches):
                raw = unwrap(raw)
                value = deref(raw, doc, where)[0]
                keys = value.keys() - ANNOTATIONS - set(UNIONS) if isinstance(value, dict) else set()
                if keys <= {"type", "enum", "const"} and keys & {"enum", "const"}:
                    plain.append(value)
                else:
                    others.append((index, raw))
            if len(plain) > 1:  # several value branches are one enum
                kinds = {k for v in plain for k in listed(v.get("type"))}
                plain = [{"type": sorted(filter(None, kinds)),
                          "enum": [x for v in plain for x in v.get("enum", [v.get("const")])]}]
            return plain, others

        old_values, before = split(old, self.old)
        new_values, after = split(new, self.new)
        added, removed = "new oneOf/anyOf branch in a response", "oneOf/anyOf branch removed from a request"
        if old_values and new_values:
            self.schema(old_values[0], new_values[0], where, direction, in_union=True)
        elif new_values and direction == "response":
            self.add(where, added)
        elif old_values and direction == "request":
            self.add(where, removed)

        pairs = []
        for same in (lambda a, b: "$ref" in a and a.get("$ref") == b.get("$ref"),
                     lambda a, b: canonical(expand(a, self.old)) == canonical(expand(b, self.new))):
            for entry in list(before):
                match = next((other for other in after if same(entry[1], other[1])), None)
                if match:
                    pairs.append((entry, match))
                    before.remove(entry)
                    after.remove(match)
        inline = [[e for e in side if "$ref" not in e[1]] for side in (before, after)]
        if len(inline[0]) == len(inline[1]):  # edited inline branches keep their order
            for a, b in zip(*inline):
                pairs.append((a, b))
                before.remove(a)
                after.remove(b)
        for (_, a), (index, b) in pairs:
            self.schema(a, b, pointer(where, index), direction, in_union=True)
        if after and direction == "response":
            self.add(where, added)
        if before and direction == "request":
            self.add(where, removed)

        # The discriminator may only gain or lose the mapping entries of added or removed branches.
        first, second = old_union.get("discriminator"), new_union.get("discriminator")
        common = {unwrap(b).get("$ref") for b in old} & {unwrap(b).get("$ref") for b in new}

        def kept(value):
            if value is None:
                return None
            mapping = {k: v for k, v in value.get("mapping", {}).items() if v in common}
            return {**value, "mapping": mapping}

        if canonical(kept(first)) != canonical(kept(second)):
            self.add(where, f"{UNRECOGNISED}: discriminator")


def compare(old, new):
    """Breaking changes from old to new as (JSON pointer, message, first operation reaching it)."""
    return Comparison(old, new).document()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT, help=argparse.SUPPRESS)
    parser.add_argument("--base-ref", default=os.environ.get("API_CONTRACT_BASE_REF") or None,
                        help="git ref of the base branch (env API_CONTRACT_BASE_REF)")
    parser.add_argument("--require-base", action="store_true",
                        default=os.environ.get("API_CONTRACT_REQUIRE_BASE") == "1",
                        help="fail when no base ref is supplied (env API_CONTRACT_REQUIRE_BASE=1)")
    args = parser.parse_args()
    root, ref = args.root, args.base_ref
    try:
        current = root / SNAPSHOT
        new = drift.load(current) if current.exists() else None
        if not ref:
            if args.require_base:
                raise ValueError("base contract required (--base-ref) but none supplied")
            found_main = drift.git(root, "rev-parse", "--verify", "--quiet", "origin/main^{commit}")
            if found_main.returncode not in (0, 1):  # 1 = proven absent
                raise ValueError(f"cannot look up origin/main: {found_main.stderr.strip()}")
            if not found_main.returncode:
                ref = "origin/main"
        base = None
        if ref:
            drift.check_ref(root, ref)
            base = drift.fork_point(root, ref)
        existed = False
        if base:  # only an empty listing proves absence; a Git error is not one
            listing = drift.git(root, "ls-tree", "--full-tree", "--name-only", base, "--", SNAPSHOT)
            if listing.returncode:
                raise ValueError(f"cannot list {base}: {listing.stderr.strip()}")
            existed = bool(listing.stdout.strip())
        if new is None:
            print(f"FAIL: {SNAPSHOT}: snapshot "
                  f"{'present at the base but missing now' if existed else 'missing'}")
            return 1
        if not base:
            print("NOTICE: no base ref and no origin/main; no compatibility comparison was made")
            return 0
        if not existed:
            print(f"NOTICE: {SNAPSHOT} is new since {base[:12]}; first introduction, nothing to compare")
            return 0
        found = compare(drift.base_document(root, base, SNAPSHOT), new)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
        print(f"ERROR: {exc!r}", file=sys.stderr)
        return 2
    for where, message, context in found:
        print(f"BREAKING: {where}: {message} (reached from {context})")
    if found:
        print(f"FAIL: {len(found)} breaking changes against {ref} ({base[:12]}); "
              "a breaking change goes to /api/v2 (manager/docs/adr/0010-domain-api-versioning.md)")
        return 1
    print(f"PASS: no breaking change in {SNAPSHOT} against {ref} ({base[:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
