#!/usr/bin/env python3
"""#47: tests/52-ca-trust-freshness.sh against a stubbed kubectl and throwaway certificates. No cluster."""
import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts/common'))
from ca_consumers import CA_CONFIGMAP_NAMESPACES, CA_CONSUMERS  # noqa: E402

SCRIPT = ROOT / 'tests/52-ca-trust-freshness.sh'
AFTER, BEFORE = '2099-01-01T00:00:00Z', '2000-01-01T00:00:00Z'

STUB = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, sys
    args = sys.argv[1:]
    with open(os.environ['STUB_LOG'], 'a') as log:
        log.write(' '.join(args) + '\\n')
    if 'config' in args:
        print('apiVersion: v1')
        raise SystemExit(0)
    key = ' '.join(a for a in args if not a.startswith('--request-timeout'))
    state = json.load(open(os.environ['STUB_STATE']))
    if key not in state or state[key] is None:
        sys.stderr.write('Error from server (NotFound): %s\\n' % key)
        raise SystemExit(1)
    sys.stdout.write(state[key])
    ''')


def certificate(directory, name):
    key, crt = directory / f'{name}.key', directory / f'{name}.crt'
    subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '30', '-subj',
                    f'/CN={name}', '-keyout', str(key), '-out', str(crt)], check=True, capture_output=True)
    return crt.read_text()


SECRET = '-n cert-manager get secret beluga-internal-ca-secret -o jsonpath={.data.%s}'
COPIES = 'get configmap -A --field-selector metadata.name=beluga-internal-ca -o json'
ARGOCD = '-n argocd get configmap argocd-cm -o jsonpath={.data.oidc\\.config}'
OPTIONAL = '-n governance get deployment openmetadata --ignore-not-found -o name'


def pods(namespace):
    return f'-n {namespace} get pods -o json'


def copies(cas):
    return json.dumps({'items': [{'metadata': {'namespace': ns}, 'data': {'ca.crt': ca}}
                                 for ns, ca in cas.items()]})


def pod_list(*entries):
    return json.dumps({'items': [{'metadata': {'name': name, 'creationTimestamp': created},
                                  'status': {'phase': phase}} for name, created, phase in entries]})


def oidc(ca):
    return 'name: Keycloak\nissuer: https://sso.example/realms/beluga\nrootCA: |\n' + textwrap.indent(ca, '  ')


class CaTrustFreshnessTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.ca, cls.other = certificate(cls.tmp, 'current'), certificate(cls.tmp, 'previous')
        stub = cls.tmp / 'kubectl'
        stub.write_text(STUB)
        stub.chmod(0o755)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp)

    def state(self):
        encoded = base64.b64encode(self.ca.encode()).decode()
        state = {SECRET % 'tls\\.crt': encoded, SECRET % 'ca\\.crt': encoded,
                 COPIES: copies({ns: self.ca for ns in CA_CONFIGMAP_NAMESPACES}), ARGOCD: oidc(self.ca),
                 OPTIONAL: ''}
        for namespace in {c[0] for c in CA_CONSUMERS}:
            state[pods(namespace)] = pod_list(*[
                (f'{w}-bcdfg24567-bcdfg', AFTER, 'Running') for ns, w, _ in CA_CONSUMERS
                if ns == namespace and w != 'openmetadata'])
        return state

    def run_check(self, state):
        state_file, log = self.tmp / 'state.json', self.tmp / 'calls.log'
        state_file.write_text(json.dumps(state))
        log.write_text('')
        env = {**os.environ, 'PATH': f'{self.tmp}{os.pathsep}{os.environ["PATH"]}', 'STUB_STATE': str(state_file),
               'STUB_LOG': str(log), 'KUBECONFIG': os.devnull}
        result = subprocess.run(['bash', str(SCRIPT)], env=env, capture_output=True, text=True, timeout=120)
        self.calls = log.read_text()
        return result.returncode, result.stdout + result.stderr

    def fingerprint(self, pem):
        out = subprocess.run(['openssl', 'x509', '-noout', '-fingerprint', '-sha256'], input=pem, check=True,
                             capture_output=True, text=True).stdout
        return out.split('=', 1)[1].strip().replace(':', '').lower()

    def fails(self, mutate, *needles):
        state = self.state()
        mutate(state)
        code, output = self.run_check(state)
        self.assertNotEqual(code, 0, output)
        for needle in needles:
            self.assertIn(needle, output)

    def test_fresh_cluster_passes_without_reading_the_private_key(self):
        code, output = self.run_check(self.state())
        self.assertEqual(code, 0, output)
        self.assertIn('SKIP governance/openmetadata', output)
        secret_calls = [c for c in self.calls.splitlines() if 'secret' in c.split()]
        self.assertEqual(len(secret_calls), 2, self.calls)
        for call in secret_calls:
            self.assertRegex(call, r'-o jsonpath=\{\.data\.(tls|ca)\\\.crt\}$')
        self.assertNotIn('tls.key', self.calls)
        for verb in ('apply', 'patch', 'delete', 'create', 'restart', 'exec'):
            self.assertNotRegex(self.calls, rf'\b{verb}\b')

    def test_stale_configmap_copy_names_both_fingerprints(self):
        stale = {ns: self.ca for ns in CA_CONFIGMAP_NAMESPACES}
        stale['analytics'] = self.other
        self.fails(lambda s: s.update({COPIES: copies(stale)}), 'ConfigMap analytics/beluga-internal-ca',
                   self.fingerprint(self.ca), self.fingerprint(self.other))

    def test_missing_extra_and_unreadable_copies(self):
        current = {ns: self.ca for ns in CA_CONFIGMAP_NAMESPACES}
        missing = {ns: ca for ns, ca in current.items() if ns != 'iam'}
        self.fails(lambda s: s.update({COPIES: copies(missing)}), 'ConfigMap iam/beluga-internal-ca', 'missing')
        self.fails(lambda s: s.update({COPIES: copies({**current, 'extra': self.other})}),
                   'ConfigMap extra/beluga-internal-ca')
        self.fails(lambda s: s.update({COPIES: copies({**current, 'iam': ''})}), 'ConfigMap iam/beluga-internal-ca')
        self.fails(lambda s: s.update({COPIES: copies({**current, 'iam': 'garbage'})}),
                   'ConfigMap iam/beluga-internal-ca')
        self.fails(lambda s: s.pop(COPIES), 'ConfigMap')

    def test_argocd_root_ca(self):
        self.fails(lambda s: s.update({ARGOCD: oidc(self.other)}), 'ConfigMap argocd/argocd-cm',
                   self.fingerprint(self.other))
        self.fails(lambda s: s.update({ARGOCD: 'name: Keycloak\n'}), 'argocd-cm', 'rootCA')
        self.fails(lambda s: s.pop(ARGOCD), 'argocd-cm')

    def test_secret_problems(self):
        other = base64.b64encode(self.other.encode()).decode()
        self.fails(lambda s: s.pop(SECRET % 'tls\\.crt'), 'Secret cert-manager/beluga-internal-ca-secret')
        self.fails(lambda s: s.update({SECRET % 'ca\\.crt': ''}), 'ca.crt')
        self.fails(lambda s: s.update({SECRET % 'ca\\.crt': other}), 'ca.crt', self.fingerprint(self.other))

    def test_consumer_pod_created_before_the_ca(self):
        stale = pod_list(('superset-bcdfg24567-bcdfg', BEFORE, 'Running'),
                         ('trino-coordinator-bcdfg24567-bcdfg', AFTER, 'Running'))
        self.fails(lambda s: s.update({pods('analytics'): stale}), 'Pod analytics/superset-bcdfg24567-bcdfg',
                   BEFORE, self.fingerprint(self.ca))

    def test_consumer_pods_missing_or_unreadable(self):
        only_job = pod_list(('superset-init-abcde', AFTER, 'Running'),
                            ('trino-coordinator-bcdfg24567-bcdfg', AFTER, 'Running'))
        self.fails(lambda s: s.update({pods('analytics'): only_job}), 'analytics/superset', 'no')
        finished = pod_list(('superset-bcdfg24567-bcdfg', AFTER, 'Failed'),
                            ('trino-coordinator-bcdfg24567-bcdfg', AFTER, 'Running'))
        self.fails(lambda s: s.update({pods('analytics'): finished}), 'analytics/superset')
        self.fails(lambda s: s.pop(pods('iam')), 'iam')
        self.fails(lambda s: s.pop(OPTIONAL), 'openmetadata')

    def test_enabled_openmetadata_is_checked(self):
        def enable(state):
            state[OPTIONAL] = 'deployment.apps/openmetadata\n'
            state[pods('governance')] = pod_list(('openmetadata-bcdfg24567-bcdfg', BEFORE, 'Running'))
        self.fails(enable, 'Pod governance/openmetadata-bcdfg24567-bcdfg')

    def test_namespace_list_matches_the_distribution_hook(self):
        template = (ROOT / 'gitops/charts/beluga-platform/templates/internal-ca-distribution.yaml').read_text()
        listed = template.split('for ns in [', 1)[1].split(']', 1)[0]
        self.assertEqual(tuple(n.strip().strip('"') for n in listed.split(',')), CA_CONFIGMAP_NAMESPACES)


if __name__ == '__main__':
    unittest.main()
