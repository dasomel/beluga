"""Static client scopes: one definition file, no scratch realm (#3).

Replays the whole rendered keycloak-clients Job against a fake Keycloak that only knows the `beluga` realm.

EXPECTED_BUILTINS was compared field by field with Keycloak tag 26.8.2 (the image pinned in VERSIONS.md),
all under services/src/main/java/org/keycloak/protocol/oidc/ unless noted:
- email scope: OIDCLoginProtocolFactory.java 143 (consent text), 462-469 (description, flags, mappers)
- web-origins scope: OIDCLoginProtocolFactory.java 554-565
- acr scope: OIDCLoginProtocolFactory.java 600-611 (no consent screen text is set)
- "email" mapper: OIDCLoginProtocolFactory.java 325-328 -> mappers/UserAttributeMapper.java createClaimMapper
  (multivalued=false) -> mappers/OIDCAttributeMapperHelper.java 383-410
- "email verified" mapper: OIDCLoginProtocolFactory.java 357-360 -> mappers/UserPropertyMapper.java
  createClaimMapper -> the same helper
- "allowed web origins" mapper: OIDCLoginProtocolFactory.java 384 ->
  mappers/AllowedWebOriginsProtocolMapper.java createClaimMapper (access token, introspection)
- "acr loa level" mapper: OIDCLoginProtocolFactory.java 398-400 -> mappers/AcrProtocolMapper.java create
  (access token, ID token, introspection)
- attribute keys: server-spi/src/main/java/org/keycloak/models/ClientScopeModel.java 91-94
A Keycloak version change must repeat this comparison.
"""
import contextlib
import copy
import io
import json
import os
import re
import subprocess
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest.mock import patch

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFINITIONS = ROOT / "gitops/charts/beluga-platform/files/keycloak-client-scopes.json"
REQUIRED = ["web-origins", "acr", "profile", "roles", "email", "groups"]
BUILTINS = ["email", "web-origins", "acr"]


def _mapper(name, kind, config):
    return {"name": name, "protocol": "openid-connect", "protocolMapper": kind, "consentRequired": False,
            "config": config}


def _claim(attribute, claim, json_type):
    return {"user.attribute": attribute, "claim.name": claim, "jsonType.label": json_type,
            "access.token.claim": "true", "id.token.claim": "true", "userinfo.token.claim": "true",
            "introspection.token.claim": "true"}


EXPECTED_BUILTINS = {
    "email": {
        "name": "email",
        "description": "OpenID Connect built-in scope: email",
        "protocol": "openid-connect",
        "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": "true",
                       "consent.screen.text": "${emailScopeConsentText}"},
        "protocolMappers": [
            _mapper("email", "oidc-usermodel-attribute-mapper", _claim("email", "email", "String")),
            _mapper("email verified", "oidc-usermodel-property-mapper",
                    _claim("emailVerified", "email_verified", "boolean")),
        ],
    },
    "web-origins": {
        "name": "web-origins",
        "description": "OpenID Connect scope for add allowed web origins to the access token",
        "protocol": "openid-connect",
        "attributes": {"include.in.token.scope": "false", "display.on.consent.screen": "false",
                       "consent.screen.text": ""},
        "protocolMappers": [
            _mapper("allowed web origins", "oidc-allowed-origins-mapper",
                    {"access.token.claim": "true", "introspection.token.claim": "true"}),
        ],
    },
    "acr": {
        "name": "acr",
        "description": "OpenID Connect scope for add acr (authentication context class reference) to the token",
        "protocol": "openid-connect",
        "attributes": {"include.in.token.scope": "false", "display.on.consent.screen": "false"},
        "protocolMappers": [
            _mapper("acr loa level", "oidc-acr-mapper",
                    {"access.token.claim": "true", "id.token.claim": "true", "introspection.token.claim": "true"}),
        ],
    },
}


def _scope(name, consent, mapper):
    return {"name": name, "protocol": "openid-connect",
            "attributes": {"include.in.token.scope": "true", "display.on.consent.screen": consent},
            "protocolMappers": [mapper]}


