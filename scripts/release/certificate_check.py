#!/usr/bin/env python3
"""Release preflight certificate check (Issue #47). Read-only (kubectl get), fail closed.

Every cert-manager Certificate on the cluster must be Ready with a status.notAfter at least the
CertificateExpiringSoon window away (read from the vmalert rule, so there is one threshold), the
certificates this repository always renders must exist, and the CA trust check of tests/52
(scripts/ops/ca_trust_freshness.py) must pass. Exit 0 pass, 1 a certificate or CA trust finding,
2 the certificates or the threshold cannot be read. Not covered: certificates outside cert-manager
(CNPG, Strimzi, k3s, Cilium), and what an endpoint actually serves.
"""
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/ops"))
import ca_trust_freshness  # noqa: E402

RULES = ROOT / "gitops/charts/beluga-platform/files/observability/rules/certificates.yml"
# Rendered by every profile; check-certificate-inventory.py fails when this list and the charts differ.
REQUIRED = (
    "analytics/trino-coordinator-tls",
    "cert-manager/beluga-internal-ca",
    "iam/openldap-tls",
    "platform-system/apisix-gateway-tls",
)


def expiry_window(rules: Path = RULES) -> int:
    """Seconds of the CertificateExpiringSoon rule; ValueError when it cannot be read."""
    found = re.search(r"- alert: CertificateExpiringSoon\n\s+expr: [^\n]*- time\(\) < (\d+)\s*\n",
                      rules.read_text(encoding="utf-8"))
    if not found:
        raise ValueError(f"{rules}: no CertificateExpiringSoon threshold")
    return int(found[1])


def live_certificates() -> list:
    result = subprocess.run([os.environ.get("KUBECTL") or "kubectl", "--request-timeout=30s", "get",
                             "certificates.cert-manager.io", "-A", "-o", "json"],
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        raise ValueError(f"kubectl get certificates failed: {result.stderr.strip() or result.returncode}")
    items = json.loads(result.stdout)["items"]
    if not isinstance(items, list) or not items:
        raise ValueError("no Certificate returned")
    return items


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
         now: dt.datetime | None = None) -> int:
    try:
        window = expiry_window(rules)
        problems = findings(certificates(), now or dt.datetime.now(dt.timezone.utc), window)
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
