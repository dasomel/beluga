#!/usr/bin/env python3
"""D-KTLS-1/2/4 (#6): SCRAM-over-TLS Kafka listener and the migrated clients.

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
   cluster authorization is on, and the plaintext rollback when the listener is off.
"""
import importlib.util
import os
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


def producer_env(docs):
    container = one(docs, "Deployment", "clickstream-gen")["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e for e in container["env"]}, container


def connect_env(docs):
    container = one(docs, "Deployment", "debezium-connect")["spec"]["template"]["spec"]["containers"][0]
    return {e["name"]: e for e in container["env"]}, container


# Debezium Connect image (quay.io/debezium/connect:3.6.1.Final) /docker-entrypoint.sh default
# SENSITIVE_PROPERTIES entries for the JAAS config; the entrypoint prints every other CONNECT_* value.
MASKED_JAAS = {"CONNECT_SASL_JAAS_CONFIG", "CONNECT_PRODUCER_SASL_JAAS_CONFIG", "CONNECT_CONSUMER_SASL_JAAS_CONFIG"}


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

    def test_tls_listener_next_to_plain(self):
        found = listeners(self.docs)
        self.assertEqual(found["tls"], {"name": "tls", "port": 9095, "type": "internal", "tls": True,
                                        "authentication": {"type": "scram-sha-512"}})
        self.assertIn("plain", found)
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
        # Secret-backed values only under the names the entrypoint masks; no admin.* override.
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
