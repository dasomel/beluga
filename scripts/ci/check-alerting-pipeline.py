#!/usr/bin/env python3
"""Offline #408 structural contract; stdlib + the repository's existing PyYAML.

No new binary/dependency: this validates rendered YAML and known metric names,
not PromQL evaluation, TLS reachability or notification delivery (test 31).
"""
from __future__ import annotations

import argparse
import copy
import os
import re
import subprocess
from pathlib import Path

import yaml

from alerting_network_contract import follower_targets, self_test_network, validate_network
from alerting_rule_contract import (CORE_SERVICES, expected_alertmanager_config, live_selectors, validate_ca_consumers, validate_memory_inhibition,
                                    validate_receiver_wiring, validate_restart_owners, validate_rule_inputs,
                                    validate_service_workloads, validate_wiring)

ROOT = Path(__file__).resolve().parents[2]
CHART = ROOT / 'gitops/charts/beluga-platform'
SA_DIR = '/var/run/secrets/kubernetes.io/serviceaccount/'
METRICS = {
    'node_memory_working_set_bytes', 'machine_memory_bytes',
    'up', 'container_fs_usage_bytes', 'container_fs_limit_bytes',
    'kubelet_volume_stats_used_bytes', 'kubelet_volume_stats_capacity_bytes',
    'kubelet_volume_stats_available_bytes', 'cnpg_pg_replication_slots_pg_wal_lsn_diff',
    'cnpg_pg_replication_slots_active', 'cnpg_collector_pg_wal',
    'cnpg_collector_pg_wal_archive_status', 'vm_rows_inserted_total',
    'vm_promscrape_scrapes_failed_total', 'flink_jobmanager_numRunningJobs',
    'flink_jobmanager_Status_JVM_CPU_Time', 'container_start_time_seconds',
    'flink_jobmanager_job_numberOfCompletedCheckpoints', 'flink_jobmanager_job_numberOfFailedCheckpoints',
    'kubelet_evictions', 'SeaweedFS_filerSync_sync_offset',
    # D-ALERT-35 (#47): cert-manager v1.21.1 controller metrics, measured live 2026-12-08.
    'certmanager_certificate_ready_status', 'certmanager_certificate_renewal_timestamp_seconds',
    'certmanager_certificate_not_after_timestamp_seconds',
    'certmanager_certificate_not_before_timestamp_seconds',
    # D-ALERT-36 (#14): ArgoCD v3.5.0 application controller info metric, measured live 2026-12-21.
    'argocd_app_info',
    # D-ALERT-39 (#47): pushed by the cnpg-cert-expiry CronJob; Strimzi cluster operator gauge, measured live 2026-12-28.
    'beluga_cnpg_certificate_not_after_timestamp_seconds', 'strimzi_certificate_expiration_timestamp_ms',
    # D-ALERT-37 (#5): CNPG exporter and Barman Cloud Plugin v0.16.0, measured live 2026-12-22.
    'cnpg_collector_up', 'barman_cloud_cloudnative_pg_io_last_available_backup_timestamp',
    'barman_cloud_cloudnative_pg_io_last_failed_backup_timestamp',
    # ADR-0016: VictoriaLogs v1.57.0 and Fluent Bit v5.2.1 metrics (from upstream source; live check pending).
    'vl_rows_ingested_total', 'vl_data_size_bytes', 'vl_storage_is_read_only', 'fluentbit_output_retries_total',
    'fluentbit_filter_records_total',
    # #49: Fluent Bit v5.2.1 uptime, measured live 2026-12-28.
    'fluentbit_uptime',
}
# D-ALERT-10: deliberately bounded lexer rejects unreviewed metric/function names.
# Cost: new PromQL syntax needs a reviewed extension; escape: use a real offline evaluator.
FUNCTIONS = {'vector', 'time', 'absent', 'absent_over_time', 'count_over_time', 'last_over_time', 'rate', 'increase_prometheus', 'min', 'max', 'sum', 'avg', 'count', 'changes', 'resets'}
OPERATORS = {'and', 'or', 'unless', 'bool'}
FLINK_ALERTS = {'FlinkNoRunningJobs', 'FlinkJobManagerRestarting', 'FlinkCheckpointsStalled', 'FlinkCheckpointsFailing',
                'FlinkJobMissing'}
CERT_ALERTS = {'CertificateNotReady', 'CertificateRenewalOverdue', 'CertificateExpiringSoon',
               'CAConsumerStartedBeforeCA', 'LeafConsumerStartedBeforeCertificate',
               'CNPGCertificateExpiringSoon', 'CNPGCertificateExpiryStale', 'StrimziCACertificateExpiringSoon',
               'StrimziCACertificateMetricsMissing'}
