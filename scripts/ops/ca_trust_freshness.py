#!/usr/bin/env python3
"""#47: does every trust store source hold the current internal CA, and did each consumer read it after issuance?

A consumer is judged by the start time of the container that reads the CA (the init container that builds its
truststore, or the main container), not by pod age: a pod may be created before the CA and wait for the
ConfigMap. Kubernetes times are whole seconds; a start in the same second as notBefore counts as stale, since
the ConfigMap cannot have been written by then.

Read-only (kubectl get), stdlib plus the openssl CLI for public certificates. Only tls.crt and ca.crt of
the CA Secret are requested by jsonpath; tls.key is never read. Every unreadable, missing or unparsable
object is a failure.
"""
import base64
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import ssl
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'common'))
from ca_consumers import (CA_CONFIGMAP, CA_CONFIGMAP_NAMESPACES, CA_CONSUMERS, CA_INIT_READERS,  # noqa: E402
                          OPTIONAL_CA_CONSUMERS, pod_regex)

SECRET = 'beluga-internal-ca-secret'
PEM = re.compile(r'-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\s]+?-----END CERTIFICATE-----')


def kubectl(*args):
    result = subprocess.run([os.environ.get('KUBECTL') or 'kubectl', '--request-timeout=30s', *args], capture_output=True, text=True,
                            timeout=60)
    if result.returncode != 0:
        lines = result.stderr.strip().splitlines()
        raise ValueError(f'kubectl {" ".join(args[:5])} failed: {lines[-1] if lines else "no error text"}')
    return result.stdout


def fingerprints(text):
    """SHA-256 of the DER of each PEM certificate in text; ValueError when there is none."""
    found = [hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem.strip())).hexdigest() for pem in PEM.findall(text)]
    if not found:
        raise ValueError('no PEM certificate')
    return found


def secret_certificate(key):
    encoded = kubectl('-n', 'cert-manager', 'get', 'secret', SECRET, '-o',
                      'jsonpath={.data.' + key.replace('.', '\\.') + '}')
    pem = base64.b64decode(encoded.strip(), validate=True).decode('ascii')
    return pem, fingerprints(pem)[0]


def not_before(pem):
    out = subprocess.run(['openssl', 'x509', '-noout', '-startdate'], input=pem, capture_output=True, text=True,
                         check=True, timeout=30).stdout.strip()
    stamp = datetime.datetime.strptime(out.split('=', 1)[1], '%b %d %H:%M:%S %Y GMT')
    return stamp.replace(tzinfo=datetime.timezone.utc)


def current_ca():
    name = f'Secret cert-manager/{SECRET}'
    try:
        pem, expected = secret_certificate('tls.crt')
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f'{name} tls.crt: unreadable ({exc})') from exc
    try:
        _, actual = secret_certificate('ca.crt')
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f'{name} ca.crt: unreadable ({exc})') from exc
    if actual != expected:
        raise ValueError(f'{name} ca.crt: expected the tls.crt fingerprint {expected}, actual {actual}')
    return expected, not_before(pem)


def holds(name, text, expected, failures):
    try:
        actual = fingerprints(text)
    except ValueError as exc:
        failures.append(f'{name}: expected {expected}, actual unreadable ({exc})')
        return
    if expected in actual:
        print(f'PASS {name}: holds {expected}')
    else:
        failures.append(f'{name}: expected {expected}, actual {",".join(actual)}')


def check_configmaps(expected, failures):
    items = json.loads(kubectl('get', 'configmap', '-A', '--field-selector', f'metadata.name={CA_CONFIGMAP}',
                               '-o', 'json'))['items']
    copies = {i['metadata']['namespace']: (i.get('data') or {}).get('ca.crt', '') for i in items}
    for namespace in sorted(set(CA_CONFIGMAP_NAMESPACES) | set(copies)):
        name = f'ConfigMap {namespace}/{CA_CONFIGMAP}'
        if namespace not in copies:
            failures.append(f'{name}: missing, expected {expected}')
        else:
            holds(name, copies[namespace], expected, failures)


