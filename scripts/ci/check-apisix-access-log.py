#!/usr/bin/env python3
"""Fail-closed rendered-manifest gate for the APISIX gateway access log (Issue #9).

The access log must never carry the query string (OIDC code/state, id_token_hint,
presigned URL signatures) or credential headers. Renders every gateway overlay and
requires: only reviewed variables in the format (allowlist), the query-stripping map
as the sole configuration snippet content, and the reviewed values for the other
access_log settings that APISIX copies verbatim into nginx.conf.
Colima deploys the chart with no overlay, so the default render covers it.

Limits (this is not an nginx parser): other nginx_config values that APISIX copies
verbatim into nginx.conf, logger plugins on routes, a changed APISIX template or
image, and the nginx error log are not checked.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
CHART = "gitops/charts/beluga-platform"
RENDERS: list[tuple[str, list[str]]] = [
    ("default (Vagrant, Colima)", []),
    ("argocd", ["-f", "gitops/values/sso.yaml"]),
    ("kakao", ["-f", f"{CHART}/values-kakao.yaml", "-f", "gitops/values/sso.yaml",
               "-f", "gitops/values/domain-kakao.yaml"]),
]
# The variables of the reviewed format. To add one: confirm it cannot carry a query string,
# a credential or a body in the pinned APISIX version, then add it here in the same PR.
ALLOWED = frozenset({
    "remote_addr", "remote_user", "time_local", "http_host", "request_method", "beluga_log_path",
    "server_protocol", "status", "body_bytes_sent", "request_time", "request_id",
})
# $name, ${name}, or a bare "$" that is neither (rejected). nginx names are case-insensitive.
VARIABLE = re.compile(r"\$(?:\{([A-Za-z0-9_]+)\}|([A-Za-z0-9_]+))?")
# The only permitted snippet content, compared with whitespace collapsed and comment lines removed.
PATH_MAP = 'map $request_uri $beluga_log_path { "~^(?<beluga_path>[^?#]*)" $beluga_path; }'


def audit_config(config: object, identity: str) -> list[str]:
    """Validate one APISIX config.yaml document."""
    nginx = config.get("nginx_config") if isinstance(config, dict) else None
    http = nginx.get("http") if isinstance(nginx, dict) else None
    if not isinstance(http, dict):
        return [f"{identity}: missing nginx_config.http map"]
    errors: list[str] = []
    snippets: dict[str, str] = {}
    for key, value in nginx.items():
        if str(key).endswith("_snippet") and value is not None:
            if not isinstance(value, str):
                errors.append(f"{identity}: nginx_config.{key} must be a string, got {type(value).__name__}")
                continue
            code = " ".join(re.sub(r"(?m)^\s*#.*$", "", value).split())
            if code:
                snippets[str(key)] = code
    for key, code in snippets.items():
        if key != "http_configuration_snippet" or code != PATH_MAP:
            errors.append(
                f"{identity}: nginx_config.{key} may hold only the query-stripping map in "
                "http_configuration_snippet; review the addition and update PATH_MAP in this gate"
            )
    for key, allowed in (
        ("access_log", ("/dev/stdout",)),
        ("access_log_format_escape", (None, "default", "json")),
        ("access_log_buffer", (None,)),
    ):
        if http.get(key) not in allowed:
            errors.append(f"{identity}: nginx_config.http.{key} must be one of {allowed}, got {http.get(key)!r}")
    fmt = http.get("access_log_format")
    if not isinstance(fmt, str) or not fmt.strip():
        # Fail closed: APISIX's default format logs $request and $http_referer.
        errors.append(f"{identity}: nginx_config.http.access_log_format must be a non-empty string, got {fmt!r}")
        return errors
    if "'" in fmt:
        errors.append(f"{identity}: access_log_format must not contain a single quote (it ends the nginx string)")
    for match in VARIABLE.finditer(fmt):
        name = (match.group(1) or match.group(2) or "").lower()
        if name not in ALLOWED:
            errors.append(
                f"{identity}: access_log_format variable {match.group(0)!r} is not reviewed; confirm it "
                "carries no query string or credential, then add it to ALLOWED in this gate"
            )
    if "beluga_log_path" in fmt.lower() and snippets.get("http_configuration_snippet") != PATH_MAP:
        errors.append(f"{identity}: $beluga_log_path needs the query-stripping map in http_configuration_snippet")
    return errors


def audit_manifest(manifest: str, source: str) -> list[str]:
    try:
        docs = [d for d in yaml.safe_load_all(manifest) if isinstance(d, dict)]
        raws = [
            d.get("data", {}).get("config.yaml")
            for d in docs
            if d.get("kind") == "ConfigMap" and d.get("metadata", {}).get("name") == "apisix-config"
        ]
        if len(raws) != 1 or not isinstance(raws[0], str):
            return [f"{source}: expected exactly one ConfigMap apisix-config with data.config.yaml, got {len(raws)}"]
        return audit_config(yaml.safe_load(raws[0]), f"{source}: ConfigMap apisix-config data.config.yaml")
    except yaml.YAMLError as exc:
        return [f"{source}: invalid YAML: {exc}"]


def self_test() -> int:
    good_map = 'map $request_uri $beluga_log_path {\n  "~^(?<beluga_path>[^?#]*)" $beluga_path;\n}\n'
    count = 0

    def run(fmt: object = "$status", http: dict | None = None, **nginx: str) -> list[str]:
        settings = {"access_log": "/dev/stdout", "access_log_format": fmt, **(http or {})}
        nginx.setdefault("http_configuration_snippet", good_map)
        return audit_config({"nginx_config": {"http": settings, **nginx}}, "fixture")

    def reject(label: str, errors: list[str], expected: str = "") -> None:
        nonlocal count
        assert errors and expected in " ".join(errors), f"accepted {label}: {errors}"
        count += 1

    good = '"$request_method $beluga_log_path $server_protocol" $request_time $request_id'
    for fmt in (good, "${status} $Request_Method $request_id"):
        assert not run(fmt), f"safe format rejected: {run(fmt)}"
        count += 1
    for name in ("request", "request_uri", "args", "query_string", "arg_code", "upstream_uri",
                 "http_referer", "http_cookie", "http_authorization", "request_line",
                 "sent_http_location", "upstream_http_location", "cookie_session",
                 "sent_http_set_cookie", "http_x_api_key", "request_body", "upstream_mirror_uri", "is_args"):
        for variant in (f"${name}", f"${{{name}}}", f"${name.upper()}"):
            reject(variant, run(f'$status "{variant}"'), variant)
    for fmt in (None, "", 7, "$status $", "$status ${request", "$status'; access_log /dev/stderr; #"):
        reject(f"format {fmt!r}", run(fmt))
    reject("missing map", run(good, http_configuration_snippet=""), "needs the query-stripping map")
    for label, snippet in (
        ("non-stripping map", good_map.replace("[^?#]*", ".*")),
        ("second map", good_map + "map $uri $beluga_log_path { default $request_uri; }"),
        ("new variable from request_uri", good_map + "map $request_uri $leak { default $request_uri; }"),
        ("log_format newline", good_map + "log_format\n x '$request';"),
    ):
        reject(label, run(good, http_configuration_snippet=snippet))
    reject("server set override", run(good, http_server_configuration_snippet="set $beluga_log_path $request_uri;"))
    reject("location access_log", run(http_server_location_configuration_snippet="access_log /dev/stdout combined;"))
    for key, value in (
        ("access_log", "/dev/stdout combined; access_log /dev/stderr"),
        ("access_log_format_escape", "default 'x';"),
        ("access_log_buffer", "1k; access_log /dev/stderr"),
    ):
        reject(f"{key} injection", run(http={key: value}), key)
    assert not run(http_server_configuration_snippet="  # comment only\n"), "comment-only snippet rejected"
    reject("missing gateway config", audit_manifest("kind: ConfigMap\nmetadata: {name: other}\n", "none"))
    return count + 1


def main() -> int:
    try:
        print(f"Self-tests OK: {self_test()} fixtures.")
    except AssertionError as exc:
        print(f"FAIL: access-log gate self-test: {exc}", file=sys.stderr)
        return 1
    errors: list[str] = []
    for label, args in RENDERS:
        result = subprocess.run(
            ["helm", "template", CHART, *args], cwd=REPO_ROOT, capture_output=True, text=True,
            env={**os.environ, "KUBECONFIG": os.devnull},
        )
        if result.returncode != 0:
            errors.append(f"{label}: helm template exited {result.returncode}: {result.stderr.strip()}")
            continue
        errors.extend(audit_manifest(result.stdout, label))
    for error in errors:
        print(f"FAIL: {error}", file=sys.stderr)
    if errors:
        return 1
    print(f"APISIX access-log check PASSED: {len(RENDERS)} renders.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