ARGOCD_ALERTS = {'ArgoCDAppOutOfSync', 'ArgoCDAppUnhealthy'}
CNPG_ALERTS = {'CNPGDatabaseDown', 'CNPGBackupMetricsMissing', 'CNPGBackupFailed', 'CNPGBackupStale',
               'CNPGBackupNeverSucceeded'}
SERVICE_ALERTS = {'ServiceDown', 'KafkaBrokerMissing', 'KafkaQuorumLost', 'KafkaAllBrokersDown'}
LOG_ALERTS = {'LogStoreDown', 'LogCollectorDown', 'LogIngestionStopped', 'LogDeliveryFailing', 'LogStoreNearDiskCap',
              'LogSourceStopped', 'KeycloakLoginFailures'}
# D-ALERT-36: the ArgoCD alerts link one section of the GitOps runbook; the heading must exist there.
ARGOCD_RUNBOOK = '/docs/runbooks/gitops-state-recovery.md#symptoms-and-alerts'
ARGOCD_RUNBOOK_HEADING = '## Symptoms and alerts'
ALERTS = {'NodeRootFilesystemMetricAbsent', 'NodeRootFilesystemLow', 'DataFilesystemLow', 'ReplicationSlotRetainedWALHigh',
          'ReplicationSlotInactive', 'PgWalDirectoryLarge', 'WalArchiveBacklog',
          'ScrapeTargetDown', 'Watchdog', 'NodeMemoryLow', 'NodeMemoryMetricsMissing', 'ContainerRestartingFrequently',
          'KubeletPodEvictions', 'BackupCopySyncStalled'} | FLINK_ALERTS | CERT_ALERTS | ARGOCD_ALERTS | CNPG_ALERTS | SERVICE_ALERTS | LOG_ALERTS
# Alerts shipped as a warning + critical pair; every other alert has exactly one rule.
TWO_TIER_ALERTS = {'NodeRootFilesystemLow', 'DataFilesystemLow', 'ReplicationSlotRetainedWALHigh', 'NodeMemoryLow'}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def find(docs, kind, name, namespace='platform-system'):
    found = [d for d in docs if d['kind'] == kind and d['metadata']['name'] == name
             and d['metadata'].get('namespace', '') == namespace]
    require(len(found) == 1, f'{kind}/{namespace}/{name}: expected one resource')
    return found[0]


def parsed(docs, name, key):
    return yaml.safe_load(find(docs, 'ConfigMap', name)['data'][key])


def auth(config):
    require(config.get('bearer_token_file') == SA_DIR + 'token', 'bearer token file missing')
    require(config.get('tls_config') == {'ca_file': SA_DIR + 'ca.crt'}, 'TLS CA/verification drift')


