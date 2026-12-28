#!/usr/bin/env bash
# LIVE ONLY, read-only: Ready status, port-forward, HTTP queries; no test alerts/writes.
# D-ALERT-34: where the portal receiver is enabled, also checks routing, webhook delivery counters and Manager intake.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=/dev/null
source "${SCRIPT_DIR}/../scripts/common/logging.sh"
# D-ALERT-11: isolate repo/caller kubeconfig as test 29 does. Cost: temp file;
# escape hatch: regenerate repo config. Never use the shared current-context.
CHECK_DIR="$(mktemp -d)"
trap 'rm -rf "${CHECK_DIR}"' EXIT
chmod 700 "${CHECK_DIR}"
kubectl --kubeconfig "${KUBECONFIG:-${SCRIPT_DIR}/../.kube/config}" config view --minify --flatten > "${CHECK_DIR}/kubeconfig"
export KUBECONFIG="${CHECK_DIR}/kubeconfig"
log_info "[TEST 31] LIVE alerting readiness, scrape coverage, Watchdog and evaluation..."
RULES_DIR="${SCRIPT_DIR}/../gitops/charts/beluga-platform/files/observability/rules" python3 - <<'PY'
import contextlib
import datetime
import json
import math
import os
import pathlib
import re
import subprocess
import tempfile
import time
import urllib.parse
import urllib.request


def kubectl(*args):
    return json.loads(subprocess.check_output(
        ['kubectl', '--request-timeout=30s', *args], text=True, timeout=60))


def require(ok, message):
    if not ok:
        raise ValueError(message)


def declared_rules(directory):
    """Rule group names and the number of rules declared in the chart (PyYAML is not on every host)."""
    text = '\n'.join(p.read_text(encoding='utf-8') for p in sorted(pathlib.Path(directory).glob('*.yml')))
    groups = set(re.findall(r'^ *- name: *(\S+)', text, re.M))
    count = len(re.findall(r'^ *- (?:alert|record):', text, re.M))
    require(groups and count, f'no alerting rules found in {directory}')
    return groups, count


@contextlib.contextmanager
def forward(service, port):
    # D-ALERT-12: ephemeral local ports avoid concurrent workers' collisions.
    # Cost: three short-lived forwards; escape hatch: query from an existing authorized pod.
    with tempfile.TemporaryFile(mode='w+') as log:
        proc = subprocess.Popen(['kubectl', '-n', 'platform-system', 'port-forward',
                                 '--address=127.0.0.1', f'svc/{service}', f':{port}'],
                                stdout=log, stderr=log, text=True)
        try:
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                log.seek(0)
                match = re.search(r'Forwarding from 127\.0\.0\.1:(\d+)', log.read())
                if match:
                    yield f'http://127.0.0.1:{match[1]}'
                    return
                require(proc.poll() is None, f'{service}: port-forward exited')
                time.sleep(0.2)
            raise ValueError(f'{service}: port-forward timeout')
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=5)


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=20) as response:
        return json.load(response)


def query(base, expr, hint=''):
    # VM query API is unprotected by design (observability.yaml); admin auth-key is
    # needed only for management endpoints. Never fetch/print that Secret here.
    result = get(base, '/api/v1/query?' + urllib.parse.urlencode({'query': expr}))
    require(result.get('status') == 'success', 'VM query failed')
    values = result['data']['result']
    require(bool(values), 'VM query returned no series: ' + expr + '; ' + hint)
    require(all(math.isfinite(float(v['value'][1])) for v in values), 'non-finite sample')
    return values


