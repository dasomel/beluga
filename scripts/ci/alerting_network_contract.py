"""Offline alerting network paths and Cilium identity regression fixtures."""
from __future__ import annotations

import copy

CNP_NAME = 'victoria-metrics-entity-egress'
ENTITY_SPEC = {
    'endpointSelector': {'matchLabels': {'app': 'victoria-metrics'}},
    'egress': [
        {'toEntities': ['kube-apiserver'], 'toPorts': [{'ports': [
            {'port': '6443', 'protocol': 'TCP'}, {'port': '443', 'protocol': 'TCP'}]}]},
        {'toEntities': ['host', 'remote-node'], 'toPorts': [{'ports': [
            {'port': '10250', 'protocol': 'TCP'}]}]},
    ],
}


# D-SHOP-6: allow only the new generator's exact selectors/destinations beside VM.
# Cost: policy edits need a reviewed contract update; escape hatch: disable shopGenerator.
def tcp(port):
    return [{'ports': [{'port': str(port), 'protocol': 'TCP'}]}]


SHOP_SPECS = {
    'shop-gen-db-ingress': {
        'endpointSelector': {'matchLabels': {'cnpg.io/cluster': 'postgres-main'}},
        'enableDefaultDeny': {'ingress': False},
        'ingress': [{'fromEndpoints': [{'matchLabels': {
            'k8s:io.kubernetes.pod.namespace': 'database', 'app': 'shop-gen'}}],
            'toPorts': tcp(5432)}],
    },
    'shop-gen-egress': {
        'endpointSelector': {'matchLabels': {'app': 'shop-gen'}},
        'egress': [
            {'toEndpoints': [{'matchLabels': {
                'k8s:io.kubernetes.pod.namespace': 'database', 'cnpg.io/cluster': 'postgres-main'}}],
                'toPorts': tcp(5432)},
            {'toEndpoints': [{'matchLabels': {
                'k8s:io.kubernetes.pod.namespace': 'kube-system', 'k8s:k8s-app': 'kube-dns'}}],
                'toPorts': [{'ports': [{'port': '53', 'protocol': 'ANY'}],
                             'rules': {'dns': [{'matchPattern': '*'}]}}]},
            {'toFQDNs': [{'matchName': 'pypi.org'}, {'matchName': 'files.pythonhosted.org'}],
                'toPorts': tcp(443)},
        ],
    },
}


# D-NP-ORCH-1 (#125): the Airflow pod's KubernetesPodOperator reaches only the API server entity.
# Cost: a policy edit needs this contract updated; escape hatch: git revert the orchestration default-deny.
ORCH_SPECS = {
    'airflow-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'app': 'airflow'}},
        'egress': [{'toEntities': ['kube-apiserver'], 'toPorts': [{'ports': [
            {'port': '6443', 'protocol': 'TCP'}, {'port': '443', 'protocol': 'TCP'}]}]}],
    },
}


# D-NP-ANA-2 (#125): Superset's pod-start package install reaches only the two package-index hosts, with the DNS
# rule the FQDN allow needs (same shape as shop-gen-egress). Cost: a policy edit needs this contract updated;
# escape hatch: revert the analytics default-deny commit.
ANALYTICS_SPECS = {
    'superset-package-index-egress': {
        'endpointSelector': {'matchLabels': {'app': 'superset'}},
        'egress': [
            {'toEndpoints': [{'matchLabels': {
                'k8s:io.kubernetes.pod.namespace': 'kube-system', 'k8s:k8s-app': 'kube-dns'}}],
                'toPorts': [{'ports': [{'port': '53', 'protocol': 'ANY'}],
                             'rules': {'dns': [{'matchPattern': '*'}]}}]},
            {'toFQDNs': [{'matchName': 'pypi.org'}, {'matchName': 'files.pythonhosted.org'}],
                'toPorts': tcp(443)},
        ],
    },
}

# D-NP-DB-1 (#125): the CNPG instance manager and the barman-cloud sidecar of postgres-main reach only the API server
# entity. Cost: a policy edit needs this contract updated; escape hatch: revert the database default-deny commit.
DATABASE_SPECS = {
    'postgres-main-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'cnpg.io/cluster': 'postgres-main'}},
        'egress': [{'toEntities': ['kube-apiserver'], 'toPorts': [{'ports': [
            {'port': '6443', 'protocol': 'TCP'}, {'port': '443', 'protocol': 'TCP'}]}]}],
    },
}

# D-NP-STR-1 (#125): under the streaming default-deny the Strimzi cluster/entity operators and the Flink
# cluster/operator reach only the API server entity, and clickstream-gen only the two package index hosts.
# Cost: a policy edit needs this contract updated; escape hatch: revert the streaming default-deny commit.
_API_EGRESS = [{'toEntities': ['kube-apiserver'], 'toPorts': [{'ports': [
    {'port': '6443', 'protocol': 'TCP'}, {'port': '443', 'protocol': 'TCP'}]}]}]
