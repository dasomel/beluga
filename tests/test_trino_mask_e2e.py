#!/usr/bin/env python3
"""D-PII-8 (issue #8): execute compiled column masks in a real Trino that asks a real OPA.

The fixture policy (tests/fixtures/trino-mask) is compiled by the real policy compiler. OPA and
Trino run in containers from the images the charts deploy, with the OPA URIs of the chart's
access-control.properties and a memory catalog named like the deployed one (`iceberg`). Users and
groups come from Trino's file group provider, not from Keycloak. It also runs the query-owner grant
(issue #14) over the coordinator REST API: admins view and kill, others cannot. This is container evidence: it
does not show the Iceberg connector, OIDC group claims or a live cluster.

Needs Docker and the manager/ npm dependencies. Outside CI a missing Docker skips with a notice;
with CI=true it fails closed.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_trino_opa_policy import docker_available, opa_image  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/trino-mask"
TRINO_VALUES = ROOT / "gitops/charts/beluga-data/values.yaml"
TRINO_TEMPLATE = ROOT / "gitops/charts/beluga-data/templates/06-trino.yaml"
GROUPS = "analysts:alice,eve,root\nengineers:eve,root\nadmins:root\n"  # Keycloak composites: an engineer is also an analyst
ANALYST, ENGINEER, ADMIN = "alice", "eve", "root"
# Cross join of 10^15 rows: keeps running until somebody kills it.
SLOW_SQL = "select count(*) from " + ", ".join(
    f"unnest(sequence(1, 10000)) as t{n}(c{n})" for n in range(4))


def trino_image() -> str:
    images = set(re.findall(r"image:\s*\"?(trinodb/trino:[^\s\"]+)", TRINO_VALUES.read_text(encoding="utf-8")))
    if len(images) != 1:
        raise AssertionError(f"expected exactly one Trino image in {TRINO_VALUES}, found {sorted(images)}")
    return images.pop()


def access_control_properties() -> str:
    """The chart's OPA settings, with the in-cluster OPA host replaced by the container alias."""
    lines = re.findall(r"^\s+((?:access-control\.name|opa\.policy\.[\w-]+)=\S+)$",
                       TRINO_TEMPLATE.read_text(encoding="utf-8"), re.M)
    text = "\n".join(lines).replace("opa.iam.svc.cluster.local", "opa") + "\n"
    for key in ("access-control.name=opa", "opa.policy.uri=", "opa.policy.row-filters-uri=",
                "opa.policy.column-masking-uri="):
        if text.count(key) != 1:
            raise AssertionError(f"expected exactly one '{key}' in {TRINO_TEMPLATE}")
    return text


def compile_policy(out: Path) -> Path:
    subprocess.run(["npm", "run", "--silent", "policyctl", "--", "compile", str(FIXTURE), "--out", str(out)],
                   cwd=ROOT / "manager", check=True, timeout=600)
    return out / "trino.rego"


def docker(*args: str, timeout: int = 120) -> subprocess.CompletedProcess:
    result = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=timeout)
    if result.returncode != 0:
        raise AssertionError(f"docker {' '.join(args)} failed:\n{result.stdout}\n{result.stderr}")
    return result