def _tokens(claim, **extra):
    return {**extra, "claim.name": claim, "id.token.claim": "true", "access.token.claim": "true",
            "userinfo.token.claim": "true"}


# Beluga's own scopes: a change here changes issued tokens, so it has to be made on purpose.
EXPECTED_BELUGA = {
    # Superset (AUTH_ROLES_MAPPING) and Grafana (role_attribute_path) match bare names: full.path stays false.
    # beluga-manager has its own full-path mapper and drops this scope; Trino takes groups from LDAP.
    "groups": _scope("groups", "true", _mapper("groups", "oidc-group-membership-mapper",
                                                _tokens("groups", **{"full.path": "false"}))),
    # Lakekeeper checks this audience in the access token (see ConsumerContract).
    "lakekeeper": _scope("lakekeeper", "false", _mapper(
        "lakekeeper audience", "oidc-audience-mapper",
        {"included.client.audience": "lakekeeper", "id.token.claim": "false", "access.token.claim": "true"})),
    # No reader in this repository; pinned as the published token shape.
    "roles": _scope("roles", "true", _mapper("realm roles", "oidc-usermodel-realm-role-mapper",
                                             _tokens("roles", multivalued="true"))),
    # The user identity for Trino, Lakekeeper, Superset, Grafana, OpenMetadata and the Manager.
    "profile": _scope("profile", "true", _mapper(
        "username", "oidc-usermodel-property-mapper",
        _tokens("preferred_username", **{"user.attribute": "username", "jsonType.label": "String"}))),
}


def render(chart, profile="default", manager_readers=False):
    command = ["helm", "template", str(ROOT / "gitops/charts" / chart)]
    if profile != "default":
        command += ["-f", str(ROOT / "gitops/values/sso.yaml"), "-f", str(ROOT / "gitops/values/profile-full.yaml")]
    if profile == "kakao":
        if chart == "beluga-platform":
            command += ["-f", str(ROOT / "gitops/charts/beluga-platform/values-kakao.yaml")]
        command += ["-f", str(ROOT / "gitops/values/domain-kakao.yaml")]
    if manager_readers:
        command += ["--set", "managerQueryHistory.enabled=true", "--set", "managerQualityReader.enabled=true"]
    out = subprocess.run(command, check=True, capture_output=True, text=True).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def job_and_realm(docs):
    job = next(d for d in docs if d["kind"] == "Job" and d["metadata"]["name"] == "keycloak-clients")
    container = job["spec"]["template"]["spec"]["containers"][0]
    config = next(d for d in docs if d["kind"] == "ConfigMap" and d["metadata"]["name"] == "keycloak-realm")
    return container, json.loads(config["data"]["beluga-realm.json"])


