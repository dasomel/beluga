#!/usr/bin/env python3
"""Negative and positive fixtures of the secret-in-argv gate (scripts/ci/check-secret-argv.py, Issue #3)."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("check_secret_argv", ROOT / "scripts/ci/check-secret-argv.py")
GATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(GATE)

LEAKS = [
    'ldapsearch -x -H "ldap://h:389" -D "$ADMIN_DN" -w "$ADMIN_PW" "(objectClass=*)"',
    'printf "%s" "$ldif" | ldapadd -x -D "$ADMIN_DN" -w"${LDAP_ADMIN_PASSWORD}"',
    'ldapmodify -x -D "$ADMIN_DN" \\\n  -w $PW',
    'HASH="$(slappasswd -s "$TRINO_LDAP_SERVICE_PASSWORD")"',
    'TOKEN=$(curl -fsS -u "lakekeeper-admin:${LAKEKEEPER_ADMIN_CLIENT_SECRET}" -d grant_type=client_credentials "$URL")',
    'curl -fsSu "$ADMIN:$PASS" https://x',
    'curl --user="flink:${S}" https://x',
    'curl -H "Authorization: Bearer ${LK_TOKEN}" https://x',
    'gw_curl -H "Authorization: Bearer ${t}" https://x',
    'curl -s -H "${AUTH_HEADER}" "${ASSIGN_URL}"',
    "kubectl run p -- sh -c \"curl -H 'X-API-KEY: ${ADMIN_KEY}' http://apisix\"",
    'curl -d "client_secret=${CLIENT_SECRET}" https://x',
    'curl --data-urlencode "password=$pw" https://x',
    'sed -e "s|__FLINK_S3_SECRET_KEY__|${FLINK_S3_SECRET_KEY}|g" "$src"',
    'sed \\\n  -e "s|__X__|flink:${FLINK_LAKEKEEPER_CLIENT_SECRET}|g" "$src"',
    'superset fab create-admin --username a --password "$SUPERSET_ADMIN_PASSWORD"',
    'superset fab reset-password --username admin --password "$(python3 -c \'x\')"',
    'kubectl create secret generic s --from-literal=password="${PG_PASS}"',
    'kubectl create secret generic s \\\n  --from-literal=pg-password="$(openssl rand -hex 16)"',
    'kubectl create secret generic s --from-literal=secret="${V}"',
    'kubectl exec p -- env PGPASSWORD="$pw" psql -c 1',
    'curl -sH "Authorization: Bearer ${T}" https://x',
    'curl -fsSd "client_secret=${CLIENT_SECRET}" https://x',
    'curl --oauth2-bearer "$T" https://x',
    'curl --proxy-user "a:${P}" https://x',
    'curl -U "a:$P" https://x',
    'sed -e "s:__X__:${S3_SECRET_KEY}:g" f',
    "sed \"s@__X__@$PASSWORD@\" f",
    'sed -e "${SED_SCRIPT}" "$src"',
    'printf x | sed "$SED_SCRIPT" f',
]
SAFE = [
    'ldapsearch -x -H "ldap://$LDAP_HOST:389" -D "$ADMIN_DN" -y "$ADMIN_PW_FILE" -b "$BASE_DN"',
    'HASH="$(slappasswd -T /secrets/ldap-reader/password)"',
    'curl -s -o /dev/null -w "%{http_code}" -H "Content-Type: application/json" "$URL"',
    'printf "Authorization: Bearer %s\\n" "$TOKEN" | curl -H @- "$URL"',
    'curl -H "@${ADMIN_HDR}" -H "Idempotency-Key: ${IDEM_KEY}" "$URL"',
    'curl -H @<(printf "Authorization: Bearer %s\\n" "$token") "$URL"',
    'curl --data-urlencode "password@${pass_file}" --data-urlencode "client_secret@${TMP}/s" "$URL"',
    'curl --netrc-file "${TMPDIR_L}/s3.netrc" --data-binary @"${TMPDIR_L}/w.json" "$URL"',
    'printf "s|__X__|%s|g\\n" "$SECRET_KEY" | sed -f - "$src"',
    'kubectl create secret generic s --from-literal=username=beluga_admin --from-file=password=<(printf "%s" "$PG_PASS")',
    '# curl -u "a:$PASSWORD" is only a comment',
    'sed -f "$SCRIPT" "$src"',
    'sed -n -f - "$SCRIPT_DIR/x"',
    'curl -sH "Accept: application/json" "$URL"',
    "bash -c 'PGPASSWORD=\"$(cat)\" exec psql -c \"$1\"' bash \"$1\"",
]


class GateFixtures(unittest.TestCase):
    def test_leaks_are_rejected(self):
        for script in LEAKS:
            with self.subTest(script=script):
                self.assertTrue(GATE.scan_shell(script))

    def test_safe_forms_are_accepted(self):
        for script in SAFE:
            with self.subTest(script=script):
                self.assertEqual(GATE.scan_shell(script), [])

    def test_exception_excuses_one_finding_and_goes_stale(self):
        (prefix, rule), = GATE.EXCEPTIONS
        excused = f"{prefix} line 3: {rule}"
        self.assertEqual(GATE.apply_exceptions([[excused]]), (set(), []))
        second = f"{prefix} line 9: {rule}"
        self.assertEqual(GATE.apply_exceptions([[excused, second]]), ({second}, []))
        other_rule = f"{prefix} line 3: secret flag with a variable"
        self.assertEqual(GATE.apply_exceptions([[excused, other_rule]]), ({other_rule}, []))
        other_container = excused.replace("render-s3-identities", "seaweedfs")
        remaining, stale = GATE.apply_exceptions([[other_container]])
        self.assertEqual((remaining, len(stale)), ({other_container}, 1))
        self.assertEqual(len(GATE.apply_exceptions([])[1]), 1)

    def test_findings_never_echo_the_line(self):
        for finding in GATE.scan_shell('curl -u "a:hunter2$X" https://x'):
            self.assertNotIn("hunter2", finding)

    def test_argv_form_and_k8s_substitution_in_workloads(self):
        def job(container):
            return {"kind": "Job", "metadata": {"name": "j", "namespace": "n"},
                    "spec": {"template": {"spec": {"containers": [container]}}}}
        for container in (
            {"name": "c", "args": ["--admin-key=$(APISIX_ADMIN_KEY)"]},
            {"name": "c", "command": ["curl", "-u", "a:$(CLIENT_SECRET)", "http://x"]},
            {"name": "c", "lifecycle": {"postStart": {"exec": {"command": ["sh", "-c", 'slappasswd -s "$PW"']}}}},
            {"name": "c", "readinessProbe": {"exec": {"command": ["sh", "-c", 'ldapwhoami -w "$PW"']}}},
        ):
            with self.subTest(container=container):
                self.assertTrue(GATE.scan_resource(job(container)))
        self.assertEqual(GATE.scan_resource(job({"name": "c", "args": ["--url=$(DB_HOST)"]})), [])

    def test_secret_in_flink_properties_is_rejected(self):
        secret = {"name": "S3_KEY", "valueFrom": {"secretKeyRef": {"name": "s", "key": "k"}}}
        opaque = {"name": "S3_ID", "valueFrom": {"secretKeyRef": {"name": "s", "key": "k"}}}

        def flink(*env, job_manager_env=(), env_from=()):
            main = {"name": "flink-main-container", "env": list(env), "envFrom": list(env_from)}
            spec = {"podTemplate": {"spec": {"containers": [main]}}}
            if job_manager_env:
                other = {"name": "flink-main-container", "env": list(job_manager_env)}
                spec["jobManager"] = {"podTemplate": {"spec": {"containers": [other]}}}
            return {"kind": "FlinkDeployment", "metadata": {"name": "f"}, "spec": spec}

        def properties(value):
            return {"name": "FLINK_PROPERTIES", "value": value}

        leaks = {
            "k8s reference": flink(secret, properties("s3.secret-key: $(S3_KEY)\n")),
            "secret-backed name that does not say so": flink(opaque, properties("s3.access-key: $(S3_ID)")),
            "entrypoint envsubst": flink(secret, properties("s3.secret-key: ${S3_KEY}")),
            "through another variable": flink(opaque, {"name": "A", "value": "$(S3_ID)"}, properties("a: $(A)")),
            "across pod templates": flink(opaque, job_manager_env=[properties("a: $(S3_ID)")]),
            "secretKeyRef itself": flink({"name": "FLINK_PROPERTIES", "valueFrom": secret["valueFrom"]}),
            "envFrom secret": flink(properties("a: $(UNDECLARED)"), env_from=[{"secretRef": {"name": "s"}}]),
            "Job": {"kind": "Job", "metadata": {"name": "j"}, "spec": {"template": {"spec": {
                "containers": [{"name": "c", "env": [secret, properties("k: $(S3_KEY)")]}]}}}},
        }
        for name, resource in leaks.items():
            with self.subTest(name):
                self.assertEqual([f for f in GATE.scan_resource(resource) if f.endswith(GATE.FLINK_RULE)],
                                 GATE.scan_resource(resource))
                self.assertEqual(len(GATE.scan_resource(resource)), 1)
        host = {"name": "HOST", "valueFrom": {"fieldRef": {"fieldPath": "status.podIP"}}}
        self.assertEqual(GATE.scan_resource(flink(host, secret, properties("jobmanager.rpc.address: $(HOST)"))), [])

    def test_configmap_shell_scripts_are_scanned(self):
        cm = {"kind": "ConfigMap", "metadata": {"name": "c", "namespace": "n"},
              "data": {"run.sh": 'curl -u "a:$PASSWORD" http://x'}}
        self.assertTrue(GATE.scan_resource(cm))


if __name__ == "__main__":
    unittest.main()
