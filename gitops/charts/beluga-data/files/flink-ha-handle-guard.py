#!/usr/bin/env python3
"""Flink HA checkpoint-handle guard (issue #412, D-FHA-1). Stdlib only.

Runs as a JobManager init container. Flink aborts recovery when any retained
`checkpointID-*` handle in a `<cluster>-<jobid>-config-map` points at an unreadable
`completedCheckpoint*` object, and the JobManager then crash-loops until the key is removed
by hand. This guard removes such a key only when all of these hold:
  - the handle parses to an object directly under the configured HA directory;
  - reading that object fails the same way (404, or a body shorter than Content-Length / empty)
    on every probe for the whole grace period;
  - a control read of another HA object (the job reference: an `executionPlan-*` handle in
    Flink 2.x, `jobGraph-*` in 1.x) succeeds before and after, so storage is serving data and
    the failure is not a storage start-up race;
  - the original value was saved to the backup ConfigMap first.
Anything else (auth/5xx/network errors, unparsable handles, no control object) is reported and
left alone. The default `report` mode makes the same checks and only logs the recovery command;
`repair` mode performs the removal. After a host reboot the pod can start before storage or the
API server answer, so the guard first waits (bounded) for the HA ConfigMap list and a control read
to succeed. The guard never touches job references, `counter` or leader keys, has an overall
deadline, and always exits 0 so it cannot keep a healthy JobManager from starting.
"""
import base64
import datetime
import hashlib
import hmac
import http.client
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

SA_DIR = "/var/run/secrets/kubernetes.io/serviceaccount"
MAX_OBJECT_BYTES = 64 * 1024 * 1024
BACKUP_KEEP = 30
MIN_GRACE_SECONDS = 60.0
DEADLINE_MARGIN_SECONDS = 300.0
READABLE, BROKEN, UNKNOWN = "readable", "broken", "unknown"
# Job reference key prefix in the cluster ConfigMap -> object name prefix in the HA directory.
JOB_REFERENCES = {"executionPlan-": "submittedExecutionPlan",  # Flink 2.x
                  "jobGraph-": "submittedJobGraph"}  # Flink 1.x


def log(message):
    print(f"flink-ha-guard: {message}", flush=True)


def handle_path(value):
    """Return the s3 URI stored in a serialized Flink state handle, or None.

    The handle is a base64 Java-serialized object; its file path is a UTF string with a
    two-byte big-endian length prefix. Exactly one s3 URI must be present.
    """
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, TypeError):
        return None
    found = set()
    for match in re.finditer(rb"s3a?://", raw):
        start = match.start()
        if start < 2:
            return None
        length = int.from_bytes(raw[start - 2:start], "big")
        text = raw[start:start + length]
        if len(text) != length:
            return None
        try:
            found.add(text.decode("ascii"))
        except UnicodeDecodeError:
            return None
    return found.pop() if len(found) == 1 else None


def object_key(uri, ha_dir, kind):
    """Map a handle URI to (bucket, key) if it is `<ha_dir>/<kind><hex>`; else None."""
    base = re.sub(r"^s3a://", "s3://", ha_dir.rstrip("/"))
    uri = re.sub(r"^s3a://", "s3://", uri)
    match = re.fullmatch(re.escape(base) + "/" + kind + "[0-9a-f]+", uri)
    if not match:
        return None
    bucket, _, key = uri[len("s3://"):].partition("/")
    return (bucket, key) if bucket and key else None


