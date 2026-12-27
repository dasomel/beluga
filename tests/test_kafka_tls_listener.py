#!/usr/bin/env python3
"""D-KTLS-1/2/4/5a (#6): SCRAM-over-TLS Kafka listener and the migrated clients.

Offline checks, no cluster:
1. the default render has an internal TLS listener with SCRAM-SHA-512 next to plain 9092, and it
   survives the OAuth profile (which removes plain 9092);
2. the clickstream generator uses that listener: TLS bootstrap FQDN (in the broker certificate
   SANs), SASL_SSL, the KafkaUser's password Secret and only the public CA file;
3. its KafkaUser carries ACLs only where cluster authorization is enabled;
4. disabling the listener renders the plaintext rollback path and no KafkaUser;
5. the producer's security options never fall back to plaintext when SASL_SSL is incomplete;
6. Debezium Connect (D-KTLS-4) uses the listener for the worker, the task producer and consumer, with the
   KafkaUser's JAAS config only in the env names the image masks (never CONNECT_ADMIN_*), its ACLs only where
   cluster authorization is on, and the plaintext rollback when the listener is off;
7. the Flink SQL jobs (D-KTLS-5a) render the listener options with the shaded Kafka class names and a
   DirectoryConfigProvider reference instead of the password, as KafkaUser flink-sql (ACLs only where cluster
   authorization is on), with the CA and password files on the JobManager and TaskManagers after the
   operator's index-wise pod template merge, and the exact plaintext 9092 option when the listener is off.
"""
import copy
import importlib.util
import os
import re
import subprocess
import sys
import types
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHART = ROOT / "gitops/charts/beluga-data"
PRODUCER = CHART / "files/clickstream-producer.py"
TLS_BOOTSTRAP = "beluga-kafka-kafka-bootstrap.streaming.svc.cluster.local:9095"


def render(*args):
    out = subprocess.check_output(["helm", "template", "beluga-data", str(CHART), *args], text=True,
                                  env={**os.environ, "KUBECONFIG": os.devnull})
    return [d for d in yaml.safe_load_all(out) if d]


def one(docs, kind, name):
    found = [d for d in docs if d["kind"] == kind and d["metadata"]["name"] == name]
    return found[0] if found else None


def listeners(docs):
    return {l["name"]: l for l in one(docs, "Kafka", "beluga-kafka")["spec"]["kafka"]["listeners"]}


class DurableAckTests(unittest.TestCase):
    def test_single_replica_topics_are_flushed_before_the_ack(self):
        """D-KFSYNC-1 (#867): with one replica, only an fsync keeps an acknowledged record over a power loss."""
        for args in ([], ["--set", "strimzi.scramTlsListener.enabled=false"]):
            config = one(render(*args), "Kafka", "beluga-kafka")["spec"]["kafka"]["config"]
            if config["default.replication.factor"] == 1:
                self.assertEqual(config.get("log.flush.interval.messages"), 1)


