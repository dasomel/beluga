"""Opt-in live CDC lifecycle check. No live operations occur on import."""
import importlib.util
import json
import signal
import subprocess
import time
import uuid
from pathlib import Path

from live_checks import internal_query, kubectl

# #613: Kafka is read by kafka_probe.py inside clickstream-gen (pure Python, the generator's listener and
# KafkaUser), never by a Kafka CLI exec'd into a broker: each CLI is a second JVM in the broker's 2Gi cgroup.
PROBE = Path(__file__).resolve().parents[1] / 'common' / 'kafka_probe.py'
# Host-side margin over the probe's own watchdog, so a hang reports the probe's reason, not a kubectl timeout.
PROBE_KUBECTL_MARGIN = 15


def _load_probe():
    spec = importlib.util.spec_from_file_location('kafka_probe', PROBE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)  # imports no Kafka client and does nothing at load
    return module


def kafka_probe(*args):
    probe = _load_probe()
    mode, parsed = probe.parse([str(arg) for arg in args])
    timeout = probe.watchdog_seconds(mode, parsed) + PROBE_KUBECTL_MARGIN
    return kubectl('-n', 'streaming', 'exec', '-i', 'deploy/clickstream-gen', '-c', 'producer', '--',
                   'python', '-', *args, input=PROBE.read_text(encoding='utf-8'), timeout=timeout)