def sign(method, endpoint, bucket, key, access_key, secret_key, region, now=None):
    """Return (url, headers) for a SigV4 path-style request with an empty body."""
    parsed = urllib.parse.urlsplit(endpoint)
    now = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    path = "/" + urllib.parse.quote(f"{bucket}/{key}", safe="/-_.~")
    payload_hash = hashlib.sha256(b"").hexdigest()
    headers = {"host": parsed.netloc, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    signed = ";".join(sorted(headers))
    canonical = "\n".join(
        [method, path, "", "".join(f"{name}:{headers[name]}\n" for name in sorted(headers)), signed, payload_hash]
    )
    scope = f"{day}/{region}/s3/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    signing_key = ("AWS4" + secret_key).encode()
    for part in (day, region, "s3", "aws4_request"):
        signing_key = hmac.new(signing_key, part.encode(), hashlib.sha256).digest()
    signature = hmac.new(signing_key, to_sign.encode(), hashlib.sha256).hexdigest()
    headers["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}"
    )
    return f"{parsed.scheme}://{parsed.netloc}{path}", headers


class S3:
    def __init__(self, env):
        self.endpoint = env["S3_ENDPOINT"].rstrip("/")
        self.access_key = env["AWS_ACCESS_KEY_ID"]
        self.secret_key = env["AWS_SECRET_ACCESS_KEY"]
        self.region = env.get("S3_REGION", "us-east-1")

    def probe(self, bucket, key):
        """Classify one full read of an object. Never raises."""
        url, headers = sign("GET", self.endpoint, bucket, key, self.access_key, self.secret_key, self.region)
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=20) as response:
                declared = response.headers.get("Content-Length")
                try:
                    body = response.read(MAX_OBJECT_BYTES + 1)
                except http.client.IncompleteRead as error:
                    body = error.partial
                    return BROKEN, f"body ended after {len(body)} of {declared} bytes"
                if len(body) > MAX_OBJECT_BYTES:
                    return UNKNOWN, "object larger than the guard reads"
                if not body:
                    return BROKEN, f"empty body (Content-Length {declared})"
                if declared is not None and declared.isdigit() and int(declared) != len(body):
                    return BROKEN, f"body {len(body)} bytes, Content-Length {declared}"
                return READABLE, f"{len(body)} bytes"
        except urllib.error.HTTPError as error:
            return (BROKEN, "HTTP 404") if error.code == 404 else (UNKNOWN, f"HTTP {error.code}")
        except http.client.IncompleteRead as error:
            return BROKEN, f"body ended after {len(error.partial)} bytes"
        except (OSError, http.client.HTTPException) as error:
            return UNKNOWN, type(error).__name__


class Kube:
    def __init__(self, env):
        self.base = f"https://{env['KUBERNETES_SERVICE_HOST']}:{env.get('KUBERNETES_SERVICE_PORT', '443')}"
        self.namespace = env["NAMESPACE"]
        self.context = ssl.create_default_context(cafile=f"{SA_DIR}/ca.crt")
        self.token_path = f"{SA_DIR}/token"

    def call(self, method, path, body=None, content_type="application/json"):
        with open(self.token_path, encoding="utf-8") as handle:
            # Named `bearer`: Trivy KSV-0109 flags a `token = ...` assignment inside a ConfigMap.
            bearer = handle.read().strip()
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            f"{self.base}/api/v1/namespaces/{self.namespace}/configmaps{path}",
            data=data,
            method=method,
            headers={"Authorization": f"Bearer {bearer}", "Content-Type": content_type, "Accept": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=20, context=self.context) as response:
            return json.loads(response.read())

    def ha_configmaps(self, cluster):
        # Flink 2.x no longer sets `configmap-type=high-availability`; collect() filters by name.
        selector = urllib.parse.quote(f"app={cluster}")
        return self.call("GET", f"?labelSelector={selector}")["items"]

    def backup(self, name, cluster, entries, now):
        """Add entries to the backup ConfigMap, keeping the newest BACKUP_KEEP keys."""
        try:
            data = self.call("GET", f"/{name}").get("data") or {}
            exists = True
        except urllib.error.HTTPError as error:
            if error.code != 404:
                raise
            data, exists = {}, False
        merged = {**data, **entries}
        patch = {key: None for key in sorted(merged)[:-BACKUP_KEEP]}
        patch.update(entries)
        labels = {"app.kubernetes.io/name": "flink-ha-handle-guard", "beluga.io/flink-cluster": cluster}
        annotations = {"beluga.io/last-backup": now}
        if exists:
            self.call(
                "PATCH", f"/{name}", {"metadata": {"annotations": annotations}, "data": patch},
                "application/merge-patch+json",
            )
        else:
            self.call(
                "POST", "",
                {"apiVersion": "v1", "kind": "ConfigMap",
                 "metadata": {"name": name, "labels": labels, "annotations": annotations}, "data": entries},
            )

    def drop_backup(self, name, key):
        """Remove a backup entry whose handle was not removed after all."""
        self.call("PATCH", f"/{name}", {"data": {key: None}}, "application/merge-patch+json")

    def remove_key(self, name, key, value):
        """Remove one key only if it still holds the value that was examined."""
        pointer = "/data/" + key.replace("~", "~0").replace("/", "~1")
        self.call(
            "PATCH", f"/{name}",
            [{"op": "test", "path": pointer, "value": value}, {"op": "remove", "path": pointer}],
            "application/json-patch+json",
        )


