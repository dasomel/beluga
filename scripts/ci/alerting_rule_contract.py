"""Offline mounted-rule, runtime endpoint and live-input coverage contracts."""
from __future__ import annotations

import ast
import copy
import fnmatch
import re
import sys
from pathlib import Path, PurePosixPath

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from ca_consumers import (CA_CONFIGMAP, CA_CONSUMERS, CA_INIT_READERS, LEAF_CONSUMERS,  # noqa: E402
                          LEAF_EXEMPT, OPTIONAL_CA_CONSUMERS, start_selector)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def live_selectors(root):
    script = (root / 'tests/31-alerting-pipeline.sh').read_text().split("<<'PY'\n", 1)[1].rsplit('\nPY', 1)[0]
    tree = ast.parse(script)
    # D-ALERT-31: `event_series` lists rule inputs that legitimately have no samples until the
    # event happens (kubelet_evictions); test 31 cannot require them to be present.
    def named(name):
        return set(next(ast.literal_eval(n.value) for n in ast.walk(tree)
                        if isinstance(n, ast.Assign) and any(
                            isinstance(t, ast.Name) and t.id == name for t in n.targets)))
    return named('required_series') | named('event_series') | named('backup_copy_series')


def validate_rule_inputs(data, selectors, jobs):
    # D-ALERT-17: compare full selectors, including labels, so presence checks
    # cannot silently drift. Cost: bounded PromQL syntax; escape: a real parser.
    for content in data.values():
        for selector in re.findall(r'\b[A-Za-z_:][A-Za-z0-9_:]*\{[^{}]*\}', content):
            require(selector in selectors or selector.startswith('up{'),
                    f'live metric presence check missing: {selector}')
    root_usage = 'container_fs_usage_bytes{job="kubelet-cadvisor",id="/",device=~"/dev/.+",device!="/dev/shm"}'
    root_limit = 'container_fs_limit_bytes{job="kubelet-cadvisor",id="/",device=~"/dev/.+",device!="/dev/shm"}'
    rules = yaml.safe_load(data['storage.yml'])['groups'][0]['rules']
    for rule in rules:
        if rule['alert'] == 'NodeRootFilesystemLow':
            require(rule['expr'] == f'min by (node, device) (100 * (1 - {root_usage} / ({root_limit} > 1073741824))) < '
                    + ('20' if rule['labels']['severity'] == 'warning' else '12'), 'node/device filesystem selector or capacity filter drift')
        if rule['alert'] == 'NodeRootFilesystemMetricAbsent':
            require(rule['expr'] == f'absent({root_usage}) or absent({root_limit})' and
                    rule['for'] == '15m' and rule['labels']['severity'] == 'warning', 'root absence drift')
        if rule['alert'] == 'KubeletPodEvictions':
            require(rule['expr'] == '(kubelet_evictions{job="kubelet"} - (kubelet_evictions{job="kubelet"} offset 30m or kubelet_evictions{job="kubelet"} * 0)) > 0' and
                    rule['for'] == '0m' and rule['labels']['severity'] == 'warning', 'kubelet eviction rule drift')
        if rule['alert'] == 'BackupCopySyncStalled':
            # D-ALERT-33: per backup_path, lag over 15 min, or scraped without any offset; exact text, window, severity.
            require(rule['expr'] == '(time() - max by (backup_path) (SeaweedFS_filerSync_sync_offset{job="seaweedfs-backup-sync"}) / 1e9 > 900) or on(backup_path) (up{job="seaweedfs-backup-sync"} == 1 unless on(backup_path) SeaweedFS_filerSync_sync_offset{job="seaweedfs-backup-sync"})' and
                    rule['for'] == '10m' and rule['labels']['severity'] == 'warning', 'backup copy sync rule drift')
    validate_log_rules(data)
    validate_certificate_rules(data)
    validate_cnpg_rules(data, jobs)
    validate_service_rules(data)
    require(jobs['kubelet']['metric_relabel_configs'] == [
        {'source_labels': ['__name__'], 'action': 'keep',
         'regex': 'kubelet_volume_stats_(used|capacity|available)_bytes|kubelet_evictions'},
    ], 'kubelet volume/eviction keep filter drift')
    filters = jobs['kubelet-cadvisor']['metric_relabel_configs']
    require(filters == [
        {'source_labels': ['__name__'], 'action': 'keep', 'regex': 'container_fs_(usage|limit)_bytes|machine_memory_bytes'},
        {'source_labels': ['__name__', 'id'], 'action': 'keep',
         'regex': 'machine_memory_bytes;|container_fs_(usage|limit)_bytes;/'},
        {'source_labels': ['__name__', 'device'], 'action': 'keep',
         'regex': 'machine_memory_bytes;|container_fs_(usage|limit)_bytes;/dev/.+'},
        {'source_labels': ['device'], 'action': 'drop', 'regex': '/dev/shm'},
    ], 'cAdvisor block-device keep filter drift')
    require(jobs['kubelet-resource']['metric_relabel_configs'] == [
        {'source_labels': ['__name__'], 'action': 'keep',
         'regex': '(node|pod)_(cpu|memory)_.*|container_start_time_seconds'},
    ], 'kubelet-resource container_start_time_seconds keep filter drift')
    entries = yaml.safe_load(data['pipeline.yml'])['groups'][0]['rules']
    require({r['labels']['severity'] for r in entries if r['alert'] == 'NodeMemoryLow'} ==
            {'warning', 'critical'}, 'memory severity tiers missing')
    for rule in entries:
        if rule['alert'] == 'NodeMemoryLow':
            severity = rule['labels']['severity']
            require(rule['expr'] == '100 * (1 - max by (node) (node_memory_working_set_bytes{job="kubelet-resource"}) / (max by (node) (machine_memory_bytes{job="kubelet-cadvisor"}) > 0)) < ' +
                    ('15' if severity == 'warning' else '10') and
                    rule['for'] == ('5m' if severity == 'warning' else '2m'), 'memory headroom drift')
    pipeline_rules = {r['alert']: r for r in entries}
    missing = pipeline_rules.get('NodeMemoryMetricsMissing', {})
    require(missing.get('expr') ==
            'absent(node_memory_working_set_bytes{job="kubelet-resource"}) or absent(machine_memory_bytes{job="kubelet-cadvisor"})' and
            missing.get('for') == '15m' and missing.get('labels', {}).get('severity') == 'warning',
            'memory input absence rule missing or drifted')
    restart = pipeline_rules['ContainerRestartingFrequently']
    require(restart['expr'] == 'changes(container_start_time_seconds{job="kubelet-resource",pod=~"(apisix|apisix-ingress-controller|manager-domain-api|manager-web|vmalert|alertmanager|victoria-logs|grafana|keycloak|opa|openfga|openldap|debezium-connect|lakekeeper|trino-coordinator|trino-worker|opensearch|openmetadata|airflow-webserver|superset|clickstream-gen|shop-gen|seaweedfs-backup-sync)-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+|(victoria-metrics|seaweedfs|seaweedfs-backup-copy|beluga-kafka-mixed)-[0-9]+"}[30m]) >= 3' and
            restart['for'] == '5m' and restart['labels']['severity'] == 'warning', 'container restart drift')
    require(pipeline_rules['FlinkNoRunningJobs']['expr'] ==
            'up{job="flink"} == 0 or absent(flink_jobmanager_numRunningJobs{job="flink"}) '
            'or flink_jobmanager_numRunningJobs{job="flink"} < 1' and
            pipeline_rules['FlinkNoRunningJobs']['for'] == '5m' and
            pipeline_rules['FlinkNoRunningJobs']['labels']['severity'] == 'critical',
            'FlinkNoRunningJobs rule drift')
    require(pipeline_rules['FlinkJobManagerRestarting']['expr'] ==
            'changes(container_start_time_seconds{job="kubelet-resource",namespace="streaming",'
            'container="flink-main-container"}[15m]) >= 2 or '
            'resets(flink_jobmanager_Status_JVM_CPU_Time{job="flink"}[15m]) >= 2' and
            pipeline_rules['FlinkJobManagerRestarting']['for'] == '5m' and
            pipeline_rules['FlinkJobManagerRestarting']['labels']['severity'] == 'warning',
            'FlinkJobManagerRestarting rule drift')
    # D-ALERT-29: freshness rules keep exact expressions, windows and severities.
    require(pipeline_rules['FlinkCheckpointsStalled']['expr'] == 'changes(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink"}[10m]) == 0' and
            pipeline_rules['FlinkCheckpointsStalled']['for'] == '5m' and
            pipeline_rules['FlinkCheckpointsStalled']['labels']['severity'] == 'critical',
            'FlinkCheckpointsStalled rule drift')
    require(pipeline_rules['FlinkCheckpointsFailing']['expr'] == 'changes(flink_jobmanager_job_numberOfFailedCheckpoints{job="flink"}[15m]) >= 3' and
            pipeline_rules['FlinkCheckpointsFailing']['for'] == '5m' and
            pipeline_rules['FlinkCheckpointsFailing']['labels']['severity'] == 'warning',
            'FlinkCheckpointsFailing rule drift')
    # D-ALERT-30: one absent() per expected SQL job, exact names.
    require(pipeline_rules['FlinkJobMissing']['expr'] == '(absent(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="beluga_cdc_orders"}) or absent(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="beluga_cdc_customers"}) or absent(flink_jobmanager_job_numberOfCompletedCheckpoints{job="flink",job_name="beluga_events_sessionization"})) and on() up{job="flink"} == 1' and
            pipeline_rules['FlinkJobMissing']['for'] == '10m' and
            pipeline_rules['FlinkJobMissing']['labels']['severity'] == 'critical',
            'FlinkJobMissing rule drift')
    validate_argocd_rules(pipeline_rules)


