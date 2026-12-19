"""Replay of the rendered keycloak-clients Job's security audit reconcile (#49 C2)."""
import json
import subprocess
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BEGIN = "# 8. #49 C2:"
END = 'print("Keycloak client reconciliation completed successfully.")'


def rendered_script():
    out = subprocess.run(
        ["/opt/homebrew/bin/helm" if Path("/opt/homebrew/bin/helm").exists() else "helm",
         "template", "t", str(ROOT / "gitops/charts/beluga-platform")],
        check=True, capture_output=True, text=True).stdout
    for d in yaml.safe_load_all(out):
        if d and d.get("kind") == "Job" and d["metadata"]["name"].startswith("keycloak-clients"):
            return d["spec"]["template"]["spec"]["containers"][0]["command"][-1] \
                if True else None
    raise AssertionError("keycloak-clients Job not rendered")


def block(source):
    lines = source[source.index(BEGIN):source.index(END)].splitlines()
    # dedent to the block's own indent
    indent = len(lines[0]) - len(lines[0].lstrip())
    return "\n".join(l[indent:] for l in lines)


def replay(realm_now, put_status=204, apply_put=True):
    src = rendered_script()
    state = dict(realm_now)
    puts = []

    def make_req(url, data=None, headers=None, method=None):
        if method == "PUT":
            puts.append(data)
            if put_status == 204 and apply_put:
                state.update(data)
            return put_status, ""
        return 200, json.dumps(state)

    class Exit(Exception):
        pass

    import sys as _sys
    env = {"make_req": make_req, "get_admin_token": lambda: "t", "json": json,
           "admin_realm_url": "u", "REALM": "beluga", "realm_now": realm_now,
           "sys": type("S", (), {"exit": staticmethod(lambda c=0: (_ for _ in ()).throw(SystemExit(c)))})}
    code = 0
    try:
        exec(block(src), env)
    except SystemExit as e:
        code = e.code
    return puts, code


class SecurityAuditReconcile(unittest.TestCase):
    def test_fresh_realm_gets_events_and_brute_force(self):
        puts, code = replay({})
        self.assertEqual(code, 0)
        self.assertEqual(len(puts), 1)
        p = puts[0]
        self.assertIs(p["eventsEnabled"], True)
        self.assertIs(p["adminEventsEnabled"], True)
        self.assertNotIn("adminEventsDetailsEnabled", p)
        self.assertIs(p["bruteForceProtected"], True)
        self.assertIs(p["permanentLockout"], False)
        self.assertEqual(p["eventsExpiration"], 2592000)

    def test_already_configured_realm_is_untouched(self):
        puts, code = replay({"eventsEnabled": True, "adminEventsEnabled": True, "bruteForceProtected": True})
        self.assertEqual((puts, code), ([], 0))

    def test_only_missing_groups_are_patched(self):
        puts, _ = replay({"eventsEnabled": True, "adminEventsEnabled": True})
        self.assertEqual(len(puts), 1)
        self.assertNotIn("eventsEnabled", puts[0])
        self.assertIn("bruteForceProtected", puts[0])

    def test_put_failure_fails_closed(self):
        _, code = replay({}, put_status=500)
        self.assertEqual(code, 1)

    def test_unapplied_put_fails_verification(self):
        _, code = replay({}, apply_put=False)
        self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