STREAMING_ENTITY_SPECS = {
    'strimzi-operator-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'strimzi.io/kind': 'cluster-operator'}}, 'egress': _API_EGRESS},
    'kafka-entity-operator-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'strimzi.io/name': 'beluga-kafka-entity-operator'}}, 'egress': _API_EGRESS},
    'kafka-broker-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'strimzi.io/name': 'beluga-kafka-kafka'}}, 'egress': _API_EGRESS},
    'flink-cluster-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'app': 'flink-cluster'}}, 'egress': _API_EGRESS},
    'flink-operator-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'app.kubernetes.io/name': 'flink-kubernetes-operator'}}, 'egress': _API_EGRESS},
}
STREAMING_FQDN_SPECS = {
    'clickstream-gen-package-index-egress': {
        'endpointSelector': {'matchLabels': {'app': 'clickstream-gen'}},
        'egress': [
            {'toEndpoints': [{'matchLabels': {'k8s:io.kubernetes.pod.namespace': 'kube-system', 'k8s:k8s-app': 'kube-dns'}}],
             'toPorts': [{'ports': [{'port': '53', 'protocol': 'ANY'}], 'rules': {'dns': [{'matchPattern': '*'}]}}]},
            {'toFQDNs': [{'matchName': 'pypi.org'}, {'matchName': 'files.pythonhosted.org'}],
             'toPorts': [{'ports': [{'port': '443', 'protocol': 'TCP'}]}]},
        ],
    },
}
STREAMING_SPECS = {**STREAMING_ENTITY_SPECS, **STREAMING_FQDN_SPECS}

# D-NP-CM-1 (#125): under the cert-manager default-deny the three cert-manager pods reach only the API server entity,
# and only the API server (host/kube-apiserver on its own node, remote-node from a worker, observed live 2026-12-04
# with a server-side dry-run) reaches the webhook, on its admission port only. Cost: a policy edit needs this contract
# updated; escape hatch: revert the cert-manager default-deny commit.
CERT_MANAGER_SPECS = {
    'cert-manager-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'app.kubernetes.io/instance': 'cert-manager'}}, 'egress': _API_EGRESS},
    'cert-manager-webhook-apiserver-ingress': {
        'endpointSelector': {'matchLabels': {'app.kubernetes.io/component': 'webhook',
                                             'app.kubernetes.io/instance': 'cert-manager'}},
        'ingress': [{'fromEntities': ['kube-apiserver', 'host', 'remote-node'],
                     'toPorts': [{'ports': [{'port': '10250', 'protocol': 'TCP'}]}]}]},
}

# D-NP-ARGO-1 (#125): under the argocd default-deny six ArgoCD pods reach only the API server entity (the repo-server
# is not among them) and the repo-server alone reaches github.com through the DNS proxy. Cost: a policy edit needs
# this contract updated; escape hatch: argocd.ciliumPolicies=false or revert the argocd default-deny commit.
ARGOCD_API_USERS = ['argocd-application-controller', 'argocd-applicationset-controller', 'argocd-dex-server',
                    'argocd-notifications-controller', 'argocd-redis', 'argocd-server']
ARGOCD_ENTITY_SPECS = {
    'beluga-argocd-kube-apiserver-egress': {
        'endpointSelector': {'matchExpressions': [{'key': 'app.kubernetes.io/name', 'operator': 'In',
                                                   'values': ARGOCD_API_USERS}]},
        'egress': _API_EGRESS},
}
ARGOCD_FQDN_SPECS = {
    'beluga-argocd-repo-server-github-egress': {
        'endpointSelector': {'matchLabels': {'app.kubernetes.io/name': 'argocd-repo-server'}},
        'egress': [
            {'toEndpoints': [{'matchLabels': {'k8s:io.kubernetes.pod.namespace': 'kube-system', 'k8s:k8s-app': 'kube-dns'}}],
             'toPorts': [{'ports': [{'port': '53', 'protocol': 'ANY'}], 'rules': {'dns': [{'matchPattern': '*'}]}}]},
            {'toFQDNs': [{'matchName': 'github.com'}],
             'toPorts': [{'ports': [{'port': '443', 'protocol': 'TCP'}]}]},
        ],
    },
}
ARGOCD_SPECS = {**ARGOCD_ENTITY_SPECS, **ARGOCD_FQDN_SPECS}

# D-NP-PS-1 (#125): under the platform-system default-deny the APISIX ingress controller, manager-domain-api and the
# internal-ca-distribution hook, and the manager-db instance pods, reach only the API server entity; manager-domain-api
# alone reaches api.github.com through the DNS proxy. VictoriaMetrics keeps CNP_NAME. Cost: a policy edit needs this
# contract updated; escape hatch: platformSystem.ciliumPolicies=false or revert the platform-system default-deny.
PLATFORM_SYSTEM_API_USERS = ['apisix-ingress-controller', 'cnpg-cert-expiry', 'internal-ca-distribution',
                             'manager-domain-api']