# #49: exact expression and severity. Dropping the uptime gate would count replayed log files as new failures, and
# increase() instead of increase_prometheus() would count an old total again after a scrape gap.
LOGIN_FAILURES_EXPR = (
    'sum(increase_prometheus(fluentbit_filter_records_total{job="log-collector",name="keycloak-login-error"}[10m]) '
    'and on(instance) (fluentbit_uptime{job="log-collector"} > 900)) >= 10')


def validate_log_rules(data):
    rules = {r['alert']: r for r in yaml.safe_load(data['logs.yml'])['groups'][0]['rules']}
    rule = rules.get('KeycloakLoginFailures', {})
    require(rule.get('expr') == LOGIN_FAILURES_EXPR and rule.get('for') == '0m' and
            rule.get('labels') == {'severity': 'warning'}, 'KeycloakLoginFailures rule drift')


# D-ALERT-36 (#14): exact expression, window and severity per ArgoCD Application alert. No Application name is
# matched (Kakao and later profiles run their own); `max by (namespace, name, project)` keeps the `for` timer
# across changes of operation, autosync_enabled and the other status label. Progressing and Suspended stay excluded.
ARGOCD_RULES = {
    'ArgoCDAppOutOfSync': (
        'max by (namespace, name, project) (argocd_app_info{job="argocd-application-controller",sync_status!="Synced"}) == 1',
        '30m', 'warning'),
    'ArgoCDAppUnhealthy': (
        'max by (namespace, name, project) '
        '(argocd_app_info{job="argocd-application-controller",health_status=~"Degraded|Missing|Unknown"}) == 1',
        '15m', 'warning'),
}


