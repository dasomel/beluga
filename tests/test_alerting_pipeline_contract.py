"""Offline contract tests: the alerting checker and its contracts reject removed or drifted rules and inhibition."""
import copy
import importlib.util
import os
from pathlib import Path
import sys
import subprocess
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/ci'))
sys.path.insert(0, str(ROOT / 'scripts/common'))
from alerting_rule_contract import (live_selectors, validate_memory_inhibition, validate_rule_inputs,
                                    validate_ca_consumers, validate_service_workloads)

SPEC = importlib.util.spec_from_file_location('alerting_checker', ROOT / 'scripts/ci/check-alerting-pipeline.py')
CHECKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(CHECKER)


class AlertingPipelineContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        env = {**os.environ, 'KUBECONFIG': os.devnull}
        rendered = subprocess.check_output(['helm', 'template', 'beluga-platform',
                                           str(ROOT / 'gitops/charts/beluga-platform')], text=True, env=env)
        data = subprocess.check_output(['helm', 'template', 'beluga-data',
                                       str(ROOT / 'gitops/charts/beluga-data')], text=True, env=env)
        cls.docs = [d for d in yaml.safe_load_all(rendered + '\n---\n' + data) if d]
        cls.scrape = CHECKER.parsed(cls.docs, 'victoria-metrics-scrape', 'scrape.yml')

    def setUp(self):
        chart = ROOT / 'gitops/charts/beluga-platform'
        self.data = {p.name: p.read_text() for p in (chart / 'files/observability/rules').glob('*.yml')}
        self.jobs = {j['job_name']: j for j in self.scrape['scrape_configs']}
        self.config = yaml.safe_load((chart / 'values.yaml').read_text())['observability']['alertmanager']['config']

    def validate(self):
        validate_rule_inputs(self.data, live_selectors(ROOT), self.jobs)

    def test_shipped_contract(self):
        self.validate()
        validate_memory_inhibition(self.config)

    def test_checker_rejects_removed_rules(self):
        for alert in ('NodeMemoryLow', 'NodeMemoryMetricsMissing', 'ContainerRestartingFrequently',
                      'ArgoCDAppOutOfSync', 'ArgoCDAppUnhealthy'):
            with self.subTest(alert=alert):
                bad = copy.deepcopy(self.docs)
                data = CHECKER.find(bad, 'ConfigMap', 'vmalert-rules')['data']
                pipeline = yaml.safe_load(data['pipeline.yml'])
                pipeline['groups'][0]['rules'] = [r for r in pipeline['groups'][0]['rules'] if r['alert'] != alert]
                data['pipeline.yml'] = yaml.safe_dump(pipeline)
                with self.assertRaises(ValueError):
                    CHECKER.validate(bad, self.config)

    def test_checker_rejects_inhibition_removed_from_values_and_render(self):
        bad = copy.deepcopy(self.docs)
        config = copy.deepcopy(self.config)
        config.pop('inhibit_rules')
        CHECKER.find(bad, 'ConfigMap', 'alertmanager-config')['data']['alertmanager.yml'] = yaml.safe_dump(config)
        with self.assertRaisesRegex(ValueError, 'node memory inhibition'):
            CHECKER.validate(bad, config)

    def test_memory_absence_rule_drift_rejected(self):
        original = yaml.safe_load(self.data['pipeline.yml'])
        for field, value in (('expr', 'vector(1)'), ('for', '1m'), ('labels', {'severity': 'critical'})):
            with self.subTest(field=field):
                bad = copy.deepcopy(original)
                next(r for r in bad['groups'][0]['rules'] if r['alert'] == 'NodeMemoryMetricsMissing')[field] = value
                self.data['pipeline.yml'] = yaml.safe_dump(bad)
                with self.assertRaises(ValueError):
                    self.validate()

    def test_kubelet_eviction_rule_and_scrape_filter_drift_rejected(self):
        # D-ALERT-31: the series is absent until the first eviction, so the fallback to 0,
        # the window and the kubelet keep filter must not drift.
        original = yaml.safe_load(self.data['storage.yml'])
        for field, value in (('expr', 'kubelet_evictions{job="kubelet"} > 0'), ('for', '10m'),
                             ('labels', {'severity': 'info'})):
            with self.subTest(field=field):
                bad = copy.deepcopy(original)
                next(r for r in bad['groups'][0]['rules'] if r['alert'] == 'KubeletPodEvictions')[field] = value
                self.data['storage.yml'] = yaml.safe_dump(bad)
                with self.assertRaises(ValueError):
                    self.validate()
        self.data['storage.yml'] = yaml.safe_dump(original)
        self.validate()
        self.jobs = copy.deepcopy(self.jobs)
        self.jobs['kubelet']['metric_relabel_configs'][0]['regex'] = 'kubelet_volume_stats_(used|capacity|available)_bytes'
        with self.assertRaisesRegex(ValueError, 'keep filter'):
            self.validate()

    def test_certificate_rule_drift_rejected(self):
        # D-ALERT-35 (#47): grace, floor, Ready selector, window and severity are exact; the file must exist.
        original = yaml.safe_load(self.data['certificates.yml'])
        for alert, field, value in (
                ('CertificateNotReady', 'expr', 'certmanager_certificate_ready_status{job="cert-manager"} != 1'),
                ('CertificateNotReady', 'for', '1h'),
                ('CertificateRenewalOverdue', 'expr',
                 'time() - (certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"} > 0) > 86400'),
                ('CertificateExpiringSoon', 'expr',
                 '(certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"} > 0) - time() < 86400'),
                ('CertificateExpiringSoon', 'labels', {'severity': 'warning'}),
                # Unguarded: cert-manager exports 0 for a never-issued Certificate, so these would fire at once.
                ('CertificateRenewalOverdue', 'expr',
                 'time() - certmanager_certificate_renewal_timestamp_seconds{job="cert-manager"} > 3600'),
                ('CertificateExpiringSoon', 'expr',
                 'certmanager_certificate_not_after_timestamp_seconds{job="cert-manager"} - time() < 604800')):
            with self.subTest(alert=alert, field=field):
                bad = copy.deepcopy(original)
                next(r for r in bad['groups'][0]['rules'] if r['alert'] == alert)[field] = value
                self.data['certificates.yml'] = yaml.safe_dump(bad)
                with self.assertRaises(ValueError):
                    self.validate()
        bad = copy.deepcopy(original)
        bad['groups'][0]['rules'].pop()
        self.data['certificates.yml'] = yaml.safe_dump(bad)
        with self.assertRaisesRegex(ValueError, 'certificate alerts'):
            self.validate()
        self.data.pop('certificates.yml')
        with self.assertRaisesRegex(ValueError, 'certificate rule file missing'):
            self.validate()
        self.data['certificates.yml'] = yaml.safe_dump(original)
        self.validate()

    def test_ca_staleness_rule_drift_rejected(self):
        # #47: every listed consumer is in the expression, compared with not_before of the right certificate.
        original = yaml.safe_load(self.data['certificates.yml'])
        rules = {r['alert']: r for r in original['groups'][0]['rules']}
        ca, leaf = rules['CAConsumerStartedBeforeCA'], rules['LeafConsumerStartedBeforeCertificate']
        for alert, field, value in (
                ('CAConsumerStartedBeforeCA', 'expr', ca['expr'].replace('not_before', 'not_after')),
                ('CAConsumerStartedBeforeCA', 'expr', ca['expr'].replace('name="beluga-internal-ca"', 'name="x"')),
                ('CAConsumerStartedBeforeCA', 'expr', ca['expr'].replace('superset', 'supersett')),
                ('CAConsumerStartedBeforeCA', 'for', '5m'),
                ('LeafConsumerStartedBeforeCertificate', 'expr', leaf['expr'].replace('<', '>')),
                ('LeafConsumerStartedBeforeCertificate', 'labels', {'severity': 'info'})):
            with self.subTest(alert=alert, field=field, value=value):
                bad = copy.deepcopy(original)
                next(r for r in bad['groups'][0]['rules'] if r['alert'] == alert)[field] = value
                self.data['certificates.yml'] = yaml.safe_dump(bad)
                with self.assertRaises(ValueError):
                    self.validate()

    def test_ca_consumers_follow_the_rendered_charts(self):
        # #47: a workload that mounts the CA ConfigMap without a selector in the alert fails.
        validate_ca_consumers(self.docs)
        env = {**os.environ, 'KUBECONFIG': os.devnull}
        full = []
        for chart in ('beluga-platform', 'beluga-data'):
            text = subprocess.check_output(
                ['helm', 'template', chart, str(ROOT / 'gitops/charts' / chart),
                 '-f', str(ROOT / 'gitops/values/sso.yaml'),
                 '-f', str(ROOT / 'gitops/values/profile-full.yaml')], text=True, env=env)
            full.extend(d for d in yaml.safe_load_all(text) if d)
        validate_ca_consumers(full, require_optional=True)

        def get(docs, kind, name):
            return next(d for d in docs if d['kind'] == kind and d['metadata']['name'] == name)

        def rejected(mutate, message):
            bad = copy.deepcopy(full)
            mutate(bad)
            with self.assertRaisesRegex(ValueError, message):
                validate_ca_consumers(bad, require_optional=True)

        def add(docs, kind, source='superset'):
            extra = copy.deepcopy(get(full, 'Deployment', source))
            extra['kind'] = kind
            extra['metadata']['name'] = 'new-client'
            docs.append(extra)

        def env_ref(docs):
            container = get(docs, 'Deployment', 'opa')['spec']['template']['spec']['containers'][0]
            container['env'] = [{'name': 'CA', 'valueFrom': {'configMapKeyRef': {
                'name': 'beluga-internal-ca', 'key': 'ca.crt'}}}]

        def projected(docs):
            spec = get(docs, 'Deployment', 'opa')['spec']['template']['spec']
            spec.setdefault('volumes', []).append(
                {'name': 'p', 'projected': {'sources': [{'configMap': {'name': 'beluga-internal-ca'}}]}})

        def second_mount(docs):
            spec = get(docs, 'Deployment', 'keycloak')['spec']['template']['spec']
            spec['containers'].append({'name': 'sidecar', 'volumeMounts': [{'name': 'internal-ca', 'mountPath': '/c'}]})

        for kind in ('Deployment', 'StatefulSet', 'DaemonSet'):
            rejected(lambda d, k=kind: add(d, k), 'new-client.*no selector')
        rejected(lambda d: add(d, 'FlinkDeployment'), 'new-client.*unsupported kind')
        rejected(env_ref, 'opa.*no selector')
        rejected(projected, 'opa.*no selector')
        rejected(second_mount, "keycloak.*no selector.*'sidecar'")
        rejected(lambda d: d.remove(get(d, 'Deployment', 'grafana')), 'grafana.*not rendered')
        rejected(lambda d: d.remove(get(d, 'Deployment', 'openmetadata')), 'openmetadata.*not rendered')
        rejected(lambda d: get(d, 'Deployment', 'superset')['spec']['template']['spec'].pop('volumes'),
                 'superset.*does not reference')
        rejected(lambda d: d.remove(get(d, 'Deployment', 'openldap')), 'openldap.*not rendered')
        # The declared CA reader must be the container (or init container) that mounts the CA in the render.
        def pod_spec(docs, name):
            return get(docs, 'Deployment', name)['spec']['template']['spec']

        rejected(lambda d: next(c for c in pod_spec(d, 'superset')['initContainers']
                                if c['name'] == 'build-ca-bundle').update(name='renamed'),
                 'superset.*reader initContainers/build-ca-bundle')
        rejected(lambda d: next(c for c in pod_spec(d, 'trino-coordinator')['initContainers']
                                if c['name'] == 'build-truststore').update(volumeMounts=[]),
                 'trino-coordinator.*reader initContainers/build-truststore')
        rejected(lambda d: pod_spec(d, 'keycloak')['containers'][0].update(
            volumeMounts=[m for m in pod_spec(d, 'keycloak')['containers'][0]['volumeMounts']
                          if m['name'] != 'internal-ca']), 'keycloak.*reader containers/keycloak')
        rejected(lambda d: pod_spec(d, 'superset')['containers'][0].setdefault('volumeMounts', []).append(
            {'name': 'internal-ca', 'mountPath': '/c'}), 'superset.*also reads')

        # A new Deployment that mounts a leaf Secret issued by cert-manager needs a decision.
        def leaf_copy(docs):
            extra = copy.deepcopy(get(full, 'Deployment', 'openldap'))
            extra['metadata']['name'] = 'new-server'
            docs.append(extra)

        def projected_leaf(docs):
            pod_spec(docs, 'opa').setdefault('volumes', []).append(
                {'name': 'p', 'projected': {'sources': [{'secret': {'name': 'apisix-gateway-tls-secret'}}]}})
            get(docs, 'Deployment', 'opa')['metadata']['namespace'] = 'platform-system'

        rejected(leaf_copy, 'new-server.*openldap-tls-secret')
        rejected(projected_leaf, 'opa.*apisix-gateway-tls-secret')
        # Jobs are short-lived and need no selector.
        jobs = copy.deepcopy(full)
        add(jobs, 'Job')
        validate_ca_consumers(jobs, require_optional=True)

    def test_cnpg_rule_and_scrape_filter_drift_rejected(self):
        # D-ALERT-37 (#5): windows, the 26h bound, the value-0 guard, the per-cluster absent() and the
        # plugin metric names are exact; the backup series must survive the scrape keep filter.
        original = yaml.safe_load(self.data['cnpg.yml'])
        rules = {r['alert']: r for r in original['groups'][0]['rules']}
        for alert, field, value in (
                ('CNPGBackupStale', 'expr', rules.get('CNPGBackupStale', {}).get('expr', '').replace(' > 0)', ')')),
                ('CNPGBackupStale', 'expr', rules['CNPGBackupStale']['expr'].replace('93600', '936000')),
                ('CNPGBackupStale', 'for', '10m'),
                ('CNPGDatabaseDown', 'expr', 'cnpg_collector_up{job="cnpg"} == 0'),
                ('CNPGBackupFailed', 'expr', rules['CNPGBackupFailed']['expr'].replace(
                    'barman_cloud_cloudnative_pg_io_', 'cnpg_collector_')),
                ('CNPGBackupNeverSucceeded', 'labels', {'severity': 'info'}),
                ('CNPGBackupMetricsMissing', 'for', '1d')):
            with self.subTest(alert=alert, field=field, value=value):
                bad = copy.deepcopy(original)
                next(r for r in bad['groups'][0]['rules'] if r['alert'] == alert)[field] = value
                self.data['cnpg.yml'] = yaml.safe_dump(bad)
                with self.assertRaises(ValueError):
                    self.validate()
        self.data.pop('cnpg.yml')
        with self.assertRaisesRegex(ValueError, 'CNPG rule file missing'):
            self.validate()
        self.data['cnpg.yml'] = yaml.safe_dump(original)
        self.validate()
        self.jobs = copy.deepcopy(self.jobs)
        self.jobs['cnpg']['metric_relabel_configs'][0]['regex'] = \
            'cnpg_pg_replication_slots_(pg_wal_lsn_diff|active)|cnpg_collector_pg_wal(_archive_status)?'
        with self.assertRaisesRegex(ValueError, 'CNPG keep filter'):
            self.validate()

    def test_argocd_rule_drift_rejected(self):
        # D-ALERT-36 (#14): job filter, exclusions, per-Application aggregation, window, severity and the
        # Application name in the summary are exact; no Application name may be matched.
        original = yaml.safe_load(self.data['pipeline.yml'])
        sync = 'argocd_app_info{job="argocd-application-controller",sync_status!="Synced"}'
        health = 'argocd_app_info{job="argocd-application-controller",health_status=~"Degraded|Missing|Unknown"}'
        for alert, field, value in (
                ('ArgoCDAppOutOfSync', 'expr', 'max by (namespace, name, project) (argocd_app_info{sync_status!="Synced"}) == 1'),
                ('ArgoCDAppOutOfSync', 'expr', 'max by (namespace, name, project) (argocd_app_info{job="argocd-application-controller"}) == 1'),
                ('ArgoCDAppOutOfSync', 'expr', f'{sync} == 1'),
                ('ArgoCDAppOutOfSync', 'expr', sync.replace('}', ',name="beluga-platform"}') + ' == 1'),
                ('ArgoCDAppOutOfSync', 'for', '10m'),
                ('ArgoCDAppOutOfSync', 'labels', {'severity': 'critical'}),
                ('ArgoCDAppOutOfSync', 'annotations', {'summary': 'ArgoCD Application not Synced'}),
                ('ArgoCDAppUnhealthy', 'expr', 'max by (namespace, name, project) (' +
                 health.replace('Unknown', 'Unknown|Progressing') + ') == 1'),
                ('ArgoCDAppUnhealthy', 'expr', 'max by (namespace, name, project) (' +
                 health.replace('|Unknown', '') + ') == 1'),
                ('ArgoCDAppUnhealthy', 'expr', 'max by (namespace, name, project) ('
                 'argocd_app_info{job="argocd-application-controller",health_status!="Healthy"}) == 1'),
                ('ArgoCDAppUnhealthy', 'for', '30m'),
                ('ArgoCDAppUnhealthy', 'labels', {'severity': 'info'})):
            with self.subTest(alert=alert, field=field, value=value):
                bad = copy.deepcopy(original)
                next(r for r in bad['groups'][0]['rules'] if r['alert'] == alert)[field] = value
                self.data['pipeline.yml'] = yaml.safe_dump(bad)
                with self.assertRaises(ValueError):
                    self.validate()
        self.data['pipeline.yml'] = yaml.safe_dump(original)
        self.validate()

    def test_argocd_selectors_are_live_checked_without_app_names(self):
        selectors = live_selectors(ROOT)
        for selector in ('argocd_app_info{job="argocd-application-controller"}',
                         'argocd_app_info{job="argocd-application-controller",sync_status!="Synced"}',
                         'argocd_app_info{job="argocd-application-controller",health_status=~"Degraded|Missing|Unknown"}'):
            self.assertIn(selector, selectors)
        self.assertFalse([s for s in selectors if s.startswith('argocd_app_info') and 'name=' in s])

    def test_service_down_rule_drift_rejected(self):
        # D-ALERT-38 (#14): selector, scrape gate, window, severity and the service label are exact per service;
        # the broker thresholds are exact; the file must exist.
        original = yaml.safe_load(self.data['services.yml'])
        rules = original['groups'][0]['rules']

        def mutate(index, field, value):
            bad = copy.deepcopy(original)
            bad['groups'][0]['rules'][index][field] = value
            self.data['services.yml'] = yaml.safe_dump(bad)
            with self.assertRaises(ValueError):
                self.validate()

        keycloak = next(i for i, r in enumerate(rules) if r['labels'].get('service') == 'keycloak')
        missing = next(i for i, r in enumerate(rules) if r['alert'] == 'KafkaBrokerMissing')
        quorum = next(i for i, r in enumerate(rules) if r['alert'] == 'KafkaQuorumLost')
        for index, field, value in (
                (keycloak, 'expr', rules[keycloak]['expr'].split(' and on()')[0]),
                (keycloak, 'expr', rules[keycloak]['expr'].replace('namespace="iam",', '')),
                (keycloak, 'for', '1h'),
                (keycloak, 'labels', {'severity': 'critical'}),
                (missing, 'expr', rules[missing]['expr'].replace('< 3', '< 2')),
                (missing, 'expr', rules[missing]['expr'].replace('< 3', '< 3 >= 2')),
                (missing, 'expr', rules[missing]['expr'].replace(' or vector(0)', '')),
                (quorum, 'expr', rules[quorum]['expr'].replace('>= 10', '>= 1')),
                (quorum, 'expr', rules[quorum]['expr'].split(' and on() ((')[0]),
                (quorum, 'for', '10m'),
                (missing, 'labels', {'severity': 'info', 'service': 'kafka', 'namespace': 'streaming'})):
            with self.subTest(index=index, field=field, value=value):
                mutate(index, field, value)
        bad = copy.deepcopy(original)
        bad['groups'][0]['rules'].pop(keycloak)
        self.data['services.yml'] = yaml.safe_dump(bad)
        with self.assertRaisesRegex(ValueError, 'service alerts'):
            self.validate()
        self.data.pop('services.yml')
        with self.assertRaisesRegex(ValueError, 'service rule file missing'):
            self.validate()

    def test_service_list_follows_the_rendered_charts(self):
        # D-ALERT-38: a listed container that is no longer rendered, an unlisted new workload and a changed
        # broker replica count must all fail.
        validate_service_workloads(self.docs)

        def rejected(mutate, message):
            bad = copy.deepcopy(self.docs)
            mutate(bad)
            with self.assertRaisesRegex(ValueError, message):
                validate_service_workloads(bad)

        def get(docs, kind, name):
            return next(d for d in docs if d['kind'] == kind and d['metadata']['name'] == name)

        def containers(docs, kind, name):
            return get(docs, kind, name)['spec']['template']['spec']['containers']

        rejected(lambda d: d.remove(get(d, 'Deployment', 'keycloak')), 'keycloak.*not rendered')
        rejected(lambda d: containers(d, 'Deployment', 'superset')[0].update(name='web'), 'superset.*not rendered')
        rejected(lambda d: get(d, 'StatefulSet', 'seaweedfs')['spec'].update(replicas=0), 'seaweedfs.*replicas')
        rejected(lambda d: get(d, 'KafkaNodePool', 'mixed')['spec'].update(replicas=5), 'replicas.*expected 3.*5')
        rejected(lambda d: get(d, 'KafkaNodePool', 'mixed')['metadata'].update(name='brokers'), 'KafkaNodePool')
        extra = copy.deepcopy(get(self.docs, 'Deployment', 'opa'))
        extra['metadata']['name'] = 'new-service'
        rejected(lambda d: d.append(extra), 'new-service.*neither')

    def test_certificate_inhibition_drift_rejected(self):
        # D-ALERT-35: ExpiringSoon inhibits RenewalOverdue for the same certificate only.
        for value in (['namespace'], ['name'], []):
            with self.subTest(equal=value):
                bad = copy.deepcopy(self.config)
                bad['inhibit_rules'][1]['equal'] = value
                with self.assertRaisesRegex(ValueError, 'certificate inhibition'):
                    validate_memory_inhibition(bad)
        bad = copy.deepcopy(self.config)
        bad['inhibit_rules'].pop(1)
        with self.assertRaisesRegex(ValueError, 'certificate inhibition'):
            validate_memory_inhibition(bad)

    def test_kafka_inhibition_drift_rejected(self):
        # D-ALERT-38: the more severe broker alert suppresses the lesser one; nothing else may be matched.
        kafka = [i for i, r in enumerate(self.config['inhibit_rules']) if 'Kafka' in r['source_matchers'][0]]
        self.assertEqual(len(kafka), 2)
        for index in kafka:
            for field, value in (('equal', []), ('target_matchers', ['service="kafka"']), (None, None)):
                with self.subTest(index=index, field=field):
                    bad = copy.deepcopy(self.config)
                    if field is None:
                        bad['inhibit_rules'].pop(index)
                    else:
                        bad['inhibit_rules'][index][field] = value
                    with self.assertRaisesRegex(ValueError, 'broker inhibition'):
                        validate_memory_inhibition(bad)

    def test_inhibition_required_even_with_matching_values_override(self):
        # D-ALERT-28: check semantics separately from values equality; cost: fixed
        # memory contract; escape: review together with a future aggregation change.
        for field, value in (('equal', ['instance']), ('equal', []),
                             ('source_matchers', ['severity="critical"']),
                             ('target_matchers', ['alertname="NodeMemoryLow"', 'severity="critical"'])):
            with self.subTest(field=field):
                bad = copy.deepcopy(self.config)
                bad['inhibit_rules'][0][field] = value
                with self.assertRaises(ValueError):
                    validate_memory_inhibition(bad)
        for remove in (lambda c: c.pop('inhibit_rules'), lambda c: c.update(inhibit_rules=[])):
            bad = copy.deepcopy(self.config)
            remove(bad)
            with self.assertRaises(ValueError):
                validate_memory_inhibition(bad)


if __name__ == '__main__':
    unittest.main()