PLATFORM_SYSTEM_ENTITY_SPECS = {
    'platform-system-kube-apiserver-egress': {
        'endpointSelector': {'matchExpressions': [{'key': 'app', 'operator': 'In',
                                                   'values': PLATFORM_SYSTEM_API_USERS}]},
        'egress': _API_EGRESS},
    'manager-db-kube-apiserver-egress': {
        'endpointSelector': {'matchLabels': {'cnpg.io/cluster': 'manager-db'}}, 'egress': _API_EGRESS},
}
PLATFORM_SYSTEM_FQDN_SPECS = {
    'manager-domain-api-github-egress': {
        'endpointSelector': {'matchLabels': {'app': 'manager-domain-api'}},
        'egress': [
            {'toEndpoints': [{'matchLabels': {'k8s:io.kubernetes.pod.namespace': 'kube-system', 'k8s:k8s-app': 'kube-dns'}}],
             'toPorts': [{'ports': [{'port': '53', 'protocol': 'ANY'}], 'rules': {'dns': [{'matchPattern': '*'}]}}]},
            {'toFQDNs': [{'matchName': 'api.github.com'}],
             'toPorts': [{'ports': [{'port': '443', 'protocol': 'TCP'}]}]},
        ],
    },
}
PLATFORM_SYSTEM_SPECS = {**PLATFORM_SYSTEM_ENTITY_SPECS, **PLATFORM_SYSTEM_FQDN_SPECS}
# VictoriaMetrics scrape port per ArgoCD pod (files/observability/scrape.yml), each admitted only from VM.
ARGOCD_METRICS = {
    'beluga-argocd-application-controller-ingress': ('argocd-application-controller', 8082),
    'beluga-argocd-server-ingress': ('argocd-server', 8083),
    'beluga-argocd-repo-server-ingress': ('argocd-repo-server', 8084),
    'beluga-argocd-notifications-controller-ingress': ('argocd-notifications-controller', 9001),
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def policy(docs, name, namespace='platform-system'):
    matches = [d for d in docs if d['kind'] == 'NetworkPolicy'
               and d['metadata']['name'] == name
               and d['metadata'].get('namespace') == namespace]
    require(len(matches) == 1, f'NetworkPolicy/{namespace}/{name}: expected one policy')
    return matches[0]['spec']


def peer(app):
    return {'podSelector': {'matchLabels': {'app': app}}}


def validate_network(docs, cilium_enabled=True):
    # D-ALERT-14: disallow CIDR shortcuts for node/API ports across both charts.
    # Cost: CIDR-based HTTPS needs review; escape: use identity-aware Cilium rules.
    for doc in docs:
        if doc['kind'] != 'NetworkPolicy':
            continue
        for rule in doc['spec'].get('egress', []):
            if not any('ipBlock' in dest for dest in rule.get('to', [])):
                continue
            ports = rule.get('ports', [])
            for port in (443, 6443, 10250):
                hits = not ports or any(
                    p.get('protocol', 'TCP') == 'TCP' and
                    (p.get('port') is None or (str(p['port']).isdigit() and
                     int(p['port']) <= port <= int(p.get('endPort', p['port']))))
                    for p in ports)
                require(not hits, f"{doc['metadata']['name']}: ipBlock cannot select node/API identities on {port}")
    # D-ALERT-19: additive policies can bypass a correct named policy. Inspect
    # all CNPs and exact receiver peers. Cost: new CNPs need review; escape:
    # extend this contract with an explicit, least-privilege policy allow-list.
    def check_entities(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key in {'toEntities', 'fromEntities'}:
                    require(not set(child) & {'world', 'cluster', 'all'}, 'broad Cilium entity')
                check_entities(child)
        elif isinstance(value, list):
            for child in value:
                check_entities(child)

    cnps = []
    seen = set()
    for cnp in (d for d in docs if d['kind'] == 'CiliumNetworkPolicy'):
        check_entities(cnp)
        name = cnp['metadata']['name']
        require(name not in seen, 'duplicate CiliumNetworkPolicy')
        seen.add(name)
        if name in SHOP_SPECS:
            require(cnp['apiVersion'] == 'cilium.io/v2' and
                    cnp['metadata'].get('namespace') == 'database' and
                    cnp.get('spec') == SHOP_SPECS[name] and 'specs' not in cnp,
                    'shop generator network policy drift')
        elif name in ORCH_SPECS:
            require(cnp['apiVersion'] == 'cilium.io/v2' and
                    cnp['metadata'].get('namespace') == 'orchestration' and
                    cnp.get('spec') == ORCH_SPECS[name] and 'specs' not in cnp,
                    'orchestration network policy drift')
        elif name in ANALYTICS_SPECS:
            require(cnp['apiVersion'] == 'cilium.io/v2' and
                    cnp['metadata'].get('namespace') == 'analytics' and
                    cnp.get('spec') == ANALYTICS_SPECS[name] and 'specs' not in cnp,
                    'analytics network policy drift')
        elif name in DATABASE_SPECS:
            require(cnp['apiVersion'] == 'cilium.io/v2' and
                    cnp['metadata'].get('namespace') == 'database' and
                    cnp.get('spec') == DATABASE_SPECS[name] and 'specs' not in cnp,
                    'database network policy drift')
        elif name in STREAMING_SPECS:
            require(cnp['apiVersion'] == 'cilium.io/v2' and
                    cnp['metadata'].get('namespace') == 'streaming' and
                    cnp.get('spec') == STREAMING_SPECS[name] and 'specs' not in cnp,
                    'streaming network policy drift')
        elif name in CERT_MANAGER_SPECS:
            require(cnp['apiVersion'] == 'cilium.io/v2' and
                    cnp['metadata'].get('namespace') == 'cert-manager' and
                    cnp.get('spec') == CERT_MANAGER_SPECS[name] and 'specs' not in cnp,
                    'cert-manager network policy drift')
        elif name in ARGOCD_SPECS:
            require(cnp['apiVersion'] == 'cilium.io/v2' and
                    cnp['metadata'].get('namespace') == 'argocd' and
                    cnp.get('spec') == ARGOCD_SPECS[name] and 'specs' not in cnp,
                    'argocd network policy drift')
        elif name in PLATFORM_SYSTEM_SPECS:
            require(cnp['apiVersion'] == 'cilium.io/v2' and
                    cnp['metadata'].get('namespace') == 'platform-system' and
                    cnp.get('spec') == PLATFORM_SYSTEM_SPECS[name] and 'specs' not in cnp,
                    'platform-system network policy drift')
        else:
            require(name == CNP_NAME, 'unexpected CiliumNetworkPolicy')
            cnps.append(cnp)
    require(len(cnps) == int(cilium_enabled), 'Cilium entity egress flag/render drift')
    if cilium_enabled:
        cnp = cnps[0]
        require(cnp['apiVersion'] == 'cilium.io/v2' and
                cnp['metadata'].get('namespace') == 'platform-system' and
                cnp.get('spec') == ENTITY_SPEC and 'specs' not in cnp,
                'Cilium entity rules/VM-only selector drift')

    paths = [
        ('grafana', 'alertmanager', 9093),
        ('grafana', 'victoria-metrics', 8428),
        ('vmalert', 'victoria-metrics', 8428),
        ('victoria-metrics', 'vmalert', 8880),
        ('vmalert', 'alertmanager', 9093),
        ('victoria-metrics', 'grafana', 3000),
        ('cnpg-cert-expiry', 'victoria-metrics', 8428),  # D-ALERT-39
    ]
    for source, target, port in paths:
        for name, direction, key, app, selected in (
            (source + '-egress', 'egress', 'to', target, source),
            (target + '-ingress', 'ingress', 'from', source, target),
        ):
            spec = policy(docs, name)
            require(spec['podSelector'] == {'matchLabels': {'app': selected}}, f'{name}: selector drift')
            require(any(peer(app) in rule.get(key, []) and
                        {'protocol': 'TCP', 'port': port} in rule.get('ports', [])
                        for rule in spec.get(direction, [])), f'{source} -> {target}:{port}: missing {name}')
    for target, sources, port in (
        ('alertmanager', ['vmalert', 'grafana'], 9093),
        ('vmalert', ['victoria-metrics'], 8880),
    ):
        require(policy(docs, target + '-ingress')['ingress'] == [
            {'from': [peer(source) for source in sources], 'ports': [{'protocol': 'TCP', 'port': port}]}
        ], f'{target}-ingress: exact peer allow-list drift')
    metrics_rule = {'from': [peer('victoria-metrics')], 'ports': [{'protocol': 'TCP', 'port': 9187}]}
    db = policy(docs, 'manager-db-ingress')
    require(db['podSelector'] == {'matchLabels': {'cnpg.io/cluster': 'manager-db'}} and
            [r for r in db['ingress'] if peer('victoria-metrics') in r.get('from', [])] == [metrics_rule],
            'manager-db-ingress: expected VM-only 9187 rule')
    vm = policy(docs, 'victoria-metrics-egress')
    destinations = [
        {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'database'}},
         'podSelector': {'matchLabels': {'cnpg.io/cluster': 'postgres-main'}}},
        {'podSelector': {'matchLabels': {'cnpg.io/cluster': 'manager-db'}}},
    ]
    require(any(r.get('to') == destinations and r.get('ports') == [{'protocol': 'TCP', 'port': 9187}]
                for r in vm['egress']), 'VM -> both CNPG exporters:9187 egress missing')
    # D-NP-DB-1 (#125): under the database default-deny the postgres-main exporter admits only VM on 9187.
    # Cost: a peer change needs this contract updated; escape hatch: revert the database default-deny commit.
    vm_peer = {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'platform-system'}},
               'podSelector': {'matchLabels': {'app': 'victoria-metrics'}}}
    pg = policy(docs, 'postgres-main-ingress', 'database')
    require(pg['podSelector'] == {'matchLabels': {'cnpg.io/cluster': 'postgres-main'}} and
            [r for r in pg['ingress'] if {'protocol': 'TCP', 'port': 9187} in r.get('ports', [])] ==
            [{'from': [vm_peer], 'ports': [{'protocol': 'TCP', 'port': 9187}]}],
            'postgres-main-ingress: expected VM-only 9187 rule')
    # D-NP-CM-1 (#125): under the cert-manager default-deny the metrics port admits only VM, and VM's egress names it.
    # Cost: a peer change needs this contract updated; escape hatch: revert the cert-manager default-deny commit.
    if any(d['kind'] == 'NetworkPolicy' and d['metadata']['name'] == 'cert-manager-metrics-ingress' for d in docs):
        cm = policy(docs, 'cert-manager-metrics-ingress', 'cert-manager')
        require(cm['podSelector'] == {'matchLabels': {'app.kubernetes.io/instance': 'cert-manager'}} and
                cm['ingress'] == [{'from': [vm_peer], 'ports': [{'protocol': 'TCP', 'port': 9402}]}],
                'cert-manager-metrics-ingress: expected VM-only 9402 rule')
        cm_dest = [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'cert-manager'}}}]
        require(any(r.get('to') == cm_dest and r.get('ports') == [{'protocol': 'TCP', 'port': 9402}]
                    for r in vm['egress']), 'VM -> cert-manager:9402 egress missing')
    # D-NP-ARGO-1 (#125): under the argocd default-deny each ArgoCD metrics port admits only VM, and VM's egress names
    # all four. Cost: a peer change needs this contract updated; escape hatch: revert the argocd default-deny commit.
    if any(d['kind'] == 'NetworkPolicy' and d['metadata']['name'] in ARGOCD_METRICS for d in docs):
        for np_name, (selected, port) in ARGOCD_METRICS.items():
            spec = policy(docs, np_name, 'argocd')
            on_port = [r for r in spec['ingress'] if {'protocol': 'TCP', 'port': port} in r.get('ports', [])]
            require(spec['podSelector'] == {'matchLabels': {'app.kubernetes.io/name': selected}} and
                    on_port == [{'from': [vm_peer], 'ports': [{'protocol': 'TCP', 'port': port}]}],
                    f'{np_name}: expected VM-only {port} rule')
        argo_dest = [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'argocd'}}}]
        require(any(r.get('to') == argo_dest and r.get('ports') == [
            {'protocol': 'TCP', 'port': p} for p in (8082, 8083, 8084, 9001)] for r in vm['egress']),
            'VM -> argocd metrics egress missing')
    # D-NP-IAM-1 (#125): under the iam default-deny OPA's single port 8181 (Trino authz API and /metrics) admits
    # exactly Trino and VM, and VM's egress names it. Cost: a peer change needs this contract updated; escape hatch:
    # revert the iam default-deny commit.
    if any(d['kind'] == 'NetworkPolicy' and d['metadata']['name'] == 'opa-ingress' for d in docs):
        opa = policy(docs, 'opa-ingress', 'iam')
        trino_peer = {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'analytics'}},
                      'podSelector': {'matchLabels': {'app': 'trino'}}}
        require(opa['podSelector'] == {'matchLabels': {'app': 'opa'}} and
                opa['ingress'] == [{'from': [trino_peer, vm_peer], 'ports': [{'protocol': 'TCP', 'port': 8181}]}],
                'opa-ingress: expected Trino and VM only on 8181')
        opa_dest = [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'iam'}},
                     'podSelector': {'matchLabels': {'app': 'opa'}}}]
        require(any(r.get('to') == opa_dest and r.get('ports') == [{'protocol': 'TCP', 'port': 8181}]
                    for r in vm['egress']), 'VM -> iam/opa:8181 egress missing')
    flink_dest = [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'streaming'}},
                   'podSelector': {'matchLabels': {'app': 'flink-cluster'}}}]
    require(any(r.get('to') == flink_dest and r.get('ports') == [{'protocol': 'TCP', 'port': 9249}]
                for r in vm['egress']), 'VM -> streaming/flink-cluster:9249 egress missing')
    flink_vm_peer = {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'platform-system'}},
                     'podSelector': {'matchLabels': {'app': 'victoria-metrics'}}}
    flink_metrics_rule = {'from': [flink_vm_peer], 'ports': [{'protocol': 'TCP', 'port': 9249}]}
    flink_np = policy(docs, 'flink-cluster-ingress', 'streaming')
    # D-ALERT-21: pin every ingress peer/port, including REST and internal metric queries.
    # Cost: peer/port changes need review; escape: update this explicit allow-list.
    flink_ingress = [
        flink_metrics_rule,
        {'from': [
            {'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'platform-system'}},
             'podSelector': {'matchLabels': {'app': app}}}
            for app in ('apisix', 'manager-domain-api')
        ] + [peer('flink-sql-submit'),
             {'podSelector': {'matchLabels': {'app.kubernetes.io/name': 'flink-kubernetes-operator'}}},
             peer('flink-cluster')], 'ports': [{'protocol': 'TCP', 'port': 8081}]},
        {'from': [peer('flink-cluster')], 'ports': [
            {'protocol': 'TCP', 'port': port} for port in (6121, 6122, 6123, 6124, 6125)]},
    ]
    require(flink_np['podSelector'] == {'matchLabels': {'app': 'flink-cluster'}} and
            flink_np['ingress'] == flink_ingress,
            'flink-cluster-ingress: exact peer/port allow-list drift')
    # D-ALERT-33: VM scrapes the backup copy follower only when beluga-data renders it, on the
    # metrics port only, and the follower admits only VM there. Cost: the two charts' toggles must
    # agree; escape: observability.seaweedfsBackupSync.enabled=false with seaweedfs.backupCopy off.
    sync_dest = [{'namespaceSelector': {'matchLabels': {'kubernetes.io/metadata.name': 'storage'}},
                  'podSelector': {'matchLabels': {'app': 'seaweedfs-backup-sync'}}}]
    sync_egress = [r for r in vm['egress'] if r.get('to') == sync_dest]
    follower = [d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] == 'seaweedfs-backup-sync']
    require(bool(sync_egress) == bool(follower), 'VM -> storage/seaweedfs-backup-sync egress and the follower disagree')
    if follower:
        # One metrics port per follower container (one per followed path), all of them and nothing else.
        ports = [{'protocol': 'TCP', 'port': port} for _, port in follower_targets(follower[0])]
        require(sync_egress == [{'to': sync_dest, 'ports': ports}],
                'VM -> seaweedfs-backup-sync metrics egress drift')
        sync_np = policy(docs, 'seaweedfs-backup-sync-metrics-ingress', 'storage')
        require(sync_np['podSelector'] == {'matchLabels': {'app': 'seaweedfs-backup-sync'}} and
                sync_np['ingress'] == [{'from': [flink_vm_peer], 'ports': ports}],
                'seaweedfs-backup-sync-metrics-ingress: exact VM-only allow-list drift')


