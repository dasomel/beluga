#!/usr/bin/env python3
"""Ratchet gate for TLS and authentication on rendered Strimzi Kafka listeners."""
from __future__ import annotations

import datetime
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
AUTH_TYPES = {"scram-sha-512", "tls", "oauth", "custom"}
# Issue #6: exact listener contracts freeze the known debt. Remove an entry once
# secured; changed listener attributes must be reviewed and explicitly rebased.
# D-KTLS-3: every entry names an owner and a review-by date; the gate fails once the date
# has passed, so plaintext debt cannot stay frozen indefinitely without a decision.
BASELINE = {
    "Kafka/streaming/beluga-kafka/listener/plain": {
        "attributes": {"name": "plain", "port": 9092, "type": "internal", "tls": False, "authentication": None},
        "reason": "internal plain listener has tls:false and no authentication; rendered only in the explicit insecure "
                  "dev profile (strimzi.scramTlsListener.enabled=false, D-KTLS-5c); no shipped profile has it and "
                  "this gate fails if one does (docs/kafka-tls-migration.md)",
        "issue": "#6",
        "owner": "dasomel",
        "review_by": "2027-03-31",
    },
    "Kafka/streaming/beluga-kafka/listener/external": {
        "attributes": {"name": "external", "port": 9094, "type": "nodeport", "tls": False, "authentication": None},
        "reason": "opt-in external nodeport listener (strimzi.externalListenerEnabled: true) has tls:false and no authentication (allows anonymous access even when oauthListener: true is enabled)",
        "issue": "#6",
        "owner": "dasomel",
        "review_by": "2027-03-31",
    },
}
REQUIRED_BASELINE_FIELDS = ("attributes", "reason", "issue", "owner", "review_by")
# Rendered clients still on the plaintext 9092 listener. A client leaves this set when it moves to the
# TLS listener (D-KTLS-2 moved clickstream-gen, D-KTLS-4 debezium-connect, D-KTLS-5a the Flink SQL files);
# the gate fails if a listed client stops being observed (update the set) or an unlisted one appears on 9092
# (a regression). Empty now, so any rendered 9092 client fails the gate. The Flink jobs run on 9095 since
# D-KTLS-5b; the plain listener is rendered only in the insecure dev profile (D-KTLS-5c), which is not checked here.
PLAINTEXT_CLIENTS: set[str] = set()
# A Kafka bootstrap address on the plaintext port: the short Service name or any FQDN form of it.
PLAINTEXT_BOOTSTRAP = re.compile(r"beluga-kafka-kafka-bootstrap(?:\.streaming(?:\.svc(?:\.cluster\.local)?)?)?:9092\b")


def baseline_entry_errors(baseline: dict, today: datetime.date) -> list[str]:
    """D-KTLS-3: every frozen entry carries an issue, owner and a review-by date not yet passed."""
    errors = []
    for key, entry in baseline.items():
        missing = [field for field in REQUIRED_BASELINE_FIELDS if not entry.get(field)]
        if missing:
            errors.append(f"{key}: baseline entry missing {', '.join(missing)}")
            continue
        if not re.fullmatch(r"#\d+", str(entry["issue"])):
            errors.append(f"{key}: issue must be a reference like #6")
        try:
            review_by = datetime.date.fromisoformat(str(entry["review_by"]))
        except ValueError:
            errors.append(f"{key}: review_by must be YYYY-MM-DD")
            continue
        if review_by < today:
            errors.append(f"{key}: review_by {review_by} has passed; secure the listener or re-approve the debt")
    return errors


def identity(resource: dict) -> str:
    metadata = resource.get("metadata") or {}
    return f"{resource.get('kind')}/{metadata.get('namespace', 'default')}/{metadata.get('name')}"


def compliant(listener: dict) -> bool:
    auth = listener.get("authentication")
    return (
        listener.get("tls") is True
        and isinstance(auth, dict)
        and auth.get("type") in AUTH_TYPES
        and listener.get("type") != "nodeport"
    )


def baseline_state(key: str, listener: dict | None) -> str | None:
    """Return changed/stale when frozen listener debt no longer matches."""
    if listener is None:
        return "changed"
    if compliant(listener):
        return "stale"
    expected = BASELINE[key]["attributes"]
    actual = {field: listener.get(field) for field in expected}
    if actual != expected:
        return "changed"
    return None


