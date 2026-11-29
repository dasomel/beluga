"""Offline contract: analysts can use the "Beluga Trino" database in SQL Lab (D-SSQL-1, D-SSQL-2).

Superset 6.1's built-in sql_lab role grants the SQL Lab UI but no database access and Gamma has none,
so analysts (Gamma + sql_lab) could open SQL Lab yet not see the database. The superset-dashboard-import
Job therefore ensures a dedicated role holding exactly database_access on that database, looked up by
Superset's perm string, and the SSO role mapping gives analysts that role. This test renders the chart,
checks the mapping, and runs the Job's ensure_sql_role against a fake Superset security API.
"""
from pathlib import Path
import ast
import os
import re
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[1]
ROLE = "beluga_trino_sql"


def render(*extra):
    cmd = ["helm", "template", str(ROOT / "gitops/charts/beluga-data"), *extra]
    return [d for d in yaml.safe_load_all(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout) if d]


def role_mapping(docs):
    config = next(d for d in docs if d["kind"] == "Secret" and d["metadata"]["name"] == "superset-config")
    source = config["stringData"]["superset_config.py"]
    match = re.search(r"^AUTH_ROLES_MAPPING = (\{.*?\n\})", source, re.M | re.S)
    assert match, "AUTH_ROLES_MAPPING not found"
    return ast.literal_eval(match.group(1))


class FakeSecurityApi:
    def __init__(self, database_id):
        self.roles = [{"id": 1, "name": "Admin"}, {"id": 4, "name": "Gamma"}, {"id": 5, "name": "sql_lab"}]
        self.grants = {}
        self.posts = []
        self.pvms = [{"id": i, "permission": {"name": "can_read"}, "view_menu": {"name": f"View{i}"}} for i in range(1, 230)]
        self.pvms.append({"id": 230, "permission": {"name": "database_access"}, "view_menu": {"name": f"[Beluga Trino].(id:{database_id})"}})
        self.pvms.append({"id": 231, "permission": {"name": "database_access"}, "view_menu": {"name": "[Other DB].(id:99)"}})
        self.pvms.append({"id": 232, "permission": {"name": "schema_access"}, "view_menu": {"name": f"[Beluga Trino].[lake]"}})

    def __call__(self, method, path, payload=None):
        if method == "GET" and path.startswith("/api/v1/security/roles/?"):
            return 200, {"result": self.roles}
        if method == "POST" and path == "/api/v1/security/roles/":
            self.posts.append(payload)
            self.roles.append({"id": 9, "name": payload["name"]})
            return 201, {"id": 9, "result": payload}
        if method == "GET" and path.startswith("/api/v1/security/permissions-resources/"):
            page = int(path.split("page:")[1].split(",")[0])
            return 200, {"result": self.pvms[page * 100:(page + 1) * 100]}
        if method == "POST" and path.endswith("/permissions"):
            self.grants[int(path.split("/")[-2])] = list(payload["permission_view_menu_ids"])
            return 200, {"result": payload}
        if method == "GET" and path.endswith("/permissions/"):
            ids = self.grants.get(int(path.split("/")[-3]), [])
            rows = [p for p in self.pvms if p["id"] in ids]
            return 200, {"result": [{"id": p["id"], "permission_name": p["permission"]["name"],
                                     "view_menu_name": p["view_menu"]["name"]} for p in rows]}
        raise AssertionError((method, path))


def main():
    full = ["-f", str(ROOT / "gitops/values/sso.yaml"), "-f", str(ROOT / "gitops/values/profile-full.yaml")]
    for name, extra in {"default": [], "full": full}.items():
        docs = render(*extra)
        mapping = role_mapping(docs)
        assert mapping["analysts"] == ["Gamma", "sql_lab", ROLE], (name, mapping)
        assert mapping["engineers"] == ["Alpha", "sql_lab"], (name, mapping)
        assert mapping["admins"] == ["Admin"], (name, mapping)

        job = next(d for d in docs if d["kind"] == "Job" and d["metadata"]["name"] == "superset-dashboard-import")
        script = job["spec"]["template"]["spec"]["containers"][0]["command"][2]
        assert "ensure_sql_role(database_id)" in script, name
        os.environ.setdefault("SUPERSET_ADMIN_PASSWORD", "unit")
        os.environ.setdefault("TRINO_SVC_PASSWORD", "unit")
        namespace = {"__name__": "superset_import_under_test"}
        exec(compile(script, "superset-dashboard-import.py", "exec"), namespace)

        # The database id is whatever Superset assigned; the grant follows the perm string, not a fixed id.
        for database_id in (1, 7):
            fake = FakeSecurityApi(database_id)
            namespace["api"] = fake
            namespace["time"].sleep = lambda _seconds: None
            namespace["ensure_sql_role"](database_id)
            assert fake.grants == {9: [230]}, (name, database_id, fake.grants)
            # Rerun: the role is reused and its permissions are set, not appended.
            fake.grants[9] = [230, 1]
            namespace["ensure_sql_role"](database_id)
            assert fake.grants == {9: [230]}, (name, database_id, fake.grants)
            assert fake.posts == [{"name": ROLE}], (name, fake.posts)
    print("PASS: analysts map to Gamma+sql_lab+beluga_trino_sql; the import Job grants that role exactly "
          "database_access on [Beluga Trino].(id:<id>) and converges on rerun")


if __name__ == "__main__":
    main()