def validate(docs, expected_config):
    data = find(docs, 'ConfigMap', 'vmalert-rules')['data']
    require(set(data) == {'storage.yml', 'cdc-wal.yml', 'pipeline.yml', 'certificates.yml', 'cnpg.yml', 'services.yml', 'logs.yml'},
            'rule ConfigMap keys drift')
    selectors = live_selectors(ROOT)
    covered_metrics = {s.split("{", 1)[0] for s in selectors} | {"up"}
    names = set()
    identities = set()
    for content in data.values():
        groups = yaml.safe_load(content)['groups']
        require(bool(groups), 'empty rule groups')
        for group in groups:
            require(bool(group.get('name')) and bool(group.get('rules')), 'invalid rule group')
            for rule in group['rules']:
                name = rule.get('alert')
                require(name in ALERTS, f'unknown alert: {name}')
                names.add(name)
                severity = rule.get('labels', {}).get('severity')
                identity = (name, severity, rule['labels'].get('service'))
                require(identity not in identities, 'duplicate alert/severity')
                identities.add(identity)
                require(severity in {'info', 'warning', 'critical'}, 'severity missing/invalid')
                require(re.fullmatch(r'\d+[smhd]', str(rule.get('for', ''))), 'for missing/invalid')
                annotations = rule.get('annotations', {})
                require(all(isinstance(annotations.get(k), str) and annotations[k].strip()
                            for k in ('summary', 'description', 'runbook_url')), 'annotations missing')
                expected_runbook = ('/docs/monitoring-alerting-coverage.md'
                                    if name in {'NodeMemoryLow', 'NodeMemoryMetricsMissing', 'ContainerRestartingFrequently',
                                                'KubeletPodEvictions'} else
                                    '/docs/runbooks/flink-ha-broken-checkpoint.md'
                                    if name in FLINK_ALERTS else
                                    '/docs/ha-dr-objectives.md' if name == 'BackupCopySyncStalled' else
                                    '/docs/certificate-lifecycle.md' if name in CERT_ALERTS else
                                    ARGOCD_RUNBOOK if name in ARGOCD_ALERTS else
                                    '/docs/runbooks/cnpg-failure.md' if name in CNPG_ALERTS else
                                    '/docs/runbooks/service-down.md' if name in SERVICE_ALERTS else
                                    '/docs/runbooks/central-log-store.md' if name in LOG_ALERTS else
                                    '/docs/runbooks/cdc-slot-wal-retention.md')
                require(annotations['runbook_url'].endswith(expected_runbook),
                        'runbook path drift')
                expr = rule.get('expr')
                require(isinstance(expr, str) and bool(expr.strip()), 'expr missing')
                # Strip label matchers, grouping labels, ranges, numeric literals; remaining
                # identifiers must be exact known metrics, operators or approved functions.
                lexed = re.sub(r'\{[^{}]*\}|\[[^\]]*\]', '', expr)
                lexed = re.sub(r'\b(?:by|without|on|ignoring|group_left|group_right)\s*\([^)]*\)', '', lexed)
                # D-ALERT-31: `offset <duration>` is the only modifier accepted outside brackets.
                lexed = re.sub(r'\boffset\s+\d+[smhd]\b', '', lexed)
                lexed = re.sub(r'\b\d+(?:\.\d+)?(?:[eE][+-]?\d+)?\b', '', lexed)
                tokens = set(re.findall(r'[A-Za-z_:][A-Za-z0-9_:]*', lexed))
                require(tokens <= METRICS | FUNCTIONS | OPERATORS,
                        f'unknown metric/function: {sorted(tokens - METRICS - FUNCTIONS - OPERATORS)}')
                require(tokens & METRICS <= covered_metrics, 'rule metric missing from live test list')
    require(names == ALERTS and len(identities) == len(ALERTS) + len(TWO_TIER_ALERTS) + len(CORE_SERVICES) - 1, 'required alerts/severities missing')
    runbook = (ROOT / 'docs/runbooks/gitops-state-recovery.md').read_text()
    require(ARGOCD_RUNBOOK_HEADING in runbook.splitlines(), 'ArgoCD alert runbook section missing')

    scrape = parsed(docs, 'victoria-metrics-scrape', 'scrape.yml')
    jobs = {j['job_name']: j for j in scrape['scrape_configs']}
    expected = {'victoria-metrics', 'grafana', 'argocd-application-controller', 'argocd-server',
                'argocd-repo-server', 'argocd-notifications-controller', 'cert-manager', 'opa', 'strimzi-operator',
                'flink', 'kubelet', 'kubelet-cadvisor', 'kubelet-resource', 'cnpg',
                'victoria-logs', 'log-collector'}
    # D-ALERT-33: the backup copy follower is scraped exactly when beluga-data renders it (a
    # single-node lab turns both toggles off), with one static target per follower container (one per
    # followed path, labelled backup_path) that keeps only the offset gauge.
    follower = [d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'seaweedfs-backup-sync']
    if follower:
        expected.add('seaweedfs-backup-sync')
    require(set(jobs) == expected and len(scrape['scrape_configs']) == len(expected), 'scrape jobs drift')
    require(jobs['flink'].get('static_configs') == [
        {'targets': ['flink-cluster-metrics.streaming.svc.cluster.local:9249']}
    ], 'flink static scrape target drift')
    if follower:
        targets = follower_targets(follower[0])
        sync_svc = find(docs, 'Service', 'seaweedfs-backup-sync-metrics', 'storage')['spec']
        require(sync_svc.get('selector') == {'app': 'seaweedfs-backup-sync'} and
                sorted((p['port'], p['targetPort'], p['protocol']) for p in sync_svc.get('ports', [])) ==
                sorted((port, port, 'TCP') for _, port in targets),
                'seaweedfs-backup-sync-metrics Service drift (one port per follower container)')
        require(jobs['seaweedfs-backup-sync'].get('static_configs') == [
            {'targets': [f'seaweedfs-backup-sync-metrics.storage.svc.cluster.local:{port}'],
             'labels': {'backup_path': path}} for path, port in targets
        ] and jobs['seaweedfs-backup-sync'].get('metric_relabel_configs') == [
            {'source_labels': ['__name__'], 'action': 'keep', 'regex': 'SeaweedFS_filerSync_sync_offset'}
        ], 'seaweedfs-backup-sync scrape drift')
    require(jobs['strimzi-operator'].get('static_configs') == [
        {'targets': ['strimzi-operator-metrics.streaming.svc.cluster.local:8080']}
    ] and jobs['strimzi-operator'].get('metric_relabel_configs') == [
        {'source_labels': ['__name__'], 'action': 'keep', 'regex': 'strimzi_certificate_expiration_timestamp_ms'}
    ], 'strimzi-operator scrape drift')
    strimzi_svc = find(docs, 'Service', 'strimzi-operator-metrics', 'streaming')['spec']
    require(strimzi_svc.get('selector') == {'name': 'strimzi-cluster-operator'} and
            strimzi_svc.get('ports') == [{'name': 'metrics', 'port': 8080, 'targetPort': 8080, 'protocol': 'TCP'}],
            'strimzi-operator-metrics Service drift')
    flink_svc = find(docs, 'Service', 'flink-cluster-metrics', 'streaming')['spec']
    require(flink_svc.get('selector') == {'app': 'flink-cluster', 'component': 'jobmanager'} and
            flink_svc.get('ports') == [{'name': 'metrics', 'port': 9249, 'targetPort': 9249, 'protocol': 'TCP'}],
            'flink-cluster-metrics Service drift')
    flink_cfg = find(docs, 'FlinkDeployment', 'flink-cluster', 'streaming')['spec']['flinkConfiguration']
    require(flink_cfg.get('metrics.reporter.prom.factory.class') ==
            'org.apache.flink.metrics.prometheus.PrometheusReporterFactory' and
            flink_cfg.get('metrics.reporter.prom.port') == '9249', 'Flink Prometheus reporter config drift')
    for name, job in jobs.items():
        if name.startswith('kubelet') or name == 'cnpg':
            sd = job['kubernetes_sd_configs']
            require(len(sd) == 1 and sd[0]['api_server'] == 'https://kubernetes.default.svc', 'SD API drift')
            auth(sd[0])
            require(sd[0]['role'] == ('pod' if name == 'cnpg' else 'node'), 'SD role drift')
            require(bool(job.get('metric_relabel_configs')), 'metric cardinality filter missing')
            if name == 'cnpg':
                require(sd[0]['namespaces']['names'] == ['database', 'platform-system'], 'pod discovery scope')
                require(job['scheme'] == 'http', 'CNPG exporter scheme drift')
                require(any(r.get('regex') == '9187' and r.get('action') == 'keep'
                            for r in job['relabel_configs']), 'CNPG port filter missing')
            else:
                auth(job)
                path = {'kubelet': '/metrics', 'kubelet-cadvisor': '/metrics/cadvisor',
                        'kubelet-resource': '/metrics/resource'}[name]
                require(job['scheme'] == 'https' and job['metrics_path'] == path, 'kubelet endpoint drift')
                require(not any(r.get('target_label') == '__address__' for r in job['relabel_configs']),
                        'kubelet must retain node SD InternalIP:10250 address')
        elif name == 'log-collector':
            # ADR-0016: one Fluent Bit per node behind a headless Service, DNS discovery (no Kubernetes RBAC).
            require(job.get('dns_sd_configs') == [
                {'names': ['log-collector.log-collection.svc.cluster.local'], 'type': 'A', 'port': 2020}
            ] and job.get('metrics_path') == '/api/v2/metrics/prometheus', 'log-collector discovery drift')
        else:
            require(bool(job.get('static_configs')) and job.get('scheme', 'http') == 'http', 'static job drift')
            require(not any(k in job for k in ('tls_config', 'bearer_token', 'bearer_token_file')), 'static auth drift')

    validate_rule_inputs(data, selectors, jobs)
    validate_restart_owners(docs, data)
    validate_service_workloads(docs)
    validate_ca_consumers(docs)
    role = find(docs, 'ClusterRole', 'victoria-metrics-scraper', '')
    require(role['rules'] == [dict(apiGroups=[''], resources=['nodes'], verbs=['list', 'watch']),
                              dict(apiGroups=[''], resources=['nodes/metrics'], verbs=['get'])], 'RBAC scope drift')
    expected_bindings = {('ClusterRoleBinding', '', 'victoria-metrics-scraper'),
                         ('RoleBinding', 'database', 'victoria-metrics-pod-discovery'),
                         ('RoleBinding', 'platform-system', 'victoria-metrics-pod-discovery')}
    actual = set()
    for d in docs:
        if d['kind'] not in {'RoleBinding', 'ClusterRoleBinding'}:
            continue
        if not any(s.get('name') == 'victoria-metrics' and s.get('namespace') == 'platform-system'
                   for s in d.get('subjects', [])):
            continue
        key = (d['kind'], d['metadata'].get('namespace', ''), d['metadata']['name'])
        actual.add(key)
        require(d['subjects'] == [dict(kind='ServiceAccount', name='victoria-metrics', namespace='platform-system')],
                'RBAC subject drift')
        require(d['roleRef'] == dict(apiGroup='rbac.authorization.k8s.io',
                kind='ClusterRole' if key[0] == 'ClusterRoleBinding' else 'Role', name=key[2]), 'RBAC binding drift')
    require(actual == expected_bindings, 'RBAC bindings drift')
    for ns in ('database', 'platform-system'):
        require(find(docs, 'Role', 'victoria-metrics-pod-discovery', ns)['rules'] ==
                [dict(apiGroups=[''], resources=['pods'], verbs=['list', 'watch'])], 'pod RBAC drift')
    vm = find(docs, 'StatefulSet', 'victoria-metrics')['spec']['template']['spec']
    require(vm['serviceAccountName'] == 'victoria-metrics' and vm['automountServiceAccountToken'], 'VM SA missing')
    for name in ('vmalert', 'alertmanager'):
        pod = find(docs, 'Deployment', name)['spec']['template']
        container = pod['spec']['containers'][0]
        require(re.fullmatch(r'.+:[^@]+@sha256:[0-9a-f]{64}', container['image']), 'image not digest-pinned')
        require(bool(pod['metadata']['annotations'].get('checksum/config')), 'rollout checksum missing')
        require(pod['spec']['automountServiceAccountToken'] is False, 'unneeded SA token')
    validate_wiring(docs, find, CHART)
    sources = parsed(docs, 'grafana-provisioning', 'datasource.yaml')['datasources']
    prometheus = next(s for s in sources if s['uid'] == 'victoriametrics')
    require(prometheus['jsonData']['manageAlerts'] is True and
            prometheus['jsonData']['prometheusType'] == 'Prometheus', 'Grafana rules visibility missing')
    am = next(s for s in sources if s['uid'] == 'alertmanager')
    require(am['type'] == 'alertmanager' and am['jsonData'] ==
            dict(implementation='prometheus', handleGrafanaManagedAlerts=False), 'Grafana AM datasource drift')
    require(any(a.startswith('-vmalert.proxyURL=http://vmalert.platform-system.svc.cluster.local:')
                for a in vm['containers'][0]['args']), 'VM rules proxy missing')
    config = parsed(docs, 'alertmanager-config', 'alertmanager.yml')
    validate_memory_inhibition(config)
    require(config == expected_config, 'Alertmanager receiver/config differs from values')
    require(config['route']['group_by'] == ['alertname', 'namespace'], 'alert grouping drift')
    require(config['route']['receiver'] in {r['name'] for r in config['receivers']}, 'undefined receiver')
    return len(identities)


