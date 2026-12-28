"""D-ALERT-39 (#47): push the certificate expiry of the CNPG clusters to VictoriaMetrics.

Neither the instance exporter (:9187) nor the CNPG operator exports it; it is only in
Cluster.status.certificates.expirations (Secret name -> "2027-03-27 22:41:49 +0000 UTC").
All clusters are read and parsed before anything is pushed, so a failure never leaves a partial push:
the script exits non-zero and CNPGCertificateExpiryStale notices the missing series.
The parser is shared with scripts/release/certificate_check.py. Standard library only.
"""
import datetime as dt
import json
import os
import re
import ssl
import time
import urllib.request

METRIC = "beluga_cnpg_certificate_not_after_timestamp_seconds"
JOB = "cnpg-cert-expiry"
# (namespace, Cluster name); the CronJob's Roles name the same objects (resourceNames).
CLUSTERS = (("database", "postgres-main"), ("platform-system", "manager-db"))
EXPIRATION = re.compile(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \+0000 UTC")
SECRET_NAME = re.compile(r"[a-z0-9]([a-z0-9.-]*[a-z0-9])?")
SA = "/var/run/secrets/kubernetes.io/serviceaccount"
API = "https://kubernetes.default.svc"


def expirations(cluster: dict, name: str) -> dict:
    """{Secret name: aware UTC datetime} of one Cluster; ValueError when the map is empty or unreadable."""
    found = (((cluster.get("status") or {}).get("certificates") or {}).get("expirations"))
    if not isinstance(found, dict) or not found:
        raise ValueError(f"Cluster {name}: status.certificates.expirations is missing or empty")
    parsed = {}
    for secret, value in found.items():
        match = EXPIRATION.fullmatch(value) if isinstance(value, str) else None
        if not match or not SECRET_NAME.fullmatch(secret):
            raise ValueError(f"Cluster {name}: unreadable expiration {secret!r}: {value!r}")
        parsed[secret] = dt.datetime.strptime(match[1], "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.timezone.utc)
    return parsed


def exposition(read) -> str:
    """Prometheus text for every certificate of every cluster; read(namespace, name) returns the Cluster."""
    lines = []
    for namespace, cluster in CLUSTERS:
        for secret, not_after in sorted(expirations(read(namespace, cluster), f"{namespace}/{cluster}").items()):
            lines.append(f'{METRIC}{{job="{JOB}",namespace="{namespace}",cluster="{cluster}",'
                         f'certificate="{secret}"}} {int(not_after.timestamp())}')
    return "\n".join(lines) + "\n"


def retry(call, attempts: int = 5, wait: float = 3.0):
    # A new pod's Cilium policy may not be programmed on its first connection.
    for attempt in range(1, attempts + 1):
        try:
            return call()
        except OSError as exc:
            if attempt == attempts:
                raise
            print(f"attempt {attempt} failed: {exc}", flush=True)
            time.sleep(wait)


def read_cluster(namespace: str, name: str) -> dict:
    with open(f"{SA}/token", encoding="utf-8") as handle:
        token = handle.read().strip()
    request = urllib.request.Request(
        f"{API}/apis/postgresql.cnpg.io/v1/namespaces/{namespace}/clusters/{name}",
        headers={"Authorization": f"Bearer {token}"})
    context = ssl.create_default_context(cafile=f"{SA}/ca.crt")
    with urllib.request.urlopen(request, context=context, timeout=10) as response:
        return json.load(response)


def push(url: str, body: str) -> None:
    request = urllib.request.Request(url, data=body.encode(), method="POST")
    with urllib.request.urlopen(request, timeout=10) as response:
        if response.status not in (200, 204):
            raise OSError(f"push failed: HTTP {response.status}")


def main() -> None:
    url = os.environ["VM_URL"]
    body = exposition(lambda namespace, name: retry(lambda: read_cluster(namespace, name)))
    retry(lambda: push(url, body))
    print(body, end="")


if __name__ == "__main__":
    main()
