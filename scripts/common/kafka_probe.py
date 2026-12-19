#!/usr/bin/env python3
"""Read-only Kafka probe run inside the clickstream-gen pod, never inside a broker (#613).

Live tests used to run the Kafka CLIs (topics, get-offsets, console-consumer) inside a broker pod.
Each one starts a second JVM in the broker's 2Gi cgroup; on 2026-12-07 one such CLI OOMKilled a broker
(docs/mistakes-log.md). tests/test_kafka_broker_cli_guard.py keeps them out.

This file is streamed on stdin to the pure-Python client already in clickstream-gen
(kafka-python-ng from its pod-start lock):

    kubectl -n streaming exec -i deploy/clickstream-gen -c producer -- python - <mode> <args> < kafka_probe.py

It connects exactly as the generator does: the generator's own security_options() (loaded from its
mounted script) and KAFKA_BOOTSTRAP, so it uses the listener, KafkaUser and CA the generator already
has and adds no KafkaUser, ACL, RBAC or NetworkPolicy. The password stays in the pod environment and is
never printed. Without cluster authorization (the shipped profiles) that user can describe, read and
describe the configs of every topic. With an ACL profile (strimzi.aclAuthorizer) its ACLs grant only Write
and Describe on events.clickstream: end-offsets of that topic still work, while any other topic, every
consume and every topic-configs are denied. The probe still fails closed, but the reason differs: topics the
user may not Describe are absent from the metadata ("not found in the cluster metadata"), while
topic-configs of events.clickstream fails with the broker's authorization error (no DescribeConfigs).

A SIGALRM watchdog bounds every run (WATCHDOG_SECONDS, plus <seconds> for consume), so a broker that stops
answering after the first connection fails the probe instead of hanging the calling test.

Modes (each exits non-zero with a one-line reason on any failure):
  topics <prefix>                                  topic names from broker metadata, one per line
  end-offsets <topic>...                           <topic>:<partition>:<end offset> lines (kafka-get-offsets format)
  consume <topic> <partition> <offset> <seconds>   <key>\t<value> lines from <offset> up to the end offset
                                                   captured at start; fails if that end is not reached in <seconds>
  topic-configs <topic>...                         <topic>:<config>=<value> lines, the broker's effective topic
                                                   configs (DescribeConfigs, read-only; replaces kafka-configs.sh
                                                   --describe), every config including defaults, sorted by name;
                                                   a sensitive value prints as [hidden]
  placement <topic>...                             <topic>:<partition>:leader=<id>:replicas=<ids>:isr=<ids> lines (ids
                                                   comma-separated, partitions in order): which broker holds each
                                                   partition, from the broker's own metadata (DescribeTopics via the
                                                   Metadata API, read-only; replaces kafka-topics.sh --describe).
                                                   Broker id N is pod beluga-kafka-mixed-N on the shipped profiles.
"""
import importlib.util
import os
import signal
import sys
import time

PRODUCER_SCRIPT = "/app/clickstream-producer.py"
CLIENT_ID = "beluga-live-probe"
WATCHDOG_SECONDS = 90


def usage(message):
    raise SystemExit(f"kafka_probe: {message}")


def parse(argv):
    """(mode, args) validated before any network access."""
    if not argv:
        usage("missing mode")
    mode, args = argv[0], argv[1:]
    if mode == "topics":
        if len(args) != 1 or not args[0]:
            usage("topics needs exactly one non-empty prefix")
        return mode, args
    if mode in ("end-offsets", "topic-configs", "placement"):
        if not args or any(not topic for topic in args):
            usage(f"{mode} needs at least one topic")
        return mode, args
    if mode == "consume":
        if len(args) != 4:
            usage("consume needs <topic> <partition> <offset> <seconds>")
        topic, partition, offset, seconds = args
        if not topic or not partition.isdecimal() or not offset.isdecimal() or not seconds.isdecimal():
            usage("consume needs a topic and decimal partition, offset and seconds")
        if not 1 <= int(seconds) <= 300:
            usage("consume seconds must be 1..300")
        return mode, [topic, int(partition), int(offset), int(seconds)]
    usage(f"unknown mode {mode!r}")