def validate_argocd_rules(pipeline_rules):
    for name, (expr, window, severity) in ARGOCD_RULES.items():
        rule = pipeline_rules.get(name, {})
        require(rule.get('expr') == expr and rule.get('for') == window and
                rule.get('labels', {}).get('severity') == severity, f'{name} rule drift')
        require('{{ $labels.name }}' in rule.get('annotations', {}).get('summary', ''),
                f'{name} summary must name the Application')


# D-ALERT-37 (#5): exact expression, window and severity per CNPG alert. Backups are read only from the Barman
# Cloud Plugin series (the cnpg_collector_*_backup_timestamp ones stay 0 with the plugin). 93600s = the daily
# ScheduledBackup period plus 2h; values of 0 mean never and are excluded from the age.
_AVAILABLE = 'barman_cloud_cloudnative_pg_io_last_available_backup_timestamp'
_FAILED = 'barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp'
_PG = '{job="cnpg",namespace="database",cluster="postgres-main"}'
_MDB = '{job="cnpg",namespace="platform-system",cluster="manager-db"}'
_ANY = '{job="cnpg"}'
CNPG_RULES = {
    'CNPGDatabaseDown': (
        f'absent(cnpg_collector_up{_PG}) or absent(cnpg_collector_up{_MDB}) or '
        f'max by (job, namespace, cluster) (cnpg_collector_up{_ANY}) == 0', '10m', 'critical'),
    'CNPGBackupMetricsMissing': (
        f'(absent({_AVAILABLE}{_PG}) or absent({_FAILED}{_PG}) or absent({_AVAILABLE}{_MDB}) or '
        f'absent({_FAILED}{_MDB})) and on(cluster) max by (cluster) (cnpg_collector_up{_ANY}) == 1', '15m', 'warning'),
    'CNPGBackupFailed': (
        f'max by (namespace, cluster) ({_FAILED}{_ANY}) > max by (namespace, cluster) ({_AVAILABLE}{_ANY})',
        '5m', 'warning'),
    'CNPGBackupStale': (
        f'time() - max by (namespace, cluster) ({_AVAILABLE}{_ANY} > 0) > 93600', '1h', 'critical'),
    'CNPGBackupNeverSucceeded': (
        f'max by (namespace, cluster) ({_AVAILABLE}{_ANY}) == 0', '1h', 'critical'),
}
CNPG_KEEP = ('cnpg_pg_replication_slots_(pg_wal_lsn_diff|active)|cnpg_collector_pg_wal(_archive_status)?|'
             f'cnpg_collector_up|{_AVAILABLE}|{_FAILED}')


def validate_cnpg_rules(data, jobs):
    require('cnpg.yml' in data, 'CNPG rule file missing')
    groups = yaml.safe_load(data['cnpg.yml'])['groups']
    require([g['name'] for g in groups] == ['cnpg'], 'CNPG rule group drift')
    rules = {r['alert']: r for r in groups[0]['rules']}
    require(set(rules) == set(CNPG_RULES) and len(groups[0]['rules']) == len(CNPG_RULES),
            'CNPG alerts missing or duplicated')
    for name, (expr, window, severity) in CNPG_RULES.items():
        rule = rules[name]
        require(rule['expr'] == expr and rule['for'] == window and rule['labels']['severity'] == severity,
                f'{name} rule drift')
    require(jobs['cnpg']['metric_relabel_configs'] == [
        {'source_labels': ['__name__'], 'action': 'keep', 'regex': CNPG_KEEP}], 'CNPG keep filter drift')


# D-ALERT-38 (#14): one ServiceDown rule per always-on core service, keyed by the `service` label:
# (namespace, kind, workload, container). Rule files are not templated, so every entry must be rendered in every
# profile and every other rendered Deployment/StatefulSet must be exempt here for a stated reason.
CORE_SERVICES = {
    'apisix': ('platform-system', 'Deployment', 'apisix', 'apisix'),
    'apisix-ingress-controller': ('platform-system', 'Deployment', 'apisix-ingress-controller', 'ingress-controller'),
    'manager-domain-api': ('platform-system', 'Deployment', 'manager-domain-api', 'domain-api'),
    'manager-web': ('platform-system', 'Deployment', 'manager-web', 'web'),
    'keycloak': ('iam', 'Deployment', 'keycloak', 'keycloak'),
    'openldap': ('iam', 'Deployment', 'openldap', 'openldap'),
    'opa': ('iam', 'Deployment', 'opa', 'opa'),
    'openfga': ('iam', 'Deployment', 'openfga', 'openfga'),
    'lakekeeper': ('lakehouse', 'Deployment', 'lakekeeper', 'lakekeeper'),
    'seaweedfs': ('storage', 'StatefulSet', 'seaweedfs', 'master-volume-s3'),
    'airflow': ('orchestration', 'Deployment', 'airflow-webserver', 'airflow'),
    'trino-coordinator': ('analytics', 'Deployment', 'trino-coordinator', 'trino'),
    'superset': ('analytics', 'Deployment', 'superset', 'superset'),
    'debezium-connect': ('streaming', 'Deployment', 'debezium-connect', 'connect'),
}
SERVICE_EXEMPT = {
    # Monitoring stack: it cannot report its own absence through itself (Watchdog heartbeat covers delivery).
    'victoria-metrics', 'vmalert', 'alertmanager', 'grafana',
    # ADR-0016: the log store has its own absence alert (LogStoreDown).
    'victoria-logs',
    # Optional per profile or lab-only.
    'trino-worker', 'opensearch', 'openmetadata', 'clickstream-gen', 'shop-gen',
    # Off on single-node labs; BackupCopySyncStalled covers the copy where it runs.
    'seaweedfs-backup-copy', 'seaweedfs-backup-sync',
}
# Must equal strimzi.replicas; the quorum is a majority of the combined controller/broker pool.
KAFKA_REPLICAS = 3
KAFKA_QUORUM = KAFKA_REPLICAS // 2 + 1
_STARTED = 'container_start_time_seconds{job="kubelet-resource",'
_GATE = ' and on() max(up{job="kubelet-resource"}) == 1'
_BROKERS = _STARTED + 'namespace="streaming",container="kafka",pod=~"beluga-kafka-mixed-[0-9]+"}'
_BROKER_COUNT = f'(count(count by (pod) ({_BROKERS})) or vector(0))'