def violations(resources: list[dict]) -> dict[str, str]:
    errors: dict[str, str] = {}
    # Deployment references are reported separately so known in-chart clients
    # remain visible without masking the listener ratchet's exit status.
    observations: dict[str, str] = {}
    kafkas = [r for r in resources if r.get("apiVersion", "").startswith("kafka.strimzi.io/") and r.get("kind") == "Kafka"]
    users = [r for r in resources if r.get("apiVersion", "").startswith("kafka.strimzi.io/") and r.get("kind") == "KafkaUser"]
    clients = [r for r in resources if r.get("apiVersion", "").startswith("kafka.strimzi.io/")
               and r.get("kind") in {"KafkaConnect", "KafkaMirrorMaker2", "KafkaBridge"}]
    if not kafkas and not users and not clients:
        raise ValueError("rendered input contains zero relevant Kafka resources")

    enabled_auth: dict[tuple[str, str], set[str]] = {}
    oauth_enabled: set[tuple[str, str]] = set()
    for kafka in kafkas:
        k_id = identity(kafka)
        spec = kafka.get("spec") or {}
        listeners = (spec.get("kafka") or {}).get("listeners")
        if not isinstance(listeners, list) or not listeners:
            errors[f"{k_id}/listener/<missing>"] = "Kafka has no listeners"
            continue
        metadata = kafka.get("metadata") or {}
        cluster = (metadata.get("namespace", "default"), metadata.get("name", ""))
        auth_types = set()
        for listener in listeners:
            if not isinstance(listener, dict):
                errors[f"{k_id}/listener/<invalid>"] = "listener must be a mapping"
                continue
            lid = f"{k_id}/listener/{listener.get('name', '<missing>')}"
            auth = listener.get("authentication")
            if listener.get("tls") is not True:
                errors[lid] = "listener tls must be true"
            if not isinstance(auth, dict) or auth.get("type") not in AUTH_TYPES:
                errors[lid] = errors.get(lid, "") + ("; " if lid in errors else "") + "listener requires supported authentication"
            else:
                auth_types.add(auth["type"])
                if auth["type"] == "oauth":
                    oauth_enabled.add(cluster)
                    certs = auth.get("tlsTrustedCertificates")
                    if not isinstance(certs, list) or not certs:
                        errors[lid] = errors.get(lid, "") + ("; " if lid in errors else "") + "OAuth listener requires tlsTrustedCertificates"
                    else:
                        for cert in certs:
                            if not isinstance(cert, dict) or not cert.get("secretName"):
                                errors[lid] = errors.get(lid, "") + ("; " if lid in errors else "") + "OAuth tlsTrustedCertificates requires secretName"
            if listener.get("type") == "nodeport":
                errors[lid] = errors.get(lid, "") + ("; " if lid in errors else "") + "nodeport listener requires opt-in externalListenerEnabled"
        enabled_auth[cluster] = auth_types

    for user in users:
        spec = user.get("spec") or {}
        metadata = user.get("metadata") or {}
        uid = identity(user)
        cluster = (metadata.get("namespace", "default"), (metadata.get("labels") or {}).get("strimzi.io/cluster", ""))
        auth = spec.get("authentication")
        auth_type = auth.get("type") if isinstance(auth, dict) else None
        # Strimzi OAuth KafkaUsers have no spec.authentication: OAuth identity
        # is supplied by the client token and broker listener, not user credentials.
        oauth_only = auth is None and cluster in oauth_enabled
        if oauth_only:
            continue
        if auth_type not in enabled_auth.get(cluster, set()):
            errors[f"{uid}/authentication"] = (
                f"KafkaUser authentication must be present and match an enabled listener; "
                f"only OAuth-only users with omitted authentication and an enabled OAuth listener are exempt "
                f"(found: {auth_type!r})"
            )

    for client in clients:
        metadata = client.get("metadata") or {}
        cid = identity(client)
        spec = client.get("spec") or {}
        if client.get("kind") == "KafkaConnect":
            config = spec.get("config") or {}
            bootstrap = config.get("bootstrap.servers", "")
            if "9092" in str(bootstrap):
                errors[f"{cid}/bootstrap"] = "KafkaConnect bootstrap points to plaintext port 9092"
            if spec.get("tls") is None or spec.get("authentication") is None:
                errors[f"{cid}/security"] = "KafkaConnect requires tls and authentication"
        else:
            errors[f"{cid}/review"] = "Kafka client CR requires security review (tls and authentication)"

    # Deployments carry client env; ConfigMaps carry client configs such as the Flink SQL job files.
    for resource in resources:
        if resource.get("kind") not in ("Deployment", "ConfigMap"):
            continue
        text = yaml.safe_dump(resource, sort_keys=False)
        if PLAINTEXT_BOOTSTRAP.search(text) or "bootstrap.servers:9092" in text:
            observations[f"{identity(resource)}/bootstrap"] = (
                f"{resource.get('kind')} references plaintext Kafka bootstrap port 9092")
    violations.last_observations = observations
    return errors


