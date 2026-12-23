#!/usr/bin/env python3
"""Fail-closed rendered-manifest gate for the APISIX gateway access log (Issue #9).

The access log must never carry the query string (OIDC code/state, id_token_hint,
presigned URL signatures) or credential headers. Renders every gateway overlay and
rejects a missing format, a forbidden nginx variable, an extra log directive in a
configuration snippet, and a $beluga_log_path that is not the query-stripping map.
Colima deploys the chart with no overlay, so the default render covers it.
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
# nginx variable names are case-insensitive and may be written ${name}. The trailing
# lookahead makes the match word-exact, so $request_method and $request_id pass.
FORBIDDEN = re.compile(
    r"\$\{?(request|request_uri|args|query_string|arg_[a-z0-9_]+|upstream_uri"
    r"|http_referer|http_cookie|http_authorization)\}?(?![a-z0-9_])",
    re.IGNORECASE,
)
PATH_VAR = re.compile(r"\$\{?beluga_log_path\}?(?![a-z0-9_])", re.IGNORECASE)
PATH_MAP = re.compile(
    r'map\s+\$request_uri\s+\$beluga_log_path\s*\{\s*'
    r'"~\^\(\?<beluga_path>\[\^\?#\]\*\)"\s+\$beluga_path;\s*\}'
)
LOG_DIRECTIVE = re.compile(r"(?m)(?:^|[;{}])[ \t]*(log_format|access_log)[ \t]+(?!off[ \t]*;)")


def audit_config(config: object, identity: str) -> list[str]:
    """Validate one APISIX config.yaml document."""
    nginx = config.get("nginx_config") if isinstance(config, dict) else None
    http = nginx.get("http") if isinstance(nginx, dict) else None
    if not isinstance(http, dict):
        return [f"{identity}: missing nginx_config.http map"]
    errors: list[str] = []
    snippets = ""
    for key, value in nginx.items():
        if str(key).endswith("_snippet") and value is not None:
            if not isinstance(value, str):
                errors.append(f"{identity}: nginx_config.{key} must be a string, got {type(value).__name__}")
                continue
            code = re.sub(r"(?m)^\s*#.*$", "", value)
            found = LOG_DIRECTIVE.search(code)
            if found:
                errors.append(f"{identity}: nginx_config.{key} must not declare {found.group(1)}")
            if key == "http_configuration_snippet":
                snippets = code
    fmt = http.get("access_log_format")
    if not isinstance(fmt, str) or not fmt.strip():
        # Fail closed: APISIX's default format logs $request and $http_referer.
        errors.append(f"{identity}: nginx_config.http.access_log_format must be a non-empty string, got {fmt!r}")
        return errors
    for match in FORBIDDEN.finditer(fmt):
        errors.append(f"{identity}: access_log_format must not contain ${match.group(1)}")
    if PATH_VAR.search(fmt) and not PATH_MAP.search(snippets):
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

    def run(fmt: object, **nginx: str) -> list[str]:
        http = {} if fmt is None else {"access_log_format": fmt}
        return audit_config({"nginx_config": {"http": http, **nginx}}, "fixture")

    good = '"$request_method $beluga_log_path $server_protocol" $request_time $request_id'
    count = 0
    assert not run(good, http_configuration_snippet=good_map), "safe format rejected"
    assert not run("$status $request_method $request_id $arg $args_x $upstream_status"), "word-exact match broken"
    count += 2
    for name in ("request", "request_uri", "args", "query_string", "arg_code", "upstream_uri",
                 "http_referer", "http_cookie", "http_authorization"):
        for variant in (f"${name}", f"${{{name}}}", f"${name.upper()}"):
            assert run(f'$status "{variant}"'), f"accepted {variant}"
            count += 1
    for bad in (None, "", 7):
        assert run(bad), f"accepted format {bad!r}"
        count += 1
    assert run(good), "accepted $beluga_log_path without a map"
    assert run(good, http_configuration_snippet=good_map.replace("[^?#]*", ".*")), "accepted a non-stripping map"
    assert run("$status", http_server_configuration_snippet="access_log /dev/stdout combined;"), "extra access_log"
    assert run("$status", http_configuration_snippet="log_format x '$request';"), "extra log_format"
    assert not run("$status", http_server_configuration_snippet="access_log off;"), "access_log off rejected"
    assert audit_manifest("kind: ConfigMap\nmetadata: {name: other}\n", "none"), "accepted missing gateway config"
    return count + 6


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