def text(raw):
    """Record key/value as one line of text; a null (tombstone) is the literal `null` like the CLI's print.key."""
    if raw is None:
        return "null"
    return raw.decode("utf-8", errors="replace").replace("\n", " ").replace("\t", " ")


def offset_lines(topic, end_offsets):
    """kafka-get-offsets style lines for one topic, partitions in order; a topic without partitions fails."""
    if not end_offsets:
        raise RuntimeError(f"topic {topic} has no partitions (missing from the cluster?)")
    return [f"{topic}:{tp.partition}:{offset}" for tp, offset in sorted(end_offsets.items(), key=lambda i: i[0].partition)]


def config_lines(topics, responses):
    """<topic>:<config>=<value> lines from DescribeConfigs responses (v0-v2), topics in the requested order.

    Fails closed: a resource error (unknown topic, authorization) or a requested topic missing from the
    responses raises. Entry fields 0, 1 and 4 (name, value, is_sensitive) are the same in v0-v2; a sensitive
    value is never printed, and a null value prints as `null`."""
    found = {}
    for response in responses:
        for error_code, error_message, _type, name, entries in response.resources:
            if error_code:
                raise RuntimeError(f"describe configs of {name} failed: error {error_code} {error_message or ''}".rstrip())
            found[name] = sorted(
                f"{name}:{entry[0]}=" + ("[hidden]" if entry[4] else "null" if entry[1] is None else entry[1])
                for entry in entries)
    lines = []
    for topic in topics:
        if not found.get(topic):
            raise RuntimeError(f"no configs returned for topic {topic}")
        lines.extend(found[topic])
    return lines


def placement_lines(topics, descriptions):
    """<topic>:<partition>:leader=..:replicas=..:isr=.. lines from describe_topics results, topics in the requested order.

    Fails closed: a topic error code, a requested topic missing from the results, a topic without partitions or a
    partition error code raises. A partition without a leader prints leader=-1 (the broker's own value)."""
    by_name = {}
    for description in descriptions:
        name = description["topic"]
        if description.get("error_code"):
            raise RuntimeError(f"describe of {name} failed: error {description['error_code']}")
        by_name[name] = description
    lines = []
    for topic in topics:
        partitions = by_name.get(topic, {}).get("partitions") or []
        if not partitions:
            raise RuntimeError(f"no partitions returned for topic {topic}")
        for partition in sorted(partitions, key=lambda item: item["partition"]):
            if partition.get("error_code"):
                raise RuntimeError(f"describe of {topic}:{partition['partition']} failed: error {partition['error_code']}")
            ids = lambda key: ",".join(str(node) for node in partition[key])  # noqa: E731
            lines.append(f"{topic}:{partition['partition']}:leader={partition['leader']}:replicas={ids('replicas')}:isr={ids('isr')}")
    return lines


def topic_placement(topics, out):
    from kafka.admin import KafkaAdminClient  # in the pod's /pylibs

    admin = KafkaAdminClient(**client_options())
    try:
        # Same guard as topic-configs: an all-topic listing never auto-creates, a per-topic metadata request might.
        existing = set(admin.list_topics())
        missing = [t for t in topics if t not in existing]
        if missing:
            raise RuntimeError(f"topic {missing[0]} not found in the cluster metadata")
        for line in placement_lines(topics, admin.describe_topics(list(topics))):
            print(line, file=out)
    finally:
        admin.close()


