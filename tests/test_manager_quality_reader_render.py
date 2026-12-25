"""Offline Manager dbt-quality reader identity, wiring, bootstrap and grant contract (ADR-0015 D-DQC-2)."""
import json
from pathlib import Path
import re
import subprocess
import sys

import yaml
from test_dbt_identity_render import assignments, container, document, replay, replay_private_secret

ROOT = Path(__file__).resolve().parents[1]
CLIENT = "manager-quality-reader"
PRINCIPAL = "svc-manager-quality-reader"
GROUP = "quality_readers"
TABLE = "gold_shop.dbt_run_audit"
SECRET = {"name": "keycloak-manager-quality-reader-secret", "key": CLIENT}
TOKEN_ENDPOINT = "http://keycloak.iam.svc.cluster.local:8080/realms/beluga/protocol/openid-connect/token"


def egress(platform):
    policy = document(platform, "NetworkPolicy", "manager-domain-api-egress")
    return {(peer["namespaceSelector"]["matchLabels"]["kubernetes.io/metadata.name"], port["port"])
            for rule in policy["spec"]["egress"] for peer in rule.get("to", []) if "namespaceSelector" in peer
            for port in rule.get("ports", [])}


def verify_directory(platform):
    # Unconditional: the group mapper requires every declared group, and the entry alone cannot log in.
    seed = document(platform, "ConfigMap", "openldap-seed-ldifs")["data"]["10-beluga-structure.ldif"]
    entries = {e.split("\n", 1)[0]: e for e in seed.split("\n\n")}
    user = entries[f"dn: uid={PRINCIPAL},ou=users,dc=beluga,dc=internal"]
    assert "userPassword" not in user
    group = entries[f"dn: cn={GROUP},ou=groups,dc=beluga,dc=internal"]
    assert re.findall(r"^member: (.*)$", group, re.M) == [f"uid={PRINCIPAL},ou=users,dc=beluga,dc=internal"]
    assert [dn for dn, text in entries.items() if f"member: uid={PRINCIPAL}," in text] == [f"dn: cn={GROUP},ou=groups,dc=beluga,dc=internal"]
    init = container(platform, "openldap-init")["command"][-1]
    assert f'add_if_missing "cn={GROUP},ou=groups,$BASE_DN"' in init
    memberships = re.findall(r'add_member_if_missing "cn=([^,]+),ou=groups,\$BASE_DN" "uid=([^,]+),', init)
    assert [group for group, uid in memberships if uid == PRINCIPAL] == [GROUP]
    assert [uid for group, uid in memberships if group == GROUP] == [PRINCIPAL]
    assert f'"{GROUP}"' in container(platform, "keycloak-group-mapper")["command"][-1]


def verify(platform, enabled):
    verify_directory(platform)
    job = container(platform, "keycloak-clients")
    source = job["command"][-1]
    realm = json.loads(document(platform, "ConfigMap", "keycloak-realm")["data"]["beluga-realm.json"])
    identity = next((c for c in realm["clients"] if c["clientId"] == CLIENT), None)
    refs = [e for e in job["env"] if e["name"] == "CLIENT_SECRET_MANAGER_QUALITY_READER"]
    deploy = document(platform, "Deployment", "manager-domain-api")
    env = {e["name"]: e for e in deploy["spec"]["template"]["spec"]["containers"][0]["env"]}
    if not enabled:
        # No client and no Secret reference anywhere: an absent Secret must not break the Job or the Pod.
        assert identity is None and refs == []
        assert CLIENT not in assignments(source, {"SERVICE_IDENTITIES"})["SERVICE_IDENTITIES"]
        assert "CLIENT_SECRET_MANAGER_QUALITY_READER" not in source
        assert not any(name.startswith("BELUGA_DBT_QUALITY_") for name in env)
        return
    assert "secret" not in identity
    for key in ("publicClient", "bearerOnly", "standardFlowEnabled", "implicitFlowEnabled", "directAccessGrantsEnabled", "fullScopeAllowed"):
        assert identity[key] is False, key
    assert identity["serviceAccountsEnabled"] is True
    assert identity["defaultClientScopes"] == identity["optionalClientScopes"] == identity["redirectUris"] == identity["webOrigins"] == []
    assert identity["protocolMappers"][0]["config"]["claim.value"] == PRINCIPAL
    assert identity["protocolMappers"][1]["config"]["included.client.audience"] == "trino"
    names = assignments(source, {"CLIENT_REDIRECT_URIS", "CLIENT_ATTRIBUTES", "SERVICE_IDENTITIES", "SERVICE_MAPPERS", "CLIENT_SETTINGS", "CLIENT_SPECS"})
    assert names["CLIENT_SPECS"][CLIENT] == identity
    assert names["SERVICE_IDENTITIES"][CLIENT] == (PRINCIPAL, "trino")
    replay_private_secret(source, CLIENT)
    replay(source, names["SERVICE_MAPPERS"][CLIENT], CLIENT)
    assert [r["valueFrom"]["secretKeyRef"] for r in refs] == [SECRET]
    expected = {"BELUGA_DBT_QUALITY_ENABLED": "true", "BELUGA_DBT_QUALITY_BASE_URL": "https://trino.analytics.svc.cluster.local:8443",
                "BELUGA_DBT_QUALITY_TOKEN_ENDPOINT": TOKEN_ENDPOINT, "BELUGA_DBT_QUALITY_CLIENT_ID": CLIENT,
                "BELUGA_UPSTREAM_ALLOW_INSECURE_BEARER": "true"}
    for name, value in expected.items():
        assert env[name]["value"] == value, name
    assert env["BELUGA_DBT_QUALITY_CLIENT_SECRET"]["valueFrom"]["secretKeyRef"] == SECRET
    assert env["NODE_EXTRA_CA_CERTS"]["value"] == "/etc/internal-ca/ca.crt"
    assert {("iam", 8080), ("analytics", 8443)} <= egress(platform)