def service_selector(namespace, kind, workload, container):
    pod = f'{workload}-[bcdfghjklmnpqrstvwxz2456789]+-[a-z0-9]+' if kind == 'Deployment' else f'{workload}-[0-9]+'
    return f'{_STARTED}namespace="{namespace}",container="{container}",pod=~"{pod}"}}'


def expected_service_rules():
    """(alert, service) -> (expr, labels, for). The broker conditions are cumulative; see rules/services.yml."""
    rules = {('ServiceDown', name): (f'absent({service_selector(*spec)}){_GATE}',
                                     {'severity': 'critical', 'service': name}, '10m')
             for name, spec in CORE_SERVICES.items()}
    below_quorum = f'count_over_time((({_BROKER_COUNT} < {KAFKA_QUORUM}){_GATE})[15m:1m]) >= 10'
    for alert, expr, severity, window in (
            ('KafkaBrokerMissing', f'{_BROKER_COUNT} < {KAFKA_REPLICAS}', 'warning', '10m'),
            ('KafkaQuorumLost', f'{below_quorum} and on() ({_BROKER_COUNT} < {KAFKA_REPLICAS})', 'critical', '0m'),
            ('KafkaAllBrokersDown', f'absent({_BROKERS})', 'critical', '10m')):
        rules[(alert, 'kafka')] = (expr + _GATE, {'severity': severity, 'service': 'kafka', 'namespace': 'streaming'},
                                   window)
    return rules


def validate_service_rules(data):
    require('services.yml' in data, 'service rule file missing')
    groups = yaml.safe_load(data['services.yml'])['groups']
    require([g['name'] for g in groups] == ['services'], 'service rule group drift')
    expected = expected_service_rules()
    rules = {(r['alert'], r['labels'].get('service')): r for r in groups[0]['rules']}
    require(set(rules) == set(expected) and len(groups[0]['rules']) == len(expected),
            f'service alerts missing, unlisted or duplicated: {sorted(set(rules) ^ set(expected), key=str)}')
    for key, (expr, labels, window) in expected.items():
        rule = rules[key]
        require(rule['expr'] == expr and rule['for'] == window and rule['labels'] == labels,
                f'{key[0]} {key[1]} rule drift: expected {expr!r} for {window}, got {rule["expr"]!r} for {rule["for"]}')


def validate_service_workloads(docs):
    workloads = {(d['metadata'].get('namespace', ''), d['kind'], d['metadata']['name']): d['spec']
                 for d in docs if d['kind'] in ('Deployment', 'StatefulSet')}
    for name, (namespace, kind, workload, container) in CORE_SERVICES.items():
        spec = workloads.get((namespace, kind, workload), {})
        found = [c['name'] for c in spec.get('template', {}).get('spec', {}).get('containers', [])]
        require(container in found, f'ServiceDown {name}: {kind} {namespace}/{workload} container {container} '
                                    f'not rendered (containers: {found})')
        require(spec.get('replicas', 1) >= 1, f'ServiceDown {name}: rendered replicas 0')
    listed = {spec[:3] for spec in CORE_SERVICES.values()}
    for key in workloads:
        require(key in listed or key[2] in SERVICE_EXEMPT,
                f'workload {key[1]} {key[0]}/{key[2]} is neither in CORE_SERVICES nor SERVICE_EXEMPT')
    pools = [d for d in docs if d['kind'] == 'KafkaNodePool']
    require(len(pools) == 1 and pools[0]['metadata']['name'] == 'mixed' and
            pools[0]['metadata'].get('namespace') == 'streaming' and
            pools[0]['metadata'].get('labels', {}).get('strimzi.io/cluster') == 'beluga-kafka',
            'expected exactly one KafkaNodePool streaming/mixed of beluga-kafka (broker pod names beluga-kafka-mixed-N)')
    replicas = pools[0]['spec'].get('replicas')
    require(replicas == KAFKA_REPLICAS, f'KafkaNodePool mixed replicas: expected {KAFKA_REPLICAS} (rules/services.yml '
                                        f'and KAFKA_REPLICAS), rendered {replicas}')


