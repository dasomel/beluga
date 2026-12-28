#!/usr/bin/env python3
"""Every compatibility rule of check-domain-api-compat.py, in both directions (Issue #251)."""

import copy
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/ci/check-domain-api-compat.py"
spec = importlib.util.spec_from_file_location("domain_api_compat", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

REF = "#/components/schemas/"
OP = "#/paths/~1api~1v1~1things/post"


def document():
    """One operation whose request and response use separate schemas."""
    def record():
        return {"type": "object", "required": ["id", "kind"], "properties": {
            "id": {"type": "string", "minLength": 2, "maxLength": 8},
            "kind": {"type": "string", "enum": ["a", "b"]},
            "note": {"type": ["string", "null"]},
            "count": {"type": "integer", "minimum": 1, "maximum": 9},
            "tags": {"type": "array", "minItems": 1, "maxItems": 3, "items": {"type": "string"}},
            "version": {"type": "string", "const": "1", "format": "x", "pattern": "^1$"},
        }}

    def body(name):
        return {"application/json": {"schema": {"$ref": REF + name}}}

    return {
        "openapi": "3.1.0", "info": {"title": "t", "version": "1"}, "security": [{"bearer": []}],
        "components": {"schemas": {"In": record(), "Out": record()},
                       "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
        "paths": {"/api/v1/things": {"post": {
            "operationId": "make",
            "parameters": [{"name": "page", "in": "query", "schema": {"type": "integer"}},
                           {"name": "q", "in": "query", "required": True, "schema": {"type": "string"}}],
            "requestBody": {"required": False, "content": body("In")},
            "responses": {"200": {"description": "ok", "content": body("Out")},
                          "404": {"description": "no", "content": body("Out")}},
        }}},
    }


def op(doc):
    return doc["paths"]["/api/v1/things"]["post"]


def schema(doc, name):
    return doc["components"]["schemas"][name]


def prop(doc, side, name):
    return schema(doc, side)["properties"][name]


class Rules(unittest.TestCase):
    def check(self, mutate, expected, base=None):
        """expected lists every finding (a substring of each); None means a compatible change."""
        old = document()
        if base:
            base(old)
        new = copy.deepcopy(old)
        mutate(new)
        self.assertNotEqual(json.dumps(old), json.dumps(new), "the case did not change anything")
        found = [f"{where}: {message}" for where, message, _ in mod.compare(old, new)]
        expected = [] if expected is None else [expected] if isinstance(expected, str) else expected
        self.assertEqual(len(found), len(expected), found)
        for part in expected:
            matches = [finding for finding in found if part in finding]
            self.assertEqual(len(matches), 1, f"{part!r} in {found}")
            found.remove(matches[0])

    def table(self, cases):
        for name, *case in cases:
            with self.subTest(name):
                self.check(*case)

    def test_unchanged(self):
        self.assertEqual(mod.compare(document(), document()), [])

    def test_operations(self):
        self.table([
            ("path removed", lambda d: d["paths"].pop("/api/v1/things"), "~1things: path removed"),
            ("path added", lambda d: d["paths"].update({"/api/v2/things": {}}), None),
            ("method removed", lambda d: d["paths"]["/api/v1/things"].pop("post"), f"{OP}: method removed"),
            ("method added", lambda d: d["paths"]["/api/v1/things"].update(get=copy.deepcopy(op(d))), None),
            ("status removed", lambda d: op(d)["responses"].pop("404"), "404: response status removed"),
            ("status added", lambda d: op(d)["responses"].update({"503": {"description": "x"}}), None),
            ("response media removed", lambda d: op(d)["responses"]["200"]["content"].clear(),
             "media type removed from a response"),
            ("response media added",
             lambda d: op(d)["responses"]["200"]["content"].update({"text/plain": {}}), None),
            ("request media removed", lambda d: op(d)["requestBody"]["content"].clear(),
             "media type removed from a request"),
            ("request media added", lambda d: op(d)["requestBody"]["content"].update({"text/plain": {}}), None),
            ("operationId", lambda d: op(d).update(operationId="other"), "operationId changed"),
            ("security removed", lambda d: op(d).update(security=[]), "security requirements changed"),
            ("global security", lambda d: d.update(security=[{"other": []}]), "security requirements changed"),
            ("same security spelled out", lambda d: op(d).update(security=[{"bearer": []}]), None),
            ("scheme changed", lambda d: d["components"]["securitySchemes"]["bearer"].update(scheme="basic"),
             "security requirements changed: scheme"),
            ("annotations", lambda d: (op(d).update(summary="s", description="d", tags=["t"], deprecated=True),
                                       d["info"].update(version="2", description="d"),
                                       prop(d, "Out", "id").update(title="t", example="ab", deprecated=True)), None),
        ])

    def test_parameters_and_body(self):
        parameters = lambda d: op(d)["parameters"]
        self.table([
            ("removed", lambda d: parameters(d).pop(0), "parameter removed: query parameter 'page'"),
            ("new optional", lambda d: parameters(d).append({"name": "n", "in": "query"}), None),
            ("new required", lambda d: parameters(d).append({"name": "n", "in": "query", "required": True}),
             "new required parameter: query parameter 'n'"),
            ("made required", lambda d: parameters(d)[0].update(required=True), "optional parameter made required"),
            ("made optional", lambda d: parameters(d)[1].update(required=False), None),
            ("type", lambda d: parameters(d)[0]["schema"].update(type="string"), "type changed in a request"),
            ("style", lambda d: parameters(d)[0].update(style="form"), "unrecognised schema change: style"),
            ("body removed", lambda d: op(d).pop("requestBody"), "request body removed"),
            ("body required", lambda d: op(d)["requestBody"].update(required=True),
             "optional request body made required"),
            ("new required body", lambda d: op(d).update(requestBody={"required": True, "content": {}}),
             "new required request body", lambda d: op(d).pop("requestBody")),
        ])

    def test_properties(self):
        def add(side, required):
            def mutate(d):
                schema(d, side)["properties"]["extra"] = {"type": "string"}
                if required:
                    schema(d, side)["required"].append("extra")
            return mutate

        def remove(side):
            return lambda d: schema(d, side)["properties"].pop("note")

        self.table([
            ("response removed", remove("Out"), "Out/properties/note: property removed from a response"),
            ("request removed", remove("In"), "In/properties/note: property removed from a request"),
            ("response optional added", add("Out", False), None),
            ("response required added", add("Out", True), None),
            ("request optional added", add("In", False), None),
            ("request required added", add("In", True), "new required request property: extra"),
            ("response made optional", lambda d: schema(d, "Out")["required"].remove("id"),
             "required response property made optional: id"),
            ("response made required", lambda d: schema(d, "Out")["required"].append("note"), None),
            ("request made required", lambda d: schema(d, "In")["required"].append("note"),
             "optional request property made required: note"),
            ("request made optional", lambda d: schema(d, "In")["required"].remove("id"), None),
        ])

    def test_types_and_values(self):
        def set_(side, name, **change):
            return lambda d: prop(d, side, name).update(change)

        def drop(side, name, key):
            return lambda d: prop(d, side, name).pop(key)

        cases = []
        for side, direction in (("In", "request"), ("Out", "response")):
            cases += [
                (f"{direction} type", set_(side, "id", type="integer"), f"type changed in a {direction}"),
                (f"{direction} items type", set_(side, "tags", items={"type": "integer"}),
                 f"{side}/properties/tags/items: type changed in a {direction}"),
                (f"{direction} format", set_(side, "version", format="y"), f"format changed in a {direction}"),
                (f"{direction} const", set_(side, "version", const="2"), f"const changed in a {direction}"),
                (f"{direction} new enum value", set_(side, "kind", enum=["a", "b", "c"]), None),
                (f"{direction} const to enum with it",
                 lambda d, side=side: (prop(d, side, "version").pop("const"),
                                       prop(d, side, "version").update(enum=["1", "2"])), None),
            ]
        cases += [
            ("request enum value removed", set_("In", "kind", enum=["a"]), 'enum value removed from a request: "b"'),
            ("response enum value removed", set_("Out", "kind", enum=["a"]), None),
            ("request enum added", set_("In", "id", enum=["ab"]), "enum or const constraint added"),
            ("response enum added", set_("Out", "id", enum=["ab"]), None),
            ("request enum dropped", drop("In", "kind", "enum"), None),
            ("response enum dropped", drop("Out", "kind", "enum"), "response enum removed"),
            ("response const dropped", drop("Out", "version", "const"), "const changed in a response"),
            ("request null removed", set_("In", "note", type="string"), "null no longer allowed in a request"),
            ("request null added", set_("In", "id", type=["string", "null"]), None),
            ("response null added", set_("Out", "id", type=["string", "null"]), "null newly allowed in a response"),
            ("response null removed", set_("Out", "note", type="string"), None),
        ]
        self.table(cases)

    def test_constraints(self):
        tighter = [("id", "minLength", 3), ("id", "maxLength", 7), ("count", "minimum", 2),
                   ("count", "maximum", 8), ("tags", "minItems", 2), ("tags", "maxItems", 2),
                   ("count", "exclusiveMinimum", 0), ("note", "pattern", "x"), ("note", "maxLength", 1),
                   ("version", "pattern", "^2$")]
        looser = [("id", "minLength", 1), ("id", "maxLength", 9), ("count", "minimum", 0),
                  ("count", "maximum", 10), ("tags", "minItems", 0), ("tags", "maxItems", 4),
                  ("version", "pattern", "^2$")]
        for name, key, value in tighter:
            with self.subTest(f"tighten {key} {name}"):
                self.check(lambda d: prop(d, "In", name).update({key: value}),
                           f"request constraint added or tightened: {key}")
                if key != "pattern":
                    self.check(lambda d: prop(d, "Out", name).update({key: value}), None)
        for name, key, value in looser:
            with self.subTest(f"loosen {key} {name}"):
                self.check(lambda d: prop(d, "Out", name).update({key: value}),
                           f"response constraint loosened: {key}")
                if key != "pattern":
                    self.check(lambda d: prop(d, "In", name).update({key: value}), None)
        for name, key in (("id", "minLength"), ("version", "pattern")):
            with self.subTest(f"drop {key}"):
                self.check(lambda d: prop(d, "In", name).pop(key), None)
                self.check(lambda d: prop(d, "Out", name).pop(key), f"response constraint loosened: {key}")

    def test_additional_properties(self):
        def put(side, value):
            return lambda d: schema(d, side).update(additionalProperties=value)

        text = {"type": "string"}
        self.table([
            ("request closed", put("In", False), "additionalProperties false added"),
            ("request typed", put("In", text), "additionalProperties constraint added"),
            ("response closed", put("Out", False), None),
            ("request opened", put("In", True), None, put("In", False)),
            ("response opened", put("Out", True), "response additionalProperties loosened", put("Out", False)),
            ("value type", put("Out", {"type": "integer"}), "type changed in a response", put("Out", text)),
        ])

    def test_unions(self):
        def union(side, *branches, key="anyOf"):
            return lambda d: schema(d, side)["properties"].update(u={key: list(branches)})

        text, number, null = {"type": "string"}, {"type": "integer"}, {"type": "null"}
        a, b = {"type": "string", "const": "a"}, {"type": "string", "const": "b"}
        cases = []
        for key in ("oneOf", "anyOf"):
            cases += [
                (f"response new {key} branch", union("Out", text, number, key=key),
                 "new oneOf/anyOf branch in a response", union("Out", text, key=key)),
                (f"request new {key} branch", union("In", text, number, key=key), None, union("In", text, key=key)),
                (f"request removed {key} branch", union("In", text, key=key),
                 "oneOf/anyOf branch removed from a request", union("In", text, number, key=key)),
                (f"response removed {key} branch", union("Out", text, key=key), None,
                 union("Out", text, number, key=key)),
            ]
        for side in ("In", "Out"):
            cases.append((f"{side} const branch added", union(side, a, b), None, union(side, a)))
        cases += [
            ("request const branch removed", union("In", a), "enum value removed from a request",
             union("In", a, b)),
            ("response becomes nullable", union("Out", text, null), "null newly allowed in a response",
             union("Out", text)),
            ("request stops being nullable", union("In", text, number), "null no longer allowed in a request",
             union("In", text, number, null)),
            ("plain to union", lambda d: schema(d, "Out")["properties"].update(
                tags={"oneOf": [prop(d, "Out", "tags"), {"type": "string"}]}), "new oneOf/anyOf branch in a response"),
            ("nullable ref", lambda d: schema(d, "Out")["properties"].update(
                u={"anyOf": [{"$ref": REF + "In"}, null]}), "null newly allowed",
             lambda d: schema(d, "Out")["properties"].update(u={"$ref": REF + "In"})),
            ("oneOf to anyOf", union("Out", text, number), "unrecognised schema change: oneOf -> anyOf",
             union("Out", text, number, key="oneOf")),
            ("edited inline branch", union("Out", {"type": "object"}, number),
             "type changed in a response", union("Out", text, number)),
        ]
        self.table(cases)

    def test_all_of_and_discriminator(self):
        def parts(d):
            return schema(d, "Out")["properties"]["u"]

        def base(d):
            for name in ("A", "B"):
                d["components"]["schemas"][name] = {"type": "object", "properties": {name: {"type": "string"}}}
            schema(d, "Out")["properties"]["u"] = {
                "oneOf": [{"$ref": REF + "A"}, {"$ref": REF + "B"}],
                "discriminator": {"propertyName": "k", "mapping": {"a": REF + "A", "b": REF + "B"}}}

        def both(d):
            schema(d, "Out")["properties"]["u"] = {"allOf": [{"type": "object"}, {"type": "object"}]}

        self.table([
            ("discriminator name", lambda d: parts(d)["discriminator"].update(propertyName="j"),
             "unrecognised schema change: discriminator", base),
            ("discriminator value", lambda d: parts(d)["discriminator"]["mapping"].update(z=REF + "A"),
             "unrecognised schema change: discriminator", base),
            ("property in a ref branch", lambda d: schema(d, "A")["properties"].clear(),
             "A/properties/A: property removed from a response", base),
            ("allOf length", lambda d: parts(d)["allOf"].pop(), ["unrecognised schema change: allOf", "type changed in a response: any -> ['object']"], both),
            ("allOf member", lambda d: parts(d)["allOf"][1].update(type="string"), "allOf/1: type changed", both),
        ])

    def test_shared_schema_applies_each_direction(self):
        def share(d):
            op(d)["requestBody"]["content"]["application/json"]["schema"]["$ref"] = REF + "Out"

        self.check(lambda d: schema(d, "Out")["required"].remove("id"), "response property made optional", share)
        self.check(lambda d: schema(d, "Out")["required"].append("note"), "request property made required", share)
        self.check(lambda d: prop(d, "Out", "kind").update(enum=["a"]), "enum value removed from a request", share)

    def test_the_same_change_is_listed_at_every_location(self):
        new = document()
        for side in ("In", "Out"):
            prop(new, side, "count")["type"] = "string"
        places = [where for where, message, _ in mod.compare(document(), new) if "type changed" in message]
        self.assertEqual(places, [REF + "In/properties/count", REF + "Out/properties/count"])

    # The shapes below are what the generator writes: z.literal is a one-value enum.
    def test_literals_are_one_value_enums(self):
        for name, value, other, kind in (("readOnly", True, False, "boolean"), ("basis", "measured", "estimated", "string")):
            base = lambda d: [schema(d, side)["properties"].update({name: {"type": kind, "enum": [value]}})
                              for side in ("In", "Out")]
            swap = lambda side: (lambda d: prop(d, side, name).update(enum=[other]))
            with self.subTest(name):
                self.check(swap("Out"), "const changed in a response", base)
                self.check(swap("In"), "const changed in a request", base)
                self.check(lambda d: prop(d, "Out", name).update(enum=[value, other]), None, base)
                self.check(lambda d: prop(d, "Out", name).pop("enum"), "const changed in a response: removed", base)
        self.check(lambda d: prop(d, "Out", "kind").update(enum=["c", "d"]), "every enum value replaced in a response")
        self.check(lambda d: prop(d, "Out", "kind").update(enum=["b", "c"]), None)

    def test_annotation_wrappers_around_a_ref(self):
        plain = {"$ref": REF + "H"}
        wrapped = {"allOf": [plain, {"deprecated": True}]}
        described = {"allOf": [{"description": "d"}, plain]}
        null = {"type": "null"}

        def put(value):
            def mutate(d):
                d["components"]["schemas"]["H"] = {"type": "string", "enum": ["a"]}
                for side in ("In", "Out"):
                    schema(d, side)["properties"]["status"] = copy.deepcopy(value)
            return mutate

        for before, after in ((plain, wrapped), (wrapped, plain), (plain, described),
                              ({"anyOf": [plain, null]}, {"anyOf": [wrapped, null]}),
                              ({"anyOf": [plain, null]}, {"allOf": [{"anyOf": [plain, null]}, {"deprecated": True}]}),
                              ({"oneOf": [plain, {"type": "integer"}]}, {"oneOf": [wrapped, {"type": "integer"}]})):
            with self.subTest(before=before, after=after):
                self.check(put(after), None, put(before))
        two = {"allOf": [plain, {"maxLength": 9}]}
        longer = {"allOf": [plain, {"maxLength": 9}, {"minLength": 1}]}
        self.check(put(longer), ["Out/properties/status: unrecognised schema change: allOf",
                                 "In/properties/status: unrecognised schema change: allOf"], put(two))

        # The generator's nullable form of a referenced enum.
        marked = {"allOf": [plain, {"type": ["string", "null"]}]}
        self.check(put(marked), "Out/properties/status: null newly allowed in a response", put(plain))
        self.check(put(plain), "In/properties/status: null no longer allowed in a request", put(marked))
        noted = {"allOf": [plain, {"type": ["string", "null"], "description": "d", "deprecated": True}]}
        self.check(put(noted), None, put(marked))

    def test_nullable_unions_and_null_only(self):
        text, number, null = {"type": "string"}, {"type": "integer"}, {"type": "null"}

        def put(side, value):
            return lambda d: schema(d, side)["properties"].update(u=value)

        def any_of(*branches):
            return {"anyOf": list(branches)}

        listed = {"type": ["string", "null"]}
        self.check(put("In", any_of(text, number, null)), None, put("In", any_of(text, null)))
        self.check(put("In", any_of(text, number, null)), None, put("In", listed))
        self.check(put("Out", any_of(text, null)), None, put("Out", any_of(text, number, null)))
        self.check(put("Out", any_of(text, number, null)), "new oneOf/anyOf branch", put("Out", listed))
        self.check(put("Out", {}), "type changed in a response: [] -> any", put("Out", null))
        self.check(put("In", null), "type changed in a request: any -> []", put("In", {}))
        for value, other in (({**listed, "enum": ["a"]}, {**listed, "enum": ["a", None]}),
                             (any_of({**listed, "enum": ["a"]}, number), any_of({**listed, "enum": ["a", None]}, number))):
            with self.subTest(value):
                self.check(put("Out", other), "null newly allowed in a response", put("Out", value))
                self.check(put("In", value), "null no longer allowed in a request", put("In", other))
                self.check(put("Out", value), None, put("Out", other))
        literal = {"type": "string", "enum": ["a"]}
        nullable_literal = {"type": ["string", "null"], "enum": ["a"]}
        self.check(put("Out", nullable_literal), "null newly allowed in a response", put("Out", literal))

    def test_canonical_comparison(self):
        base = lambda d: prop(d, "In", "count").update(default=1)
        self.check(lambda d: prop(d, "In", "count").update(default=True), "unrecognised schema change: default", base)

    def test_keywords_without_a_rule_outside_schemas(self):
        item = lambda d: d["paths"]["/api/v1/things"]
        media = lambda d: op(d)["requestBody"]["content"]["application/json"]
        for name, mutate in (("operation", lambda d: op(d).update(callbacks={})),
                             ("path item", lambda d: item(d).update(servers=[])),
                             ("media type", lambda d: media(d).update(encoding={})),
                             ("request body", lambda d: op(d)["requestBody"].update({"x-limit": 1}))):
            with self.subTest(name):
                self.check(mutate, "unrecognised schema change")

    def test_path_level_and_header_parameters(self):
        item = lambda d: d["paths"]["/api/v1/things"]
        shared = lambda d: item(d).update(parameters=[{"name": "X-Id", "in": "header", "schema": {"type": "string"}}])
        self.check(lambda d: item(d).pop("parameters"), "parameter removed: header parameter 'x-id'", shared)
        self.check(lambda d: item(d)["parameters"][0].update(required=True), "optional parameter made required", shared)
        self.check(lambda d: item(d)["parameters"][0].update(name="x-id"), None, shared)

    def test_keywords_beside_a_ref(self):
        base = lambda d: (d["components"]["schemas"].update(N={"type": "string"}),
                          schema(d, "In")["properties"].update(n={"$ref": REF + "N"}))
        self.check(lambda d: prop(d, "In", "n").update(maxLength=1), "request constraint added or tightened", base)

        def overlap(d):
            base(d)
            prop(d, "In", "n").update(type="string")

        self.check(lambda d: prop(d, "In", "n").update(type="integer"),
                   "unrecognised schema change: $ref sibling type", overlap)

    def test_schema_or_items_added_and_removed(self):
        media = lambda d: op(d)["responses"]["200"]["content"]["application/json"]
        self.check(lambda d: media(d).pop("schema"), "schema added or removed")
        self.check(lambda d: media(d).update(schema={}), "schema added or removed", lambda d: media(d).pop("schema"))
        self.check(lambda d: prop(d, "Out", "tags").pop("items"), "items added or removed")
        self.check(lambda d: prop(d, "Out", "id").update(items={}), "items added or removed")

    def test_const_response_to_enum_without_the_old_value(self):
        self.check(lambda d: (prop(d, "Out", "version").pop("const"), prop(d, "Out", "version").update(enum=["2", "3"])),
                   "const changed in a response")

    def test_structure_beside_unions_is_still_compared(self):
        def base(d):
            schema(d, "Out")["properties"]["u"] = {"type": "object", "properties": {"k": {"type": "string"}},
                                                  "oneOf": [{"type": "object"}, {"type": "object", "required": ["k"]}]}

        self.check(lambda d: prop(d, "Out", "u")["properties"].clear(), "u/properties/k: property removed", base)

    def test_recursion(self):
        def base(d):
            schema(d, "Out")["properties"]["child"] = {"$ref": REF + "Out"}
            schema(d, "In")["properties"]["child"] = {"anyOf": [{"$ref": REF + "In"}, {"type": "null"}]}

        self.check(lambda d: d["info"].update(version="2"), None, base)
        self.check(lambda d: prop(d, "Out", "id").update(type="integer"), "type changed in a response", base)
        loop = lambda d: schema(d, "Out")["properties"].update(x={"not": {"$ref": REF + "Out"}})
        self.check(lambda d: d["info"].update(version="2"), None, loop)

    def test_unrecognised_keywords_fail_closed(self):
        ref = lambda d: (d["components"]["schemas"].update(N={"type": "string"}),
                         prop(d, "Out", "id").update({"not": {"$ref": REF + "N"}}))
        self.table([
            ("new keyword", lambda d: prop(d, "Out", "id").update(uniqueItems=True),
             "unrecognised schema change: uniqueItems"),
            ("default", lambda d: prop(d, "In", "id").update(default="ab"), "unrecognised schema change: default"),
            ("behind a ref", lambda d: schema(d, "N").update(type="integer"),
             "unrecognised schema change: not", ref),
            ("response header", lambda d: op(d)["responses"]["200"].update(headers={"X": {}}),
             "unrecognised schema change: headers"),
            ("servers", lambda d: d.update(servers=[{"url": "/x"}]), "unrecognised schema change: servers"),
            ("boolean schema", lambda d: schema(d, "Out")["properties"].update(id=True),
             ["unrecognised schema change", "null newly allowed"]),
        ])

    def test_broken_reference_is_an_error(self):
        new = document()
        op(new)["requestBody"]["content"]["application/json"]["schema"]["$ref"] = REF + "Gone"
        with self.assertRaisesRegex(ValueError, "unresolved reference"):
            mod.compare(document(), new)


class BaseRef(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        dropped = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE",
                   "API_CONTRACT_BASE_REF", "API_CONTRACT_REQUIRE_BASE")
        self.env = {k: v for k, v in os.environ.items() if k not in dropped}
        self.env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        self.snapshot = self.root / mod.SNAPSHOT
        self.git("init", "-q", "-b", "main")
        self.commit("empty")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, env=self.env, check=True, capture_output=True)

    def write(self, doc):
        self.snapshot.parent.mkdir(parents=True, exist_ok=True)
        self.snapshot.write_text(json.dumps(doc), encoding="utf-8")

    def commit(self, message):
        self.git("add", "--all")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def cli(self, status, message, **env):
        result = subprocess.run([sys.executable, str(SCRIPT), "--root", str(self.root)],
                                env={**self.env, **env}, capture_output=True, text=True, check=False)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, status, output)
        self.assertIn(message, output)

    def broken(self):
        doc = document()
        del schema(doc, "Out")["properties"]["note"]
        return doc

    def test_first_introduction(self):
        self.write(document())
        self.cli(0, "first introduction", API_CONTRACT_BASE_REF="main")

    def test_git_error_is_not_absence(self):
        self.write(document())
        self.commit("contract")
        tree = subprocess.run(["git", "rev-parse", "HEAD:manager"], cwd=self.root, env=self.env,
                              check=True, capture_output=True, text=True).stdout.strip()
        (self.root / ".git/objects" / tree[:2] / tree[2:]).unlink()
        self.cli(2, "cannot list", API_CONTRACT_BASE_REF="main")

    def test_broken_repository_is_an_error(self):
        self.write(document())
        (self.root / ".git/HEAD").unlink()
        self.cli(2, "cannot look up origin/main", GIT_CEILING_DIRECTORIES=str(self.root.parent))

    def test_compares_with_base_ref(self):
        self.write(document())
        self.commit("contract")
        self.cli(0, "PASS: no breaking change", API_CONTRACT_BASE_REF="main", API_CONTRACT_REQUIRE_BASE="1")
        self.write(self.broken())
        self.cli(1, "BREAKING: #/components/schemas/Out/properties/note: property removed from a response",
                 API_CONTRACT_BASE_REF="main")
        self.snapshot.unlink()
        self.cli(1, "present at the base but missing now", API_CONTRACT_BASE_REF="main")

    def test_fork_point_ignores_later_base_commits(self):
        self.write(document())
        self.commit("contract")
        self.git("checkout", "-q", "-b", "topic")
        self.git("checkout", "-q", "main")
        newer = document()
        schema(newer, "Out")["properties"]["later"] = {"type": "string"}
        self.write(newer)
        self.commit("later")
        self.git("checkout", "-q", "topic")
        self.cli(0, "PASS: no breaking change", API_CONTRACT_BASE_REF="main")

    def test_local_run_falls_back_to_origin_main(self):
        self.write(document())
        self.cli(0, "no compatibility comparison was made")
        self.commit("contract")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.write(self.broken())
        self.cli(1, "property removed from a response")

    def test_required_or_unresolvable_base_fails(self):
        self.write(document())
        self.commit("contract")
        self.git("update-ref", "refs/remotes/origin/main", "HEAD")
        self.cli(2, "base contract required", API_CONTRACT_REQUIRE_BASE="1")
        self.cli(2, "does not resolve", API_CONTRACT_BASE_REF="nope", API_CONTRACT_REQUIRE_BASE="1")
        self.cli(2, "does not resolve", API_CONTRACT_BASE_REF="nope")
        self.git("checkout", "-q", "--orphan", "other")
        self.commit("unrelated")
        self.cli(2, "no merge base", API_CONTRACT_BASE_REF="main")


if __name__ == "__main__":
    unittest.main()