def self_test() -> int:
    def parse(text: str) -> list[dict]:
        return [doc for doc in yaml.safe_load_all(text) if doc is not None]

    kafka = """apiVersion: kafka.strimzi.io/v1
kind: Kafka
metadata: {name: test, namespace: streaming}
spec:
  kafka:
    listeners:
      - {name: secure, port: 9092, type: internal, tls: true, authentication: {type: scram-sha-512}}
"""
    if violations(parse(kafka)):
        raise AssertionError("secure listener fixture rejected")
    fixtures = [
        ("zero resources", "apiVersion: v1\nkind: ConfigMap\nmetadata: {name: x}\n", "zero relevant"),
        ("TLS disabled", kafka.replace("tls: true", "tls: false"), "tls must be true"),
        ("missing authentication", kafka.replace(", authentication: {type: scram-sha-512}", ""), "requires supported authentication"),
        ("empty authentication", kafka.replace("{type: scram-sha-512}", "{}"), "requires supported authentication"),
        ("missing auth type", kafka.replace("{type: scram-sha-512}", "{foo: bar}"), "requires supported authentication"),
        ("unsupported authentication", kafka.replace("scram-sha-512", "basic"), "requires supported authentication"),
        ("missing listeners", kafka.replace("    listeners:\n      - {name: secure, port: 9092, type: internal, tls: true, authentication: {type: scram-sha-512}}\n", "    listeners: []\n"), "no listeners"),
        ("OAuth missing tlsTrustedCertificates", kafka.replace("type: scram-sha-512", "type: oauth"), "OAuth listener requires tlsTrustedCertificates"),
        ("OAuth empty tlsTrustedCertificates", kafka.replace("{type: scram-sha-512}", "{type: oauth, tlsTrustedCertificates: []}"), "OAuth listener requires tlsTrustedCertificates"),
        ("OAuth invalid secretName", kafka.replace("{type: scram-sha-512}", "{type: oauth, tlsTrustedCertificates: [{certificate: ca.crt}]}"), "OAuth tlsTrustedCertificates requires secretName"),
        ("external listener without opt-in flag", kafka.replace("type: internal", "type: nodeport"), "nodeport listener requires opt-in externalListenerEnabled"),
    ]
    for label, fixture, expected in fixtures:
        try:
            found = violations(parse(fixture))
        except ValueError as exc:
            found = {"error": str(exc)}
        if not any(expected in message for message in found.values()):
            raise AssertionError(f"self-test {label} did not fail as expected: {found}")

    baseline_resource = {"apiVersion": "kafka.strimzi.io/v1", "kind": "Kafka", "metadata": {"name": "beluga-kafka", "namespace": "streaming"},
                         "spec": {"kafka": {"listeners": [dict(entry["attributes"]) for key, entry in BASELINE.items() if key.endswith("/plain") or key.endswith("/external")]}}}
    frozen = violations([baseline_resource])
    for key, entry in BASELINE.items():
        if key.endswith("/oauth"):
            continue
        if key not in frozen:
            raise AssertionError(f"baseline fixture missing violation {key}: {frozen}")
        changed = dict(entry["attributes"], port=entry["attributes"]["port"] + 1)
        if baseline_state(key, changed) != "changed":
            raise AssertionError(f"baseline attribute change did not fail for {key}")
        compliant_listener = dict(entry["attributes"], tls=True, authentication={"type": "scram-sha-512"}, type="internal")
        if baseline_state(key, compliant_listener) != "stale":
            raise AssertionError(f"compliant listener did not become stale for {key}")

    user = """apiVersion: kafka.strimzi.io/v1
kind: KafkaUser
metadata: {name: user, namespace: streaming, labels: {strimzi.io/cluster: test}}
spec: {authorization: {type: simple}, authentication: {type: tls}}
"""
    if not any("must be present" in message for message in violations(parse(kafka + "---\n" + user)).values()):
        raise AssertionError("KafkaUser authentication mismatch fixture was not rejected")
    if violations(parse(kafka + "---\n" + user.replace("type: tls", "type: scram-sha-512"))):
        raise AssertionError("matching KafkaUser authentication fixture rejected")
    oauth_user = user.replace("test}", "test}").replace("authentication: {type: tls}", "")
    oauth_kafka = kafka.replace("type: scram-sha-512", "type: oauth, tlsTrustedCertificates: [{secretName: ca-secret}]")
    if violations(parse(oauth_kafka + "---\n" + oauth_user)):
        raise AssertionError("OAuth-only KafkaUser omission should be accepted")

    valid_oauth_kafka = """apiVersion: kafka.strimzi.io/v1
kind: Kafka
metadata: {name: test, namespace: streaming}
spec:
  kafka:
    listeners:
      - name: oauth
        port: 9093
        type: internal
        tls: true
        authentication:
          type: oauth
          validIssuerUri: https://sso.local.beluga.internal/realms/beluga
          jwksEndpointUri: https://sso.local.beluga.internal/realms/beluga/protocol/openid-connect/certs
          userNameClaim: preferred_username
          tlsTrustedCertificates:
            - secretName: beluga-kafka-oauth-ca
              certificate: ca.crt
"""
    if violations(parse(valid_oauth_kafka)):
        raise AssertionError(f"valid OAuth listener fixture rejected: {violations(parse(valid_oauth_kafka))}")

    # Acceptance criteria #3 & #4: default render (no overrides) must not contain external nodeport listener
    default_manifest = render("beluga-data", False, False)
    for doc in parse_resources(default_manifest):
        if doc.get("kind") == "Kafka":
            for listener in ((doc.get("spec") or {}).get("kafka") or {}).get("listeners", []):
                if listener.get("type") == "nodeport" or listener.get("name") == "external":
                    raise AssertionError("external nodeport listener present in default render without opt-in flag")

    # Opt-in render must contain external nodeport listener
    optin_manifest = render("beluga-data", False, False, external=True)
    has_nodeport = any(
        listener.get("type") == "nodeport"
        for doc in parse_resources(optin_manifest)
        if doc.get("kind") == "Kafka"
        for listener in ((doc.get("spec") or {}).get("kafka") or {}).get("listeners", [])
    )
    if not has_nodeport:
        raise AssertionError("external nodeport listener missing when opt-in flag is enabled")

    # Follow-up Fix 1: Certificate beluga-kafka-oauth-ca must use internal CA-trust dummy hostname,
    # never claiming SSO or any served domain to prevent leaf key impersonation.
    oauth_alone_manifest = render("beluga-data", False, False, oauth=True, acl=True, external=False)
    oauth_alone_docs = parse_resources(oauth_alone_manifest)
    ca_certs = [
        doc for doc in oauth_alone_docs
        if doc.get("kind") == "Certificate" and (doc.get("metadata") or {}).get("name") == "beluga-kafka-oauth-ca"
    ]
    if not ca_certs:
        raise AssertionError("Certificate beluga-kafka-oauth-ca missing when oauthListener=true")
    for cert in ca_certs:
        spec = cert.get("spec") or {}
        dns_names = spec.get("dnsNames") or []
        common_name = spec.get("commonName", "")
        for name in dns_names + ([common_name] if common_name else []):
            if name.startswith("sso.") or "local.beluga.internal" in name:
                raise AssertionError(f"Certificate beluga-kafka-oauth-ca must not claim SSO served hostnames: {name}")
        if "beluga-kafka-oauth-trust.streaming.svc.cluster.local" not in dns_names:
            raise AssertionError(f"Certificate beluga-kafka-oauth-ca missing expected dummy trust hostname: {dns_names}")

    # Follow-up Fix 2: oauthListener=true alone removes plain 9092 listener, and static check
    # must report client-bootstrap-port-9092 observations for the clients still on 9092 (PLAINTEXT_CLIENTS).
    oauth_listeners = [
        listener
        for doc in oauth_alone_docs
        if doc.get("kind") == "Kafka"
        for listener in ((doc.get("spec") or {}).get("kafka") or {}).get("listeners", [])
    ]
    if any(l.get("name") == "plain" for l in oauth_listeners):
        raise AssertionError("plain 9092 listener must be removed when oauthListener=true")
    if not any(l.get("name") == "oauth" and l.get("tls") is True for l in oauth_listeners):
        raise AssertionError("oauth 9093 listener missing or not tls:true when oauthListener=true")
    violations(oauth_alone_docs)
    oauth_observations = violations.last_observations
    missing_clients = PLAINTEXT_CLIENTS - set(oauth_observations)
    if missing_clients:
        raise AssertionError(f"oauthListener=true render did not surface incompatible 9092 clients: {missing_clients}")

    # Follow-up Fix 3: oauthListener=true + externalListenerEnabled=true combination must render
    # both oauth and external nodeport listeners (plain absent), and violations must detect the
    # unauthenticated external listener security gap.
    combo_manifest = render("beluga-data", False, False, oauth=True, acl=True, external=True)
    combo_docs = parse_resources(combo_manifest)
    combo_listeners = [
        listener
        for doc in combo_docs
        if doc.get("kind") == "Kafka"
        for listener in ((doc.get("spec") or {}).get("kafka") or {}).get("listeners", [])
    ]
    combo_names = {l.get("name") for l in combo_listeners}
    if "plain" in combo_names:
        raise AssertionError("plain 9092 listener must be removed in oauth+external combination")
    if "oauth" not in combo_names:
        raise AssertionError("oauth listener missing in oauth+external combination")
    if "external" not in combo_names:
        raise AssertionError("external nodeport listener missing in oauth+external combination")
    combo_violations = violations(combo_docs)
    if "Kafka/streaming/beluga-kafka/listener/external" not in combo_violations:
        raise AssertionError("external nodeport listener gap not detected in oauth+external combination")

    # D-KTLS-1/2/4/5a: the default render carries the SCRAM-over-TLS listener and the migrated clients'
    # KafkaUsers, and no client (clickstream generator, Debezium Connect, Flink SQL files) references the
    # plaintext port.
    default_docs = parse_resources(default_manifest)
    default_listeners = [
        listener
        for doc in default_docs
        if doc.get("kind") == "Kafka"
        for listener in ((doc.get("spec") or {}).get("kafka") or {}).get("listeners", [])
    ]
    tls_listeners = [l for l in default_listeners if l.get("name") == "tls"]
    if len(tls_listeners) != 1 or not compliant(tls_listeners[0]) or (tls_listeners[0].get("authentication") or {}).get("type") != "scram-sha-512":
        raise AssertionError(f"default render lacks a compliant SCRAM-over-TLS listener: {tls_listeners}")
    if any(l.get("port") == tls_listeners[0].get("port") for l in default_listeners if l is not tls_listeners[0]):
        raise AssertionError("TLS listener port collides with another listener")
    users = {(d.get("metadata") or {}).get("name"): d for d in default_docs if d.get("kind") == "KafkaUser"}
    if ((users.get("clickstream-gen") or {}).get("spec") or {}).get("authentication", {}).get("type") != "scram-sha-512":
        raise AssertionError("KafkaUser clickstream-gen with scram-sha-512 missing from the default render")
    for name in ("debezium-connect", "flink-sql"):
        if ((users.get(name) or {}).get("spec") or {}).get("authentication", {}).get("type") != "scram-sha-512":
            raise AssertionError(f"KafkaUser {name} with scram-sha-512 missing from the default render")
    violations(default_docs)
    if any(word in key for key in violations.last_observations for word in ("clickstream", "debezium", "flink")):
        raise AssertionError("clickstream generator, Debezium Connect or the Flink SQL files still reference the plaintext 9092 bootstrap")
    if violations.last_observations.keys() != PLAINTEXT_CLIENTS:
        raise AssertionError(f"plaintext clients changed: {sorted(violations.last_observations)} != {sorted(PLAINTEXT_CLIENTS)}")
    # With PLAINTEXT_CLIENTS empty the gate must still see a 9092 client: the listener rollback render
    # (strimzi.scramTlsListener.enabled=false) puts the three migrated clients back on 9092, and a new client
    # naming any spelling of the bootstrap address on 9092 is observed (main() then fails its exact-set check).
    violations(parse_resources(render("beluga-data", False, False, scram_tls=False)))
    rollback_clients = set(violations.last_observations)
    expected_rollback = {"Deployment/streaming/clickstream-gen/bootstrap", "Deployment/streaming/debezium-connect/bootstrap",
                         "ConfigMap/streaming/flink-sql-files/bootstrap"}
    if rollback_clients != expected_rollback:
        raise AssertionError(f"listener rollback render did not surface the 9092 clients: {sorted(rollback_clients)}")

    def client(name: str, address: str) -> dict:
        return {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": {"name": name, "namespace": "streaming"},
                "spec": {"template": {"spec": {"containers": [{"name": "c", "env": [{"name": "B", "value": address}]}]}}}}

    for address in ("beluga-kafka-kafka-bootstrap:9092", "beluga-kafka-kafka-bootstrap.streaming:9092",
                    "beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local:9092"):
        violations(default_docs + [client("new", address)])
        if set(violations.last_observations) - PLAINTEXT_CLIENTS != {"Deployment/streaming/new/bootstrap"}:
            raise AssertionError(f"new plaintext client on {address} was not observed: {violations.last_observations}")
    violations(default_docs + [client("tls", "beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local:9095")])
    if violations.last_observations:
        raise AssertionError(f"TLS client observed as plaintext: {violations.last_observations}")
    # The TLS listener stays when the OAuth listener replaces plain 9092.
    if not any(l.get("name") == "tls" for l in oauth_listeners):
        raise AssertionError("TLS listener must stay when oauthListener=true")

    # D-KTLS-3: baseline entries need owner/review-by and expire.
    if baseline_entry_errors(BASELINE, datetime.date(2026, 12, 1)):
        raise AssertionError(f"baseline entries invalid: {baseline_entry_errors(BASELINE, datetime.date(2026, 12, 1))}")
    sample = {"k": {"attributes": {"name": "x"}, "reason": "r", "issue": "#6", "owner": "o", "review_by": "2027-01-01"}}
    if not any("has passed" in e for e in baseline_entry_errors(sample, datetime.date(2027, 1, 2))):
        raise AssertionError("expired baseline entry was not rejected")
    if not any("missing owner" in e for e in baseline_entry_errors({"k": dict(sample["k"], owner="")}, datetime.date(2026, 12, 1))):
        raise AssertionError("baseline entry without owner was not rejected")
    if not any("issue must be" in e for e in baseline_entry_errors({"k": dict(sample["k"], issue="six")}, datetime.date(2026, 12, 1))):
        raise AssertionError("baseline entry without an issue reference was not rejected")

    return len(fixtures) + 20