def verify_policy():
    load = lambda name: yaml.safe_load((ROOT / f"policies/{name}.yaml").read_text())
    assert next(g for g in load("groups")["groups"] if g["name"] == GROUP)["roles"] == [GROUP]
    assert next(r for r in load("roles")["roles"] if r["name"] == GROUP) == {"name": GROUP}
    grants = [(r["resource"], g["privileges"]) for r in load("resources")["resources"] for g in r.get("grants", []) if GROUP in g["roles"]]
    assert grants == [(TABLE, ["select"])], grants
    others = [g["roles"] for r in load("resources")["resources"] if r["resource"] == TABLE for g in r["grants"]]
    assert others == [[GROUP]], others
    operations = [g["operations"] for g in load("catalog")["catalogGrants"] if GROUP in g["roles"]]
    assert operations == [["ExecuteQuery", "AccessCatalog"]], operations


def main():
    verify_policy()
    print(f"PASS: {GROUP} holds exactly select on {TABLE}")
    bootstrap = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text()
    assert f"ensure_cred client-secret-{CLIENT}" in bootstrap
    assert f'CLIENT_SECRET_MANAGER_QUALITY_READER="$(get_cred client-secret-{CLIENT})"' in bootstrap
    loops = [b for b in bootstrap.split("for ns in ") if CLIENT in b.split("done", 1)[0] and "create secret" in b.split("done", 1)[0]]
    assert len(loops) == 1 and loops[0].startswith("iam platform-system; do\n")
    assert f"--from-file={CLIENT}=<(printf '%s' \"${{CLIENT_SECRET_MANAGER_QUALITY_READER}}\")" in loops[0].split("done", 1)[0]
    sys.path.insert(0, str(ROOT / "scripts/ci"))
    from certificate_endpoints import BOOTSTRAP_KEYS
    assert BOOTSTRAP_KEYS[SECRET["name"]] == ("iam platform-system", CLIENT)
    print("PASS: bootstrap creates a dedicated Secret only in iam and platform-system")
    for profile in ("default", "full", "kakao"):
        for enabled in (False, True):
            cmd = ["helm", "template", str(ROOT / "gitops/charts/beluga-platform")]
            if profile in ("full", "kakao"):
                cmd += ["-f", str(ROOT / "gitops/values/sso.yaml"), "-f", str(ROOT / "gitops/values/profile-full.yaml")]
            if profile == "kakao":
                cmd += ["-f", str(ROOT / "gitops/charts/beluga-platform/values-kakao.yaml"), "-f", str(ROOT / "gitops/values/domain-kakao.yaml")]
            # The sibling identities are off when this one is on, so the network rules are proved on their own.
            cmd += ["--set", f"managerQualityReader.enabled={str(enabled).lower()}", "--set", f"managerQueryHistory.enabled={str(not enabled).lower()}"]
            result = subprocess.run(cmd, capture_output=True, text=True, check=True)
            verify([d for d in yaml.safe_load_all(result.stdout) if d], enabled)
            print(f"PASS: {profile} enabled={enabled}: identity/secret/reconcile/wiring/egress")


if __name__ == "__main__":
    main()