# D-ALERT-35 (#47): exact expression, window and severity per certificate alert. The 1h grace and the 7d floor
# must stay below the shortest renewBefore in use (360h, barman plugin); see certificate-lifecycle.md 3.1.
CERTIFICATE_RULES = {
    'CertificateNotReady': (
        'certmanager_certificate_ready_status{job="cert-manager",condition="True"} != 1', '15m', 'warning'),
    'CertificateRenewalOverdue': (
        'time() - (certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"} > 0) > 3600', '5m', 'warning'),
    'CertificateExpiringSoon': (
        '(certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"} > 0) - time() < 604800', '5m', 'critical'),
    # D-ALERT-39: floors below the upstream renewal thresholds (CNPG 7d, Strimzi 30d), so a healthy renewal
    # never fires them.
    'CNPGCertificateExpiringSoon': (
        'last_over_time(beluga_cnpg_certificate_not_after_timestamp_seconds{job="cnpg-cert-expiry"}[3h]) - time() < 432000',
        '30m', 'warning'),
    'CNPGCertificateExpiryStale': (
        'absent_over_time(beluga_cnpg_certificate_not_after_timestamp_seconds{job="cnpg-cert-expiry",namespace="database",cluster="postgres-main"}[3h]) '
        'or absent_over_time(beluga_cnpg_certificate_not_after_timestamp_seconds{job="cnpg-cert-expiry",namespace="platform-system",cluster="manager-db"}[3h])',
        '90m', 'warning'),
    'StrimziCACertificateExpiringSoon': (
        'strimzi_certificate_expiration_timestamp_ms{job="strimzi-operator",cluster="beluga-kafka",type=~"cluster-ca|client-ca"} / 1000 - time() < 1209600',
        '30m', 'warning'),
    'StrimziCACertificateMetricsMissing': (
        'absent(strimzi_certificate_expiration_timestamp_ms{job="strimzi-operator",cluster="beluga-kafka",type="cluster-ca"}) '
        'or absent(strimzi_certificate_expiration_timestamp_ms{job="strimzi-operator",cluster="beluga-kafka",type="client-ca"})',
        '30m', 'warning'),
}


def not_before(namespace, name):
    return ('certmanager_certificate_not_before_timestamp_seconds'
            f'{{job="cert-manager",namespace="{namespace}",name="{name}"}}')


def predates(selectors, namespace, name):
    return f'({" or ".join(selectors)}) < on() group_left() {not_before(namespace, name)}'


CERTIFICATE_RULES['CAConsumerStartedBeforeCA'] = (
    predates([start_selector(*c) for c in CA_CONSUMERS], 'cert-manager', 'beluga-internal-ca'), '6h', 'warning')
CERTIFICATE_RULES['LeafConsumerStartedBeforeCertificate'] = (
    ' or '.join(predates([start_selector(ns, w, c)], ns, cert) for ns, w, c, cert in LEAF_CONSUMERS), '6h', 'warning')


def references_ca(node):
    """True when a manifest subtree reads ConfigMap beluga-internal-ca (volume, projection or env)."""
    if isinstance(node, list):
        return any(map(references_ca, node))
    if not isinstance(node, dict):
        return False
    return any((key in ('configMap', 'configMapRef', 'configMapKeyRef') and isinstance(value, dict)
                and value.get('name') == CA_CONFIGMAP) or references_ca(value) for key, value in node.items())


def secret_refs(node):
    """Secret names a manifest subtree mounts or reads (volume, projection, env)."""
    if isinstance(node, list):
        return set().union(*map(secret_refs, node)) if node else set()
    if not isinstance(node, dict):
        return set()
    found = set()
    for key, value in node.items():
        if key in ('secret', 'secretRef', 'secretKeyRef') and isinstance(value, dict):
            found.add(value.get('secretName', value.get('name')))
        found |= secret_refs(value)
    return found


def validate_leaf_secrets(docs):
    # #47: a long-running workload that mounts an internal-CA leaf needs a selector or a stated exemption.
    issued = {(d['metadata'].get('namespace', ''), d['spec']['secretName']) for d in docs
              if d.get('kind') == 'Certificate'
              and d['spec'].get('issuerRef', {}).get('name') == 'beluga-internal-ca-issuer'}
    decided = set(LEAF_EXEMPT) | {
        (ns, d['spec']['secretName'], workload) for ns, workload, _, certificate in LEAF_CONSUMERS
        for d in docs if d.get('kind') == 'Certificate' and d['metadata']['name'] == certificate
        and d['metadata'].get('namespace') == ns}
    for doc in docs:
        if doc.get('kind') not in ('Deployment', 'StatefulSet', 'DaemonSet'):
            continue
        namespace, name = doc['metadata'].get('namespace', ''), doc['metadata']['name']
        for secret in sorted(filter(None, secret_refs(doc))):
            require((namespace, secret) not in issued or (namespace, secret, name) in decided,
                    f'{doc["kind"]} {namespace}/{name} reads leaf Secret {secret}: add it to LEAF_CONSUMERS '
                    'or LEAF_EXEMPT')