def render(
    chart: str,
    worker: bool,
    metadata: bool,
    oauth: bool = False,
    acl: bool = False,
    external: bool | None = None,
    scram_tls: bool | None = None,
) -> str:
    command = ["helm", "template", str(REPO_ROOT / "gitops/charts" / chart)]
    if chart == "beluga-data":
        command += [
            "--set", f"trino.workerEnabled={str(worker).lower()}",
            "--set", f"openmetadata.enabled={str(metadata).lower()}",
            "--set", f"strimzi.oauthListener={str(oauth).lower()}",
            "--set", f"strimzi.aclAuthorizer={str(acl).lower()}",
        ]
        if external is not None:
            command += ["--set", f"strimzi.externalListenerEnabled={str(external).lower()}"]
        if scram_tls is not None:
            command += ["--set", f"strimzi.scramTlsListener.enabled={str(scram_tls).lower()}"]
    result = subprocess.run(
        command,
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "KUBECONFIG": os.devnull},
    )
    return result.stdout


def parse_resources(manifest: str) -> list[dict]:
    resources = []
    for doc in yaml.safe_load_all(manifest):
        if doc is None:
            continue
        if not isinstance(doc, dict):
            raise ValueError("rendered YAML document must be a mapping")
        if doc.get("kind") == "List":
            resources.extend(item for item in doc.get("items", []) if isinstance(item, dict))
        else:
            resources.append(doc)
    return resources