class Stack:
    """OPA + Trino on a private --internal network; queries go through the Trino CLI in the container."""

    def __init__(self):
        run = uuid.uuid4().hex[:8]
        self.network, self.opa, self.trino = (f"beluga-mask-{name}-{run}" for name in ("net", "opa", "trino"))

    def start(self, work: Path):
        policy_dir = work / "policy"
        policy_dir.mkdir()
        compile_policy(policy_dir)
        files = {
            "catalog/iceberg.properties": "connector.name=memory\n",
            "access-control.properties": access_control_properties(),
            "group-provider.properties": "group-provider.name=file\nfile.group-file=/etc/trino/groups.txt\n",
            "groups.txt": GROUPS,
        }
        for name, content in files.items():
            (work / name).parent.mkdir(exist_ok=True)
            (work / name).write_text(content, encoding="utf-8")
        docker("network", "create", "--internal", self.network)
        docker("create", "--name", self.opa, "--network", self.network, "--network-alias", "opa", opa_image(),
               "run", "--server", "--addr=0.0.0.0:8181", "--disable-telemetry", "/work/trino.rego", timeout=600)
        docker("cp", str(policy_dir), f"{self.opa}:/work")
        docker("start", self.opa)
        docker("create", "--name", self.trino, "--network", self.network, trino_image(), timeout=900)
        for name in files:
            docker("cp", str(work / name), f"{self.trino}:/etc/trino/{name}")
        docker("start", self.trino)
        self.wait()

    def wait(self):
        deadline = time.monotonic() + 300
        while True:
            _, error = self.query(ANALYST, "select 1")
            if error is None:
                return
            if time.monotonic() > deadline:
                logs = subprocess.run(["docker", "logs", "--tail", "80", self.trino], capture_output=True, text=True)
                raise AssertionError(f"Trino did not become ready: {error}\n{logs.stdout}\n{logs.stderr}")
            time.sleep(3)

    def query(self, user: str, sql: str):
        """Returns (rows, None) or (None, error text)."""
        result = subprocess.run(
            ["docker", "exec", self.trino, "trino", "--user", user, "--output-format", "JSON", "--execute", sql],
            capture_output=True, text=True, timeout=120,
        )
        if result.returncode != 0:
            return None, result.stdout + result.stderr
        return [list(json.loads(line).values()) for line in result.stdout.splitlines() if line.startswith("{")], None

    def api(self, user: str, method: str, url: str, body=None):
        """REST call to the coordinator as `user`; returns (HTTP status, response body)."""
        if url.startswith("/"):
            url = "http://localhost:8080" + url
        args = ["docker", "exec", self.trino, "curl", "-sS", "-X", method, "-H", f"X-Trino-User: {user}",
                "-w", "\n%{http_code}", url]
        if body is not None:
            args += ["--data-binary", body]
        result = subprocess.run(args, capture_output=True, text=True, timeout=120)
        if result.returncode != 0:
            raise AssertionError(f"{method} {url} failed:\n{result.stderr}")
        text, _, status = result.stdout.rpartition("\n")
        return int(status), text

    def close(self):
        for args in (["rm", "-f", self.trino], ["rm", "-f", self.opa], ["network", "rm", self.network]):
            subprocess.run(["docker", *args], capture_output=True, timeout=120)