class _Response:
    def __init__(self, status, body):
        self.status, self.body = status, body

    def read(self):
        return self.body.encode()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeKeycloak:
    """The `beluga` realm as --import-realm leaves it: unknown scope names on a client are skipped."""

    def __init__(self, realm, scopes=None, lose_scope_writes=False):
        self.serial = 0
        self.lose_scope_writes = lose_scope_writes
        self.writes = []
        self.outside = []
        self.realm = {k: v for k, v in realm.items() if k not in ("clients", "clientScopes", "roles", "groups")}
        definitions = realm["clientScopes"] if scopes is None else scopes
        self.scopes = {s["name"]: self._stored(s) for s in definitions}
        self.clients = {}
        for client in realm["clients"]:
            self._add_client(client)

    def _new_id(self):
        self.serial += 1
        return f"id-{self.serial}"

    def _stored(self, rep):
        stored = copy.deepcopy(rep)
        stored["id"] = self._new_id()
        for mapper in stored.get("protocolMappers", []):
            mapper["id"] = self._new_id()
        return stored

    def _add_client(self, rep):
        client = self._stored(rep)
        client.setdefault("attributes", {})
        client["secret"] = "generated-by-keycloak"
        for kind in ("default", "optional"):
            names = client.pop(f"{kind}ClientScopes", [])
            client[kind] = [n for n in names if n in self.scopes]
        self.clients[client["id"]] = client

    def urlopen(self, request):
        method = request.get_method()
        path = urllib.parse.urlsplit(request.full_url).path
        if path.endswith("/protocol/openid-connect/token"):
            return _Response(200, json.dumps({"access_token": "synthetic"}))
        if path == "/realms/beluga":
            return _Response(200, "{}")
        if path != "/admin/realms/beluga" and not path.startswith("/admin/realms/beluga/"):
            self.outside.append((method, path))
            raise urllib.error.HTTPError(request.full_url, 403, "outside beluga", {}, io.BytesIO(b""))
        if method == "DELETE" and path == "/admin/realms/beluga":
            self.outside.append((method, path))
        if method != "GET":
            self.writes.append((method, path))
        data = json.loads(request.data) if request.data else None
        status, body = self._route(method, path.split("/")[4:], data)
        return _Response(status, "" if body is None else json.dumps(body))

    def _route(self, method, parts, data):
        if not parts:
            if method == "GET":
                return 200, self.realm
            self.realm.update(data)
            return 204, None
        if parts == ["client-scopes"]:
            if method == "GET":
                return 200, list(self.scopes.values())
            if not self.lose_scope_writes:
                assert data["name"] not in self.scopes, f"overwrote scope {data['name']}"
                self.scopes[data["name"]] = self._stored(data)
            return 201, None
        assert parts[0] == "clients", parts
        if len(parts) == 1:
            if method == "GET":
                return 200, list(self.clients.values())
            self._add_client(data)
            return 201, None
        client = self.clients[parts[1]]
        rest = parts[2:]
        if not rest:
            if method == "GET":
                return 200, client
            attributes = data.pop("attributes", None)
            client.update(data)
            client["attributes"].update(attributes or {})
            return 204, None
        if rest == ["client-secret"]:
            return 200, {"value": client["secret"]}
        if rest[0] in ("default-client-scopes", "optional-client-scopes"):
            kind = rest[0].split("-")[0]
            if method == "GET":
                return 200, [{"id": self.scopes[n]["id"], "name": n} for n in client[kind]]
            name = next(n for n, s in self.scopes.items() if s["id"] == rest[1])
            if method == "PUT":
                client[kind].append(name)
            else:
                client[kind].remove(name)
            return 204, None
        assert rest[:2] == ["protocol-mappers", "models"], rest
        mappers = client.setdefault("protocolMappers", [])
        if method == "GET":
            return 200, mappers
        if method == "POST":
            mappers.append({**data, "id": self._new_id()})
            return 201, None
        client["protocolMappers"] = [data if m["id"] == rest[2] else m for m in mappers]
        return 204, None


def run_job(container, server):
    env = {e["name"]: f"synthetic-{e['name']}" for e in container["env"]}
    code, output = 0, io.StringIO()
    with patch.dict(os.environ, env), patch("urllib.request.urlopen", server.urlopen), \
            patch("time.sleep", lambda *_: None), contextlib.redirect_stdout(output):
        try:
            exec(compile(container["command"][-1], "keycloak-clients", "exec"), {"__name__": "__main__"})
        except SystemExit as error:
            code = error.code
    return code, output.getvalue()


REALM_PATH = re.compile(r"/admin/realms(?!/(?:\{REALM\}|\$\{?REALM\}?|beluga)(?![-\w]))")


def realm_scope_violations(source):
    """Lines of a Job script that reach the realm collection or a realm other than `beluga`."""
    bad = [line.strip() for line in source.splitlines()
           if not line.lstrip().startswith("#") and REALM_PATH.search(line)]
    bad += [f"REALM = {value!r}" for value in re.findall(r"^\s*REALM *= *[\"']?([-\w]+)", source, re.M)
            if value != "beluga"]
    return bad