def main() -> int:
    try:
        count = self_test()
        print(f"Kafka listener security self-test: {count} rule fixtures passed.", file=sys.stderr)
        rendered_violations: dict[str, str] = {}
        client_observations: dict[str, str] = {}
        all_listeners: dict[str, dict] = {}
        matrix = (
            (False, False, False, False, None, None),
            (True, True, False, False, None, None),
            (True, True, True, True, False, None),
            (False, False, False, False, True, None),
            (False, False, True, True, True, None),
            # D-KTLS-5c: the explicit insecure dev profile, the only one that renders the plain listener.
            (False, False, False, False, None, False),
        )
        for worker, metadata, oauth, acl, external, scram_tls in matrix:
            rendered = []
            for chart in ("beluga-platform", "beluga-data"):
                rendered.extend(parse_resources(render(chart, worker, metadata, oauth, acl, external, scram_tls)))
            for resource in rendered:
                if resource.get("kind") == "Kafka":
                    for listener in ((resource.get("spec") or {}).get("kafka") or {}).get("listeners", []):
                        if isinstance(listener, dict) and "name" in listener:
                            all_listeners[listener["name"]] = listener
                            if listener["name"] == "plain" and scram_tls is not False:
                                raise AssertionError(
                                    "plain 9092 listener rendered outside the insecure dev profile "
                                    "(strimzi.scramTlsListener.enabled=false); D-KTLS-5c removed it from every shipped profile")
            current = violations(rendered)
            rendered_violations.update(current)
            if scram_tls is not False:
                # The dev profile deliberately points every client back at 9092; only shipped profiles are checked.
                client_observations.update(violations.last_observations)

        # The plaintext clients across the matrix must be exactly the known, not-yet-migrated set.
        if set(client_observations) != PLAINTEXT_CLIENTS:
            raise AssertionError(
                f"plaintext 9092 clients changed: observed {sorted(client_observations)}, "
                f"expected {sorted(PLAINTEXT_CLIENTS)} (update PLAINTEXT_CLIENTS and docs/kafka-tls-migration.md)"
            )
        entry_errors = baseline_entry_errors(BASELINE, datetime.date.today())
        for error in entry_errors:
            print(f"FAIL: {error}", file=sys.stderr)
        if entry_errors:
            return 1

        unexpected = set(rendered_violations) - set(BASELINE)
        stale = set(BASELINE) - set(rendered_violations)
        for key in sorted(set(rendered_violations) & set(BASELINE)):
            actual = rendered_violations[key]
            entry = BASELINE[key]
            # Find current attributes by their stable listener identity across all rendered profiles.
            listener_name = key.rsplit("/", 1)[-1]
            current_listener = all_listeners.get(listener_name)
            state = baseline_state(key, current_listener)
            if state == "changed":
                expected = entry["attributes"]
                found = None if current_listener is None else {field: current_listener.get(field) for field in expected}
                print(f"FAIL: baseline attributes changed for {key}: expected {expected}, found {found}", file=sys.stderr)
                unexpected.add(key)
            elif state == "stale":
                stale.add(key)
        for key in sorted(unexpected - set(BASELINE)):
            print(f"FAIL: new violation {key}: {rendered_violations[key]}", file=sys.stderr)
        for key in sorted(stale):
            print(f"FAIL: stale baseline entry must be removed: {key}", file=sys.stderr)
        if unexpected or stale:
            return 1
        print("Kafka listener security ratchet passed; frozen violations:")
        for key in sorted(BASELINE):
            entry = BASELINE[key]
            print(f"- {key}: {entry['reason']} ({entry['issue']}, owner {entry['owner']}, review by {entry['review_by']})")
        for key, message in sorted(client_observations.items()):
            print(f"- observed client: {key}: {message}")
        return 0
    except subprocess.CalledProcessError as exc:
        print(f"FAIL: helm template exited {exc.returncode}\n{exc.stderr}", file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError, yaml.YAMLError, AssertionError) as exc:
        print(f"FAIL: Kafka listener security: {exc}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