def topic_configs(topics, out):
    from kafka.admin import ConfigResource, ConfigResourceType, KafkaAdminClient  # in the pod's /pylibs

    admin = KafkaAdminClient(**client_options())
    try:
        # list_topics sends an all-topic metadata request (never auto-creates); DescribeConfigs itself does not
        # create topics either, but a missing topic is reported by name before asking.
        existing = set(admin.list_topics())
        missing = [t for t in topics if t not in existing]
        if missing:
            raise RuntimeError(f"topic {missing[0]} not found in the cluster metadata")
        responses = admin.describe_configs([ConfigResource(ConfigResourceType.TOPIC, t) for t in topics])
        for line in config_lines(topics, responses):
            print(line, file=out)
    finally:
        admin.close()


def client_options():
    spec = importlib.util.spec_from_file_location("clickstream_producer", PRODUCER_SCRIPT)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {PRODUCER_SCRIPT} (not the clickstream-gen pod?)")
    producer = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(producer)
    return {"bootstrap_servers": os.environ["KAFKA_BOOTSTRAP"], "client_id": CLIENT_ID,
            "request_timeout_ms": 30000, **producer.security_options()}


def run(mode, args, out=sys.stdout):
    if mode == "topic-configs":
        topic_configs(args, out)
        return
    if mode == "placement":
        topic_placement(args, out)
        return
    from kafka import KafkaConsumer, TopicPartition  # in the pod's /pylibs; imported only for a live run

    consumer = KafkaConsumer(enable_auto_commit=False, group_id=None, **client_options())
    try:
        # All-topic metadata first: a per-topic metadata request for a missing topic could make a broker with
        # auto.create.topics.enable create it; listing never does.
        existing = consumer.topics()
        if mode == "topics":
            for name in sorted(t for t in existing if t.startswith(args[0])):
                print(name, file=out)
            return
        if mode == "end-offsets":
            for topic in args:
                partitions = consumer.partitions_for_topic(topic) if topic in existing else None
                if not partitions:
                    raise RuntimeError(f"topic {topic} not found in the cluster metadata")
                ends = consumer.end_offsets([TopicPartition(topic, p) for p in partitions])
                for line in offset_lines(topic, ends):
                    print(line, file=out)
            return
        topic, partition, offset, seconds = args
        tp = TopicPartition(topic, partition)
        if topic not in existing or partition not in (consumer.partitions_for_topic(topic) or set()):
            raise RuntimeError(f"{topic}:{partition} not found in the cluster metadata")
        end = consumer.end_offsets([tp])[tp]
        consumer.assign([tp])
        consumer.seek(tp, offset)
        deadline = time.monotonic() + seconds
        while consumer.position(tp) < end:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"{topic}:{partition} not read up to offset {end} within {seconds}s")
            for record in consumer.poll(timeout_ms=1000).get(tp, []):
                print(f"{text(record.key)}\t{text(record.value)}", file=out)
    finally:
        consumer.close()


def watchdog_seconds(mode, args):
    """Hard upper bound for one run: the client's own timeouts do not bound every metadata wait."""
    return WATCHDOG_SECONDS + (args[3] if mode == "consume" else 0)


# Indirection so the unit test can observe the exit without ending the test process.
_exit = os._exit


def arm_watchdog(mode, seconds):
    """Exit the process when <seconds> pass. The handler must not raise: kafka-python catches TimeoutError and
    broad exceptions around SCRAM login, TLS handshake and socket send/receive and then reconnects, and the
    one-shot alarm would never fire again. os._exit cannot be caught; the kernel closes the sockets."""
    def expired(signum, frame):
        sys.stderr.write(f"kafka_probe {mode}: watchdog expired after {seconds}s (Kafka did not answer in time)\n")
        sys.stderr.flush()
        _exit(1)

    signal.signal(signal.SIGALRM, expired)
    signal.alarm(seconds)


def main(argv):
    mode, args = parse(argv)
    arm_watchdog(mode, watchdog_seconds(mode, args))
    try:
        run(mode, args)
    except SystemExit:
        raise
    except Exception as exc:  # one line, the exception type and message only (no client config)
        raise SystemExit(f"kafka_probe {mode}: {type(exc).__name__}: {exc}") from None


if __name__ == "__main__":
    main(sys.argv[1:])