class SharedDefinitions(unittest.TestCase):
    def test_builtin_definitions_match_keycloak_26_8_2(self):
        by_name = {s["name"]: s for s in json.loads(DEFINITIONS.read_text())}
        self.assertEqual({n: by_name[n] for n in BUILTINS}, EXPECTED_BUILTINS)

    def test_keycloak_version_still_matches_the_comparison(self):
        self.assertRegex((ROOT / "VERSIONS.md").read_text(), r"\| Keycloak \| 26\.8\.2 \|")

    def test_import_and_job_read_the_same_definitions(self):
        definitions = json.loads(DEFINITIONS.read_text())
        self.assertEqual(sorted(s["name"] for s in definitions), sorted(REQUIRED + ["lakekeeper"]))
        for profile in ("default", "full", "kakao"):
            container, realm = job_and_realm(render("beluga-platform", profile))
            server = FakeKeycloak(realm, scopes=[])
            code, output = run_job(container, server)
            self.assertEqual(code, 0, output)
            self.assertEqual(realm["clientScopes"], definitions, profile)
            created = {n: s for n, s in server.scopes.items()}
            self.assertEqual(sorted(created), sorted(REQUIRED), profile)
            for name, stored in created.items():
                stored = copy.deepcopy(stored)
                del stored["id"]
                for mapper in stored["protocolMappers"]:
                    del mapper["id"]
                self.assertEqual(stored, next(s for s in definitions if s["name"] == name), f"{profile} {name}")


class ConsumerContract(unittest.TestCase):
    def test_beluga_definitions_are_pinned(self):
        by_name = {s["name"]: s for s in json.loads(DEFINITIONS.read_text())}
        self.assertEqual({n: by_name[n] for n in EXPECTED_BELUGA}, EXPECTED_BELUGA)

    def test_realm_default_scopes(self):
        # A client created without its own list gets these: `email` is requested by Superset, Grafana and
        # Airflow; `lakekeeper` must stay out, or every such client would get the Lakekeeper audience.
        for profile in ("default", "full", "kakao"):
            _, realm = job_and_realm(render("beluga-platform", profile))
            self.assertEqual(realm["defaultDefaultClientScopes"], REQUIRED, profile)

    def test_claims_match_what_the_consumers_are_configured_to_read(self):
        docs = render("beluga-data", "full")
        rendered = yaml.safe_dump(docs, width=10_000)
        audiences = [e["value"] for d in docs if d["kind"] == "Deployment"
                     for c in d["spec"]["template"]["spec"]["containers"] for e in c.get("env", [])
                     if e["name"] == "LAKEKEEPER__OPENID_AUDIENCE"]
        by_name = {s["name"]: s for s in json.loads(DEFINITIONS.read_text())}
        mappers = {n: by_name[n]["protocolMappers"][0]["config"] for n in EXPECTED_BELUGA}
        self.assertEqual(audiences, [mappers["lakekeeper"]["included.client.audience"]])
        self.assertIn("iceberg.rest-catalog.oauth2.scope=lakekeeper", rendered)
        username = mappers["profile"]["claim.name"]
        self.assertIn(f"http-server.authentication.oauth2.principal-field={username}", rendered)
        grafana = (ROOT / "gitops/charts/beluga-platform/files/observability/grafana.ini").read_text()
        self.assertIn(f"login_attribute_path = {username}\n", grafana)
        groups = mappers["groups"]["claim.name"]
        self.assertIn(f"contains({groups}[*], 'admins')", grafana)
        superset = (ROOT / "gitops/charts/beluga-data/templates/08-superset.yaml").read_text()
        self.assertIn(f'"role_keys": me.get("{groups}", [])', superset)