def check():
    for app in ('victoria-metrics', 'vmalert', 'alertmanager'):
        pods = kubectl('-n', 'platform-system', 'get', 'pods', '-l', f'app={app}', '-o', 'json')['items']
        require(bool(pods), f'{app}: no pods')
        for pod in pods:
            conditions = pod.get('status', {}).get('conditions', [])
            require(not pod['metadata'].get('deletionTimestamp') and
                    any(c['type'] == 'Ready' and c['status'] == 'True' for c in conditions),
                    f'{app}: pod not Ready')
        print(f'PASS Ready: {app} ({len(pods)} pods)')
    nodes = {n['metadata']['name'] for n in kubectl('get', 'nodes', '-o', 'json')['items']}
    require(bool(nodes), 'no nodes')
    with forward('victoria-metrics', 8428) as vm, forward('vmalert', 8880) as va, forward('alertmanager', 9093) as am:
        kubelet_hint = 'check CiliumNetworkPolicy/victoria-metrics-entity-egress, API discovery, kubelet TLS/RBAC'
        healthy = query(vm, 'up{job=~"kubelet.*"} == 1', kubelet_hint)
        for job in ('kubelet', 'kubelet-cadvisor', 'kubelet-resource'):
            values = query(vm, f'up{{job="{job}"}}', kubelet_hint)
            require({v['metric'].get('node') for v in values} == nodes,
                    f'{job}: node discovery gap; {kubelet_hint}')
            require(all(float(v['value'][1]) == 1 for v in values) and
                    {v['metric'].get('node') for v in healthy if v['metric'].get('job') == job} == nodes,
                    f'{job}: scrape down; {kubelet_hint}')
            print(f'PASS up==1: {job} ({len(values)} targets)')
        cnpg_hint = 'check CiliumNetworkPolicy/victoria-metrics-entity-egress (API SD) and manager-db-ingress (VM TCP 9187)'
        values = query(vm, 'up{job="cnpg"}', cnpg_hint)
        healthy = query(vm, 'up{job="cnpg"} == 1', cnpg_hint)
        require(all(float(v['value'][1]) == 1 for v in values), f'cnpg scrape down; {cnpg_hint}')
        require({v['metric'].get('cluster') for v in values} == {'postgres-main', 'manager-db'},
                f'CNPG cluster gap; {cnpg_hint}')
        for ns, cluster in (('database', 'postgres-main'), ('platform-system', 'manager-db')):
            expected = {p['metadata']['name'] for p in kubectl('-n', ns, 'get', 'pods', '-l',
                        f'cnpg.io/cluster={cluster}', '-o', 'json')['items'] if not p['metadata'].get('deletionTimestamp')}
            require(expected and expected == {v['metric'].get('pod') for v in healthy
                                              if v['metric'].get('namespace') == ns and
                                              v['metric'].get('cluster') == cluster},
                    f'{ns}/{cluster}: expected every CNPG pod up == 1; {cnpg_hint}')
            print(f'PASS up==1: cnpg {ns}/{cluster} ({len(expected)} targets)')
        flink_hint = 'check Service/flink-cluster-metrics, victoria-metrics-egress and flink-cluster-ingress (TCP 9249)'
        flink_values = query(vm, 'up{job="flink"}', flink_hint)
        require(len(flink_values) == 1 and float(flink_values[0]['value'][1]) == 1,
                f'flink scrape down; {flink_hint}')
        print('PASS up==1: flink (1 target)')
        # D-ALERT-33: the backup copy follower is scraped only where beluga-data runs it.
        # By name, not by label: the chart labels only the pod template, so a label selector on the
        # Deployment found nothing and the check was skipped on a cluster that runs the follower.
        follower = kubectl('-n', 'storage', 'get', 'deployments', '--field-selector',
                           'metadata.name=seaweedfs-backup-sync', '-o', 'json')['items']
        sync_hint = ('check Service/seaweedfs-backup-sync-metrics, victoria-metrics-egress, '
                     'seaweedfs-backup-sync-metrics-ingress and observability.seaweedfsBackupSync')
        if follower:
            # One target per filer.sync container (one per followed path), labelled backup_path.
            paths = {next(a.split('=', 1)[1] for a in c['command'] if a.startswith('-a.path='))
                     for c in follower[0]['spec']['template']['spec']['containers']}
            sync_values = query(vm, 'up{job="seaweedfs-backup-sync"}', sync_hint)
            seen = sorted(v['metric'].get('backup_path', '') for v in sync_values)
            require(set(seen) == paths and len(seen) == len(paths),
                    f'seaweedfs-backup-sync targets {seen} != followed paths {sorted(paths)}; {sync_hint}')
            require(all(float(v['value'][1]) == 1 for v in sync_values), f'seaweedfs-backup-sync scrape down; {sync_hint}')
            lag = query(vm, 'time() - max by (backup_path) (SeaweedFS_filerSync_sync_offset{job="seaweedfs-backup-sync"}) / 1e9',
                        'a follower container has not reported an offset yet (initial replay?)')
            lags = {v['metric'].get('backup_path'): float(v['value'][1]) for v in lag}
            require(set(lags) == paths, f'no sync offset for {sorted(paths - set(lags))}')
            require(all(x < 900 for x in lags.values()), f'backup copy follower behind: {lags}')
            print(f'PASS up==1: seaweedfs-backup-sync ({len(paths)} targets); copy lag per path '
                  + ', '.join(f'{k} {v:.0f}s' for k, v in sorted(lags.items())))
        else:
            print('SKIP seaweedfs-backup-sync: follower not deployed (seaweedfs.backupCopy.enabled=false)')
        # D-ALERT-17: explicit selectors keep the live test stdlib-only; the static
        # checker enforces coverage of every rule selector. Cost: maintained list;
        # escape: load rule YAML here if a runtime YAML dependency is accepted.
        required_series = (
            'node_memory_working_set_bytes{job="kubelet-resource"}',
            'machine_memory_bytes{job="kubelet-cadvisor"}',
            'container_start_time_seconds{job="kubelet-resource",pod=~"(apisix|apisix-ingress-controller|manager-domain-api|manager-web|vmalert|alertmanager|victoria-logs|grafana|keycloak|opa|openfga|openldap|debezium-connect|lakekeeper|trino-coordinator|trino-worker|opensearch|openmetadata|airflow-webserver|superset|clickstream-gen|shop-gen|seaweedfs-backup-sync)-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+|(victoria-metrics|seaweedfs|seaweedfs-backup-copy|beluga-kafka-mixed)-[0-9]+"}',
            'container_fs_usage_bytes{job="kubelet-cadvisor",id="/",device=~"/dev/.+",device!="/dev/shm"}',
            'container_fs_limit_bytes{job="kubelet-cadvisor",id="/",device=~"/dev/.+",device!="/dev/shm"}',
            'kubelet_volume_stats_used_bytes{job="kubelet"}',
            'kubelet_volume_stats_available_bytes{job="kubelet"}',
            'kubelet_volume_stats_capacity_bytes{job="kubelet"}',
            'cnpg_pg_replication_slots_pg_wal_lsn_diff{job="cnpg"}',
            'cnpg_pg_replication_slots_active{job="cnpg"}',
            'cnpg_collector_pg_wal{job="cnpg",value="size"}',
            'cnpg_collector_pg_wal_archive_status{job="cnpg",value="ready"}',
            'flink_jobmanager_numRunningJobs{job="flink"}',
            'flink_jobmanager_Status_JVM_CPU_Time{job="flink"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="flink-main-container"}',
            'flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink"}',
            'flink_jobmanager_job_numberOfFailedCheckpoints{job="flink"}',
            'flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="beluga_cdc_orders"}',
            'flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="beluga_cdc_customers"}',
            'flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="beluga_events_sessionization"}',
            # D-ALERT-35 (#47): the internal CA Certificate always exists, so these are never empty.
            'certmanager_certificate_ready_status{job="cert-manager",condition="True"}',
            'certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"}',
            'certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"}',
            # #47: the start-before-issuance alerts stay silent without these; the CA and leaf consumers not
            # already listed for D-ALERT-38 below.
            'certmanager_certificate_not_before_timestamp_seconds{job="cert-manager",namespace="cert-manager",name="beluga-internal-ca"}',
            'certmanager_certificate_not_before_timestamp_seconds{job="cert-manager",namespace="iam",name="openldap-tls"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="platform-system",container="grafana",pod=~"grafana-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            # D-ALERT-36 (#14): one info series per ArgoCD Application; no Application name is required.
            'argocd_app_info{job="argocd-application-controller"}',
            # ADR-0016: the central log store; LogIngestionStopped is silent without the ingest counter.
            'vl_rows_ingested_total{job="victoria-logs",type="jsonline"}',
            'vl_data_size_bytes{job="victoria-logs"}',
            'vl_storage_is_read_only{job="victoria-logs"}',
            # LogSourceStopped: per-source kept records; the counters exist from collector start, at 0.
            'fluentbit_filter_records_total{job="log-collector",name="apisix-kept"}',
            'fluentbit_filter_records_total{job="log-collector",name=~"(opa|lakekeeper|keycloak)-kept"}',
            # KeycloakLoginFailures (#49): the failure counter is 0 until a failed login; uptime gates replay.
            'fluentbit_filter_records_total{job="log-collector",name="keycloak-login-error"}',
            'fluentbit_uptime{job="log-collector"}',
            # D-ALERT-37 (#5): exported by every CNPG instance with the plugin; a failed timestamp of 0 means never.
            'cnpg_collector_up{job="cnpg"}',
            'cnpg_collector_up{job="cnpg",namespace="database",cluster="postgres-main"}',
            'cnpg_collector_up{job="cnpg",namespace="platform-system",cluster="manager-db"}',
            'barman_cloud_cloudnative_pg_io_last_available_backup_timestamp{job="cnpg"}',
            'barman_cloud_cloudnative_pg_io_last_available_backup_timestamp{job="cnpg",namespace="database",cluster="postgres-main"}',
            'barman_cloud_cloudnative_pg_io_last_available_backup_timestamp{job="cnpg",namespace="platform-system",cluster="manager-db"}',
            'barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp{job="cnpg"}',
            'barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp{job="cnpg",namespace="database",cluster="postgres-main"}',
            'barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp{job="cnpg",namespace="platform-system",cluster="manager-db"}',
            # D-ALERT-38 (#14): every core service and the brokers must be running on a healthy cluster.
            'container_start_time_seconds{job="kubelet-resource",namespace="platform-system",container="apisix",pod=~"apisix-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="platform-system",container="ingress-controller",pod=~"apisix-ingress-controller-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="platform-system",container="domain-api",pod=~"manager-domain-api-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="platform-system",container="web",pod=~"manager-web-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="iam",container="keycloak",pod=~"keycloak-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="iam",container="openldap",pod=~"openldap-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="iam",container="opa",pod=~"opa-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="iam",container="openfga",pod=~"openfga-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="lakehouse",container="lakekeeper",pod=~"lakekeeper-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="storage",container="master-volume-s3",pod=~"seaweedfs-[0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="orchestration",container="airflow",pod=~"airflow-webserver-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="analytics",container="trino",pod=~"trino-coordinator-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="analytics",container="superset",pod=~"superset-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="connect",pod=~"debezium-connect-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            'container_start_time_seconds{job="kubelet-resource",namespace="streaming",container="kafka",pod=~"beluga-kafka-mixed-[0-9]+"}',
            # D-ALERT-39 (#47): pushed hourly by CronJob cnpg-cert-expiry (queried with last_over_time).
            'beluga_cnpg_certificate_not_after_timestamp_seconds{job="cnpg-cert-expiry"}',
            'beluga_cnpg_certificate_not_after_timestamp_seconds{job="cnpg-cert-expiry",namespace="database",cluster="postgres-main"}',
            'beluga_cnpg_certificate_not_after_timestamp_seconds{job="cnpg-cert-expiry",namespace="platform-system",cluster="manager-db"}',
            'strimzi_certificate_expiration_timestamp_ms{job="strimzi-operator",cluster="beluga-kafka",type=~"cluster-ca|client-ca"}',
            'strimzi_certificate_expiration_timestamp_ms{job="strimzi-operator",cluster="beluga-kafka",type="cluster-ca"}',
            'strimzi_certificate_expiration_timestamp_ms{job="strimzi-operator",cluster="beluga-kafka",type="client-ca"}',
        )
        # D-ALERT-31: inputs with no samples until the event occurs. Listed for the static
        # selector contract only; presence cannot be required on a healthy cluster.
        event_series = (
            'kubelet_evictions{job="kubelet"}',
            # ADR-0016: a retry counter may have no sample until a delivery fails.
            'fluentbit_output_retries_total{job="log-collector"}',
            # #47: rendered only with openmetadata.enabled; the static checker matches it to the full profile.
            'container_start_time_seconds{job="kubelet-resource",namespace="governance",container="openmetadata",pod=~"openmetadata-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+"}',
            # D-ALERT-36: present only while an Application is not Synced or is Degraded/Missing/Unknown.
            'argocd_app_info{job="argocd-application-controller",sync_status!="Synced"}',
            'argocd_app_info{job="argocd-application-controller",health_status=~"Degraded|Missing|Unknown"}',
        )
        # D-ALERT-33: present only where the backup copy follower runs; checked above.
        backup_copy_series = (
            'SeaweedFS_filerSync_sync_offset{job="seaweedfs-backup-sync"}',
        )
        for expr in required_series:
            if expr.startswith('beluga_cnpg_'):
                # D-ALERT-39: an hourly push is invisible to a plain instant query. Before the first run of a
                # new CronJob (no success yet, younger than 75 minutes) there is nothing to require.
                pushed = get(vm, '/api/v1/query?' + urllib.parse.urlencode(
                    {'query': f'last_over_time({expr}[3h])'}))['data']['result']
                if not pushed:
                    job = kubectl('-n', 'platform-system', 'get', 'cronjob', 'cnpg-cert-expiry', '-o', 'json')
                    age = datetime.datetime.now(datetime.timezone.utc) - datetime.datetime.fromisoformat(
                        job['metadata']['creationTimestamp'].replace('Z', '+00:00'))
                    require(not job.get('status', {}).get('lastSuccessfulTime') and age.total_seconds() < 4500,
                            f'no pushed series for {expr}: check the Jobs of CronJob platform-system/cnpg-cert-expiry')
                    print(f'SKIP {expr}: CronJob cnpg-cert-expiry has not had its first run yet')
                continue
            if expr.startswith('cnpg_pg_replication_slots_'):
                # Rules select all exported slots; manager-db has none.
                expr = expr[:-1] + ',cluster="postgres-main",slot_name="beluga_shop_slot"}'
            samples = query(vm, expr + (' > 1073741824' if expr.startswith('container_fs_limit_bytes')
                                        else ' > 0' if expr.startswith('kubelet_volume_stats_capacity_bytes')
                                        else ''))
            if expr.startswith('container_fs_'):
                require({v['metric'].get('node') for v in samples} == nodes,
                        'selected filesystem metric missing on a node (limit must exceed 1 GiB)')
                if expr.startswith('container_fs_limit_bytes'):
                    for node in sorted(nodes):
                        devices = sorted({v['metric']['device'] for v in samples if v['metric']['node'] == node})
                        print(f'PASS selected filesystems >1 GiB: {node}: {devices}')
            elif expr.startswith(('node_memory_working_set_bytes', 'machine_memory_bytes')):
                require({v['metric'].get('node') for v in samples} == nodes and
                        all(float(v['value'][1]) > 0 for v in samples),
                        'positive memory input missing on a node: ' + expr)
            elif expr.startswith(('cnpg_collector_', 'barman_cloud_')) and 'cluster=' not in expr:
                require({v['metric'].get('cluster') for v in samples} == {'postgres-main', 'manager-db'},
                        'metric missing on a CNPG cluster: ' + expr)
            elif expr.startswith('certmanager_certificate_ready_status'):
                # Every live Certificate must be visible to CertificateNotReady. The timestamp series exist
                # for every Certificate too, with value 0 until it is issued (the rules ignore 0 samples).
                certs = {(c['metadata']['namespace'], c['metadata']['name'])
                         for c in kubectl('get', 'certificates.cert-manager.io', '-A', '-o', 'json')['items']}
                seen = {(v['metric'].get('namespace'), v['metric'].get('name')) for v in samples}
                require(certs <= seen, f'{expr}: no series for Certificates {sorted(certs - seen)}')
            elif expr.startswith('argocd_app_info'):
                # Every live Application, whatever its name, must be visible to the D-ALERT-36 rules.
                apps = {(a['metadata']['namespace'], a['metadata']['name'])
                        for a in kubectl('get', 'applications.argoproj.io', '-A', '-o', 'json')['items']}
                seen = {(v['metric'].get('namespace'), v['metric'].get('name')) for v in samples}
                require(apps and apps <= seen, f'{expr}: no series for Applications {sorted(apps - seen)}')
        print('PASS all rule input series; host filesystem on every node; slot on postgres-main; every Certificate; '
              'every ArgoCD Application')
        groups = get(va, '/api/v1/rules')['data']['groups']
        declared, count = declared_rules(os.environ['RULES_DIR'])
        loaded = {g['name'] for g in groups}
        require(loaded == declared, f'rule groups differ: not loaded {sorted(declared - loaded)}, not in the chart {sorted(loaded - declared)}')
        rules = [r for g in groups for r in g['rules']]
        require(len(rules) == count, f'{len(rules)} rules loaded, the chart declares {count}')
        for rule in rules:
            require(rule.get('health') == 'ok' and not rule.get('lastError'), 'rule evaluation error')
            # BEGIN ALERT_TIMESTAMP
            # D-ALERT-20: Python 3.10 needs exactly six fractional digits and a UTC offset.
            # Cost: discard sub-microsecond precision; escape: upgrade the runtime.
            evaluated = datetime.datetime.fromisoformat(re.sub(
                r'\.(\d+)', lambda m: '.' + (m[1] + '000000')[:6],
                rule['lastEvaluation']).replace('Z', '+00:00'))
            # END ALERT_TIMESTAMP
            age = (datetime.datetime.now(datetime.timezone.utc) - evaluated).total_seconds()
            require(0 <= age < 180, 'rule evaluation stale/uninitialized')
        firing = get(va, '/api/v1/alerts')['data']['alerts']
        require(any(a['labels'].get('alertname') == 'Watchdog' and a.get('state') == 'firing'
                    for a in firing), 'Watchdog not firing in vmalert (wait at least 1m after startup)')
        received = get(am, '/api/v2/alerts')
        require(any(a['labels'].get('alertname') == 'Watchdog' and a['status']['state'] in
                    ('active', 'suppressed') for a in received), 'Watchdog absent from Alertmanager')
        print(f'PASS {len(groups)} groups/{len(rules)} healthy evaluated rules; Watchdog firing and delivered to Alertmanager')
        check_portal(am)