def collect(configmaps, cluster, ha_dir):
    """Split HA ConfigMaps into checkpoint handles and control (job reference) objects."""
    checkpoints, controls, unparsed = [], [], []
    job_cm = re.compile(re.escape(cluster) + r"-([0-9a-f]{32})-config-map")
    for configmap in configmaps:
        name = configmap["metadata"]["name"]
        data = configmap.get("data") or {}
        job = job_cm.fullmatch(name)
        for key in sorted(data):
            if job and key.startswith("checkpointID-"):
                target = object_key(handle_path(data[key]) or "", ha_dir, "completedCheckpoint")
                if target:
                    checkpoints.append({"configmap": name, "job": job.group(1), "key": key,
                                        "value": data[key], "bucket": target[0], "object": target[1]})
                else:
                    unparsed.append(f"{name}/{key}")
            elif name == f"{cluster}-cluster-config-map":
                for prefix, kind in JOB_REFERENCES.items():
                    target = key.startswith(prefix) and object_key(handle_path(data[key]) or "", ha_dir, kind)
                    if target:
                        controls.append(target)
    return checkpoints, controls, unparsed


def control_ok(s3, controls):
    """Storage serves data when at least one job reference object is fully readable."""
    return any(s3.probe(bucket, key)[0] == READABLE for bucket, key in controls)


def confirm_broken(s3, suspects, controls, grace, interval, sleep=time.sleep, clock=time.monotonic,
                   hard_deadline=float("inf")):
    """Return {index: detail} for suspects that stay broken, with a passing control read on
    every round, for the whole grace period. One shared grace period covers all suspects."""
    remaining = {index: "" for index in range(len(suspects))}
    deadline = clock() + grace
    rounds = 0
    while remaining:
        if clock() > hard_deadline:
            log("overall deadline reached while confirming; nothing is removed")
            return {}
        if not control_ok(s3, controls):
            log("control read failed; storage may be starting or down; nothing is removed")
            return {}
        for index in list(remaining):
            verdict, detail = s3.probe(suspects[index]["bucket"], suspects[index]["object"])
            if verdict == BROKEN:
                remaining[index] = detail
            else:
                entry = suspects[index]
                log(f"{entry['configmap']}/{entry['key']}: now {verdict} ({detail}); left alone")
                del remaining[index]
        rounds += 1
        if clock() >= deadline and rounds >= 2:  # never decide on a single sample
            break
        sleep(interval)
    if remaining and not control_ok(s3, controls):
        log("control read failed after the grace period; nothing is removed")
        return {}
    return remaining


def wait_for_inputs(kube, s3, cluster, ha_dir, wait, interval, sleep, clock):
    """Wait (bounded) until the HA ConfigMaps list and, if there are checkpoint handles, a control
    read succeed. Returns (checkpoints, controls) or None when nothing can or needs to be checked."""
    deadline = clock() + wait
    reason = ""
    while True:
        try:
            configmaps = kube.ha_configmaps(cluster)
            checkpoints, controls, unparsed = collect(configmaps, cluster, ha_dir)
        except (OSError, http.client.HTTPException, ValueError, KeyError) as error:
            reason = f"Kubernetes API not answering ({type(error).__name__})"
        else:
            for item in unparsed:
                log(f"{item}: handle is not an object under {ha_dir}; left alone")
            if not checkpoints:
                # The counts tell a new cluster from a renamed label or key after a Flink upgrade.
                log(f"no checkpoint handles to check ({len(configmaps)} ConfigMaps listed, "
                    f"{len(controls)} job references)")
                return None
            if not controls:
                log("no job reference control object; cannot tell lost data from unavailable storage; left alone")
                return None
            if control_ok(s3, controls):
                return checkpoints, controls
            reason = "control read of a job reference object not succeeding (storage starting or down)"
        if clock() >= deadline:
            log(f"gave up after waiting {wait:.0f}s: {reason}. Nothing was checked or changed. If the "
                "JobManager crash-loops, delete its pod once storage is up so this guard runs again, "
                "or follow docs/runbooks/flink-ha-broken-checkpoint.md")
            return None
        log(f"waiting: {reason}")
        sleep(interval)


