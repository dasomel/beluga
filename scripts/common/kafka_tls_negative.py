#!/usr/bin/env python3
"""Negative Kafka TLS/auth probe run inside the clickstream-gen pod (#6).

Streamed on stdin like kafka_probe.py (pure-Python kafka-python-ng from the pod's lock, never a broker JVM CLI):

    kubectl -n streaming exec -i deploy/clickstream-gen -c producer -- python - < kafka_tls_negative.py

It first proves the generator's own credentials work against the SCRAM-over-TLS listener (control), then checks
that every deviation fails closed: plaintext to the TLS port, TLS without SASL, a wrong password, an unknown
user, an untrusted CA (system roots instead of the Kafka cluster CA) and the retired plaintext port 9092.
A negative that "works" fails the run; so does a failing control (a negative must not pass for an unrelated
reason such as a broker outage). The password is never printed. Exit 0 only when the control works and every
negative is rejected.
"""
import importlib.util
import os
import signal
import sys

PRODUCER_SCRIPT = "/app/clickstream-producer.py"
TIMEOUT_MS = 12000
# kafka-python can retry a rejected bootstrap for a long time; a case that has not produced a working session after
# this many seconds counts as rejected (the control proves a working session is fast).
CASE_SECONDS = 40


class CaseTimeout(Exception):
    pass


def _alarm(_signum, _frame):
    raise CaseTimeout()


def base_options():
    spec = importlib.util.spec_from_file_location("clickstream_producer", PRODUCER_SCRIPT)
    if spec is None or spec.loader is None:
        raise SystemExit(f"cannot load {PRODUCER_SCRIPT} (not the clickstream-gen pod?)")
    producer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(producer)
    options = producer.security_options()
    if options.get("security_protocol") != "SASL_SSL":
        raise SystemExit("clickstream-gen is not on SASL_SSL: the TLS listener is off, nothing to verify")
    return os.environ["KAFKA_BOOTSTRAP"], options


def connects(bootstrap, **options):
    """True when an admin client can list topics with these options."""
    from kafka.admin import KafkaAdminClient

    signal.signal(signal.SIGALRM, _alarm)
    signal.alarm(CASE_SECONDS)
    admin = None
    try:
        admin = KafkaAdminClient(bootstrap_servers=bootstrap, client_id="beluga-tls-negative",
                                 request_timeout_ms=TIMEOUT_MS, api_version_auto_timeout_ms=TIMEOUT_MS, **options)
        admin.list_topics()
        return True
    except BaseException as exc:  # includes CaseTimeout: a case that never worked is rejected
        if isinstance(exc, KeyboardInterrupt):
            raise
        return False
    finally:
        signal.alarm(0)
        if admin is not None:
            try:
                admin.close()
            except BaseException:
                pass


def main():
    bootstrap, good = base_options()
    host = bootstrap.rsplit(":", 1)[0]
    results = []
    results.append(("control: generator credentials over SASL_SSL", connects(bootstrap, **good), True))
    no_sasl = {"security_protocol": "SSL", "ssl_cafile": good["ssl_cafile"], "ssl_check_hostname": True}
    wrong = dict(good, sasl_plain_password="definitely-not-the-password")
    unknown = dict(good, sasl_plain_username="no-such-kafka-user")
    untrusted = {k: v for k, v in good.items() if k != "ssl_cafile"}
    negatives = [
        ("plaintext client to the TLS port", dict(bootstrap=bootstrap, security_protocol="PLAINTEXT")),
        ("TLS without SASL (anonymous)", dict(bootstrap=bootstrap, **no_sasl)),
        ("wrong SCRAM password", dict(bootstrap=bootstrap, **wrong)),
        ("unknown SCRAM user", dict(bootstrap=bootstrap, **unknown)),
        ("untrusted CA (system roots, not the cluster CA)", dict(bootstrap=bootstrap, **untrusted)),
        ("retired plaintext listener 9092", dict(bootstrap=f"{host}:9092", security_protocol="PLAINTEXT")),
    ]
    for label, kwargs in negatives:
        target = kwargs.pop("bootstrap")
        results.append((label, connects(target, **kwargs), False))
    failed = 0
    for label, connected, expected in results:
        ok = connected == expected
        failed += not ok
        verdict = "OK" if ok else "FAIL"
        state = "connected" if connected else "rejected"
        print(f"{verdict}: {label}: {state} (expected {'connected' if expected else 'rejected'})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