def self_test(docs, config):
    def corrupt_rule(d, field, value):
        cm = find(d, 'ConfigMap', 'vmalert-rules')['data']
        rules = yaml.safe_load(cm['pipeline.yml'])
        rules['groups'][0]['rules'][0][field] = value
        cm['pipeline.yml'] = yaml.safe_dump(rules)

    def corrupt_filesystem(d, old, new):
        data = find(d, 'ConfigMap', 'vmalert-rules')['data']
        data['storage.yml'] = data['storage.yml'].replace(old, new)

    def change_args(d, flag, replacement=None):
        args = find(d, 'Deployment', 'vmalert')['spec']['template']['spec']['containers'][0]['args']
        args[:] = [a for a in args if not a.startswith('-' + flag + '=')]
        if replacement is not None:
            args.append(f'-{flag}={replacement}')

    def corrupt_certificates(d, old, new):
        data = find(d, 'ConfigMap', 'vmalert-rules')['data']
        require(old in data['certificates.yml'], f'fixture anchor missing: {old}')
        data['certificates.yml'] = data['certificates.yml'].replace(old, new)

    def corrupt_node(d, old, new):
        cm = find(d, 'ConfigMap', 'vmalert-rules')['data']
        cm['pipeline.yml'] = cm['pipeline.yml'].replace(old, new)

    def corrupt_alert(d, alert, field, value=None, old=None):
        # Targeted: change one field of one named pipeline rule (`for` values repeat across rules).
        cm = find(d, 'ConfigMap', 'vmalert-rules')['data']
        rules = yaml.safe_load(cm['pipeline.yml'])
        rule = next(r for r in rules['groups'][0]['rules'] if r['alert'] == alert)
        if old is not None:
            require(old in rule[field], f'fixture anchor missing: {old}')
            value = rule[field].replace(old, value)
        rule[field] = value
        cm['pipeline.yml'] = yaml.safe_dump(rules)

    def corrupt_logs(d, old, new):
        data = find(d, 'ConfigMap', 'vmalert-rules')['data']
        require(old in data['logs.yml'], f'fixture anchor missing: {old}')
        data['logs.yml'] = data['logs.yml'].replace(old, new)

    mutations = [
        # #49: replay gate, threshold and first-sample semantics of the login failure alert.
        lambda d: corrupt_logs(d, '> 900', '> 0'),
        lambda d: corrupt_logs(d, '>= 10', '>= 100'),
        lambda d: corrupt_logs(d, 'increase_prometheus(', 'increase('),
        lambda d: corrupt_node(d, '< 15', '< 5'),
        lambda d: corrupt_node(d, '< 10', '< 1'),
        lambda d: corrupt_node(d, '[30m]) >= 3', '[30m]) >= 1'),
        lambda d: corrupt_node(d, 'max by (node)', 'max by (instance)'),
        lambda d: corrupt_node(d, 'pod=~', 'pod!~'),
        lambda d: find(d, 'ConfigMap', 'victoria-metrics-scrape')['data'].update(
            {'scrape.yml': find(d, 'ConfigMap', 'victoria-metrics-scrape')['data']['scrape.yml'].replace(
                'machine_memory_bytes;|', '')}),
        lambda d: corrupt_filesystem(d, ',device=~"/dev/.+"', ''),
        lambda d: corrupt_filesystem(d, ' > 1073741824', ''),
        lambda d: corrupt_filesystem(d, ' offset 30m or kubelet_evictions{job="kubelet"} * 0', ' offset 30m'),
        lambda d: find(d, 'ConfigMap', 'victoria-metrics-scrape')['data'].update(
            {'scrape.yml': find(d, 'ConfigMap', 'victoria-metrics-scrape')['data']['scrape.yml'].replace(
                '|kubelet_evictions', '')}),
        lambda d: change_args(d, 'notifier.url'),
        lambda d: change_args(d, 'rule', '/etc/vmalert/missing/*.yml'),
        lambda d: corrupt_rule(d, 'expr', 'vm_rows_inserted_total{job="unknown"} > 0'),
        lambda d: corrupt_rule(d, 'expr', 'cnpg_pg_replication_slots_typo > 1'),
        lambda d: corrupt_rule(d, 'for', ''),
        lambda d: corrupt_rule(d, 'labels', {}),
        lambda d: corrupt_rule(d, 'annotations', {}),
        lambda d: find(d, 'ConfigMap', 'vmalert-rules')['data'].update({'pipeline.yml': 'groups: ['}),
        lambda d: find(d, 'Deployment', 'vmalert')['spec']['template']['spec']['containers'][0].update(image='vm:v1'),
        lambda d: find(d, 'ClusterRole', 'victoria-metrics-scraper', '')['rules'][1].update(resources=['nodes/proxy']),
        lambda d: find(d, 'ConfigMap', 'alertmanager-config')['data'].update({'alertmanager.yml': 'receivers: []'}),
        lambda d: find(d, 'FlinkDeployment', 'flink-cluster', 'streaming')['spec']['flinkConfiguration'].update(
            {'metrics.reporter.prom.port': '9999'}),
        lambda d: find(d, 'Service', 'flink-cluster-metrics', 'streaming')['spec']['selector'].pop('component'),
        lambda d: find(d, 'ConfigMap', 'vmalert-rules')['data'].update(
            {'pipeline.yml': find(d, 'ConfigMap', 'vmalert-rules')['data']['pipeline.yml'].replace(
                'flink-ha-broken-checkpoint.md', 'cdc-slot-wal-retention.md')}),
        lambda d: find(d, 'ConfigMap', 'victoria-metrics-scrape')['data'].update(
            {'scrape.yml': find(d, 'ConfigMap', 'victoria-metrics-scrape')['data']['scrape.yml'].replace(
                '|container_start_time_seconds', '')}),
        lambda d: corrupt_filesystem(d, '> 900', '> 86400'),
        lambda d: corrupt_filesystem(d, 'max by (backup_path)', 'max'),
        # D-ALERT-35: certificate grace, floor, Ready selector and the rule file itself.
        lambda d: corrupt_certificates(d, '> 3600', '> 86400'),
        lambda d: corrupt_certificates(d, '< 604800', '< 86400'),
        lambda d: corrupt_certificates(d, ',condition="True"', ''),
        # cert-manager exports 0 for a never-issued Certificate; the `> 0` guards must stay.
        lambda d: corrupt_certificates(d, '(certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"} > 0)',
                                       'certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"}'),
        lambda d: corrupt_certificates(d, '(certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"} > 0)',
                                       'certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"}'),
        lambda d: corrupt_certificates(d, 'severity: critical', 'severity: warning'),
        lambda d: corrupt_certificates(d, 'certificate-lifecycle.md', 'cdc-slot-wal-retention.md'),
        lambda d: find(d, 'ConfigMap', 'vmalert-rules')['data'].pop('certificates.yml'),
        # D-ALERT-39: CNPG and Strimzi floors, the push window and the CA types.
        lambda d: corrupt_certificates(d, '< 432000', '< 691200'),
        lambda d: corrupt_certificates(d, '< 1209600', '< 2592000'),
        lambda d: corrupt_certificates(d, 'last_over_time(beluga', '(beluga'),
        lambda d: corrupt_certificates(d, 'type="client-ca"}', 'type="cluster-ca"}'),
        # D-ALERT-36: job filter, exclusions, per-Application aggregation, windows, severity and runbook.
        lambda d: corrupt_alert(d, 'ArgoCDAppOutOfSync', 'expr', '', 'job="argocd-application-controller",'),
        lambda d: corrupt_alert(d, 'ArgoCDAppUnhealthy', 'expr', '', 'job="argocd-application-controller",'),
        lambda d: corrupt_alert(d, 'ArgoCDAppOutOfSync', 'expr', '', ',sync_status!="Synced"'),
        lambda d: corrupt_alert(d, 'ArgoCDAppOutOfSync', 'expr', 'sync_status="OutOfSync"', 'sync_status!="Synced"'),
        lambda d: corrupt_alert(d, 'ArgoCDAppUnhealthy', 'expr', 'Degraded|Missing|Unknown|Progressing',
                                'Degraded|Missing|Unknown'),
        lambda d: corrupt_alert(d, 'ArgoCDAppUnhealthy', 'expr', 'health_status!="Healthy"',
                                'health_status=~"Degraded|Missing|Unknown"'),
        lambda d: corrupt_alert(d, 'ArgoCDAppUnhealthy', 'expr', 'Degraded|Missing', 'Degraded|Missing|Unknown'),
        lambda d: corrupt_alert(d, 'ArgoCDAppOutOfSync', 'expr', '', 'max by (namespace, name, project) '),
        lambda d: corrupt_alert(d, 'ArgoCDAppOutOfSync', 'for', '5m'),
        lambda d: corrupt_alert(d, 'ArgoCDAppUnhealthy', 'for', '30m'),
        lambda d: corrupt_alert(d, 'ArgoCDAppUnhealthy', 'labels', {'severity': 'info'}),
        lambda d: corrupt_node(d, 'gitops-state-recovery.md#symptoms-and-alerts', 'gitops-state-recovery.md'),
        lambda d: corrupt_node(d, 'ArgoCD Application {{ $labels.name }}', 'ArgoCD Application'),
    ]
    # D-ALERT-33: follower fixtures only where beluga-data renders the follower (a single-node lab
    # disables the copy and its scrape job, e.g. `--values` with the Colima settings), and the
    # extra-path fixtures only when there is a second follower container.
    sync = [d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'seaweedfs-backup-sync']
    sync_containers = len(sync[0]['spec']['template']['spec']['containers']) if sync else 0
    if sync_containers:
        mutations.extend([
            lambda d: find(d, 'Deployment', 'seaweedfs-backup-sync', 'storage')['spec']['template']['spec'][
                'containers'][0]['command'].remove('-metricsPort=9327'),
            lambda d: find(d, 'ConfigMap', 'victoria-metrics-scrape')['data'].update(
                {'scrape.yml': find(d, 'ConfigMap', 'victoria-metrics-scrape')['data']['scrape.yml'].replace(
                    "regex: 'SeaweedFS_filerSync_sync_offset'", "regex: '.*'")}),
        ])
    if sync_containers > 1:
        # The extra-path container's own target must exist (port + 1, labelled with its path).
        mutations.extend([
            lambda d: find(d, 'ConfigMap', 'victoria-metrics-scrape')['data'].update(
                {'scrape.yml': find(d, 'ConfigMap', 'victoria-metrics-scrape')['data']['scrape.yml'].replace(
                    'svc.cluster.local:9328', 'svc.cluster.local:9327')}),
            lambda d: find(d, 'Deployment', 'seaweedfs-backup-sync', 'storage')['spec']['template']['spec'][
                'containers'][1]['command'].__setitem__(2, '-metricsPort=9327'),
        ])
    for mutate in mutations:
        bad = copy.deepcopy(docs)
        mutate(bad)
        try:
            validate(bad, config)
        except (ValueError, KeyError, TypeError, yaml.YAMLError):
            continue
        raise ValueError('negative fixture unexpectedly passed')
    for field in ('bearer_token_file', 'tls_config'):
        bad = copy.deepcopy(docs)
        cm = find(bad, 'ConfigMap', 'victoria-metrics-scrape')['data']
        scrape = yaml.safe_load(cm['scrape.yml'])
        next(j for j in scrape['scrape_configs'] if j['job_name'] == 'kubelet').pop(field)
        cm['scrape.yml'] = yaml.safe_dump(scrape)
        try:
            validate(bad, config)
        except ValueError:
            continue
        raise ValueError('missing auth/TLS fixture unexpectedly passed')
    override = copy.deepcopy(config)
    override['route']['receiver'] = 'owner-selected'
    override['receivers'] = [{'name': 'owner-selected'}]
    good = copy.deepcopy(docs)
    find(good, 'ConfigMap', 'alertmanager-config')['data']['alertmanager.yml'] = yaml.safe_dump(override)
    validate(good, override)
    print(f'PASS: {len(mutations) + 2} negative fixtures rejected (rules, YAML, RBAC, auth/TLS, pin, receiver, Flink, certificates'
          f'{", backup copy" if sync_containers else ""}); receiver override accepted')