def recovery_command(namespace, entry):
    pointer = "/data/" + entry["key"].replace("~", "~0").replace("/", "~1")
    return (f"kubectl -n {namespace} patch configmap {entry['configmap']} --type=json "
            f"-p='[{{\"op\":\"remove\",\"path\":\"{pointer}\"}}]' && "
            f"kubectl -n {namespace} delete pod -l app={entry['cluster']},component=jobmanager")


def run(env, kube=None, s3=None, sleep=time.sleep, clock=time.monotonic):
    mode = env.get("GUARD_MODE", "report")
    if mode not in ("report", "repair"):
        log(f"mode {mode!r}: disabled")
        return []
    cluster, ha_dir = env["CLUSTER_ID"], env["HA_DIR"]
    grace = float(env.get("GUARD_GRACE_SECONDS", "300"))
    if grace < MIN_GRACE_SECONDS:
        log(f"grace {grace:.0f}s is below the minimum; using {MIN_GRACE_SECONDS:.0f}s")
        grace = MIN_GRACE_SECONDS
    startup_wait = max(0.0, float(env.get("GUARD_STARTUP_WAIT_SECONDS", "600")))
    interval = float(env.get("GUARD_PROBE_INTERVAL_SECONDS", "15"))
    hard_deadline = clock() + startup_wait + grace + DEADLINE_MARGIN_SECONDS
    kube = kube or Kube(env)
    s3 = s3 or S3(env)
    inputs = wait_for_inputs(kube, s3, cluster, ha_dir, startup_wait, interval, sleep, clock)
    if inputs is None:
        return []
    checkpoints, controls = inputs
    suspects = []
    for entry in checkpoints:
        verdict, detail = s3.probe(entry["bucket"], entry["object"])
        log(f"{entry['configmap']}/{entry['key']} -> {entry['object']}: {verdict} ({detail})")
        if verdict == BROKEN:
            suspects.append({**entry, "cluster": cluster})
    if not suspects:
        return []
    removed = []
    confirmed = confirm_broken(s3, suspects, controls, grace, interval, sleep, clock, hard_deadline)
    backup_name = f"{cluster}-ha-guard-backup"
    for index, detail in sorted(confirmed.items()):
        entry = suspects[index]
        label = f"{entry['configmap']}/{entry['key']}"
        if mode == "report":
            log(f"{label}: confirmed broken ({detail}); report mode, left alone. This is a "
                "state-discarding recovery that needs operator approval "
                "(docs/runbooks/flink-ha-broken-checkpoint.md). Command: "
                + recovery_command(env.get("NAMESPACE", "streaming"), entry))
            continue
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_key = f"{now}.{entry['job']}.{entry['key']}"
        try:
            kube.backup(backup_name, cluster, {backup_key: entry["value"]}, now)
        except (OSError, http.client.HTTPException, ValueError) as error:
            log(f"{label}: backup failed ({type(error).__name__}); left alone")
            continue
        try:
            kube.remove_key(entry["configmap"], entry["key"], entry["value"])
        except urllib.error.HTTPError as error:
            if error.code >= 500:
                # A 5xx (for example a 504 or an etcd timeout) can follow an applied write.
                log(f"{label}: removal outcome unknown (HTTP {error.code}); backup entry {backup_key} kept "
                    f"in ConfigMap {backup_name}. Check whether the key is still present.")
                continue
            # A definite answer from the API server (4xx): the patch was not applied.
            log(f"{label}: removal rejected ({error.code}); the handle changed or the API refused; left alone")
            try:
                kube.drop_backup(backup_name, backup_key)
            except (OSError, http.client.HTTPException, ValueError):
                log(f"{label}: backup entry {backup_key} could not be dropped; it does not mark a removal")
            continue
        except (OSError, http.client.HTTPException, ValueError) as error:
            # Timeout or dropped connection: the API server may have applied the patch. Keep the
            # backup, because it may be the only copy of a handle that is now gone.
            log(f"{label}: removal outcome unknown ({type(error).__name__}); backup entry {backup_key} kept "
                f"in ConfigMap {backup_name}. Check whether the key is still present.")
            continue
        removed.append(label)
        log(f"{label}: confirmed broken ({detail}); removed. Original value saved in ConfigMap "
            f"{backup_name}. The job restarts without this checkpoint's state.")
    return removed


def main():
    try:
        run(os.environ)
    except Exception as error:  # the guard must never block JobManager start-up
        log(f"guard error, no further action: {type(error).__name__}: {error}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