def check_argocd(expected, failures):
    name = 'ConfigMap argocd/argocd-cm oidc.config rootCA'
    config = kubectl('-n', 'argocd', 'get', 'configmap', 'argocd-cm', '-o', 'jsonpath={.data.oidc\\.config}')
    block = re.search(r'^rootCA:[ \t]*\|[-+]?[ \t]*\n((?:(?:[ \t]+.*)?(?:\n|\Z))+)', config, re.MULTILINE)
    if not block:
        failures.append(f'{name}: missing, expected {expected}')
        return
    holds(name, '\n'.join(line.strip() for line in block[1].splitlines()), expected, failures)


def reader_start(pod, container, init_reader):
    """(container name, start time) of the container that read the CA; ValueError when it cannot be told."""
    field, name = (('initContainerStatuses', init_reader) if init_reader else ('containerStatuses', container))
    statuses = [c for c in pod.get('status', {}).get(field) or [] if c.get('name') == name]
    if not statuses:
        raise ValueError(f'container {name}: no status in {field}')
    state = statuses[0].get('state') or {}
    current = state.get('running')
    if current is None and init_reader and state.get('terminated', {}).get('exitCode', 0) == 0:
        current = state.get('terminated')
    if current is None:
        raise ValueError(f'container {name}: not started or not successfully completed (state '
                         f'{",".join(state) or "empty"})')
    started = current.get('startedAt')
    if not started:
        raise ValueError(f'container {name}: no startedAt')
    try:
        stamp = datetime.datetime.strptime(started, '%Y-%m-%dT%H:%M:%SZ')
    except (TypeError, ValueError) as exc:
        raise ValueError(f'container {name}: unparsable startedAt {started!r}') from exc
    return name, stamp.replace(tzinfo=datetime.timezone.utc)


def check_pods(namespace, workload, container, expected, issued, failures):
    target = f'{namespace}/{workload}'
    if workload in OPTIONAL_CA_CONSUMERS and not kubectl(
            '-n', namespace, 'get', 'deployment', workload, '--ignore-not-found', '-o', 'name').strip():
        print(f'SKIP {target}: Deployment not rendered')
        return
    pods = [p for p in json.loads(kubectl('-n', namespace, 'get', 'pods', '-o', 'json'))['items']
            if re.fullmatch(pod_regex(workload), p['metadata']['name'])
            and p.get('status', {}).get('phase') not in ('Succeeded', 'Failed')]
    if not pods:
        failures.append(f'Deployment {target}: no live pod, cannot judge which CA it loaded (expected {expected})')
    for pod in pods:
        name = f'Pod {namespace}/{pod["metadata"]["name"]}'
        try:
            reader, started = reader_start(pod, container, CA_INIT_READERS.get(workload))
        except ValueError as exc:
            failures.append(f'{name}: {exc}; cannot judge which CA it loaded (expected {expected})')
            continue
        if started <= issued:
            failures.append(f'{name}: container {reader} started {started:%Y-%m-%dT%H:%M:%SZ}, not after the CA '
                            f'{expected} was issued ({issued:%Y-%m-%dT%H:%M:%SZ}); restart Deployment {workload}')
        else:
            print(f'PASS {name}: container {reader} started {started:%Y-%m-%dT%H:%M:%SZ}, after the CA was issued')


def main():
    failures = []
    try:
        expected, issued = current_ca()
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        print(f'FAIL {exc}')
        return 1
    print(f'current CA {expected}, notBefore {issued:%Y-%m-%dT%H:%M:%SZ}')
    checks = [('ConfigMap copies', lambda: check_configmaps(expected, failures)),
              ('ConfigMap argocd/argocd-cm', lambda: check_argocd(expected, failures))]
    checks += [(f'Deployment {ns}/{w}', lambda ns=ns, w=w, c=c: check_pods(ns, w, c, expected, issued, failures))
               for ns, w, c in CA_CONSUMERS]
    for label, run in checks:
        try:
            run()
        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
            failures.append(f'{label}: cannot judge ({exc})')
    for failure in failures:
        print(f'FAIL {failure}')
    return 1 if failures else 0


if __name__ == '__main__':
    raise SystemExit(main())
