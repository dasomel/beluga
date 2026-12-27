"""Join the evidence for traced Trino queries across control points (Issue #9).

Pure parsing and judging, no I/O. Lines are selected by the Trino query id; a line that names a
traced query id but cannot be read fails the trace. The report carries ids, user, group, action,
resource, result and time only: never log lines, addresses, paths, tokens or row values.
"""
import json
import re
from datetime import datetime, timedelta, timezone

SKEW = timedelta(seconds=30)
# Lakekeeper context: around the cluster-side evidence of the two queries (same clock as its events).
CONTEXT_TOLERANCE = timedelta(seconds=2)
GATEWAY_LINE = re.compile(
    r'^\S+ - \S+ \[(?P<time>[^\]]+)\] (?P<host>\S+) "[A-Z]+ (?P<path>\S+) [^"]*" '
    r'(?P<status>\d{3}) \d+ [\d.]+ (?P<rid>[0-9a-f]{32})\s*$')
NGINX_ERROR_LINE = re.compile(r"^\d{4}/\d{2}/\d{2} ")
TIMESTAMP = re.compile(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?(Z|[+-]\d{2}:\d{2})$")


def parse_time(value):
    """RFC 3339 with up to nanosecond precision (Python 3.9 fromisoformat takes neither Z nor 9 digits)."""
    match = TIMESTAMP.match(value or "")
    if not match:
        raise ValueError("not an RFC 3339 timestamp")
    base, fraction, zone = match.groups()
    fraction = (fraction or ".0")[1:7].ljust(6, "0")
    return datetime.fromisoformat("%s.%s%s" % (base, fraction, "+00:00" if zone == "Z" else zone))


def iso(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def strip_timestamps(text):
    """Drop the `kubectl logs --timestamps` prefix."""
    return [line.split(" ", 1)[1] if " " in line else "" for line in text.splitlines()]


def check_source(name, before, after, markers, logs):
    """Fail when a pod of a source changed, or the line seen before the queries is gone (rotation)."""
    if not before:
        return ["%s: no pod found" % name]
    if before != after:
        return ["%s: pod restarted or replaced inside the trace window; rerun the trace" % name]
    failures = []
    for pod in before:
        marker = markers.get(pod, "").strip()
        if not marker:
            failures.append("%s: no log line before the queries in pod %s, log continuity unprovable" % (name, pod))
        elif marker not in logs.get(pod, "").splitlines():
            failures.append("%s: log of pod %s rotated inside the trace window; rerun the trace" % (name, pod))
    return failures


def _resource(action):
    resource = action.get("resource")
    if not isinstance(resource, dict) or not resource:
        return "-"
    kind, value = next(iter(sorted(resource.items())))
    if kind == "table" and isinstance(value, dict):
        return ".".join(str(value.get(k, "?")) for k in ("catalogName", "schemaName", "tableName"))
    if kind == "column" and isinstance(value, dict):
        return ".".join(str(value.get(k, "?")) for k in ("catalogName", "schemaName", "tableName", "columnName"))
    name = value.get("name") if isinstance(value, dict) else None
    return "%s:%s" % (kind, name) if name else kind


def parse_opa(lines, query_ids, failures):
    decisions = {query: [] for query in query_ids}
    for line in lines:
        named = [query for query in query_ids if query in line]
        if not named:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            failures.append("OPA line naming query %s is not JSON" % named[0])
            continue
        if not isinstance(record, dict) or record.get("msg") != "Decision Log":
            continue
        field = "input.context.queryId"
        try:
            query = record["input"]["context"]["queryId"]
            if query not in decisions:
                continue
            field = "decision_id"
            decision_id = str(record["decision_id"])
            field = "time"
            when = parse_time(record["time"])
            field = "path"
            path = str(record["path"])
            field = "input.action.operation"
            action = record["input"]["action"]
            operation = str(action["operation"])
            field = "input.context.identity"
            identity = record["input"]["context"]["identity"]
            user, groups = str(identity["user"]), [str(g) for g in identity.get("groups") or []]
            field = "result"
            result = record.get("result")
            if path.endswith("/allow") and not isinstance(result, bool):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            failures.append("OPA decision line naming query %s: field %s missing or unreadable"
                            % (named[0], field))
            continue
        verdict = {True: "allow", False: "deny"}[result] if isinstance(result, bool) else "filter/mask"
        decisions[query].append({"id": decision_id, "time": when, "action": operation,
                                 "resource": _resource(action), "result": verdict,
                                 "user": user, "groups": groups})
    return decisions


def parse_gateway(lines, query_ids, host, failures):
    requests = {query: [] for query in query_ids}
    for line in lines:
        named = [query for query in query_ids if query in line]
        if not named or NGINX_ERROR_LINE.match(line):
            continue
        match = GATEWAY_LINE.match(line)
        try:
            if not match:
                raise ValueError
            when = datetime.strptime(match["time"], "%d/%b/%Y:%H:%M:%S %z")
        except ValueError:
            failures.append("gateway line naming query %s does not match access_log_format" % named[0])
            continue
        for query in named:
            if query in match["path"] and match["host"].split(":")[0] == host:
                requests[query].append({"id": match["rid"], "time": when, "status": int(match["status"])})
    return requests


def parse_lakekeeper(lines, window, failures):
    records = []
    for line in lines:
        if '"event_source"' not in line:
            continue
        try:
            record = json.loads(line)
            if record.get("event_source") != "audit":
                continue
            when = parse_time(record["time"])
        except (ValueError, KeyError, TypeError, AttributeError):
            failures.append("Lakekeeper audit line is not readable JSON with an RFC 3339 time")
            continue
        if not window or not window[0] <= when <= window[1]:
            continue
        actor = record.get("actor")
        principal = actor.get("principal", "") if isinstance(actor, dict) else ""
        # Only service identities are named; any other principal stays unnamed in the report.
        principal = principal if str(principal).startswith("oidc~service-account-") else "other"
        actions = record.get("actions")
        names = [str(a.get("action_name", "?")) for a in actions if isinstance(a, dict)] \
            if isinstance(actions, list) else []
        entities = []
        for entity in record.get("entities") or []:
            if isinstance(entity, dict):
                kind = str(entity.get("entity_type", "?"))
                name = entity.get(kind)
                # Name data objects only: a user or role entity would print a person's identity.
                named = kind in ("table", "view", "namespace") and isinstance(name, str)
                entities.append("%s:%s" % (kind, name) if named else kind)
        records.append({"entity": ",".join(entities) or "-", "reason": record.get("failure_reason"),
                        "id": str(record.get("request_id", "-")), "time": when, "actor": principal,
                        "action": ",".join(names) or "-", "result": str(record.get("decision", "-"))})
    return records


def evaluate(evidence):
    """Return (failures, result); an empty failure list means every link is present."""
    failures = []
    start, end = evidence["window"]
    window = (start - SKEW, end + SKEW)
    ids = [query["id"] for query in evidence["queries"]]
    decisions = parse_opa(evidence["opa"], ids, failures)
    requests = parse_gateway(evidence["gateway"], ids, evidence["host"], failures)
    seen = [item["time"] for found in (decisions, requests) for items in found.values() for item in items]
    span = (min(seen) - CONTEXT_TOLERANCE, max(seen) + CONTEXT_TOLERANCE) if seen else None
    context = parse_lakekeeper(evidence["lakekeeper"], span, failures)

    def in_window(what, when):
        if not window[0] <= when <= window[1]:
            failures.append("%s at %s is outside the trace window %s..%s"
                            % (what, iso(when), iso(window[0]), iso(window[1])))

    logins = []
    for event in evidence["events"]:
        if event.get("type") != "LOGIN":
            continue
        for field, expected in (("session", evidence["sid"]), ("user", evidence["user"]),
                                ("client", "trino"), ("error", None)):
            if event.get(field) != expected:
                failures.append("Keycloak LOGIN event: %s expected %s, got %s"
                                % (field, expected, event.get(field)))
        when = datetime.fromtimestamp(event["time_ms"] / 1000, timezone.utc)
        in_window("Keycloak LOGIN event", when)
        logins.append({"time": when, "session": event.get("session"), "client": event.get("client"),
                       "user": event.get("user")})
    if len(logins) != 1:
        failures.append("expected exactly one login: found %s Keycloak LOGIN events for the token session"
                        % (len(logins) or "no Keycloak LOGIN event, 0"))

    for query in evidence["queries"]:
        kind, table = query["kind"], query["table"]
        found, lines = decisions[query["id"]], requests[query["id"]]
        expected_error = None if kind == "allowed" else "PERMISSION_DENIED"
        if query["error"] != expected_error:
            failures.append("%s: Trino error expected %s, got %s" % (kind, expected_error, query["error"]))
        if not found:
            failures.append("%s: no OPA decision for query %s" % (kind, query["id"]))
        for decision in found:
            if decision["user"] != evidence["user"] or "analysts" not in decision["groups"]:
                failures.append("%s: OPA decision %s carries another identity (user expected %s with group analysts)"
                                % (kind, decision["id"], evidence["user"]))
            in_window("%s: OPA decision %s" % (kind, decision["id"]), decision["time"])
        selects = [d["result"] for d in found
                   if d["action"] == "SelectFromColumns" and d["resource"] == table]
        denies = [d for d in found if d["result"] == "deny"]
        if kind == "allowed":
            if "allow" not in selects:
                failures.append("allowed: no allow decision for SelectFromColumns on %s" % table)
            for decision in denies:
                failures.append("allowed: unexpected deny %s (%s on %s)"
                                % (decision["id"], decision["action"], decision["resource"]))
        elif "deny" not in selects:
            failures.append("denied: no deny decision for SelectFromColumns on %s" % table)
        if not any(200 <= line["status"] < 300 for line in lines):
            failures.append("%s: no gateway access line with a 2xx status for query %s" % (kind, query["id"]))
        for line in lines:
            in_window("%s: gateway request %s" % (kind, line["id"]), line["time"])

    return failures, {"user": evidence["user"], "logins": logins, "queries": evidence["queries"],
                      "decisions": decisions, "requests": requests, "context": context,
                      "context_window": span}


def render(result):
    out = ["Access trace (user %s)" % result["user"]]
    for login in result["logins"]:
        out.append("keycloak %s LOGIN session=%s client=%s user=%s"
                   % (iso(login["time"]), login["session"], login["client"], login["user"]))
    for query in result["queries"]:
        out.append("query %s id=%s action=SELECT resource=%s result=%s"
                   % (query["kind"], query["id"], query["table"], query["error"] or "success"))
        for d in sorted(result["decisions"][query["id"]], key=lambda d: d["time"]):
            out.append("  opa     %s decision_id=%s user=%s groups=%s action=%s resource=%s result=%s"
                       % (iso(d["time"]), d["id"], d["user"], ",".join(d["groups"]), d["action"],
                          d["resource"], d["result"]))
        for line in result["requests"][query["id"]]:
            out.append("  gateway %s request_id=%s status=%d" % (iso(line["time"]), line["id"], line["status"]))
    span = result["context_window"]
    out.append("lakekeeper audit events %s (first to last OPA/gateway evidence of the two queries, +/-%ds; context "
               "only, NOT linked to the user: Trino calls Lakekeeper as a service identity): %d"
               % ("%s..%s" % (iso(span[0]), iso(span[1])) if span else "(no query evidence)",
                  CONTEXT_TOLERANCE.total_seconds(), len(result["context"])))
    for record in result["context"]:
        out.append("  lakekeeper %s request_id=%s actor=%s action=%s entity=%s result=%s%s"
                   % (iso(record["time"]), record["id"], record["actor"], record["action"], record["entity"],
                      record["result"], " reason=%s" % record["reason"] if record["reason"] else ""))
    return "\n".join(out)