def check_portal(am):
    # D-ALERT-34: only where the chart enabled the portal receiver (the ConfigMap is the rendered truth).
    config = kubectl('-n', 'platform-system', 'get', 'configmap', 'alertmanager-config', '-o', 'json')['data']['alertmanager.yml']
    if 'name: manager-portal' not in config:
        print('SKIP portal receiver: observability.alertmanager.portal.enabled=false')
        return
    hint = ('check Secret alertmanager-portal-receiver (01-argocd-bootstrap.sh --alert-receiver-secrets-only), '
            'alertmanager-egress, manager-alert-intake-ingress and the Manager image pin')
    routed = get(am, '/api/v2/alerts?' + urllib.parse.urlencode({'receiver': 'manager-portal', 'filter': 'alertname="Watchdog"'}))
    require(any(a['status']['state'] == 'active' for a in routed), 'Watchdog not routed to manager-portal; ' + hint)
    # Read-only delivery proof without the token: Alertmanager counts every webhook attempt and every failure by
    # reason; more attempts than failures means at least one 2xx from the Manager since Alertmanager started. v0.34.2
    # had no receiver label on these counters (v0.35.1 since #757: not re-measured yet; the sum below holds either way),
    # so this assumes the portal is the only webhook receiver (the D-ALERT-32
    # receiver block, when it is a webhook, is counted too; the Manager-side check below is portal-only).
    with urllib.request.urlopen(am + '/metrics', timeout=20) as response:
        metrics = response.read().decode()
    def total(name):
        return sum(float(line.rsplit(' ', 1)[1]) for line in metrics.splitlines()
                   if line.startswith(name + '{') and 'integration="webhook"' in line)
    attempts, failures = total('alertmanager_notifications_total'), total('alertmanager_notifications_failed_total')
    require(attempts > failures, f'no successful webhook delivery yet ({attempts:.0f} attempts, {failures:.0f} failed); '
            'after an Alertmanager restart this can take up to about 15 min (notification log on its PVC: no Watchdog '
            'repeat within repeat_interval 10m of the last one, flushes every group_interval 5m); ' + hint)
    with forward('manager-domain-api', 8787) as manager:
        health = get(manager, '/api/v1/health')
    require(health.get('components', {}).get('alertIntake') == 'configured',
            'Manager reports alertIntake != configured (ALERT_INTAKE_TOKEN_FILE unset or no manager-db store); ' + hint)
    age_sql = ("SELECT COALESCE(EXTRACT(EPOCH FROM (now() - last_received_at))::bigint, -1) "
               "FROM alert_heartbeat WHERE alertname = 'Watchdog'")
    # The primary moves on failover, and the database name comes from the Cluster, so look both up.
    primaries = [p['metadata']['name'] for p in kubectl('-n', 'platform-system', 'get', 'pods', '-l',
                 'cnpg.io/cluster=manager-db,cnpg.io/instanceRole=primary', '-o', 'json')['items']
                 if not p['metadata'].get('deletionTimestamp')]
    require(len(primaries) == 1, f'expected one manager-db primary pod, found {primaries}; ' + hint)
    database = kubectl('-n', 'platform-system', 'get', 'clusters.postgresql.cnpg.io', 'manager-db', '-o', 'json')[
        'spec'].get('bootstrap', {}).get('initdb', {}).get('database', 'manager')
    age = subprocess.check_output([
        'kubectl', '-n', 'platform-system', 'exec', primaries[0], '-c', 'postgres', '--',
        'psql', '-d', database, '-AtXc', age_sql,
    ], text=True, timeout=60).strip()
    # Watchdog is re-sent on a group_interval tick after repeat_interval, so about every 15 min (10m + 5m); use the
    # Manager's own stale bound (HEARTBEAT_STALE_AFTER_SECONDS, 30 min) so a healthy cluster never fails here.
    require(age.isdigit() and int(age) <= 1800,
            f'Manager Watchdog heartbeat is missing or older than 30 minutes (age={age or "missing"} seconds); ' + hint)
    print(f'PASS portal receiver: Watchdog routed to manager-portal; {attempts - failures:.0f} of {attempts:.0f} webhook '
          f'deliveries accepted since Alertmanager start; Manager intake configured; Watchdog heartbeat {int(age)}s old')


try:
    check()
except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
    # No response bodies/Secret values in diagnostics.
    raise SystemExit(f'FAIL alerting pipeline: {type(exc).__name__}: {exc}') from None
PY