def event_matches(line, order_id, marker):
    try:
        key, value = (json.loads(part) for part in line.split('\t', 1))
        key = key.get('payload', key)
        value = value.get('payload', value)
        return (key['order_id'] == order_id and value['op'] == 'c'
                and value['after']['order_id'] == order_id
                and value['after']['status'] == marker)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def wait_for(hop, observe, expected, seconds=240):
    deadline = time.monotonic() + seconds
    last = None
    last_error = None
    while time.monotonic() < deadline:
        try:
            last = observe()
            if last == expected:
                print(f'PASS: {hop}', flush=True)
                return
        except (ValueError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
            # D-PIPE-6: transient observation failures share the propagation window.
            # Cost: delayed failure; escape: bounded deadline with last error retained.
            last_error = str(exc)
        time.sleep(min(5, max(0, deadline - time.monotonic())))
    raise RuntimeError(f'{hop}: timeout after {seconds}s; last={last!r}; last error={last_error}')


def main():
    marker = 'e2e_' + uuid.uuid4().hex[:16]  # VARCHAR(20), distinct from demo statuses.
    inserted = False

    def sql(statement):
        cluster = json.loads(kubectl('-n', 'database', 'get', 'cluster', 'postgres-main', '-o', 'json'))
        return kubectl('-n', 'database', 'exec', cluster['status']['currentPrimary'],
                       '-c', 'postgres', '--', 'psql', '-X', '-v', 'ON_ERROR_STOP=1',
                       '-U', 'postgres', '-d', 'shop', '-Atc', statement).strip()

    def cleanup():
        if inserted:
            # D-PIPE-4: cleanup by unique marker even when INSERT's reply is lost.
            # Cost: retained CDC delete event; escape: operator removes logged marker if DB unavailable.
            try:
                sql(f"DELETE FROM public.orders WHERE status = '{marker}'")
                print(f'PASS: source cleanup marker={marker}', flush=True)
            except (OSError, subprocess.SubprocessError) as exc:
                raise RuntimeError(f'cleanup failed; remove source marker={marker}') from exc

    def interrupted(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGINT, interrupted)
    print(f'marker={marker}', flush=True)
    hop = 'Kafka authorization preflight'
    try:
        kafka_config = json.loads(kubectl('-n', 'streaming', 'get', 'kafka', 'beluga-kafka', '-o', 'json'))['spec']['kafka']
        # The probe reads as the clickstream-gen KafkaUser; with cluster authorization its ACLs grant only Write
        # and Describe on events.clickstream, so reading cdc.shop.public.orders would fail later, less clearly.
        if kafka_config.get('authorization'):
            raise RuntimeError('requires a Kafka cluster without authorization (the clickstream-gen probe user '
                               'cannot consume any topic under ACLs); check strimzi.aclAuthorizer and '
                               'strimzi.oauthListener')
        print(f'PASS: {hop}', flush=True)
        hop = 'Debezium connector/task'
        status = json.loads(kubectl('-n', 'streaming', 'exec', 'deploy/debezium-connect', '--',
                                    'curl', '-fsS', '--max-time', '20',
                                    'http://localhost:8083/connectors/shop-cdc/status'))
        if (status['connector']['state'] != 'RUNNING' or not status['tasks']
                or any(task['state'] != 'RUNNING' for task in status['tasks'])):
            raise RuntimeError('connector/tasks not RUNNING')
        print(f'PASS: {hop}', flush=True)

        hop = 'Kafka starting offsets'
        offsets = kafka_probe('end-offsets', 'cdc.shop.public.orders')
        partitions = []
        for line in offsets.splitlines():
            topic, partition, offset = line.split(':')
            if topic != 'cdc.shop.public.orders' or not partition.isdecimal() or not offset.isdecimal():
                raise ValueError('invalid Kafka offset response')
            partitions.append((partition, offset))
        if not partitions:
            raise ValueError('no Kafka partitions')
        hop = 'Postgres INSERT'
        # D-PIPE-7: resolve seed Alice by email so concurrent dbt sees a valid FK.
        # Cost: requires seed data; escape: restore the shop seed before this test.
        customer_id = int(sql(
            "SELECT customer_id FROM public.customers WHERE email='alice@beluga.local'"))
        # Register cleanup before sending INSERT, including uncertain exec outcomes.
        inserted = True
        result = sql(f"INSERT INTO public.orders (customer_id, total_amount, status) VALUES ({customer_id}, 12.34, '{marker}') "
                     "RETURNING order_id")
        order_id = int(result.splitlines()[0])
        print(f'PASS: {hop} order_id={order_id}', flush=True)
        hop = 'Postgres -> Debezium -> Kafka keyed INSERT'

        def event_seen():
            for partition, offset in partitions:
                # D-PIPE-5: explicit pre-insert offsets avoid consumer startup races and
                # historical false positives. Cost: bounded replay; escape: isolated demo topic.
                # The probe reads from the pre-insert offset up to the partition's current end and fails
                # (a retried observation error) if it cannot reach that end within 30s.
                out = kafka_probe('consume', 'cdc.shop.public.orders', partition, offset, '30')
                if any(event_matches(line, order_id, marker) for line in out.splitlines()):
                    return True
            return False

        wait_for(hop, event_seen, True, seconds=90)
        statement = ("SELECT status, CAST(total_amount AS varchar) FROM iceberg.lake.orders "
                     f'WHERE order_id = {order_id}')
        hop = 'Kafka -> Flink -> Iceberg INSERT'
        wait_for(hop, lambda: internal_query(statement, timeout=30), [[marker, '12.34']])
        hop = 'Postgres UPDATE'
        if sql(f"UPDATE public.orders SET total_amount=56.78, updated_at=NOW() "
               f"WHERE order_id={order_id} AND status='{marker}'") != 'UPDATE 1':
            raise RuntimeError('expected UPDATE 1')
        hop = 'CDC -> Iceberg UPDATE (one PK row)'
        wait_for(hop, lambda: internal_query(statement, timeout=30), [[marker, '56.78']])
        hop = 'Postgres DELETE'
        if sql(f"DELETE FROM public.orders WHERE order_id={order_id} AND status='{marker}'") != 'DELETE 1':
            raise RuntimeError('expected DELETE 1')
        hop = 'CDC -> Iceberg DELETE'
        wait_for(hop, lambda: internal_query(statement, timeout=30), [])
    except Exception as exc:
        raise RuntimeError(f'FAIL hop={hop}: {exc}') from exc
    finally:
        cleanup()


if __name__ == '__main__':
    main()
