#!/usr/bin/env python3
"""Synthetic Clickstream Generator (Kafka Producer)."""

import json
import os
import random
import time
from datetime import datetime
from kafka import KafkaProducer


def security_options(env=os.environ):
    """Client security settings from the environment (D-KTLS-2, issue #6).

    SASL_SSL needs the SCRAM user, its password and the broker CA; anything missing is a
    configuration error, never a silent fallback to plaintext. Unset means PLAINTEXT (the
    rollback path when the TLS listener is disabled).
    """
    protocol = env.get("KAFKA_SECURITY_PROTOCOL", "PLAINTEXT")
    if protocol == "PLAINTEXT":
        return {}
    if protocol != "SASL_SSL":
        raise ValueError(f"unsupported KAFKA_SECURITY_PROTOCOL: {protocol}")
    missing = [k for k in ("KAFKA_SASL_USERNAME", "KAFKA_SASL_PASSWORD", "KAFKA_SSL_CAFILE") if not env.get(k)]
    if missing:
        raise ValueError(f"SASL_SSL needs {', '.join(missing)}")
    return {
        "security_protocol": "SASL_SSL",
        "sasl_mechanism": "SCRAM-SHA-512",
        "sasl_plain_username": env["KAFKA_SASL_USERNAME"],
        "sasl_plain_password": env["KAFKA_SASL_PASSWORD"],
        "ssl_cafile": env["KAFKA_SSL_CAFILE"],
        "ssl_check_hostname": True,
    }


def get_producer():
    # No built-in default: the Deployment always sets it, and a silent plaintext fallback would
    # hide a broken migration (D-KTLS-2).
    bootstrap_servers = os.environ["KAFKA_BOOTSTRAP"]
    return KafkaProducer(
        bootstrap_servers=bootstrap_servers,
        value_serializer=lambda v: json.dumps(v).encode("utf-8"),
        **security_options(),
    )


def generate_event():
    user_ids = [f"user_{i}" for i in range(1, 20)]
    pages = ["/home", "/product/detail", "/cart", "/checkout", "/search"]
    actions = ["view", "click", "add_to_cart", "purchase"]

    return {
        "event_id": f"evt_{int(time.time() * 1000)}_{random.randint(1000, 9999)}",
        "user_id": random.choice(user_ids),
        "page": random.choice(pages),
        "action": random.choice(actions),
        "timestamp": datetime.utcnow().isoformat(),
        "duration_ms": random.randint(100, 5000),
    }


if __name__ == "__main__":
    print("Starting Clickstream Event Producer...")
    producer = get_producer()
    topic = "events.clickstream"

    while True:
        event = generate_event()
        producer.send(topic, value=event)
        producer.flush()
        print(f"Produced event to {topic}: {event}")
        time.sleep(1)