def merge(base, override):
    result = copy.deepcopy(base)
    for key, value in override.items():
        result[key] = merge(result[key], value) if isinstance(result.get(key), dict) and isinstance(value, dict) else value
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--values', action='append', default=[])
    args = parser.parse_args()
    observability = yaml.safe_load((CHART / 'values.yaml').read_text())['observability']
    for path in args.values:
        override = yaml.safe_load(Path(path).read_text()) or {}
        observability = merge(observability, override.get('observability', {}))
    # D-ALERT-32: with the receiver enabled the expected config is values plus the generated receiver/routes.
    cilium_enabled = observability.get('ciliumEntityEgress', True)
    combos = [('shop', ['--set', 'shopGenerator.enabled=true']), ('default', []), ('sso', ['-f', str(ROOT / 'gitops/values/sso.yaml')]),
              ('full', ['-f', str(ROOT / 'gitops/values/profile-full.yaml'),
                        '-f', str(ROOT / 'gitops/values/sso.yaml')]),
              ('kakao', ['-f', str(CHART / 'values-kakao.yaml'), '-f', str(ROOT / 'gitops/values/sso.yaml'),
                         '-f', str(ROOT / 'gitops/values/domain-kakao.yaml')])]
    # D-ALERT-34: the portal receiver ships enabled since the Manager image that serves the intake is pinned; render
    # and check it disabled too (Vagrant and Kakao values), with its own expected config.
    portal_off = ['--set', 'observability.alertmanager.portal.enabled=false']
    combos += [('portal-off', list(portal_off)), ('portal-off-kakao', ['-f', str(CHART / 'values-kakao.yaml'), '-f',
               str(ROOT / 'gitops/values/sso.yaml'), '-f', str(ROOT / 'gitops/values/domain-kakao.yaml'), *portal_off])]
    portal_off_observability = merge(observability, {'alertmanager': {'portal': {'enabled': False}}})
    # Colima single-node lab overrides (docs/colima-single-node.md; no values file is committed).
    combos += [('colima', ['--set', 'debezium.avoidControlPlane=false,flink.avoidControlPlane=false,'
                                    'seaweedfs.backupCopy.enabled=false,observability.seaweedfsBackupSync.enabled=false'])]
    for label, flags in combos:
        portal_off_combo = label.startswith('portal-off')
        alertmanager = (portal_off_observability if portal_off_combo else observability)['alertmanager']
        config = expected_alertmanager_config(alertmanager)
        for path in args.values:
            flags.extend(['-f', path])
        result = subprocess.run(['helm', 'template', 'beluga-platform', str(CHART), *flags],
                                capture_output=True, text=True, check=True,
                                env={**os.environ, 'KUBECONFIG': os.devnull})
        docs = [d for d in yaml.safe_load_all(result.stdout) if d]
        data = subprocess.run(['helm', 'template', 'beluga-data', str(ROOT / 'gitops/charts/beluga-data'), *flags],
                              capture_output=True, text=True, check=True,
                              env={**os.environ, 'KUBECONFIG': os.devnull})
        docs.extend(d for d in yaml.safe_load_all(data.stdout) if d)
        validate_network(docs, cilium_enabled)
        rule_count = validate(docs, config)
        validate_receiver_wiring(docs, alertmanager)
        if label == 'default':
            self_test(docs, config)
            if cilium_enabled:
                self_test_network(docs)
                disabled = subprocess.run(['helm', 'template', 'beluga-platform', str(CHART), *flags,
                                          '--set', 'observability.ciliumEntityEgress=false'],
                                         capture_output=True, text=True, check=True,
                                         env={**os.environ, 'KUBECONFIG': os.devnull})
                disabled_docs = [d for d in yaml.safe_load_all(disabled.stdout) if d]
                disabled_docs.extend(d for d in yaml.safe_load_all(data.stdout) if d)
                validate_network(disabled_docs, False)
                print('PASS non-Cilium opt-out: no entity policy; pod network paths retained')
        scrape_jobs = len(parsed(docs, 'victoria-metrics-scrape', 'scrape.yml')['scrape_configs'])
        print(f'PASS {label}: {rule_count} rules, {scrape_jobs} scrape jobs, least-privilege RBAC, pinned images, receiver + Cilium/network contracts')
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, OSError, yaml.YAMLError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f'FAIL alerting pipeline: {exc}') from exc