def validate_ca_consumers(docs, require_optional=False):
    # #47: the alert's list follows the rendered charts in both directions. Jobs are short-lived.
    listed = {(ns, workload, container) for ns, workload, container in CA_CONSUMERS}
    workloads = {}
    for doc in docs:
        kind = doc.get('kind')
        if kind in ('ConfigMap', 'Job', 'CronJob') or not references_ca(doc):
            continue
        name = doc['metadata']['name']
        namespace = doc['metadata'].get('namespace', '')
        require(kind in ('Deployment', 'StatefulSet', 'DaemonSet'),
                f'{kind} {namespace}/{name} reads {CA_CONFIGMAP}: unsupported kind, add it to the CA consumer contract')
        spec = doc['spec']['template']['spec']
        volumes = {v['name'] for v in spec.get('volumes', []) if references_ca(v)}
        direct = {c['name'] for c in spec['containers']
                  if references_ca(c) or volumes & {m['name'] for m in c.get('volumeMounts', [])}}
        selected = {c for ns, w, c in listed if (ns, w) == (namespace, name)}
        containers = {c['name'] for c in spec['containers']}
        require(bool(selected) and selected <= containers and direct <= selected,
                f'{kind} {namespace}/{name} reads {CA_CONFIGMAP} but has no selector in CAConsumerStartedBeforeCA '
                f'for containers {sorted(direct - selected or containers)} (selected: {sorted(selected)})')
        require(kind == 'Deployment', f'{kind} {namespace}/{name}: the selector pod pattern covers Deployments only')
        for container in selected:
            group, reader = (('initContainers', CA_INIT_READERS[name]) if name in CA_INIT_READERS
                             else ('containers', container))
            require(any(c['name'] == reader and (references_ca(c) or volumes & {
                m['name'] for m in c.get('volumeMounts', [])}) for c in spec.get(group, [])),
                    f'Deployment {namespace}/{name}: CA reader {group}/{reader} is missing or does not mount the CA')
            require(group == 'containers' or container not in direct,
                    f'Deployment {namespace}/{name}: {container} also reads the CA, so init reader {reader} is wrong')
        workloads[(namespace, name)] = containers
    deployments = {(d['metadata'].get('namespace', ''), d['metadata']['name']) for d in docs
                   if d.get('kind') == 'Deployment'}
    for namespace, workload, _ in CA_CONSUMERS:
        if workload in OPTIONAL_CA_CONSUMERS and (namespace, workload) not in deployments and not require_optional:
            continue
        require((namespace, workload) in deployments, f'CA consumer {namespace}/{workload} is not rendered')
        require((namespace, workload) in workloads,
                f'CA consumer {namespace}/{workload} does not reference {CA_CONFIGMAP}')
    validate_leaf_secrets(docs)
    for namespace, workload, container, certificate in LEAF_CONSUMERS:
        secret = [d for d in docs if d.get('kind') == 'Certificate' and d['metadata']['name'] == certificate
                  and d['metadata'].get('namespace') == namespace]
        found = [d for d in docs if d.get('kind') == 'Deployment' and d['metadata']['name'] == workload
                 and d['metadata'].get('namespace') == namespace]
        require(len(found) == 1 and len(secret) == 1, f'leaf consumer {namespace}/{workload} or '
                f'Certificate {certificate} is not rendered')
        spec = found[0]['spec']['template']['spec']
        require(container in {c['name'] for c in spec['containers']} and
                secret[0]['spec']['secretName'] in
                {v.get('secret', {}).get('secretName') for v in spec.get('volumes', [])},
                f'leaf consumer {namespace}/{workload}: container {container} or Secret of {certificate} not rendered')


def validate_certificate_rules(data):
    require('certificates.yml' in data, 'certificate rule file missing')
    groups = yaml.safe_load(data['certificates.yml'])['groups']
    require([g['name'] for g in groups] == ['certificates'], 'certificate rule group drift')
    rules = {r['alert']: r for r in groups[0]['rules']}
    require(set(rules) == set(CERTIFICATE_RULES) and len(groups[0]['rules']) == len(CERTIFICATE_RULES),
            'certificate alerts missing or duplicated')
    for name, (expr, window, severity) in CERTIFICATE_RULES.items():
        rule = rules[name]
        require(rule['expr'] == expr and rule['for'] == window and rule['labels']['severity'] == severity,
                f'{name} rule drift')


def validate_wiring(docs, find, chart):
    pod = find(docs, 'Deployment', 'vmalert')['spec']['template']['spec']
    container = pod['containers'][0]
    args = container['args']
    for flag, service, port in (
        ('notifier.url', 'alertmanager', 9093),
        ('datasource.url', 'victoria-metrics', 8428),
        ('remoteWrite.url', 'victoria-metrics', 8428),
        ('remoteRead.url', 'victoria-metrics', 8428),
    ):
        svc = find(docs, 'Service', service)
        require(any(p['port'] == port for p in svc['spec']['ports']), f'{service}: port drift')
        require([a for a in args if a.startswith(f'-{flag}=')] ==
                [f'-{flag}=http://{service}.platform-system.svc.cluster.local:{port}'], f'{flag}: endpoint drift')
    # D-ALERT-18: resolve rule globs against projected ConfigMap paths, not just
    # flag text. Cost: local path model; escape: extend for subPath/other volumes.
    mounted = {}
    for volume in pod['volumes']:
        if volume.get('configMap', {}).get('name') != 'vmalert-rules':
            continue
        cm = volume['configMap']
        data = find(docs, 'ConfigMap', cm['name'])['data']
        items = cm.get('items', [{'key': k, 'path': k} for k in data])
        for mount in container['volumeMounts']:
            if mount['name'] != volume['name']:
                continue
            require('subPath' not in mount and 'subPathExpr' not in mount, 'rule subPath unsupported')
            for item in items:
                require(item['key'] in data, 'projected rule key missing')
                mounted[item['key']] = str(PurePosixPath(mount['mountPath']) / item['path'])
    globs = [a.split('=', 1)[1] for a in args if a.startswith('-rule=')]
    required = {p.name for p in (chart / 'files/observability/rules').glob('*') if p.is_file()}
    require(required <= mounted.keys() and all(any(fnmatch.fnmatchcase(mounted[k], g) for g in globs)
                                              for k in required), 'rule glob does not cover mounted rule files')


def validate_restart_owners(docs, data):
    # D-ALERT-23: prove exclusion against rendered Jobs, including hooks, in each
    # profile. Cost: naming contract; escape: owner metadata for arbitrary workloads.
    rules = yaml.safe_load(data['pipeline.yml'])['groups'][0]['rules']
    expr = next(r['expr'] for r in rules if r['alert'] == 'ContainerRestartingFrequently')
    pattern = re.search(r'pod=~"([^" ]+)"', expr)[1]
    for doc in docs:
        kind = doc['kind']
        name = doc['metadata']['name']
        if kind == 'Deployment':
            pod = name + '-bcdfg24567-bcdfg'
        elif kind == 'StatefulSet':
            pod = name + '-0'
        elif kind == 'Job':
            pod = name + '-bcdfg'
            require(not re.fullmatch(pattern, pod), f'Job included in restart rule: {name}')
            continue
        else:
            continue
        require(re.fullmatch(pattern, pod), f'chart controller missing from restart rule: {name}')