def sha256_hex(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest().upper()  # Trino to_hex is upper case


# id, email, name, city, birth_year, note
CUSTOMERS = [
    (1, "alice@example.com", "Alice", "Seoul", 1990, "x"),
    (2, None, None, None, None, None),
    (3, "한글@예시.kr", "김민", "Busan", 1985, "y"),
    (4, "a", "a", "a", 1, "z"),
    (5, "", "", "", 0, ""),
    (6, "bob@example.com", "Bob", "Daegu", 2000, "w"),
    # Padding must not turn a 1-2 character value into a "long" one.
    (7, None, "김민 ", None, None, "trailing"),
    (8, None, "  김민", None, None, "leading"),
    (9, None, "    ", None, None, "whitespace only"),
    (10, None, "김민\u00a0\u200b", None, None, "no-break and zero-width, which Trino trim() keeps"),
    (11, None, "김 민", None, None, "inner space"),
    (12, None, "  Carol", None, None, "leading, long"),
    (13, None, "Carol  ", None, None, "trailing, long"),
]
PARTIAL = {1: "Al***", 2: None, 3: "***", 4: "***", 5: "***", 6: "Bo***",
           7: "***", 8: "***", 9: "***", 10: "***", 11: "***", 12: "  ***", 13: "Ca***"}


def literal(value) -> str:
    if value is None:
        return "null"
    return str(value) if isinstance(value, int) else "'" + value.replace("'", "''") + "'"


class TrinoMaskTest(unittest.TestCase):
    stack = None

    @classmethod
    def setUpClass(cls):
        if not docker_available():
            if os.environ.get("CI") == "true":
                raise AssertionError("Docker is required for the Trino mask tests in CI")
            raise unittest.SkipTest("Docker not available; Trino mask tests skipped (CI runs them)")
        cls.tmp = tempfile.TemporaryDirectory(prefix="beluga-trino-")
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.stack = Stack()
        cls.addClassCleanup(cls.stack.close)  # registered first so a failed start is still removed
        cls.stack.start(Path(cls.tmp.name))
        rows = ", ".join("(" + ", ".join(map(literal, row)) + ")" for row in CUSTOMERS)
        for sql in (
            "create schema iceberg.lake",
            "create table iceberg.lake.customers "
            "(id integer, email varchar, name varchar, city varchar, birth_year integer, note varchar)",
            f"insert into iceberg.lake.customers values {rows}",
            "create table iceberg.lake.bounded (id integer, code varchar(12))",
            "insert into iceberg.lake.bounded values (1, 'secret')",
            "create table iceberg.lake.numeric (id integer, code integer)",
            "insert into iceberg.lake.numeric values (1, 4242)",
            "create table iceberg.lake.undeclared (id integer)",
        ):
            _, error = cls.stack.query(ENGINEER, sql)
            if error is not None:
                raise AssertionError(f"setup failed: {sql}\n{error}")

    def rows(self, user, sql):
        rows, error = self.stack.query(user, sql)
        self.assertIsNone(error, f"{user}: {sql}\n{error}")
        return rows

    def error(self, user, sql, expected):
        rows, error = self.stack.query(user, sql)
        self.assertIsNotNone(error, f"{user}: {sql} must fail, returned {rows}")
        self.assertIn(expected, error)

    def start_slow_query(self, user):
        status, text = self.stack.api(user, "POST", "/v1/statement", SLOW_SQL)
        self.assertEqual(status, 200, text)
        first = json.loads(text)
        query_id = first["id"]
        self.addCleanup(self.stack.api, user, "DELETE", f"/v1/query/{query_id}")
        status, text = self.stack.api(user, "GET", first["nextUri"])  # dispatches the query
        self.assertEqual(status, 200, text)
        return query_id

    def visible_queries(self, user):
        status, text = self.stack.api(user, "GET", "/v1/query")
        self.assertEqual(status, 200, text)
        return {query["queryId"] for query in json.loads(text)}

    def state(self, user, query_id):
        status, text = self.stack.api(user, "GET", f"/v1/query/{query_id}")
        self.assertEqual(status, 200, text)
        return json.loads(text)

    def test_admin_sees_and_kills_another_users_query(self):
        query_id = self.start_slow_query(ANALYST)
        self.assertIn(query_id, self.visible_queries(ADMIN))
        self.assertNotIn(self.state(ADMIN, query_id)["state"], ("FINISHED", "FAILED"))
        status, text = self.stack.api(ADMIN, "PUT", f"/v1/query/{query_id}/killed", "stopped by admin")
        self.assertEqual(status, 202, text)
        deadline = time.monotonic() + 60
        while (info := self.state(ANALYST, query_id))["state"] != "FAILED":
            self.assertLess(time.monotonic(), deadline, info["state"])
            time.sleep(1)
        self.assertEqual(info["errorCode"]["name"], "ADMINISTRATIVELY_KILLED")

    def test_others_cannot_see_or_kill_an_admins_query(self):
        query_id = self.start_slow_query(ADMIN)
        for user in (ANALYST, ENGINEER):
            self.assertNotIn(query_id, self.visible_queries(user))
            status, text = self.stack.api(user, "GET", f"/v1/query/{query_id}")
            self.assertEqual(status, 403, f"{user} view: {text}")
            status, text = self.stack.api(user, "PUT", f"/v1/query/{query_id}/killed", "no")
            self.assertEqual(status, 403, f"{user} kill: {text}")
        self.assertNotEqual(self.state(ADMIN, query_id)["state"], "FAILED")

    def test_admin_still_cannot_kill_through_the_system_procedure(self):
        # Only the two query abilities were granted: CALL also needs ExecuteProcedure.
        self.error(ADMIN, "call system.runtime.kill_query(query_id => '20000101_000000_00000_aaaaa')",
                   "Access Denied")

    def test_analyst_gets_masked_values(self):
        got = self.rows(ANALYST, "select * from iceberg.lake.customers order by id")
        expected = [[i, None if email is None else sha256_hex(email), PARTIAL[i], None, None, note]
                    for i, email, _, _, _, note in CUSTOMERS]
        self.assertEqual(got, expected)

    def test_analyst_predicates_see_masked_values_only(self):
        for where in ("email = 'alice@example.com'", "name = 'Alice'", "city = 'Seoul'", "birth_year = 1990"):
            self.assertEqual(self.rows(ANALYST, f"select count(*) from iceberg.lake.customers where {where}"), [[0]])

    def test_engineer_gets_raw_values(self):
        got = self.rows(ENGINEER, "select * from iceberg.lake.customers order by id")
        self.assertEqual(got, [list(row) for row in CUSTOMERS])

    def test_undeclared_table_is_denied(self):
        for user in (ANALYST, ENGINEER):
            _, error = self.stack.query(user, "select * from iceberg.lake.undeclared")
            self.assertIsNotNone(error, f"{user} must be denied")
            self.assertIn("Access Denied", error)
            self.assertIn("iceberg.lake.undeclared", error)

    def test_mask_on_bounded_varchar_fails_closed(self):
        # Known limit: Trino wants the mask to have the column's type, so even `select id` fails.
        # The deployed Iceberg catalog has no bounded varchar.
        for column in ("code", "id"):
            self.error(ANALYST, f"select {column} from iceberg.lake.bounded",
                       "Expected column mask for 'iceberg.lake.bounded.code' to be of type varchar(12)")
        self.assertEqual(self.rows(ENGINEER, "select code from iceberg.lake.bounded"), [["secret"]])

    def test_hash_mask_on_non_string_column_fails_closed(self):
        self.error(ANALYST, "select code from iceberg.lake.numeric", "Invalid column mask")
        self.assertEqual(self.rows(ENGINEER, "select code from iceberg.lake.numeric"), [[4242]])


if __name__ == "__main__":
    sys.exit(0 if unittest.main(exit=False).result.wasSuccessful() else 1)
