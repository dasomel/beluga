"""Built-in positive/negative fixtures; run on every certificate gate invocation."""
from copy import deepcopy


def self_test(documents, inventory, duration, profile_inventories):
    baseline = documents("""
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata: {name: ca}
spec: {selfSigned: {}}
---
apiVersion: cert-manager.io/v1
kind: Certificate
metadata: {name: server, namespace: apps}
spec:
  secretName: server-tls
  dnsNames: [example.test]
  duration: 2160h
  renewBefore: 720h
  issuerRef: {name: ca, kind: ClusterIssuer}
---
apiVersion: apisix.apache.org/v2
kind: ApisixTls
metadata: {name: edge, namespace: edge}
spec:
  hosts: [example.test]
  secret: {name: server-tls, namespace: apps}
---
apiVersion: apps/v1
kind: Deployment
metadata: {name: server, namespace: apps}
spec:
  template:
    spec:
      containers:
        - name: server
          volumeMounts: [{name: identity, mountPath: /identity}]
      volumes: [{name: identity, secret: {secretName: server-tls}}]
---
apiVersion: networking.k8s.io/v1
kind: Ingress
metadata: {name: ingress, namespace: apps}
spec:
  tls: [{hosts: [example.test], secretName: server-tls}]
---
apiVersion: gateway.networking.k8s.io/v1
kind: Gateway
metadata: {name: gateway, namespace: edge}
spec:
  listeners:
    - name: https
      protocol: HTTPS
      hostname: example.test
      tls:
        certificateRefs: [{name: server-tls, namespace: apps}]
""")
    if len(inventory(baseline)["certificates"][0]["consumers"]) != 4:
        raise ValueError("self-test: positive fixture lost a TLS consumer")
    kafka = {"apiVersion": "kafka.strimzi.io/v1", "kind": "Kafka",
             "metadata": {"name": "cluster", "namespace": "apps"},
             "spec": {"kafka": {"listeners": [{"name": "oauth", "port": 9093,
                 "tls": True, "authentication": {"type": "oauth",
                 "validIssuerUri": "https://example.test/realms/demo",
                 "jwksEndpointUri": "https://example.test/keys",
                 "tlsTrustedCertificates": [{"secretName": "server-tls", "certificate": "ca.crt"}]}}]}}}
    kafka_inventory = inventory(baseline + [kafka])
    if len(kafka_inventory["strimziCertificates"]) != 1:
        raise ValueError("self-test: Strimzi listener certificate was not inventoried")
    cert = kafka_inventory["certificates"][0]
    if not {"listener/oauth/validIssuerUri", "listener/oauth/jwksEndpointUri",
            "listener/oauth/tlsTrustedCertificates[0]"}.issubset(
            {consumer["field"] for consumer in cert["consumers"]}):
        raise ValueError("self-test: OAuth endpoints and trust Secret were not inventoried")
    if kafka_inventory["strimziCertificates"][0]["authority"] != "Strimzi cluster CA":
        raise ValueError("self-test: generated cluster CA was misclassified")
    if duration("1h30m0.5s") != duration("5400.5s"):
        raise ValueError("self-test: composite duration parsed incorrectly")
    negative_count = 0

    def rejected(label, resources, expected):
        nonlocal negative_count
        try:
            inventory(resources)
        except ValueError as exc:
            if expected not in str(exc):
                raise ValueError(f"self-test {label}: unexpected error: {exc}") from exc
            negative_count += 1
        else:
            raise ValueError(f"self-test {label}: unsafe fixture passed")

    broken_kafka = deepcopy(kafka)
    broken_kafka["spec"]["kafka"]["listeners"][0]["authentication"]["jwksEndpointUri"] = "http://example.test/keys"
    rejected("non-HTTPS JWKS endpoint", baseline + [broken_kafka], "expected an HTTPS URL")
    broken_kafka = deepcopy(kafka)
    broken_kafka["spec"]["kafka"]["listeners"][0]["authentication"]["validIssuerUri"] = "https://missing.test/realm"
    rejected("OIDC host without certificate", baseline + [broken_kafka], "no Certificate from a trusted issuer")
    auth = lambda item: item["spec"]["kafka"]["listeners"][0]["authentication"]
    broken_kafka = deepcopy(kafka)
    auth(broken_kafka)["tlsTrustedCertificates"][0]["secretName"] = "missing-ca"
    rejected("unresolved OAuth trust Secret", baseline + [broken_kafka], "Secret/apps/missing-ca has no valid Certificate")
    broken_kafka = deepcopy(kafka)
    auth(broken_kafka)["tlsTrustedCertificates"][0]["certificate"] = "tls.crt"
    rejected("wrong OAuth trust key", baseline + [broken_kafka], "certificate must be ca.crt")
    for field in ("validIssuerUri", "jwksEndpointUri", "introspectionEndpointUri", "userInfoEndpointUri"):
        broken_kafka = deepcopy(kafka)
        auth(broken_kafka).pop("validIssuerUri")
        auth(broken_kafka).pop("jwksEndpointUri")
        auth(broken_kafka)[field] = "https://missing.test/endpoint"
        rejected(f"single {field} endpoint", baseline + [broken_kafka], "no Certificate from a trusted issuer")
        auth(broken_kafka)[field] = "https://example.test/endpoint"
        if not any(consumer["field"] == f"listener/oauth/{field}"
                   for consumer in inventory(baseline + [broken_kafka])["certificates"][0]["consumers"]):
            raise ValueError(f"self-test: single {field} endpoint was omitted")
    broken_kafka = deepcopy(kafka)
    auth(broken_kafka)["validIssuerUri"] = "https://user:password@example.test/realm"
    rejected("credentials in OAuth URL", baseline + [broken_kafka], "no credentials")
    broken_kafka = deepcopy(kafka)
    auth(broken_kafka)["disableTlsHostnameVerification"] = True
    rejected("disabled OAuth hostname verification", baseline + [broken_kafka], "is forbidden")
    broken_kafka = deepcopy(kafka)
    auth(broken_kafka).pop("tlsTrustedCertificates")
    rejected("HTTPS without OAuth trust", baseline + [broken_kafka], "require tlsTrustedCertificates")
    broken_kafka = deepcopy(kafka)
    broken_kafka["spec"]["kafka"]["listeners"][0]["tls"] = False
    rejected("OAuth on Kafka without TLS listener", baseline + [broken_kafka], "require a TLS listener")
    for field in ("authentication",):
        broken_kafka = deepcopy(kafka)
        broken_kafka["spec"]["kafka"]["listeners"][0][field] = None
        rejected("null Kafka authentication", baseline + [broken_kafka], "authentication must be a mapping")
    broken_kafka = deepcopy(kafka)
    broken_kafka["spec"]["kafka"] = None
    rejected("null Kafka spec", baseline + [broken_kafka], "spec.kafka must be a mapping")
    other_issuer = deepcopy(baseline[0])
    other_issuer["metadata"]["name"] = "other-ca"
    other_cert = deepcopy(baseline[1])
    other_cert["metadata"]["name"] = "other-server"
    other_cert["spec"]["secretName"] = "other-server-tls"
    other_cert["spec"]["dnsNames"] = ["other.test"]
    other_cert["spec"]["issuerRef"]["name"] = "other-ca"
    broken_kafka = deepcopy(kafka)
    auth(broken_kafka)["validIssuerUri"] = "https://other.test/realm"
    rejected("OIDC host cert from untrusted issuer", baseline + [other_issuer, other_cert, broken_kafka],
             "no Certificate from a trusted issuer")
    wildcard = deepcopy(baseline)
    wildcard[1]["spec"]["dnsNames"] = ["*.test"]
    if not any(consumer["field"] == "listener/oauth/validIssuerUri"
               for consumer in inventory(wildcard + [kafka])["certificates"][0]["consumers"]):
        raise ValueError("self-test: wildcard OAuth host match was omitted")
    broken_kafka = deepcopy(kafka)
    auth(broken_kafka)["validIssuerUri"] = "https://nested.example.test/realm"
    rejected("wildcard OAuth host depth", wildcard + [broken_kafka], "no Certificate from a trusted issuer")
    custom_kafka = deepcopy(kafka)
    custom_kafka["spec"]["clusterCa"] = {"generateCertificateAuthority": False}
    custom_kafka["spec"]["clientsCa"] = {"generateCertificateAuthority": False}
    custom_kafka["spec"]["kafka"]["listeners"][0]["configuration"] = {
        "brokerCertChainAndKey": {"secretName": "external-broker", "certificate": "tls.crt", "key": "tls.key"}}
    custom_inventory = inventory(baseline + [custom_kafka])
    if (custom_inventory["strimziCertificates"][0]["authority"] != "Externally supplied listener certificate"
            or any(item["authority"] != "Externally supplied"
                   for item in custom_inventory["strimziCertificateAuthorities"])):
        raise ValueError("self-test: externally supplied Strimzi certificates were misclassified")
    del custom_kafka["spec"]["kafka"]["listeners"][0]["configuration"]
    if inventory(baseline + [custom_kafka])["strimziCertificates"][0]["authority"] != "Externally supplied cluster CA":
        raise ValueError("self-test: external cluster CA was misclassified")
    del custom_kafka["spec"]["clusterCa"]
    if inventory(baseline + [custom_kafka])["strimziCertificates"][0]["authority"] != "Strimzi cluster CA":
        raise ValueError("self-test: clients CA override changed listener certificate ownership")

    # #47: a CA Certificate must keep its key across renewals.
    ca_certificate = deepcopy(baseline)
    ca_certificate[1]["spec"]["isCA"] = True
    ca_certificate[1]["spec"]["privateKey"] = {"rotationPolicy": "Never"}
    inventory(ca_certificate)
    for private_key in (None, {}, {"algorithm": "RSA"}, {"rotationPolicy": "Always"},
                        {"rotationPolicy": "never"}, {"rotationPolicy": None}, "Never"):
        broken = deepcopy(ca_certificate)
        if private_key is None:
            del broken[1]["spec"]["privateKey"]
        else:
            broken[1]["spec"]["privateKey"] = private_key
        rejected(f"CA privateKey {private_key!r}", broken,
                 "Certificate/apps/server: spec.privateKey.rotationPolicy")
    for value in ("true", 1, None):
        broken = deepcopy(baseline)
        broken[1]["spec"]["isCA"] = value
        rejected(f"non-boolean isCA {value!r}", broken, "Certificate/apps/server: spec.isCA")

    for field in ("duration", "renewBefore", "dnsNames", "secretName", "issuerRef"):
        broken = deepcopy(baseline)
        del broken[1]["spec"][field]
        rejected(f"missing {field}", broken, field)
    # A broken Certificate only present in the optional profile must still fail
    # the same all-profile gate used for rendered production manifests.
    optional_profile = deepcopy(baseline)
    del optional_profile[1]["spec"]["renewBefore"]
    try:
        profile_inventories({"32": baseline, "48": optional_profile})
    except ValueError as exc:
        if "profile 48" not in str(exc) or "renewBefore" not in str(exc):
            raise ValueError(f"self-test non-default profile: unexpected error: {exc}") from exc
        negative_count += 1
    else:
        raise ValueError("self-test non-default profile: missing renewBefore passed")
    for value in ("2160h", "2161h", "0h", "-1h", "30d", "4m", "nonsense", 720):
        broken = deepcopy(baseline)
        broken[1]["spec"]["renewBefore"] = value
        rejected(f"invalid renewal {value}", broken, "Certificate/apps/server")
    for patch in ({"name": "absent"}, {"kind": "Issuer"}, {"group": "external.test"}):
        broken = deepcopy(baseline)
        broken[1]["spec"]["issuerRef"].update(patch)
        rejected(f"invalid issuer {patch}", broken, "missing/unsupported issuer")
    for index in (0, 1):
        rejected("missing issuer/certificate", baseline[:index] + baseline[index + 1:],
                 "missing/unsupported issuer" if index == 0 else "has no valid Certificate")
    broken = deepcopy(baseline)
    broken[1]["metadata"]["namespace"] = "elsewhere"
    rejected("wrong certificate namespace", broken, "has no valid Certificate")
    broken = deepcopy(baseline)
    broken[1]["apiVersion"] = "fake.io/v1"
    rejected("fake Certificate API", broken, "expected cert-manager.io/v1")
    rejected("duplicate resource", baseline + [baseline[1]], "duplicate resource")
    broken = deepcopy(baseline)
    another = deepcopy(baseline[1])
    another["metadata"]["name"] = "competing"
    rejected("duplicate Secret ownership", broken + [another], "multiple Certificates")
    broken = deepcopy(baseline)
    broken[1]["spec"]["dnsNames"] = ["other.test"]
    rejected("mismatched host", broken, "hostnames are not covered")
    good = deepcopy(baseline)
    good[1]["spec"]["dnsNames"] = ["*.test"]
    inventory(good)
    good[2]["spec"]["hosts"] = ["nested.example.test"]
    rejected("wildcard depth", good, "hostnames are not covered")
    for field in ("data", "stringData"):
        secret = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": "manual"},
                  "type": "kubernetes.io/tls", field: {"tls.crt": "Y2VydA=="}}
        rejected(f"inline {field}", baseline + [secret], "inline TLS")
        secret["type"] = "Opaque"
        rejected(f"disguised inline {field}", baseline + [secret], "inline TLS")
    for index in (2, 4, 5):
        broken = deepcopy(baseline)
        spec = broken[index]["spec"]
        if index == 2:
            del spec["secret"]
        elif index == 4:
            del spec["tls"][0]["secretName"]
        else:
            del spec["listeners"][0]["tls"]["certificateRefs"]
        rejected("missing TLS ref", broken, "invalid/uninventoried TLS reference")
    for patch in ({"certificateRefs": []}, {"mode": "Passthrough"},
                  {"certificateRefs": [{"name": "server-tls", "kind": "ConfigMap"}]},
                  {"certificateRefs": [{"name": "server-tls", "namespace": "wrong"}]}):
        broken = deepcopy(baseline)
        broken[5]["spec"]["listeners"][0]["tls"].update(patch)
        rejected("invalid Gateway ref", broken, "Gateway/edge/gateway")

    for projected in (False, True):
        good = deepcopy(baseline)
        volume = good[3]["spec"]["template"]["spec"]["volumes"][0]
        if projected:
            del volume["secret"]
            volume["projected"] = {"sources": [{"secret": {"name": "server-tls"}}]}
        inventory(good)
        if projected:
            volume["projected"]["sources"][0]["secret"]["name"] = "unclassified"
        else:
            volume["secret"]["secretName"] = "unclassified"
        rejected("unclassified mounted Secret", good, "Secret/apps/unclassified")

    for container_key in ("containers", "initContainers", "ephemeralContainers"):
        for env in ({"env": [{"name": "SERVER_CERT", "valueFrom": {
                "secretKeyRef": {"name": "missing", "key": "identity"}}}]},
                    {"env": [{"name": "IDENTITY", "valueFrom": {
                        "secretKeyRef": {"name": "missing", "key": "value"}}}]},
                    {"envFrom": [{"secretRef": {"name": "missing"}}]}):
            broken = deepcopy(baseline)
            pod = broken[3]["spec"]["template"]["spec"]
            pod[container_key] = [{"name": "reader", **env}]
            rejected("env certificate", broken, "Secret/apps/missing")

    good = deepcopy(baseline)
    good[3]["metadata"]["namespace"] = "analytics"
    good[3]["spec"]["template"]["spec"] = {"containers": [{"name": "client", "env": [{
        "name": "KEYSTORE_PASSWORD", "valueFrom": {
            "secretKeyRef": {"name": "trino-keystore-password", "key": "password"}}}]}]}
    inventory(good)
    ref = good[3]["spec"]["template"]["spec"]["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"]
    ref["key"] = "identity"
    rejected("unclassified bootstrap key", good, "Secret/analytics/trino-keystore-password")

    # Pod, CronJob and operator CRs embed the same Pod spec at different depths.
    for kind, wrapper in (("Pod", lambda pod: pod),
                          ("CronJob", lambda pod: {"jobTemplate": {"spec": {"template": {"spec": pod}}}}),
                          ("FlinkDeployment", lambda pod: {"podTemplate": {"spec": pod}})):
        good = deepcopy(baseline)
        pod = good[3]["spec"]["template"]["spec"]
        good[3]["kind"], good[3]["spec"] = kind, wrapper(pod)
        inventory(good)
        pod["volumes"][0]["secret"]["secretName"] = "missing"
        rejected(f"{kind} certificate", good, "Secret/apps/missing")

    good = deepcopy(baseline)
    good[0]["kind"] = "Issuer"
    good[0]["metadata"]["namespace"] = "apps"
    good[1]["spec"]["issuerRef"].pop("kind")
    good[1]["spec"]["commonName"] = good[1]["spec"].pop("dnsNames")[0]
    inventory(good)
    good[0]["metadata"]["namespace"] = "wrong"
    rejected("namespaced issuer isolation", good, "missing/unsupported issuer")
    for malformed in ("", "[]", "kind: Secret\nkind: Certificate", "metadata: {}", "null"):
        try:
            documents(malformed)
        except (ValueError, KeyError, TypeError):
            negative_count += 1
        else:
            raise ValueError("self-test: empty/malformed YAML passed")
    return negative_count