def validate_memory_inhibition(config):
    # D-ALERT-27: rationale in gitops/charts/beluga-platform/values.yaml.
    expected = {
        'source_matchers': ['alertname="NodeMemoryLow"', 'severity="critical"'],
        'target_matchers': ['alertname="NodeMemoryLow"', 'severity="warning"'],
        'equal': ['node'],
    }
    require(expected in config.get('inhibit_rules', []), 'node memory inhibition missing or drifted')
    # D-ALERT-35: one notification for a certificate that is both under the floor and renewal-overdue.
    certificate = {
        'source_matchers': ['alertname="CertificateExpiringSoon"'],
        'target_matchers': ['alertname="CertificateRenewalOverdue"'],
        'equal': ['namespace', 'name'],
    }
    require(certificate in config.get('inhibit_rules', []), 'certificate inhibition missing or drifted')
    # D-ALERT-38: broker alerts are cumulative, so the more severe one mutes the notification of the lesser.
    for source, target in (('alertname="KafkaAllBrokersDown"', 'alertname=~"KafkaQuorumLost|KafkaBrokerMissing"'),
                           ('alertname="KafkaQuorumLost"', 'alertname="KafkaBrokerMissing"')):
        require({'source_matchers': [source], 'target_matchers': [target], 'equal': ['namespace', 'service']}
                in config.get('inhibit_rules', []), f'broker inhibition missing or drifted: {source}')


RECEIVER_URL_FILE = '/etc/alertmanager-receiver/url'


def expected_alertmanager_config(alertmanager):
    """D-ALERT-32: the Alertmanager config the chart must render for these values.

    Disabled (default): exactly `alertmanager.config`. Enabled: that config plus one receiver whose
    URL is a file path (never a URL), and three routes ahead of any existing ones. Watchdog stays
    on the default receiver. Cost: this mirrors the template; escape: change both together.
    """
    config = copy.deepcopy(alertmanager['config'])
    receiver = alertmanager.get('receiver') or {}
    if receiver.get('enabled'):
        config = _with_receiver(config, alertmanager, receiver)
    return _with_portal(config, alertmanager.get('portal') or {}, receiver)


PORTAL_DIR = '/etc/alertmanager-portal'
PORTAL_EGRESS = {'to': [{'podSelector': {'matchLabels': {'app': 'manager-domain-api'}}}],
                 'ports': [{'protocol': 'TCP', 'port': 8787}]}


def _with_portal(config, portal, receiver):
    """D-ALERT-34: the internal portal (Beluga Manager) receiver, prepended ahead of every other route.

    Watchdog goes only to the portal (heartbeat every 10m); every other alert goes to the portal and then
    continues down the existing routes. URL and token are files from the bootstrap Secret."""
    if not portal.get('enabled'):
        return config
    name = portal.get('name')
    require(isinstance(name, str) and re.fullmatch(r'[a-z][a-z0-9-]{0,62}', name), 'portal name must be a DNS label')
    require(isinstance(portal.get('secretName'), str) and bool(portal['secretName']), 'portal needs a Secret name')
    require(name not in {r['name'] for r in config['receivers']}, 'portal receiver name collides')
    require(not (receiver.get('enabled') and receiver.get('name') == name), 'portal receiver name collides')
    config['receivers'].append({'name': name, 'webhook_configs': [{
        'url_file': PORTAL_DIR + '/url', 'send_resolved': True, 'max_alerts': 100,
        'http_config': {'authorization': {'type': 'Bearer', 'credentials_file': PORTAL_DIR + '/token'}}}]})
    config['route']['routes'] = [
        {'matchers': ['alertname="Watchdog"'], 'receiver': name,
         'group_wait': '10s', 'group_interval': '5m', 'repeat_interval': '10m'},
        {'receiver': name, 'continue': True},
    ] + config['route'].get('routes', [])
    return config


def _with_receiver(config, alertmanager, receiver):
    kind = receiver['type']
    require(kind in ('webhook', 'slack'), 'receiver type must be webhook or slack')
    require(bool(receiver.get('secretName')) and bool(receiver.get('secretKey')), 'receiver needs a Secret reference')
    require(isinstance(receiver['secretName'], str) and isinstance(receiver['secretKey'], str),
            'receiver Secret reference must be strings')
    require(isinstance(receiver.get('sendResolved'), bool), 'receiver sendResolved must be a boolean')
    for field in ('criticalGroupWait', 'criticalRepeatInterval'):
        value = receiver.get(field)
        require(isinstance(value, str) and re.fullmatch(r'([0-9]+(ms|s|m|h|d|w|y))+', value),
                f'receiver {field} must be a duration')
    egress = alertmanager.get('extraEgress')
    require(bool(egress), 'receiver needs an explicit egress rule')
    # An empty rule, or one without `to`/`ports`, allows all egress in a NetworkPolicy.
    require(all(isinstance(rule, dict) and rule.get('to') and rule.get('ports') for rule in egress),
            'receiver egress rules need non-empty to and ports')
    integration = {'send_resolved': receiver['sendResolved']}
    if kind == 'slack':
        integration['api_url_file'] = RECEIVER_URL_FILE
        if receiver.get('slackChannel'):
            integration['channel'] = receiver['slackChannel']
    else:
        integration['url_file'] = RECEIVER_URL_FILE
    name = receiver['name']
    require(name not in {r['name'] for r in config['receivers']}, 'receiver name collides')
    config['receivers'].append({'name': name, kind + '_configs': [integration]})
    config['route']['routes'] = [
        {'matchers': ['alertname="Watchdog"'], 'receiver': config['route']['receiver']},
        {'matchers': ['severity="critical"'], 'receiver': name,
         'group_wait': receiver['criticalGroupWait'], 'repeat_interval': receiver['criticalRepeatInterval']},
        {'matchers': ['severity="warning"'], 'receiver': name},
    ] + config['route'].get('routes', [])
    return config