def follower_targets(deployment):
    """D-ALERT-33: (followed path, metrics port) per filer.sync container of seaweedfs-backup-sync.

    Each container must run with -metricsPort equal to its declared `metrics*` containerPort, and the
    ports must be distinct (the containers share the pod network)."""
    targets = []
    for container in deployment['spec']['template']['spec']['containers']:
        args = dict(a.split('=', 1) for a in container['command'] if a.startswith('-') and '=' in a)
        require('-metricsPort' in args and '-a.path' in args, f"{container['name']}: -metricsPort/-a.path missing")
        port = int(args['-metricsPort'])
        declared = [p['containerPort'] for p in container.get('ports', []) if p['name'].startswith('metrics')]
        require(declared == [port], f"{container['name']}: metrics containerPort drift")
        targets.append((args['-a.path'], port))
    require(len({port for _, port in targets}) == len(targets), 'follower metrics ports collide')
    return targets


def self_test_network(docs):
    mutations = [
        lambda d: d.remove(next(r for r in d if r['kind'] == 'CiliumNetworkPolicy'
                               and r['metadata']['name'] == CNP_NAME)),
        lambda d: next(r for r in d if r['kind'] == 'CiliumNetworkPolicy'
                       and r['metadata']['name'] == CNP_NAME)['spec'].update(endpointSelector={}),
        lambda d: next(r for r in d if r['kind'] == 'CiliumNetworkPolicy'
                       and r['metadata']['name'] == CNP_NAME)['spec']['egress'][0].update(toEntities=['world']),
        lambda d: next(r for r in d if r['kind'] == 'CiliumNetworkPolicy'
                       and r['metadata']['name'] == CNP_NAME)['spec']['egress'][1]['toPorts'][0]['ports'].append(
                           {'port': '5432', 'protocol': 'TCP'}),
    ]
    for entity in ('world', 'cluster', 'all'):
        for direction in ('toEntities', 'fromEntities'):
            mutations.append(lambda d, e=entity, key=direction: d.append({
                'kind': 'CiliumNetworkPolicy', 'metadata': {'name': 'regression'},
                'specs': [{'egress' if key == 'toEntities' else 'ingress': [{key: [e]}]}]}))
    mutations.append(lambda d: d.append({
        'kind': 'CiliumNetworkPolicy', 'metadata': {'name': 'unexpected'}, 'spec': {}}))
    for name in ('alertmanager-ingress', 'vmalert-ingress'):
        mutations.append(lambda d, n=name: policy(d, n)['ingress'][0]['from'].append({'namespaceSelector': {}}))
        mutations.append(lambda d, n=name: policy(d, n)['ingress'].append({'from': [{'namespaceSelector': {}}]}))
    for port in (443, 6443, 10250):
        mutations.append(lambda d, p=port: d.append({
            'kind': 'NetworkPolicy', 'metadata': {'name': 'regression', 'namespace': 'database'},
            'spec': {'egress': [{'to': [{'ipBlock': {'cidr': '10.0.0.0/8'}}],
                                 'ports': [{'port': p}]}]}}))
    for name, direction, app in (
        ('grafana-egress', 'egress', 'alertmanager'),
        ('alertmanager-ingress', 'ingress', 'grafana'),
        ('vmalert-egress', 'egress', 'victoria-metrics'),
        ('victoria-metrics-ingress', 'ingress', 'vmalert'),
        ('victoria-metrics-egress', 'egress', 'vmalert'),
        ('vmalert-ingress', 'ingress', 'victoria-metrics'),
        ('manager-db-ingress', 'ingress', 'victoria-metrics'),
    ):
        def remove_path(d, n=name, direction=direction, app=app):
            spec = policy(d, n)
            key = 'to' if direction == 'egress' else 'from'
            spec[direction] = [r for r in spec[direction] if peer(app) not in r.get(key, [])]
        mutations.append(remove_path)
    mutations.extend([
        lambda d: policy(d, 'victoria-metrics-egress').update(
            egress=[r for r in policy(d, 'victoria-metrics-egress')['egress']
                    if {'protocol': 'TCP', 'port': 9249} not in r.get('ports', [])]),
        lambda d: policy(d, 'flink-cluster-ingress', 'streaming').update(
            ingress=[r for r in policy(d, 'flink-cluster-ingress', 'streaming')['ingress']
                     if {'protocol': 'TCP', 'port': 9249} not in r.get('ports', [])]),
        lambda d: policy(d, 'flink-cluster-ingress', 'streaming')['ingress'][0]['from'].append(
            {'namespaceSelector': {}}),
    ])
    mutations.extend([
        lambda d: next(r for r in policy(d, 'postgres-main-ingress', 'database')['ingress']
                       if {'protocol': 'TCP', 'port': 9187} in r['ports'])['from'].append({'namespaceSelector': {}}),
        lambda d: policy(d, 'postgres-main-ingress', 'database').update(
            ingress=[r for r in policy(d, 'postgres-main-ingress', 'database')['ingress']
                     if {'protocol': 'TCP', 'port': 9187} not in r['ports']]),
    ])
    mutations.extend([
        lambda d: policy(d, 'flink-cluster-ingress', 'streaming')['ingress'][1]['from'].append(
            peer('unexpected')),
        lambda d: policy(d, 'flink-cluster-ingress', 'streaming')['ingress'][2]['from'][0].update(
            namespaceSelector={}),
        lambda d: policy(d, 'flink-cluster-ingress', 'streaming')['ingress'][2].update(
            ports=[{'protocol': 'TCP', 'port': p} for p in (6121, 6122, 6123, 6124)]),
        lambda d: policy(d, 'flink-cluster-ingress', 'streaming')['ingress'][2]['ports'].append(
            {'protocol': 'TCP', 'port': 6126}),
    ])
    if any(d['kind'] == 'NetworkPolicy' and d['metadata']['name'] == 'cert-manager-metrics-ingress' for d in docs):
        mutations.extend([
            lambda d: policy(d, 'cert-manager-metrics-ingress', 'cert-manager')['ingress'][0]['from'].append(
                {'namespaceSelector': {}}),
            lambda d: policy(d, 'cert-manager-metrics-ingress', 'cert-manager')['ingress'][0]['ports'].append(
                {'protocol': 'TCP', 'port': 10250}),
            lambda d: policy(d, 'victoria-metrics-egress').update(
                egress=[r for r in policy(d, 'victoria-metrics-egress')['egress']
                        if {'protocol': 'TCP', 'port': 9402} not in r.get('ports', [])]),
        ])
    if any(d['kind'] == 'NetworkPolicy' and d['metadata']['name'] in ARGOCD_METRICS for d in docs):
        mutations.extend([
            lambda d: policy(d, 'beluga-argocd-server-ingress', 'argocd')['ingress'][1]['from'].append(
                {'namespaceSelector': {}}),
            lambda d: policy(d, 'beluga-argocd-repo-server-ingress', 'argocd')['ingress'][1]['ports'].append(
                {'protocol': 'TCP', 'port': 8081}),
            lambda d: policy(d, 'beluga-argocd-application-controller-ingress', 'argocd')['podSelector'].update(
                matchLabels={}),
            lambda d: policy(d, 'victoria-metrics-egress').update(
                egress=[r for r in policy(d, 'victoria-metrics-egress')['egress']
                        if {'protocol': 'TCP', 'port': 8084} not in r.get('ports', [])]),
        ])
    if any(d['kind'] == 'NetworkPolicy' and d['metadata']['name'] == 'opa-ingress' for d in docs):
        mutations.extend([
            lambda d: policy(d, 'opa-ingress', 'iam')['ingress'][0]['from'].append({'namespaceSelector': {}}),
            lambda d: policy(d, 'opa-ingress', 'iam')['ingress'][0]['ports'].append({'protocol': 'TCP', 'port': 9000}),
            lambda d: policy(d, 'opa-ingress', 'iam')['podSelector'].update(matchLabels={}),
            lambda d: policy(d, 'victoria-metrics-egress').update(
                egress=[r for r in policy(d, 'victoria-metrics-egress')['egress']
                        if {'protocol': 'TCP', 'port': 8181} not in r.get('ports', [])]),
        ])
    sync_ingress = ('seaweedfs-backup-sync-metrics-ingress', 'storage')
    # D-ALERT-33: only where beluga-data renders the follower (disabled on a single-node lab).
    has_sync = any(d['kind'] == 'Deployment' and d['metadata']['name'] == 'seaweedfs-backup-sync' for d in docs)
    mutations.extend([] if not has_sync else [
        lambda d: policy(d, 'victoria-metrics-egress').update(
            egress=[r for r in policy(d, 'victoria-metrics-egress')['egress']
                    if r.get('to', [{}])[0].get('podSelector') != {'matchLabels': {'app': 'seaweedfs-backup-sync'}}]),
        lambda d: policy(d, *sync_ingress)['ingress'][0]['from'].append({'namespaceSelector': {}}),
        lambda d: policy(d, *sync_ingress)['ingress'][0]['ports'].append({'protocol': 'TCP', 'port': 8888}),
    ])
    for name in (*SHOP_SPECS, *ORCH_SPECS, *ANALYTICS_SPECS, *DATABASE_SPECS, *STREAMING_SPECS, *CERT_MANAGER_SPECS,
                 *ARGOCD_SPECS, *PLATFORM_SYSTEM_SPECS):
        if any(d['kind'] == 'CiliumNetworkPolicy' and d['metadata']['name'] == name for d in docs):
            mutations.append(lambda d, n=name: next(
                r for r in d if r['kind'] == 'CiliumNetworkPolicy' and r['metadata']['name'] == n
            )['spec'].update(endpointSelector={}))
    for name in (*ORCH_SPECS, *DATABASE_SPECS, *STREAMING_ENTITY_SPECS, 'cert-manager-kube-apiserver-egress',
                 *ARGOCD_ENTITY_SPECS, *PLATFORM_SYSTEM_ENTITY_SPECS):
        if any(d['kind'] == 'CiliumNetworkPolicy' and d['metadata']['name'] == name for d in docs):
            mutations.append(lambda d, n=name: next(
                r for r in d if r['kind'] == 'CiliumNetworkPolicy' and r['metadata']['name'] == n
            )['spec']['egress'][0]['toEntities'].append('host'))
    webhook = 'cert-manager-webhook-apiserver-ingress'
    if any(d['kind'] == 'CiliumNetworkPolicy' and d['metadata']['name'] == webhook for d in docs):
        def webhook_rule(d):
            return next(r for r in d if r['kind'] == 'CiliumNetworkPolicy'
                        and r['metadata']['name'] == webhook)['spec']['ingress'][0]
        mutations.extend([
            lambda d: webhook_rule(d)['fromEntities'].append('ingress'),
            lambda d: webhook_rule(d)['toPorts'][0]['ports'].append({'port': '9402', 'protocol': 'TCP'}),
            lambda d: webhook_rule(d).update(fromEndpoints=[{}]),
        ])
    argocd_api = 'beluga-argocd-kube-apiserver-egress'
    if any(d['kind'] == 'CiliumNetworkPolicy' and d['metadata']['name'] == argocd_api for d in docs):
        # The repo-server must never gain API access through the shared selector.
        mutations.append(lambda d: next(
            r for r in d if r['kind'] == 'CiliumNetworkPolicy' and r['metadata']['name'] == argocd_api
        )['spec']['endpointSelector']['matchExpressions'][0]['values'].append('argocd-repo-server'))
    ps_api = 'platform-system-kube-apiserver-egress'
    if any(d['kind'] == 'CiliumNetworkPolicy' and d['metadata']['name'] == ps_api for d in docs):
        # The gateway data plane must never gain API access (etcd left in #757) through the shared selector.
        for extra in ('apisix',):
            mutations.append(lambda d, e=extra: next(
                r for r in d if r['kind'] == 'CiliumNetworkPolicy' and r['metadata']['name'] == ps_api
            )['spec']['endpointSelector']['matchExpressions'][0]['values'].append(e))
    for name in (*ANALYTICS_SPECS, *STREAMING_FQDN_SPECS, *ARGOCD_FQDN_SPECS, *PLATFORM_SYSTEM_FQDN_SPECS):
        if any(d['kind'] == 'CiliumNetworkPolicy' and d['metadata']['name'] == name for d in docs):
            mutations.append(lambda d, n=name: next(
                r for r in d if r['kind'] == 'CiliumNetworkPolicy' and r['metadata']['name'] == n
            )['spec']['egress'][1]['toFQDNs'].append({'matchPattern': '*'}))
    for mutate in mutations:
        bad = copy.deepcopy(docs)
        mutate(bad)
        try:
            validate_network(bad)
        except ValueError:
            continue
        raise ValueError('network negative fixture unexpectedly passed')
    print(f'PASS: {len(mutations)} network negative fixtures rejected (CIDR, entities, selectors, both policy directions)')