def declaration_self_test(documents, inventory, declarations_module):
    """#47: the owner/purpose declarations must match the render exactly."""
    resources = documents("""
apiVersion: cert-manager.io/v1
kind: ClusterIssuer
metadata: {name: ca}
spec: {selfSigned: {}}
---
apiVersion: cert-manager.io/v1
kind: Certificate
metadata: {name: server, namespace: apps}
spec:
  secretName: server-tls
  dnsNames: [example.test]
  duration: 2160h
  renewBefore: 720h
  issuerRef: {name: ca, kind: ClusterIssuer}
---
apiVersion: apisix.apache.org/v2
kind: ApisixTls
metadata: {name: edge, namespace: edge}
spec:
  hosts: [example.test]
  secret: {name: server-tls, namespace: apps}
---
apiVersion: postgresql.cnpg.io/v1
kind: Cluster
metadata: {name: db, namespace: apps}
spec: {instances: 1}
""")
    profiles = {"32": inventory(resources)}
    roles = ["Platform owner"]
    base = {"class": "C5", "owner": "Platform owner", "purpose": "p"}
    baseline = {"schema_version": 1,
                "rendered": [{**base, "certificate": "apps/server", "class": "C2"}],
                "declared": [{**base, "certificate": f"apps/db-{suffix}", "declared_by": "Cluster/apps/db",
                              "issuer": "i", "sans": "operator-managed", "lifetime_renewal": "l",
                              "consumers": ["c"], "expiry_source": "e"}
                             for suffix in ("ca", "server", "replication")]}
    baseline["declared"].append({**base, "certificate": "ops/webhook", "class": "C7", "issuer": "i",
                                 "sans": "none", "common_name": "webhook", "lifetime_renewal": "l",
                                 "consumers": ["c"], "expiry_source": "e"})
    required = ("ops/webhook",)
    rows = declarations_module.merge(baseline, roles, profiles, resources, required)
    if [row["certificate"] for row in rows] != ["apps/db-ca", "apps/db-replication", "apps/db-server",
                                                "apps/server", "ops/webhook"]:
        raise ValueError("self-test: declaration rows are incomplete or unsorted")
    if rows[-1]["sans"] != "none (CN only, no SAN: webhook)":
        raise ValueError("self-test: a CN without SAN is not labelled as such")
    cn_only = {**profiles["32"]["certificates"][0], "dnsNames": [], "commonName": "root"}
    if declarations_module.merge(baseline, roles, {"32": {"certificates": [cn_only]}}, resources,
                                 required)[3]["sans"] != "none (CN only, no SAN: root)":
        raise ValueError("self-test: a rendered CN without SAN is listed as a SAN")
    negative_count = 0

    def rejected(label, mutate, expected, render=resources, rendered_profiles=profiles):
        nonlocal negative_count
        broken = deepcopy(baseline)
        mutate(broken)
        try:
            declarations_module.merge(broken, roles, rendered_profiles, render, required)
        except ValueError as exc:
            if expected not in str(exc):
                raise ValueError(f"self-test {label}: unexpected error: {exc}") from exc
            negative_count += 1
        else:
            raise ValueError(f"self-test {label}: incomplete declaration passed")

    rejected("rendered Certificate without entry", lambda d: d["rendered"].clear(), "rendered without owner/purpose")
    for field in ("owner", "purpose", "class"):
        rejected(f"rendered without {field}", lambda d: d["rendered"][0].pop(field), f"field {field!r}")
    for field in declarations_module.DECLARED_FIELDS:
        rejected(f"declared without {field}", lambda d: d["declared"][0].pop(field), f"field {field!r}")
    for field, value in (("purpose", " "), ("consumers", []), ("sans", []), ("sans", "any"), ("issuer", None)):
        rejected(f"declared {field}={value!r}", lambda d: d["declared"][0].update({field: value}), f"field {field!r}")
    rejected("unknown owner", lambda d: d["rendered"][0].update(owner="Somebody"), "is not an owner role")
    rejected("unknown class", lambda d: d["rendered"][0].update({"class": "C9"}), "is not one of")
    rejected("unknown field", lambda d: d["rendered"][0].update(issuer="i"), "unknown field 'issuer'")
    rejected("stale rendered entry", lambda d: d["rendered"].append({**d["rendered"][0], "certificate": "apps/gone"}),
             "no chart renders this Certificate any more")
    rejected("stale declared_by", lambda d: d["declared"][0].update(declared_by="Cluster/apps/gone"),
             "is not rendered any more")
    rejected("missing operator certificate", lambda d: d["declared"].pop(2),
             "no declared entry apps/db-replication")
    rejected("required entry deleted", lambda d: d["declared"].pop(), "declared ops/webhook: required entry is missing")
    for value in ("TODO", "tbd later", "FIXME: owner", "-", "?", "N/A", "unknown"):
        rejected(f"placeholder purpose {value!r}", lambda d: d["rendered"][0].update(purpose=value), "field 'purpose'")
    rejected("placeholder consumer", lambda d: d["declared"][0].update(consumers=["TODO"]), "field 'consumers'")
    rejected("sans none without CN", lambda d: d["declared"][-1].pop("common_name"), "field 'sans'")
    rejected("common_name beside SANs", lambda d: d["declared"][-1].update(sans=["a.test"]), "field 'common_name'")
    rejected("boolean schema_version", lambda d: d.update(schema_version=True), "expected schema_version 1")
    rejected("duplicate entry", lambda d: d["declared"].append(d["declared"][0]), "duplicate certificate entry")
    rejected("rendered Certificate declared by hand",
             lambda d: d["declared"].append({**d["declared"][0], "certificate": "apps/server"}), "duplicate certificate")
    rejected("no consumer", lambda d: None, "none in the render",
             rendered_profiles={"32": {"certificates": [{**profiles["32"]["certificates"][0], "consumers": []}]}})
    rejected("profile difference", lambda d: None, "differ between profiles",
             rendered_profiles={**profiles, "48": {"certificates": [
                 {**profiles["32"]["certificates"][0], "duration": "4320h"}]}})
    rejected("wrong document schema", lambda d: d.update(schema_version=2), "expected schema_version 1")
    return negative_count
