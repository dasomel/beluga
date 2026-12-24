#!/usr/bin/env python3
"""LIVE, read-only: run one allowed and one denied query as beluga-analyst and trace both (Issue #9).

Run through tests/53-access-trace-live.sh, which isolates the kubeconfig. Raw logs and secrets
stay in this process's memory; secrets travel in request bodies and headers, never in argv.
"""
import base64
import json
import os
import re
import socket
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1] / "common")]
import access_trace as trace  # noqa: E402
from live_checks import kubectl, request_token  # noqa: E402

USER = "beluga-analyst"
QUERIES = (("allowed", "iceberg.lake.orders"), ("denied", "iceberg.lake.customers"))
SOURCES = (("opa", "iam", "opa"), ("gateway", "platform-system", "apisix"),
           ("lakekeeper", "lakehouse", "lakekeeper"))


class TraceError(RuntimeError):
    pass


def secret(namespace, name, key):
    obj = json.loads(kubectl("-n", namespace, "get", "secret", name, "-o", "json"))
    return base64.b64decode(obj["data"][key]).decode()


def ssl_context(pem):
    return ssl.create_default_context(cadata=pem)


def session_id(token):
    try:
        payload = token.split(".")[1]
        sid = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))["sid"]
    except (IndexError, KeyError, ValueError, TypeError):
        raise TraceError("access token carries no readable sid claim")
    if not isinstance(sid, str) or not re.fullmatch(r"[A-Za-z0-9_:.-]{8,128}", sid):
        raise TraceError("access token sid claim has an unexpected format")
    return sid


def run_query(base, headers, context, sql, timeout=40):
    """Return (query id, error name or None). Result rows are read and dropped."""
    request = urllib.request.Request(base + "/v1/statement", data=sql.encode(), headers=headers)
    deadline = time.monotonic() + timeout
    query_id = None
    while True:
        if time.monotonic() >= deadline:
            raise TraceError("Trino query deadline exceeded")
        with urllib.request.urlopen(request, context=context, timeout=20) as response:
            page = json.load(response)
        query_id = query_id or page.get("id")
        if not query_id or not re.fullmatch(r"[0-9a-z_]{10,64}", query_id):
            raise TraceError("Trino response carries no usable query id")
        if page.get("error"):
            return query_id, page["error"].get("errorName") or "UNKNOWN"
        if not page.get("nextUri"):
            return query_id, None
        parts = urllib.parse.urlsplit(page["nextUri"])
        request = urllib.request.Request(base + parts.path + ('?' + parts.query if parts.query else ''), headers=headers)


def pods(namespace, deployment):
    """{pod: (uid, restart count)} of the pods selected by the deployment."""
    labels = json.loads(kubectl("-n", namespace, "get", "deployment", deployment,
                                "-o", "jsonpath={.spec.selector.matchLabels}"))
    selector = ",".join("%s=%s" % item for item in sorted(labels.items()))
    found = {}
    for pod in json.loads(kubectl("-n", namespace, "get", "pods", "-l", selector, "-o", "json"))["items"]:
        restarts = sum(c.get("restartCount", 0) for c in pod.get("status", {}).get("containerStatuses", [])
                       if c.get("name") == deployment)
        found[pod["metadata"]["name"]] = (pod["metadata"]["uid"], restarts)
    return found


def read_log(namespace, pod, container, *options):
    return kubectl("-n", namespace, "logs", pod, "-c", container, "--timestamps", *options)


def since_time(marker, fallback):
    """Start of the second of the marker line, so the next read must contain it again."""
    try:
        moment = trace.parse_time(marker.split(" ", 1)[0])
    except ValueError:
        moment = fallback
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def keycloak_database():
    url = kubectl("-n", "iam", "get", "deployment", "keycloak", "-o",
                  'jsonpath={.spec.template.spec.containers[?(@.name=="keycloak")].env[?(@.name=="KC_DB_URL")].value}')
    match = re.fullmatch(r"jdbc:postgresql://([a-z0-9-]+)-rw\.([a-z0-9-]+)\.svc\.cluster\.local:[0-9]+/(\w+)",
                         url.strip())
    if not match:
        raise TraceError("cannot derive the Keycloak CNPG cluster: KC_DB_URL is empty or has an unexpected format")
    cluster, namespace, database = match.groups()
    primary = kubectl("-n", namespace, "get", "cluster.postgresql.cnpg.io", cluster,
                      "-o", "jsonpath={.status.currentPrimary}").strip()
    if not primary:
        raise TraceError("CNPG cluster %s/%s reports no currentPrimary" % (namespace, cluster))
    return namespace, primary, database