def validate_receiver_wiring(docs, alertmanager):
    """D-ALERT-32: the URL never appears in a manifest; the Secret is mounted only when enabled."""
    receiver = alertmanager.get('receiver') or {}
    deployment = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'alertmanager')
    pod = deployment['spec']['template']['spec']
    volumes = {v['name']: v for v in pod['volumes']}
    mounts = {m['name']: m for m in pod['containers'][0]['volumeMounts']}
    egress = next(d for d in docs if d['kind'] == 'NetworkPolicy'
                  and d['metadata']['name'] == 'alertmanager-egress')['spec']['egress']
    portal = alertmanager.get('portal') or {}
    expected_egress = ([PORTAL_EGRESS] if portal.get('enabled') else []) + list(alertmanager.get('extraEgress') or [])
    require(egress[1:] == expected_egress, 'alertmanager egress differs from the portal rule + extraEgress')
    validate_portal_wiring(docs, portal, volumes, mounts)
    volumes = {k: v for k, v in volumes.items() if k != 'portal'}
    mounts = {k: v for k, v in mounts.items() if k != 'portal'}
    rendered_config = next(d for d in docs if d['kind'] == 'ConfigMap'
                           and d['metadata']['name'] == 'alertmanager-config')['data']['alertmanager.yml']
    require('://' not in rendered_config, 'a URL is rendered into the Alertmanager ConfigMap')
    if not receiver.get('enabled'):
        require(set(volumes) == {'config', 'data'} and set(mounts) == {'config', 'data'},
                'receiver disabled but the Alertmanager pod mounts something else')
        return
    require(volumes.get('receiver') == {'name': 'receiver', 'secret': {
        'secretName': receiver['secretName'], 'defaultMode': 0o440,
        'items': [{'key': receiver['secretKey'], 'path': 'url'}]}}, 'receiver Secret projection drift')
    require(mounts.get('receiver') == {'name': 'receiver', 'mountPath': '/etc/alertmanager-receiver',
                                       'readOnly': True}, 'receiver Secret mount drift')
    rendered = next(d for d in docs if d['kind'] == 'ConfigMap'
                    and d['metadata']['name'] == 'alertmanager-config')['data']['alertmanager.yml']
    require('://' not in rendered, 'a URL is rendered into the Alertmanager ConfigMap')


def validate_portal_wiring(docs, portal, volumes, mounts):
    """D-ALERT-34: Secret projections on both pods, the Manager token path and the Manager ingress exist only when enabled."""
    manager = next(d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'manager-domain-api')
    pod = manager['spec']['template']['spec']
    container = pod['containers'][0]
    env = {e['name']: e for e in container.get('env', [])}
    m_volumes = {v['name']: v for v in pod['volumes']}
    m_mounts = {m['name']: m for m in container['volumeMounts']}
    intake = [d for d in docs if d['kind'] == 'NetworkPolicy' and d['metadata']['name'] == 'manager-alert-intake-ingress']
    if not portal.get('enabled'):
        require('portal' not in volumes and 'portal' not in mounts, 'portal disabled but Alertmanager mounts its Secret')
        require('ALERT_INTAKE_TOKEN_FILE' not in env and 'alert-intake' not in m_volumes and 'alert-intake' not in m_mounts,
                'portal disabled but the Manager mounts the intake token')
        require(not intake, 'portal disabled but manager-alert-intake-ingress is rendered')
        return
    require(volumes.get('portal') == {'name': 'portal', 'secret': {
        'secretName': portal['secretName'], 'optional': True, 'defaultMode': 0o440,
        'items': [{'key': 'url', 'path': 'url'}, {'key': 'token', 'path': 'token'}]}}, 'portal Secret projection drift')
    require(mounts.get('portal') == {'name': 'portal', 'mountPath': PORTAL_DIR, 'readOnly': True}, 'portal mount drift')
    require(env.get('ALERT_INTAKE_TOKEN_FILE') == {'name': 'ALERT_INTAKE_TOKEN_FILE',
                                                   'value': '/var/run/secrets/alert-intake/token'},
            'Manager intake token path drift')
    # The Manager gets the token only, never the url key (it needs nothing else from that Secret).
    require(m_volumes.get('alert-intake') == {'name': 'alert-intake', 'secret': {
        'secretName': portal['secretName'], 'optional': True, 'defaultMode': 0o440,
        'items': [{'key': 'token', 'path': 'token'}]}}, 'Manager intake token projection drift')
    require(m_mounts.get('alert-intake') == {'name': 'alert-intake', 'mountPath': '/var/run/secrets/alert-intake',
                                             'readOnly': True}, 'Manager intake token mount drift')
    service = next(d for d in docs if d['kind'] == 'Service' and d['metadata']['name'] == 'manager-domain-api')
    require(any(p['port'] == 8787 for p in service['spec']['ports']), 'manager-domain-api Service port drift')
    require(len(intake) == 1 and intake[0]['spec'] == {
        'podSelector': {'matchLabels': {'app': 'manager-domain-api'}}, 'policyTypes': ['Ingress'],
        'ingress': [{'from': [{'podSelector': {'matchLabels': {'app': 'alertmanager'}}}],
                     'ports': [{'protocol': 'TCP', 'port': 8787}]}]}, 'manager-alert-intake-ingress drift')