class Reconcile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.container, cls.realm = job_and_realm(render("beluga-platform"))

    def scope_writes(self, server):
        return [w for w in server.writes if "client-scopes" in w[1]]

    def assert_second_run_writes_nothing(self, server):
        server.writes.clear()
        code, output = run_job(self.container, server)
        self.assertEqual((code, server.writes, server.outside), (0, [], []), output)

    def test_every_declared_client_lists_its_scopes(self):
        # A client without an explicit list would inherit the realm defaults and gain claims on a fresh install.
        for client in self.realm["clients"]:
            self.assertIn("defaultClientScopes", client, client["clientId"])

    def test_fresh_import_needs_no_scope_write(self):
        for profile in ("default", "full", "kakao"):
            for history in (False, True):
                container, realm = job_and_realm(render("beluga-platform", profile, history))
                server = FakeKeycloak(realm)
                for client in realm["clients"]:
                    stored = next(c for c in server.clients.values() if c["clientId"] == client["clientId"])
                    self.assertEqual(stored["default"], client["defaultClientScopes"], client["clientId"])
                code, output = run_job(container, server)
                self.assertEqual((code, server.outside), (0, []), output)
                self.assertEqual(self.scope_writes(server), [], f"{profile} history={history}")

    def test_missing_builtins_are_created_and_assigned(self):
        server = FakeKeycloak(self.realm, scopes=[s for s in self.realm["clientScopes"] if s["name"] not in BUILTINS])
        code, output = run_job(self.container, server)
        self.assertEqual((code, server.outside), (0, []), output)
        self.assertEqual(server.writes.count(("POST", "/admin/realms/beluga/client-scopes")), 3)
        for client in server.clients.values():
            wanted = next((c for c in self.realm["clients"] if c["clientId"] == client["clientId"]))
            self.assertEqual(sorted(client["default"]), sorted(wanted["defaultClientScopes"]), client["clientId"])
        self.assert_second_run_writes_nothing(server)

    def test_existing_scopes_and_mappers_are_not_overwritten(self):
        scopes = copy.deepcopy(self.realm["clientScopes"])
        for scope in scopes:
            scope["attributes"]["operator.note"] = "kept"
            if scope["name"] == "email":
                scope["protocolMappers"] = []
        server = FakeKeycloak(self.realm, scopes=scopes)
        before = copy.deepcopy(server.scopes)
        code, output = run_job(self.container, server)
        self.assertEqual(code, 0, output)
        self.assertEqual(self.scope_writes(server), [])
        self.assertEqual(server.scopes, before)
        self.assert_second_run_writes_nothing(server)

    def test_lost_scope_write_fails_closed(self):
        server = FakeKeycloak(self.realm, scopes=[], lose_scope_writes=True)
        code, output = run_job(self.container, server)
        self.assertEqual(code, 1, output)
        self.assertIn("still missing", output)
        self.assertFalse([w for w in server.writes if "/default-client-scopes/" in w[1]])


class RealmScopeGate(unittest.TestCase):
    """No rendered Job may create or delete a realm, or reach a realm other than `beluga`."""

    def test_rendered_jobs_stay_inside_the_beluga_realm(self):
        for chart in ("beluga-platform", "beluga-data"):
            for profile in ("default", "full", "kakao"):
                for doc in render(chart, profile, chart == "beluga-platform"):
                    if doc["kind"] not in ("Job", "CronJob"):
                        continue
                    spec = doc["spec"] if doc["kind"] == "Job" else doc["spec"]["jobTemplate"]["spec"]
                    for container in spec["template"]["spec"]["containers"]:
                        source = "\n".join(container.get("command", []) + container.get("args", []))
                        self.assertEqual(realm_scope_violations(source), [], doc["metadata"]["name"])
                        for line in source.splitlines():
                            self.assertFalse('method="DELETE"' in line and "admin_realm_url" in line, line)

    def test_gate_rejects_scratch_realm_calls(self):
        for line in ('realms_url = f"{KC_BASE}/admin/realms"',
                     'make_req(f"{KC_BASE}/admin/realms/{SCRATCH_REALM}", method="DELETE")',
                     'curl -X POST "$KC/admin/realms" -d @realm.json',
                     'url = f"{KC_BASE}/admin/realms/master/clients"',
                     'url = KC_BASE + "/admin/realms/" + name',
                     'url = f"{KC_BASE}/admin/realms/beluga-tmp"',
                     'REALM = "master"'):
            self.assertTrue(realm_scope_violations(line), line)
        self.assertEqual(realm_scope_violations('u = f"{KC_BASE}/admin/realms/{REALM}/clients"'), [])


if __name__ == "__main__":
    unittest.main()