def login_events(database, sid):
    """Events of one session (sid is format-checked by session_id), read inside BEGIN READ ONLY."""
    namespace, primary, name = database
    sql = """BEGIN READ ONLY;
SET LOCAL statement_timeout = '20s';
SELECT json_build_object('time_ms', e.event_time, 'type', e.type, 'client', e.client_id,
  'session', e.session_id, 'error', e.error,
  'user', coalesce(e.details_json_long_value, e.details_json)::json ->> 'username')
FROM event_entity e JOIN realm r ON r.id = e.realm_id
WHERE r.name = 'beluga' AND e.session_id = '%s';
COMMIT;
""" % sid
    output = kubectl("-n", namespace, "exec", "-i", primary, "-c", "postgres", "--", "psql", "-X", "-q", "-At",
                     "-v", "ON_ERROR_STOP=1", "-U", "postgres", "-d", name, input=sql)
    return [json.loads(line) for line in output.splitlines() if line.startswith("{")]


def pin_gateway(domain, address):
    """curl --resolve for urllib: send *.<domain> to the gateway, TLS still verifies the host name."""
    original = socket.getaddrinfo

    def resolve(host, *args, **kwargs):
        return original(address if str(host).endswith("." + domain) else host, *args, **kwargs)

    socket.getaddrinfo = resolve


def trace_once(env):
    domain = env.get("BASE_DOMAIN", "local.beluga.internal")
    wait = float(env.get("TRACE_LOG_WAIT", "20"))
    if env.get("BELUGA_GATEWAY_IP"):
        pin_gateway(domain, env["BELUGA_GATEWAY_IP"])
    context = ssl_context(secret("cert-manager", "beluga-internal-ca-secret", "ca.crt"))
    form = {"client_id": "trino", "client_secret": secret("iam", "keycloak-client-secrets", "trino"),
            "grant_type": "password", "username": USER, "scope": "openid",
            "password": secret("platform-system", "beluga-credentials", "user-password-analyst")}
    database = keycloak_database()

    before, markers = {}, {}
    for name, namespace, deployment in SOURCES:
        before[name] = pods(namespace, deployment)
        markers[name] = {pod: read_log(namespace, pod, deployment, "--tail=1").rstrip("\n")
                         for pod in before[name]}

    start = datetime.now(timezone.utc)
    token = request_token("https://sso.%s/realms/beluga/protocol/openid-connect/token" % domain, form, context)
    sid = session_id(token)
    headers = {"Authorization": "Bearer " + token, "X-Trino-User": USER}
    queries = []
    for kind, table in QUERIES:
        query_id, error = run_query("https://trino." + domain, headers, context,
                                    "SELECT * FROM %s LIMIT 1" % table)
        queries.append({"kind": kind, "id": query_id, "table": table, "error": error})
    end = datetime.now(timezone.utc)

    deadline = time.monotonic() + wait
    while True:
        source_failures, lines = [], {}
        for name, namespace, deployment in SOURCES:
            logs = {pod: read_log(namespace, pod, deployment,
                                  "--since-time=" + since_time(markers[name].get(pod, ""), start))
                    for pod in before[name]}
            source_failures += trace.check_source(name, before[name], pods(namespace, deployment),
                                                  markers[name], logs)
            lines[name] = [line for text in logs.values() for line in trace.strip_timestamps(text)]
        failures, result = trace.evaluate({
            "opa": lines["opa"], "gateway": lines["gateway"], "lakekeeper": lines["lakekeeper"],
            "events": login_events(database, sid), "sid": sid, "user": USER, "host": "trino." + domain,
            "window": (start, end), "queries": queries})
        failures = source_failures + failures
        # A changed or rotated source cannot recover; only late log lines are worth a retry.
        if not failures or source_failures or time.monotonic() >= deadline:
            return failures, result
        time.sleep(2)


def main(env=None):
    env = os.environ if env is None else env
    try:
        failures, result = trace_once(env)
    except TraceError as error:
        print("FAIL: %s" % error, file=sys.stderr)
        return 1
    except urllib.error.HTTPError as error:
        print("FAIL: HTTP %s from the gateway" % error.code, file=sys.stderr)
        return 1
    except (subprocess.SubprocessError, OSError, ValueError, KeyError) as error:
        # The exception text can carry command output or URLs: print the class only.
        print("FAIL: live read or request failed (%s)" % type(error).__name__, file=sys.stderr)
        return 1
    print(trace.render(result))
    for failure in failures:
        print("FAIL: %s" % failure, file=sys.stderr)
    if failures:
        return 1
    print("PASS: allowed and denied queries traced; the token sid equals the Keycloak event session_id")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