def producer_env(docs):
    container = one(docs, "Deployment", "clickstream-gen")["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e for e in container["env"]}, container


def connect_env(docs):
    container = one(docs, "Deployment", "debezium-connect")["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e for e in container["env"]}, container


# The only names that carry the JAAS config: the worker, producer and consumer prefixes. No admin.* override is
# needed. (images/debezium-connect/entrypoint.sh prints names only.)
MASKED_JAAS = {"CONNECT_SASL_JAAS_CONFIG", "CONNECT_PRODUCER_SASL_JAAS_CONFIG", "CONNECT_CONSUMER_SASL_JAAS_CONFIG"}


# D-KTLS-5a: the Flink SQL Kafka sources, their topics and consumer groups.
SQL_SOURCES = {"events_sessionization": ("events.clickstream", "flink-events-group"),
               "cdc_orders": ("cdc.shop.public.orders", "flink-cdc-orders-group"),
               "cdc_customers": ("cdc.shop.public.customers", "flink-cdc-customers-group")}
SHADED = "org.apache.flink.kafka.shaded."
FLINK_TLS_OPTIONS = {
    "properties.bootstrap.servers": TLS_BOOTSTRAP,
    "properties.security.protocol": "SASL_SSL",
    "properties.sasl.mechanism": "SCRAM-SHA-512",
    "properties.ssl.truststore.type": "PEM",
    "properties.ssl.truststore.location": "/kafka-ca/ca.crt",
    "properties.config.providers": "dir",
    "properties.config.providers.dir.class": SHADED + "org.apache.kafka.common.config.provider.DirectoryConfigProvider",
    "properties.sasl.jaas.config": SHADED + "org.apache.kafka.common.security.scram.ScramLoginModule required "
                                   'username="flink-sql" password="${dir:/kafka-user:password}";',
}
FLINK_KAFKA_VOLUMES = [
    {"name": "kafka-ca", "secret": {"secretName": "beluga-kafka-cluster-ca-cert", "items": [{"key": "ca.crt", "path": "ca.crt"}]}},
    # optional: a missing Secret must not hold the JobManager/TaskManagers in ContainerCreating.
    {"name": "kafka-user", "secret": {"secretName": "flink-sql", "optional": True,
                                      "items": [{"key": "password", "path": "password"}]}},
]
FLINK_KAFKA_MOUNTS = [{"name": "kafka-ca", "mountPath": "/kafka-ca", "readOnly": True},
                      {"name": "kafka-user", "mountPath": "/kafka-user", "readOnly": True}]


def kafka_source_options(sql):
    """'properties.*' options of the one Kafka source table in a rendered SQL file."""
    (block,) = re.findall(r"'connector' = 'kafka',\n(.*?)\n\);", sql, re.S)
    return dict(re.findall(r"^\s*'(properties\.[^']+)' = '([^']*)',?$", block, re.M))


def merge_into(to_node, from_node):
    """flink-kubernetes-operator 1.15 FlinkUtils.mergeInto without merge-arrays-by-name: objects deep-merge,
    arrays merge element by element (index i into index i, extra elements appended), scalars are replaced."""
    for key, value in from_node.items():
        target = to_node.get(key)
        if isinstance(target, list) and isinstance(value, list):
            for i, element in enumerate(value):
                if len(target) <= i:
                    target.append(copy.deepcopy(element))
                elif isinstance(target[i], dict) and isinstance(element, dict):
                    merge_into(target[i], element)
        elif isinstance(target, dict):
            merge_into(target, value)
        else:
            to_node[key] = copy.deepcopy(value)


def flink_pods(docs):
    """{role: effective pod spec} as the operator builds it from spec.podTemplate and the role's podTemplate."""
    spec = one(docs, "FlinkDeployment", "flink-cluster")["spec"]
    pods = {}
    for role in ("jobManager", "taskManager"):
        pod = copy.deepcopy(spec["podTemplate"])
        role_template = spec[role].get("podTemplate")
        if role_template:
            merge_into(pod, role_template)
        pods[role] = pod["spec"]
    return pods


def load_producer():
    sys.modules.setdefault("kafka", types.SimpleNamespace(KafkaProducer=object))
    spec = importlib.util.spec_from_file_location("clickstream_producer", PRODUCER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class KafkaTlsListenerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = render()

    def test_default_has_the_tls_listener_and_no_plain_listener(self):
        found = listeners(self.docs)
        # networkPolicyPeers (D-NP-STR-1 residual): Strimzi's own policy admits only the three clients, not any source.
        peers = found["tls"].pop("networkPolicyPeers")
        self.assertEqual({p["podSelector"]["matchLabels"]["app"] for p in peers},
                         {"clickstream-gen", "debezium-connect", "flink-cluster"})
        self.assertEqual(found["tls"], {"name": "tls", "port": 9095, "type": "internal", "tls": True,
                                        "authentication": {"type": "scram-sha-512"}})
        # D-KTLS-5c: no plaintext listener in the default profile.
        self.assertNotIn("plain", found)
        self.assertEqual(len({l["port"] for l in found.values()}), len(found))

    def test_tls_listener_survives_oauth_profile(self):
        found = listeners(render("--set", "strimzi.oauthListener=true", "--set", "strimzi.aclAuthorizer=true"))
        self.assertNotIn("plain", found)
        self.assertEqual({found["tls"]["port"], found["oauth"]["port"]}, {9095, 9093})

    def test_clickstream_uses_scram_over_tls(self):
        env, container = producer_env(self.docs)
        self.assertEqual(env["KAFKA_BOOTSTRAP"]["value"], TLS_BOOTSTRAP)
        self.assertEqual(env["KAFKA_SECURITY_PROTOCOL"]["value"], "SASL_SSL")
        self.assertEqual(env["KAFKA_SASL_USERNAME"]["value"], "clickstream-gen")
        self.assertEqual(env["KAFKA_SASL_PASSWORD"]["valueFrom"]["secretKeyRef"], {"name": "clickstream-gen", "key": "password"})
        self.assertEqual(env["KAFKA_SSL_CAFILE"]["value"], "/kafka-ca/ca.crt")
        self.assertIn({"name": "kafka-ca", "mountPath": "/kafka-ca", "readOnly": True}, container["volumeMounts"])
        volumes = one(self.docs, "Deployment", "clickstream-gen")["spec"]["template"]["spec"]["volumes"]
        (ca,) = [v for v in volumes if v["name"] == "kafka-ca"]
        self.assertEqual(ca["secret"], {"secretName": "beluga-kafka-cluster-ca-cert", "items": [{"key": "ca.crt", "path": "ca.crt"}]})

    def test_kafka_user_acls_only_with_authorization(self):
        user = one(self.docs, "KafkaUser", "clickstream-gen")
        self.assertEqual(user["spec"], {"authentication": {"type": "scram-sha-512"}})
        self.assertEqual(user["metadata"]["labels"], {"strimzi.io/cluster": "beluga-kafka"})
        acl_user = one(render("--set", "strimzi.aclAuthorizer=true"), "KafkaUser", "clickstream-gen")
        acls = acl_user["spec"]["authorization"]["acls"]
        self.assertEqual(acls, [{"resource": {"type": "topic", "name": "events.clickstream", "patternType": "literal"},
                                 "operations": ["Write", "Describe"], "host": "*"}])
        opa_user = one(render("--set", "strimzi.aclAuthorizer=true", "--set", "strimzi.opaAuthorizer=true"),
                       "KafkaUser", "clickstream-gen")
        self.assertNotIn("authorization", opa_user["spec"])

    def test_disabling_renders_the_plaintext_rollback(self):
        docs = render("--set", "strimzi.scramTlsListener.enabled=false")
        self.assertNotIn("tls", listeners(docs))
        # The explicit insecure dev profile is the only place the plain listener renders.
        plain = dict(listeners(docs)["plain"])
        self.assertEqual(len(plain.pop("networkPolicyPeers")), 3)
        self.assertEqual(plain, {"name": "plain", "port": 9092, "type": "internal", "tls": False})
        self.assertIsNone(one(docs, "KafkaUser", "clickstream-gen"))
        env, container = producer_env(docs)
        self.assertEqual(env["KAFKA_BOOTSTRAP"]["value"], "beluga-kafka-kafka-bootstrap:9092")
        self.assertNotIn("KAFKA_SECURITY_PROTOCOL", env)
        self.assertNotIn("kafka-ca", [m["name"] for m in container["volumeMounts"]])

    def test_debezium_connect_uses_scram_over_tls(self):
        env, container = connect_env(self.docs)
        self.assertEqual(env["BOOTSTRAP_SERVERS"]["value"], TLS_BOOTSTRAP)
        for prefix in ("CONNECT_", "CONNECT_PRODUCER_", "CONNECT_CONSUMER_"):
            self.assertEqual(env[f"{prefix}SECURITY_PROTOCOL"]["value"], "SASL_SSL")
            self.assertEqual(env[f"{prefix}SASL_MECHANISM"]["value"], "SCRAM-SHA-512")
            self.assertEqual(env[f"{prefix}SASL_JAAS_CONFIG"]["valueFrom"]["secretKeyRef"],
                             {"name": "debezium-connect", "key": "sasl.jaas.config"})
            self.assertEqual(env[f"{prefix}SSL_TRUSTSTORE_TYPE"]["value"], "PEM")
            self.assertEqual(env[f"{prefix}SSL_TRUSTSTORE_LOCATION"]["value"], "/kafka-ca/ca.crt")
        # Secret-backed values only under the three client prefixes; no admin.* override.
        secret_names = {name for name, e in env.items() if "secretKeyRef" in (e.get("valueFrom") or {})}
        self.assertEqual(secret_names, MASKED_JAAS)
        self.assertFalse([name for name in env if name.startswith("CONNECT_ADMIN_")])
        self.assertIn({"name": "kafka-ca", "mountPath": "/kafka-ca", "readOnly": True}, container["volumeMounts"])
        volumes = one(self.docs, "Deployment", "debezium-connect")["spec"]["template"]["spec"]["volumes"]
        (ca,) = [v for v in volumes if v["name"] == "kafka-ca"]
        self.assertEqual(ca["secret"], {"secretName": "beluga-kafka-cluster-ca-cert", "items": [{"key": "ca.crt", "path": "ca.crt"}]})

    def test_debezium_connect_user_acls_only_with_authorization(self):
        user = one(self.docs, "KafkaUser", "debezium-connect")
        self.assertEqual(user["spec"], {"authentication": {"type": "scram-sha-512"}})
        self.assertEqual(user["metadata"]["labels"], {"strimzi.io/cluster": "beluga-kafka"})
        acls = one(render("--set", "strimzi.aclAuthorizer=true"), "KafkaUser", "debezium-connect")["spec"]["authorization"]["acls"]
        storage = ["Read", "Write", "Describe", "DescribeConfigs", "Create"]
        self.assertEqual(acls, [
            *({"resource": {"type": "topic", "name": t, "patternType": "literal"}, "operations": storage, "host": "*"}
              for t in ("debezium-cluster-configs", "debezium-cluster-offsets", "debezium-cluster-status")),
            *({"resource": {"type": "topic", "name": t, "patternType": "prefix"}, "operations": ["Write", "Describe", "Create"], "host": "*"}
              for t in ("cdc.shop.", "__debezium-heartbeat.")),
            {"resource": {"type": "group", "name": "debezium-cluster", "patternType": "literal"}, "operations": ["Read"], "host": "*"},
        ])
        # The ACL names match what the worker and the connector use.
        env, _ = connect_env(self.docs)
        self.assertEqual(env["GROUP_ID"]["value"], "debezium-cluster")
        self.assertEqual({env[k]["value"] for k in ("CONFIG_STORAGE_TOPIC", "OFFSET_STORAGE_TOPIC", "STATUS_STORAGE_TOPIC")},
                         {"debezium-cluster-configs", "debezium-cluster-offsets", "debezium-cluster-status"})
        register = one(self.docs, "Job", "debezium-register-shop")["spec"]["template"]["spec"]["containers"][0]["args"][0]
        self.assertIn('"topic.prefix": "cdc.shop"', register)
        self.assertIn('"topic.heartbeat.prefix": "__debezium-heartbeat"', register)
        opa_user = one(render("--set", "strimzi.aclAuthorizer=true", "--set", "strimzi.opaAuthorizer=true"),
                       "KafkaUser", "debezium-connect")
        self.assertNotIn("authorization", opa_user["spec"])

    def test_debezium_connect_plaintext_rollback(self):
        docs = render("--set", "strimzi.scramTlsListener.enabled=false")
        self.assertIsNone(one(docs, "KafkaUser", "debezium-connect"))
        env, container = connect_env(docs)
        self.assertEqual(env["BOOTSTRAP_SERVERS"]["value"], "beluga-kafka-kafka-bootstrap:9092")
        self.assertFalse([name for name in env if "SASL" in name or "SECURITY_PROTOCOL" in name or "SSL_" in name])
        self.assertNotIn("kafka-ca", [m["name"] for m in container["volumeMounts"]])

    def test_flink_sql_uses_scram_over_tls(self):
        data = one(self.docs, "ConfigMap", "flink-sql-files")["data"]
        self.assertEqual(set(data), {f"{name}.sql" for name in SQL_SOURCES})
        for name, (topic, group) in SQL_SOURCES.items():
            sql = data[f"{name}.sql"]
            self.assertNotIn("__KAFKA_CLIENT_OPTIONS__", sql)
            self.assertNotIn("9092", sql)
            self.assertEqual(kafka_source_options(sql), {**FLINK_TLS_OPTIONS, "properties.group.id": group,
                                                         "properties.auto.offset.reset": "earliest"}, name)
            self.assertIn(f"'topic' = '{topic}'", sql)
            # Every Kafka class name carries the connector's shading prefix (the jar relocates org.apache.kafka).
            for match in re.finditer(r"org\.apache\.kafka\.", sql):
                self.assertEqual(sql[max(0, match.start() - len(SHADED)):match.start()], SHADED, name)

    def test_flink_sql_password_never_rendered(self):
        docs = render("-f", str(ROOT / "gitops/values/sso.yaml"))
        sql = "\n".join(one(docs, "ConfigMap", "flink-sql-files")["data"].values())
        self.assertEqual(re.findall(r'password="([^"]*)"', sql), ["${dir:/kafka-user:password}"] * len(SQL_SOURCES))
        # The Secret flink-sql reaches only the Flink pods, as a file (items: password), never as an env value;
        # the submit Job neither reads it nor rewrites the options (its sed fills only __FLINK_*__ placeholders).
        refs = {doc["kind"] for doc in docs
                if re.search(r"secretName: flink-sql(?![\w-])|name: flink-sql\n\s+key:", yaml.safe_dump(doc))}
        self.assertEqual(refs, {"FlinkDeployment"})
        job = one(docs, "Job", "flink-sql-submit")["spec"]["template"]["spec"]["containers"][0]
        script = "\n".join(job["command"])
        self.assertEqual(set(re.findall(r'sed_sub (__[A-Z_0-9]+__) ', script)),
                         {"__FLINK_S3_ACCESS_KEY__", "__FLINK_S3_SECRET_KEY__", "__FLINK_LAKEKEEPER_CREDENTIAL__"})
        self.assertNotIn("kafka", script.lower())
        self.assertFalse([m for m in job.get("volumeMounts", []) if m["name"].startswith("kafka")])

    def test_flink_sql_user_acls_only_with_authorization(self):
        user = one(self.docs, "KafkaUser", "flink-sql")
        self.assertEqual(user["spec"], {"authentication": {"type": "scram-sha-512"}})
        self.assertEqual(user["metadata"]["labels"], {"strimzi.io/cluster": "beluga-kafka"})
        self.assertEqual(user["metadata"]["namespace"], "streaming")
        acls = one(render("--set", "strimzi.aclAuthorizer=true"), "KafkaUser", "flink-sql")["spec"]["authorization"]["acls"]
        order = ("cdc_orders", "cdc_customers", "events_sessionization")
        self.assertEqual(acls, [
            *({"resource": {"type": "topic", "name": SQL_SOURCES[n][0], "patternType": "literal"},
               "operations": ["Read", "Describe"], "host": "*"} for n in order),
            *({"resource": {"type": "group", "name": SQL_SOURCES[n][1], "patternType": "literal"},
               "operations": ["Read"], "host": "*"} for n in order),
        ])
        oauth = one(render("--set", "strimzi.oauthListener=true"), "KafkaUser", "flink-sql")
        self.assertEqual(oauth["spec"]["authorization"]["acls"], acls)
        opa_user = one(render("--set", "strimzi.aclAuthorizer=true", "--set", "strimzi.opaAuthorizer=true"),
                       "KafkaUser", "flink-sql")
        self.assertNotIn("authorization", opa_user["spec"])

    def test_flink_pods_mount_ca_and_password(self):
        guard_volume = {"name": "ha-handle-guard", "configMap": {"name": "flink-ha-handle-guard"}}
        for label, args in (("default", ()), ("sso", ("-f", str(ROOT / "gitops/values/sso.yaml"))),
                            ("guard off", ("--set", "flink.haHandleGuard.mode=off"))):
            with self.subTest(profile=label):
                docs = render(*args)
                spec = one(docs, "FlinkDeployment", "flink-cluster")["spec"]
                guard = "podTemplate" in spec["jobManager"]
                self.assertEqual(guard, label != "guard off")
                pods = flink_pods(docs)
                for role, pod in pods.items():
                    # An index-wise merge of different lists would leave two volume sources in one entry.
                    expected = FLINK_KAFKA_VOLUMES + ([guard_volume] if role == "jobManager" and guard else [])
                    self.assertEqual(pod["volumes"], expected, role)
                    (main,) = pod["containers"]
                    self.assertEqual(main["name"], "flink-main-container")
                    self.assertEqual(main["volumeMounts"], FLINK_KAFKA_MOUNTS, role)
                if guard:
                    (init,) = pods["jobManager"]["initContainers"]
                    self.assertEqual(init["name"], "ha-handle-guard")
                    self.assertEqual(init["volumeMounts"], [{"name": "ha-handle-guard", "mountPath": "/guard", "readOnly": True}])
                    self.assertNotIn("initContainers", pods["taskManager"])
                    jm_volumes = spec["jobManager"]["podTemplate"]["spec"]["volumes"]
                    self.assertEqual(jm_volumes[:len(FLINK_KAFKA_VOLUMES)], spec["podTemplate"]["spec"]["volumes"])

    def test_operator_merge_model(self):
        # The model is the operator's array-by-index merge: a role list unlike the top-level one corrupts the entry.
        top = {"spec": {"volumes": [{"name": "a", "secret": {"secretName": "s"}}]}}
        merge_into(top, {"spec": {"volumes": [{"name": "b", "configMap": {"name": "c"}}]}})
        self.assertEqual(top["spec"]["volumes"], [{"name": "b", "secret": {"secretName": "s"}, "configMap": {"name": "c"}}])

    def test_flink_sql_plaintext_rollback(self):
        docs = render("--set", "strimzi.scramTlsListener.enabled=false")
        self.assertIsNone(one(docs, "KafkaUser", "flink-sql"))
        data = one(docs, "ConfigMap", "flink-sql-files")["data"]
        tls_data = one(self.docs, "ConfigMap", "flink-sql-files")["data"]
        tls_block = "\n".join(f"    '{key}' = '{value}'," for key, value in FLINK_TLS_OPTIONS.items())
        plain = "    'properties.bootstrap.servers' = 'beluga-kafka-kafka-bootstrap:9092',"
        for name in SQL_SOURCES:
            source = (CHART / f"files/flink-sql/{name}.sql").read_text(encoding="utf-8")
            self.assertEqual(source.count("\n__KAFKA_CLIENT_OPTIONS__\n"), 1, name)
            # Exactly the pre-D-KTLS-5a text: the one plaintext bootstrap option where the TLS options go.
            self.assertEqual(tls_data[f"{name}.sql"].count(tls_block), 1, name)
            self.assertEqual(data[f"{name}.sql"], tls_data[f"{name}.sql"].replace(tls_block, plain), name)
        for role, pod in flink_pods(docs).items():
            self.assertFalse([v for v in pod.get("volumes", []) if v["name"].startswith("kafka-")], role)
            self.assertNotIn("volumeMounts", pod["containers"][0], role)

    def test_producer_security_options_fail_closed(self):
        module = load_producer()
        self.assertEqual(module.security_options({}), {})
        full = {"KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_USERNAME": "u",
                "KAFKA_SASL_PASSWORD": "p", "KAFKA_SSL_CAFILE": "/ca"}
        options = module.security_options(full)
        self.assertEqual(options["security_protocol"], "SASL_SSL")
        self.assertEqual(options["sasl_mechanism"], "SCRAM-SHA-512")
        self.assertIs(options["ssl_check_hostname"], True)
        for key in ("KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD", "KAFKA_SSL_CAFILE"):
            with self.assertRaises(ValueError):
                module.security_options({k: v for k, v in full.items() if k != key})
        with self.assertRaises(ValueError):
            module.security_options({"KAFKA_SECURITY_PROTOCOL": "SSL"})


if __name__ == "__main__":
    unittest.main()
