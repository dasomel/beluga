#!/usr/bin/env python3
"""Release preflight certificate check (Issue #47). Read-only (kubectl get), fail closed.

Every cert-manager Certificate on the cluster must be Ready with a status.notAfter at least the
CertificateExpiringSoon window away, the certificates this repository always renders must exist, every
certificate in the CNPG clusters' status and the Strimzi cluster and clients CA (public ca.crt only)
must be above the CNPGCertificateExpiringSoon / StrimziCACertificateExpiringSoon floors (all windows are
read from the vmalert rules, so there is one threshold each), and the CA trust check of tests/52
(scripts/ops/ca_trust_freshness.py) must pass. Exit 0 pass, 1 a certificate or CA trust finding,
2 the certificates or a threshold cannot be read. Not covered: k3s and Cilium certificates, the
CNPG, cert-manager and MetalLB/FRR-K8s webhook certificates, and what an endpoint actually serves.
"""
import base64
import datetime as dt
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/ops"))
import ca_trust_freshness  # noqa: E402

# The CNPG status parser and Cluster list are shared with the CronJob that feeds the alert.
_SPEC = importlib.util.spec_from_file_location(
    "cnpg_cert_expiry", ROOT / "gitops/charts/beluga-platform/files/cnpg-cert-expiry/push.py")
cnpg_cert_expiry = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cnpg_cert_expiry)
STRIMZI_CA_SECRETS = ("beluga-kafka-cluster-ca-cert", "beluga-kafka-clients-ca-cert")

RULES = ROOT / "gitops/charts/beluga-platform/files/observability/rules/certificates.yml"
# Rendered by every profile; check-certificate-inventory.py fails when this list and the charts differ.
REQUIRED = (
    "analytics/trino-coordinator-tls",
    "cert-manager/beluga-internal-ca",
    "iam/openldap-tls",
    "platform-system/apisix-gateway-tls",
)


def expiry_window(rules: Path = RULES, alert: str = "CertificateExpiringSoon") -> int:
    """Seconds of an expiry rule; ValueError when it cannot be read."""
    found = re.search(rf"- alert: {alert}\n\s+expr: [^\n]*- time\(\) < (\d+)\s*\n",
                      rules.read_text(encoding="utf-8"))
    if not found:
        raise ValueError(f"{rules}: no {alert} threshold")
    return int(found[1])


def kubectl_get(*args: str) -> str:
    result = subprocess.run([os.environ.get("KUBECTL") or "kubectl", "--request-timeout=30s", "get", *args],
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise ValueError(f"kubectl get {args[0]} failed: {result.stderr.strip() or result.returncode}")
    return result.stdout


def live_certificates() -> list:
    items = json.loads(kubectl_get("certificates.cert-manager.io", "-A", "-o", "json"))["items"]
    if not isinstance(items, list) or not items:
        raise ValueError("no Certificate returned")
    return items


def pem_not_after(pem: bytes) -> dt.datetime:
    result = subprocess.run(["openssl", "x509", "-noout", "-enddate"], input=pem, capture_output=True, timeout=30)
    if result.returncode != 0:
        raise ValueError("openssl cannot read a CA certificate")
    value = result.stdout.decode().strip().removeprefix("notAfter=")
    return dt.datetime.strptime(value, "%b %d %H:%M:%S %Y GMT").replace(tzinfo=dt.timezone.utc)


def live_operator_certificates() -> list:
    """(label, notAfter, rule that sets the floor) for the CNPG and Strimzi certificates."""
    found = []
    for namespace, cluster in cnpg_cert_expiry.CLUSTERS:
        name = f"{namespace}/{cluster}"
        item = json.loads(kubectl_get("clusters.postgresql.cnpg.io", cluster, "-n", namespace, "-o", "json"))
        found += [(f"CNPG {name} {secret}", not_after, "CNPGCertificateExpiringSoon")
                  for secret, not_after in sorted(cnpg_cert_expiry.expirations(item, name).items())]
    for secret in STRIMZI_CA_SECRETS:
        # jsonpath returns only the public certificate: the Secret also holds a PKCS12 store and its password.
        encoded = kubectl_get("secret", secret, "-n", "streaming", "-o", "jsonpath={.data.ca\\.crt}")
        if not encoded.strip():
            raise ValueError(f"Secret streaming/{secret}: no ca.crt")
        found.append((f"Strimzi streaming/{secret}", pem_not_after(base64.b64decode(encoded, validate=True)),
                      "StrimziCACertificateExpiringSoon"))
    return found


def operator_findings(entries: list, now: dt.datetime, windows: dict) -> list[str]:
    problems = []
    for label, not_after, alert in entries:
        remaining = (not_after - now).total_seconds()
        stamp = not_after.strftime("%Y-%m-%dT%H:%M:%SZ")
        if remaining <= 0:
            problems.append(f"{label}: expired at {stamp}")
        elif remaining < windows[alert]:
            problems.append(f"{label}: expires at {stamp}, within {windows[alert]}s")
        else:
            print(f"PASS {label}: notAfter {stamp}")
    return problems


def findings(items: list, now: dt.datetime, window: int) -> list[str]:
    problems, seen = [], set()
    for item in items:
        name = f'{item["metadata"]["namespace"]}/{item["metadata"]["name"]}'
        seen.add(name)
        status = item.get("status") or {}
        ready = [c.get("status") for c in status.get("conditions") or [] if c.get("type") == "Ready"]
        if ready != ["True"]:
            problems.append(f"Certificate {name}: not Ready (Ready={ready[0] if ready else 'absent'})")
        try:
            not_after = dt.datetime.strptime(status["notAfter"], "%Y-%m-%dT%H:%M:%SZ").replace(
                tzinfo=dt.timezone.utc)
        except (KeyError, TypeError, ValueError):
            problems.append(f"Certificate {name}: notAfter missing or unreadable")
            continue
        remaining = (not_after - now).total_seconds()
        if remaining <= 0:
            problems.append(f"Certificate {name}: expired at {status['notAfter']}")
        elif remaining < window:
            problems.append(f"Certificate {name}: expires at {status['notAfter']}, within {window}s")
        else:
            print(f"PASS Certificate {name}: notAfter {status['notAfter']}")
    problems += [f"Certificate {name}: missing from the cluster" for name in REQUIRED if name not in seen]
    return problems


def main(certificates=live_certificates, trust=ca_trust_freshness.main, rules: Path = RULES,
         now: dt.datetime | None = None, operator=live_operator_certificates) -> int:
    try:
        window = expiry_window(rules)
        windows = {alert: expiry_window(rules, alert)
                   for alert in ("CNPGCertificateExpiringSoon", "StrimziCACertificateExpiringSoon")}
        now = now or dt.datetime.now(dt.timezone.utc)
        problems = findings(certificates(), now, window)
        problems += operator_findings(operator(), now, windows)
    except (ValueError, KeyError, TypeError, AttributeError, OSError, subprocess.SubprocessError) as exc:
        print(f"FAIL certificates unverifiable: {exc}", flush=True)
        return 2
    for problem in problems:
        print(f"FAIL {problem}")
    sys.stdout.flush()
    trust_rc = trust()
    return 1 if problems or trust_rc != 0 else 0


if __name__ == "__main__":
    sys.exit(main())
