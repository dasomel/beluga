#!/usr/bin/env python3
"""Offline static validation gate for CloudNativePG PostgreSQL backup configuration (Issue #46).

Issue #46 requirements:
  "Define backup classes, retention periods, and recovery windows for ... PostgreSQL"
  "Protect backup repositories from routine modification/deletion"

This check enforces offline, fail-closed assertions on rendered Helm manifests.
D-BCP-3 (#5): postgres-main backs up through the CNPG Barman Cloud Plugin, not the in-tree
spec.backup.barmanObjectStore (deprecated in CNPG 1.30, removed in a later minor):
1. Cluster resource (postgres-main in namespace database):
   - spec.backup is absent (no in-tree barmanObjectStore, no orphaned retentionPolicy).
   - spec.plugins holds exactly one barman-cloud.cloudnative-pg.io entry with enabled: true spelled
     out (D-BCP-5: atomic list, else ArgoCD loops), isWALArchiver: true and a barmanObjectName; a
     serverName parameter, if set, equals the Cluster name (the in-tree default, so the existing
     archive stays one catalogue).
   - The referenced ObjectStore (barmancloud.cnpg.io/v1) is rendered in the same namespace, ordered
     before the Cluster (sync-wave), with configuration.destinationPath (s3://...) and endpointURL,
     no configuration.serverName (the plugin rejects it there), s3Credentials via secretKeyRef
     (mappings with non-empty 'name' and 'key', never inline plaintext), WAL compression from an
     approved list (PITR), and spec.retentionPolicy matching ^[1-9][0-9]*[dwm]$ (not nested under
     configuration).
2. ScheduledBackup resource:
   - Present in the same namespace and targeting the postgres-main Cluster, method plugin with
     pluginConfiguration.name barman-cloud.cloudnative-pg.io.
   - spec.backupOwnerReference is set to 'self' to tie backup object lifecycles to the schedule.
   - spec.schedule contains a valid robfig/cron 6-field expression (seconds included).
3. Built-in negative self-tests run on every invocation to prove fail-closed enforcement.
"""
from __future__ import annotations

import copy
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
# D-BCP-2 (#5): the same provisioner identity also creates the manager-db backup bucket (Barman Cloud Plugin).
# Its actions may be Admin on the postgres-main bucket plus Admin on exactly these buckets, nothing else.
# D-AIRFLOW-RLOG-1 (#408): it also creates the Airflow remote log bucket (airflow.remoteLogging.bucket default).
OTHER_PROVISIONED_BUCKETS = ("beluga-manager-db-backups", "airflow-logs")
CHART_PATH = REPO_ROOT / "gitops" / "charts" / "beluga-data"

PROFILES: dict[str, list[str]] = {
    "32": [],
    "48": ["--set", "openmetadata.enabled=true,trino.workerEnabled=true"],
    "64": ["--set", "openmetadata.enabled=true,trino.workerEnabled=true"],
}

RETENTION_PATTERN = re.compile(r"^[1-9][0-9]*[dwm]$")
ALLOWED_WAL_COMPRESSION = frozenset({"gzip", "bzip2", "lz4", "snappy", "xz", "zstd"})
ALLOWED_BACKUP_OWNER_REFS = frozenset({"self", "cluster", "none"})
PLUGIN_NAME = "barman-cloud.cloudnative-pg.io"


class UniqueLoader(yaml.SafeLoader):
    """Reject duplicate YAML keys instead of silently overwriting fields."""


def unique_mapping(loader, node):
    result = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node)
        if key in result:
            raise ValueError(f"duplicate YAML key: {key}")
        result[key] = loader.construct_object(value_node)
    return result


UniqueLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, unique_mapping)


def parse_manifests(manifest_text: str) -> list[dict[str, Any]]:
    """Parse a multi-document YAML stream into resource dicts."""
    resources: list[dict[str, Any]] = []
    for doc in yaml.load_all(manifest_text, Loader=UniqueLoader):
        if not doc:
            continue
        if doc.get("kind") == "List":
            resources.extend(doc.get("items", []))
        elif isinstance(doc, dict) and "kind" in doc and "metadata" in doc:
            resources.append(doc)
    return resources


def _is_valid_cron_field(field: str, min_val: int, max_val: int) -> bool:
    if field == "*":
        return True
    if "/" in field:
        parts = field.split("/")
        if len(parts) != 2:
            return False
        base, step = parts
        if not step.isdigit() or int(step) <= 0:
            return False
        if base != "*" and not _is_valid_cron_field(base, min_val, max_val):
            return False
        return True
    if "," in field:
        parts = field.split(",")
        return all(_is_valid_cron_field(p, min_val, max_val) for p in parts)
    if "-" in field:
        parts = field.split("-")
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            start, end = int(parts[0]), int(parts[1])
            return min_val <= start <= end <= max_val
        return False
    if field.isdigit():
        return min_val <= int(field) <= max_val
    return False


def validate_cron_expression(expr: str) -> tuple[bool, str]:
    # 리뷰 실측(이슈 #46): CNPG ScheduledBackup.spec.schedule은 robfig/cron 파서를 쓰며
    # 이는 Kubernetes CronJob과 달리 초 필드가 필수인 6필드 형식만 받는다. 5필드
    # Kubernetes 스타일 식을 관대하게 허용하면 CNPG가 실제로 거부하거나(필드 개수 불일치)
    # 의도와 다른 일정으로 해석하는 값을 이 게이트가 통과시키게 된다.
    if not isinstance(expr, str) or not expr.strip():
        return False, "cron expression must be a non-empty string"
    tokens = expr.strip().split()
    if len(tokens) != 6:
        return False, f"CNPG ScheduledBackup requires a 6-field robfig/cron expression (seconds minutes hours dom month dow), got {len(tokens)} field(s)"
    ranges = [(0, 59), (0, 59), (0, 23), (1, 31), (1, 12), (0, 7)]

    for token, (min_v, max_v) in zip(tokens, ranges):
        if not _is_valid_cron_field(token, min_v, max_v):
            return False, f"invalid field '{token}' for range {min_v}-{max_v}"
    return True, ""


def _wave(resource: dict[str, Any]) -> int:
    raw = resource.get("metadata", {}).get("annotations", {}).get("argocd.argoproj.io/sync-wave", "0")
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{resource.get('kind')}/{resource.get('metadata', {}).get('name')} has non-integer sync-wave {raw!r}")


def validate_bucket_provisioning(resources: list[dict[str, Any]], destination_path: str) -> dict[str, Any]:
    """Issue #5: the bucket named in destinationPath must be created at deploy time.

    barman-cloud tries CreateBucket when the bucket is missing; the backup identity (correctly)
    has no Admin, so a never-created bucket means ContinuousArchiving=False forever.
    """
    bucket = destination_path[len("s3://"):].strip("/").split("/", 1)[0]
    cluster = next(
        r for r in resources
        if r.get("kind") == "Cluster" and r.get("metadata", {}).get("name") == "postgres-main"
    )
    jobs = [
        r for r in resources
        if r.get("kind") == "Job"
        and isinstance(r.get("spec", {}).get("template", {}).get("spec"), dict)
        and any(
            bucket in " ".join(c.get("args", [])) and "-X PUT" in " ".join(c.get("args", []))
            for c in r["spec"]["template"]["spec"].get("containers", [])
        )
    ]
    if not jobs:
        raise ValueError(f"no Job provisions bucket {bucket!r} (PUT) - archiving would fail with CreateBucket AccessDenied")
    job = jobs[0]
    jname = job["metadata"]["name"]
    ann = job["metadata"].get("annotations", {})
    if ann.get("argocd.argoproj.io/hook") != "Sync":
        raise ValueError(f"Job/{jname} must be an ArgoCD Sync hook")
    if "BeforeHookCreation" not in ann.get("argocd.argoproj.io/hook-delete-policy", ""):
        raise ValueError(f"Job/{jname} must use hook-delete-policy BeforeHookCreation (repeat-sync safe)")
    if _wave(job) > _wave(cluster):
        raise ValueError(f"Job/{jname} sync-wave must not be later than the CNPG Cluster's")

    # Least privilege: only the provisioner holds Admin on the bucket; the backup writer never does.
    identities = None
    for r in resources:
        if r.get("kind") == "ConfigMap" and r.get("metadata", {}).get("name") == "seaweedfs-s3-identities-template":
            identities = json.loads(r["data"]["identities.json"])["identities"]
    if identities is None:
        raise ValueError("seaweedfs-s3-identities-template ConfigMap not found")
    admins = [i["name"] for i in identities if f"Admin:{bucket}" in i.get("actions", [])]
    if len(admins) != 1:
        raise ValueError(f"exactly one identity must hold Admin:{bucket}, got {admins}")
    allowed = {f"Admin:{bucket}", *(f"Admin:{b}" for b in OTHER_PROVISIONED_BUCKETS)}
    for i in identities:
        if i["name"] == admins[0] and not set(i.get("actions", [])) <= allowed:
            raise ValueError(
                f"{admins[0]} actions must be Admin on the backup buckets only {sorted(allowed)}, got {i.get('actions')}"
            )
        # Unnamed/global Admin grants every bucket - never allowed on any identity.
        if any(a == "Admin" or a.startswith("Admin:*") for a in i.get("actions", [])):
            raise ValueError(f"identity {i['name']} holds a global Admin action")
    placeholders = set(re.findall(r"__[A-Z0-9_]+__", next(
        r["data"]["identities.json"] for r in resources
        if r.get("kind") == "ConfigMap" and r.get("metadata", {}).get("name") == "seaweedfs-s3-identities-template"
    )))
    sts = next((r for r in resources if r.get("kind") == "StatefulSet" and r.get("metadata", {}).get("name") == "seaweedfs"), None)
    if sts is None:
        raise ValueError("StatefulSet/seaweedfs not found")
    init_text = " ".join(
        " ".join(c.get("command", []) + c.get("args", []))
        for c in sts["spec"]["template"]["spec"].get("initContainers", [])
    )
    unsubstituted = sorted(ph for ph in placeholders if ph not in init_text)
    if unsubstituted:
        raise ValueError(f"identity placeholders never substituted by the init container: {unsubstituted}")
    if "__POSTGRES_BACKUP_ADMIN_ACCESS_KEY__" not in placeholders or "__POSTGRES_BACKUP_ADMIN_SECRET_KEY__" not in placeholders:
        raise ValueError("provisioner identity placeholders missing from identities template")

    # Job must not hang forever (e.g. missing Secret -> CreateContainerConfigError) and must be egress-allowed.
    if not isinstance(job["spec"].get("activeDeadlineSeconds"), int):
        raise ValueError(f"Job/{jname} must set activeDeadlineSeconds so a stuck hook fails instead of hanging")
    pod_labels = job["spec"]["template"].get("metadata", {}).get("labels", {})
    job_ns = job["metadata"].get("namespace")

    def _selects(np: dict[str, Any]) -> bool:
        sel = np["spec"].get("podSelector", {}).get("matchLabels", {})
        return all(pod_labels.get(k) == v for k, v in sel.items())

    def _egress_ports(np: dict[str, Any], target_label: tuple[str, str] | None) -> set[tuple[str, int]]:
        found: set[tuple[str, int]] = set()
        for rule in np["spec"].get("egress", []) or []:
            tos = rule.get("to", [])
            if target_label is not None and not any(
                t.get("podSelector", {}).get("matchLabels", {}).get(target_label[0]) == target_label[1] for t in tos
            ):
                continue
            for port in rule.get("ports", []):
                found.add((port.get("protocol", "TCP"), port.get("port")))
        return found

    egress_nps = [
        r for r in resources
        if r.get("kind") == "NetworkPolicy" and r["metadata"].get("namespace") == job_ns
        and "Egress" in r["spec"].get("policyTypes", []) and _selects(r)
    ]
    s3_port = next(
        (p["port"] for r in resources if r.get("kind") == "Service" and r["metadata"].get("name") == "seaweedfs-s3"
         for p in r["spec"]["ports"] if p.get("name") == "s3"), None)
    if not any(("TCP", s3_port) in _egress_ports(np, ("app", "seaweedfs")) for np in egress_nps):
        raise ValueError(f"no NetworkPolicy lets Job/{jname} pods egress to seaweedfs:{s3_port} (namespace is default-deny)")
    if not any(("UDP", 53) in _egress_ports(np, None) and ("TCP", 53) in _egress_ports(np, None) for np in egress_nps):
        raise ValueError(f"no NetworkPolicy lets Job/{jname} pods egress to cluster DNS (53 UDP+TCP)")
    for i in identities:
        if i["name"] == "postgres-backup-service" and any(a.startswith("Admin") for a in i["actions"]):
            raise ValueError("postgres-backup-service must not hold Admin (bucket-create) actions")
    return {"job": f"{job['metadata'].get('namespace')}/{jname}", "bucket": bucket, "adminIdentity": admins[0]}


def validate_postgres_backup(resources: list[dict[str, Any]]) -> dict[str, Any]:
    """Validate CNPG Cluster backup configuration and ScheduledBackup resources.

    Returns a summary dict on success, or raises ValueError with a diagnostic.
    """
    clusters = [
        r for r in resources
        if r.get("apiVersion", "").startswith("postgresql.cnpg.io/")
        and r.get("kind") == "Cluster"
        and r.get("metadata", {}).get("name") == "postgres-main"
    ]
    if not clusters:
        raise ValueError("Cluster 'postgres-main' not found in rendered manifests")

    cluster = clusters[0]
    ns = cluster.get("metadata", {}).get("namespace", "database")
    spec = cluster.get("spec")
    if not isinstance(spec, dict):
        raise ValueError("Cluster 'postgres-main' is missing spec")

    # D-BCP-3: the in-tree path is gone. A leftover spec.backup would either keep the deprecated
    # barmanObjectStore (CNPG rejects it next to a WAL-archiver plugin) or a retentionPolicy the
    # plugin ignores (retention lives in the ObjectStore).
    if "backup" in spec:
        raise ValueError(
            "Cluster 'postgres-main' must not declare spec.backup: backups go through the Barman Cloud "
            "Plugin (spec.plugins + ObjectStore); in-tree barmanObjectStore is deprecated (D-BCP-3)"
        )

    # 1. Plugin as WAL archiver
    plugins = [p for p in spec.get("plugins") or [] if isinstance(p, dict) and p.get("name") == PLUGIN_NAME]
    if len(plugins) != 1:
        raise ValueError(f"Cluster 'postgres-main' must list plugin {PLUGIN_NAME} exactly once in spec.plugins")
    plugin = plugins[0]
    if plugin.get("enabled") is not True:
        raise ValueError(
            "spec.plugins[].enabled must be spelled out as true (CNPG defaults it; plugins is an atomic "
            "list, so omitting it keeps ArgoCD OutOfSync, D-BCP-5)"
        )
    if plugin.get("isWALArchiver") is not True:
        raise ValueError("spec.plugins[].isWALArchiver must be true (otherwise no WAL archiving, no PITR)")
    params = plugin.get("parameters") or {}
    store_name = params.get("barmanObjectName")
    if not isinstance(store_name, str) or not store_name.strip():
        raise ValueError("spec.plugins[].parameters.barmanObjectName must name the ObjectStore")
    cluster_name = cluster["metadata"]["name"]
    server_name = params.get("serverName", cluster_name)
    if server_name != cluster_name:
        raise ValueError(
            f"plugin serverName {server_name!r} differs from {cluster_name!r}, the in-tree default the "
            "existing archive was written under: base backups and WAL would split into two catalogues"
        )

    stores = [
        r for r in resources
        if r.get("apiVersion") == "barmancloud.cnpg.io/v1" and r.get("kind") == "ObjectStore"
        and r.get("metadata", {}).get("name") == store_name
    ]
    if len(stores) != 1:
        raise ValueError(f"expected one ObjectStore {store_name!r} (barmancloud.cnpg.io/v1), found {len(stores)}")
    store = stores[0]
    if store["metadata"].get("namespace") != ns:
        raise ValueError(f"ObjectStore {store_name!r} must be in the Cluster's namespace {ns!r}")
    if _wave(store) >= _wave(cluster):
        raise ValueError(f"ObjectStore {store_name!r} sync-wave must be earlier than the Cluster's")
    store_spec = store.get("spec") or {}
    barman = store_spec.get("configuration")
    if not isinstance(barman, dict) or not barman:
        raise ValueError(f"ObjectStore {store_name!r} has missing or empty spec.configuration")
    if "serverName" in barman:
        raise ValueError(
            "ObjectStore configuration.serverName must stay empty (the plugin rejects it; "
            "use the Cluster plugin parameter)"
        )

    destination_path = barman.get("destinationPath")
    if not isinstance(destination_path, str) or not destination_path.startswith("s3://"):
        raise ValueError(
            f"destinationPath must be a non-empty s3:// URI, got: {destination_path!r}"
        )

    endpoint_url = barman.get("endpointURL")
    if not isinstance(endpoint_url, str) or not (
        endpoint_url.startswith("http://") or endpoint_url.startswith("https://")
    ):
        raise ValueError(
            f"endpointURL must be a valid http(s) URL, got: {endpoint_url!r}"
        )

    # 2. Secret hygiene: credentials MUST come from secretKeyRef (no inline plaintext)
    s3_creds = barman.get("s3Credentials")
    if not isinstance(s3_creds, dict) or not s3_creds:
        raise ValueError("ObjectStore configuration is missing s3Credentials")

    for cred_field in ("accessKeyId", "secretAccessKey"):
        ref = s3_creds.get(cred_field)
        if isinstance(ref, str):
            raise ValueError(
                f"s3Credentials.{cred_field} contains inline plaintext credential; "
                "must reference a Secret via name and key"
            )
        if not isinstance(ref, dict):
            raise ValueError(
                f"s3Credentials.{cred_field} must be a dict referencing a Secret"
            )
        ref_name = ref.get("name")
        ref_key = ref.get("key")
        if not isinstance(ref_name, str) or not ref_name.strip():
            raise ValueError(f"s3Credentials.{cred_field}.name must be a non-empty string")
        if not isinstance(ref_key, str) or not ref_key.strip():
            raise ValueError(f"s3Credentials.{cred_field}.key must be a non-empty string")

    # 3. WAL archiving validation (required for PITR)
    wal = barman.get("wal")
    if not isinstance(wal, dict) or not wal:
        raise ValueError("ObjectStore configuration is missing wal archiving configuration")

    wal_compression = wal.get("compression")
    if wal_compression not in ALLOWED_WAL_COMPRESSION:
        raise ValueError(
            f"wal.compression must be one of {sorted(ALLOWED_WAL_COMPRESSION)}, got: {wal_compression!r}"
        )

    # 4. Retention policy validation
    # 리뷰 실측(이슈 #46): in-tree에서는 spec.backup 직계였고, 플러그인에서는 ObjectStore의 spec.retentionPolicy다
    # (configuration 밑은 CRD에 없는 필드). 잘못 배치된 값을 대체 경로로 구제하지 않고 그 자체로 실패시킨다.
    if "retentionPolicy" in barman:
        raise ValueError(
            "retentionPolicy must not be nested under ObjectStore spec.configuration "
            "(the plugin reads spec.retentionPolicy; the nested field is unknown to the CRD)"
        )
    retention = store_spec.get("retentionPolicy")
    if not isinstance(retention, str) or not retention.strip():
        raise ValueError("ObjectStore spec.retentionPolicy must be set")
    if not RETENTION_PATTERN.match(retention.strip()):
        raise ValueError(
            f"retentionPolicy must match CNPG duration format '^[1-9][0-9]*[dwm]$' (e.g. '30d'), got: {retention!r}"
        )

    # 5. ScheduledBackup resource validation
    scheduled_backups = [
        r for r in resources
        if r.get("apiVersion", "").startswith("postgresql.cnpg.io/")
        and r.get("kind") == "ScheduledBackup"
        and r.get("metadata", {}).get("namespace", "database") == ns
        and r.get("spec", {}).get("cluster", {}).get("name") == "postgres-main"
    ]
    if not scheduled_backups:
        raise ValueError(
            f"No ScheduledBackup found in namespace '{ns}' targeting Cluster 'postgres-main'"
        )

    sched_resource = scheduled_backups[0]
    sched_name = sched_resource.get("metadata", {}).get("name", "unknown")
    sched_spec = sched_resource.get("spec", {})

    owner_ref = sched_spec.get("backupOwnerReference")
    if owner_ref != "self":
        raise ValueError(
            f"ScheduledBackup/{sched_name} backupOwnerReference must be 'self', got: {owner_ref!r}"
        )

    schedule = sched_spec.get("schedule")
    valid_cron, cron_err = validate_cron_expression(schedule)
    if not valid_cron:
        raise ValueError(f"ScheduledBackup/{sched_name} schedule is invalid: {cron_err}")

    method = sched_spec.get("method", "barmanObjectStore")
    if method != "plugin":
        raise ValueError(
            f"ScheduledBackup/{sched_name} method must be 'plugin' (D-BCP-3), got: {method!r}"
        )
    if (sched_spec.get("pluginConfiguration") or {}).get("name") != PLUGIN_NAME:
        raise ValueError(f"ScheduledBackup/{sched_name} pluginConfiguration.name must be {PLUGIN_NAME!r}")

    bucket_provisioning = validate_bucket_provisioning(resources, destination_path)

    return {
        "cluster": f"{ns}/postgres-main",
        "objectStore": f"{ns}/{store_name}",
        "serverName": server_name,
        "bucketProvisioning": bucket_provisioning,
        "destinationPath": destination_path,
        "endpointURL": endpoint_url,
        "credentials": {
            "accessKeyIdSecret": s3_creds["accessKeyId"]["name"],
            "accessKeyIdKey": s3_creds["accessKeyId"]["key"],
            "secretAccessKeySecret": s3_creds["secretAccessKey"]["name"],
            "secretAccessKeyKey": s3_creds["secretAccessKey"]["key"],
        },
        "walCompression": wal_compression,
        "retentionPolicy": retention,
        "scheduledBackup": {
            "name": sched_name,
            "schedule": schedule,
            "backupOwnerReference": owner_ref,
            "method": method,
        },
    }


def _make_valid_fixture() -> list[dict[str, Any]]:
    cluster = {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "Cluster",
        "metadata": {"name": "postgres-main", "namespace": "database"},
        "spec": {
            "plugins": [{
                "name": PLUGIN_NAME, "enabled": True, "isWALArchiver": True,
                "parameters": {"barmanObjectName": "postgres-main-backups", "serverName": "postgres-main"},
            }],
        },
    }
    scheduled = {
        "apiVersion": "postgresql.cnpg.io/v1",
        "kind": "ScheduledBackup",
        "metadata": {"name": "postgres-main-backup", "namespace": "database"},
        "spec": {
            "cluster": {"name": "postgres-main"},
            "backupOwnerReference": "self",
            "method": "plugin",
            "pluginConfiguration": {"name": PLUGIN_NAME},
            "schedule": "0 0 2 * * *",
        },
    }
    job = {
        "apiVersion": "batch/v1",
        "kind": "Job",
        "metadata": {
            "name": "postgres-backup-bucket",
            "namespace": "storage",
            "annotations": {
                "argocd.argoproj.io/hook": "Sync",
                "argocd.argoproj.io/hook-delete-policy": "BeforeHookCreation",
                "argocd.argoproj.io/sync-wave": "0",
            },
        },
        "spec": {"template": {"spec": {"containers": [{
            "name": "create-bucket",
            "command": ["/bin/sh", "-c"],
            "args": ['curl -s -X PUT "http://s3/beluga-postgres-backups" --aws-sigv4 x'],
        }]}}},
    }
    identities = {"identities": [
        {"name": "postgres-backup-service",
         "actions": ["Read:beluga-postgres-backups", "Write:beluga-postgres-backups", "List:beluga-postgres-backups"]},
        {"name": "postgres-backup-provisioner", "actions": ["Admin:beluga-postgres-backups"],
         "credentials": [{"accessKey": "__POSTGRES_BACKUP_ADMIN_ACCESS_KEY__",
                          "secretKey": "__POSTGRES_BACKUP_ADMIN_SECRET_KEY__"}]},
    ]}
    cm = {
        "apiVersion": "v1",
        "kind": "ConfigMap",
        "metadata": {"name": "seaweedfs-s3-identities-template", "namespace": "storage"},
        "data": {"identities.json": json.dumps(identities)},
    }
    job["spec"]["activeDeadlineSeconds"] = 900
    job["spec"]["template"]["metadata"] = {"labels": {"app": "postgres-backup-bucket"}}
    sts = {
        "apiVersion": "apps/v1", "kind": "StatefulSet",
        "metadata": {"name": "seaweedfs", "namespace": "storage"},
        "spec": {"template": {"spec": {"initContainers": [{
            "name": "render-s3-identities", "command": ["sh", "-c"],
            "args": ["sed -e s|__POSTGRES_BACKUP_ADMIN_ACCESS_KEY__|a|g -e s|__POSTGRES_BACKUP_ADMIN_SECRET_KEY__|b|g in"],
        }]}}},
    }
    svc = {
        "apiVersion": "v1", "kind": "Service",
        "metadata": {"name": "seaweedfs-s3", "namespace": "storage"},
        "spec": {"ports": [{"name": "s3", "port": 8333}]},
    }
    np_s3 = {
        "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
        "metadata": {"name": "postgres-backup-bucket-egress", "namespace": "storage"},
        "spec": {"podSelector": {"matchLabels": {"app": "postgres-backup-bucket"}}, "policyTypes": ["Egress"],
                 "egress": [{"to": [{"podSelector": {"matchLabels": {"app": "seaweedfs"}}}],
                             "ports": [{"protocol": "TCP", "port": 8333}]}]},
    }
    np_dns = {
        "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
        "metadata": {"name": "allow-cluster-dns", "namespace": "storage"},
        "spec": {"podSelector": {}, "policyTypes": ["Egress"],
                 "egress": [{"to": [{"podSelector": {"matchLabels": {"k8s-app": "kube-dns"}}}],
                             "ports": [{"protocol": "UDP", "port": 53}, {"protocol": "TCP", "port": 53}]}]},
    }
    store = {
        "apiVersion": "barmancloud.cnpg.io/v1",
        "kind": "ObjectStore",
        "metadata": {"name": "postgres-main-backups", "namespace": "database",
                     "annotations": {"argocd.argoproj.io/sync-wave": "-1"}},
        "spec": {
            "retentionPolicy": "30d",
            "configuration": {
                "destinationPath": "s3://beluga-postgres-backups/",
                "endpointURL": "http://seaweedfs-s3.storage.svc.cluster.local:8333",
                "s3Credentials": {
                    "accessKeyId": {"name": "postgres-backup-s3-credential", "key": "access-key"},
                    "secretAccessKey": {"name": "postgres-backup-s3-credential", "key": "secret-key"},
                },
                "wal": {"compression": "gzip"},
            },
        },
    }
    return [cluster, scheduled, job, cm, sts, svc, np_s3, np_dns, store]


def self_test() -> int:
    """Run built-in negative and positive fixtures to prove fail-closed detection."""
    base = _make_valid_fixture()

    # 1. Positive baseline fixture must pass
    summary = validate_postgres_backup(base)
    assert summary["retentionPolicy"] == "30d", "positive fixture failed"

    negative_cases: list[tuple[str, Any]] = []

    # D-BCP-3: in-tree configuration left next to the plugin
    c = copy.deepcopy(base)
    c[0]["spec"]["backup"] = {"barmanObjectStore": {"destinationPath": "s3://beluga-postgres-backups/"}}
    negative_cases.append(("in-tree barmanObjectStore still declared", c))

    c = copy.deepcopy(base)
    c[0]["spec"]["backup"] = {"retentionPolicy": "30d"}
    negative_cases.append(("orphaned spec.backup.retentionPolicy", c))

    c = copy.deepcopy(base)
    del c[0]["spec"]["plugins"]
    negative_cases.append(("no plugins (no archiving at all)", c))

    c = copy.deepcopy(base)
    c[0]["spec"]["plugins"].append(copy.deepcopy(c[0]["spec"]["plugins"][0]))
    negative_cases.append(("plugin listed twice", c))

    c = copy.deepcopy(base)
    del c[0]["spec"]["plugins"][0]["enabled"]
    negative_cases.append(("plugin enabled left to the default (D-BCP-5)", c))

    c = copy.deepcopy(base)
    c[0]["spec"]["plugins"][0]["isWALArchiver"] = False
    negative_cases.append(("plugin is not the WAL archiver", c))

    c = copy.deepcopy(base)
    del c[0]["spec"]["plugins"][0]["parameters"]["barmanObjectName"]
    negative_cases.append(("no barmanObjectName", c))

    c = copy.deepcopy(base)
    c[0]["spec"]["plugins"][0]["parameters"]["serverName"] = "postgres-main-v2"
    negative_cases.append(("serverName splits the archive", c))

    c = copy.deepcopy(base)
    del c[8]
    negative_cases.append(("referenced ObjectStore not rendered", c))

    c = copy.deepcopy(base)
    c[8]["metadata"]["namespace"] = "platform-system"
    negative_cases.append(("ObjectStore in another namespace", c))

    c = copy.deepcopy(base)
    del c[8]["metadata"]["annotations"]
    negative_cases.append(("ObjectStore not ordered before the Cluster", c))

    c = copy.deepcopy(base)
    c[8]["spec"]["configuration"]["serverName"] = "postgres-main"
    negative_cases.append(("serverName in the ObjectStore", c))

    # Invalid destinationPath
    c = copy.deepcopy(base)
    c[8]["spec"]["configuration"]["destinationPath"] = "http://not-an-s3-uri"
    negative_cases.append(("invalid destinationPath", c))

    # Missing endpointURL
    c = copy.deepcopy(base)
    del c[8]["spec"]["configuration"]["endpointURL"]
    negative_cases.append(("missing endpointURL", c))

    # Inline plaintext accessKeyId
    c = copy.deepcopy(base)
    c[8]["spec"]["configuration"]["s3Credentials"]["accessKeyId"] = "PLAINTEXT_KEY_ID"
    negative_cases.append(("inline plaintext accessKeyId", c))

    # Inline plaintext secretAccessKey
    c = copy.deepcopy(base)
    c[8]["spec"]["configuration"]["s3Credentials"]["secretAccessKey"] = "PLAINTEXT_SECRET"
    negative_cases.append(("inline plaintext secretAccessKey", c))

    # Missing key in secretKeyRef
    c = copy.deepcopy(base)
    del c[8]["spec"]["configuration"]["s3Credentials"]["accessKeyId"]["key"]
    negative_cases.append(("missing secretKeyRef key", c))

    # Missing wal archiving
    c = copy.deepcopy(base)
    del c[8]["spec"]["configuration"]["wal"]
    negative_cases.append(("missing wal archiving", c))

    # Invalid wal compression
    c = copy.deepcopy(base)
    c[8]["spec"]["configuration"]["wal"]["compression"] = "7zip"
    negative_cases.append(("invalid wal compression", c))

    # Missing retentionPolicy
    c = copy.deepcopy(base)
    del c[8]["spec"]["retentionPolicy"]
    negative_cases.append(("missing retentionPolicy", c))

    # retentionPolicy nested under configuration instead of spec (unknown to the CRD; the gate
    # must not treat it as a valid alternate location)
    c = copy.deepcopy(base)
    del c[8]["spec"]["retentionPolicy"]
    c[8]["spec"]["configuration"]["retentionPolicy"] = "30d"
    negative_cases.append(("retentionPolicy nested under configuration", c))

    # Invalid retentionPolicy format (e.g. non-duration, negative, zero)
    for bad_ret in ("invalid", "-10d", "0d", "30days", "1y"):
        c = copy.deepcopy(base)
        c[8]["spec"]["retentionPolicy"] = bad_ret
        negative_cases.append((f"invalid retentionPolicy '{bad_ret}'", c))

    # Missing ScheduledBackup
    c = copy.deepcopy(base)
    c = [c[0]]
    negative_cases.append(("missing ScheduledBackup", c))

    # ScheduledBackup targeting different cluster
    c = copy.deepcopy(base)
    c[1]["spec"]["cluster"]["name"] = "other-cluster"
    negative_cases.append(("ScheduledBackup targeting different cluster", c))

    c = copy.deepcopy(base)
    c[1]["spec"]["method"] = "barmanObjectStore"
    negative_cases.append(("ScheduledBackup still in-tree", c))

    c = copy.deepcopy(base)
    del c[1]["spec"]["pluginConfiguration"]
    negative_cases.append(("ScheduledBackup without pluginConfiguration", c))

    # ScheduledBackup with wrong backupOwnerReference
    c = copy.deepcopy(base)
    c[1]["spec"]["backupOwnerReference"] = "none"
    negative_cases.append(("wrong backupOwnerReference", c))

    # ScheduledBackup with invalid cron schedule
    for bad_cron in ("every day", "0 2 *", "0 0 2 * * * * *", "* * * * * 99",
                     # Reviewer-found gap: a well-formed 5-field Kubernetes CronJob
                     # expression must still fail - CNPG's ScheduledBackup uses
                     # robfig/cron, which requires 6 fields (seconds included).
                     "0 2 * * *"):
        c = copy.deepcopy(base)
        c[1]["spec"]["schedule"] = bad_cron
        negative_cases.append((f"invalid cron '{bad_cron}'", c))

    # Issue #5: bucket never provisioned (the 2026-10-04 production outage)
    c = copy.deepcopy(base)
    del c[2]
    negative_cases.append(("missing bucket-provisioning Job", c))

    c = copy.deepcopy(base)
    c[2]["spec"]["template"]["spec"]["containers"][0]["args"] = ["echo noop"]
    negative_cases.append(("Job does not PUT the bucket", c))

    c = copy.deepcopy(base)
    c[2]["metadata"]["annotations"]["argocd.argoproj.io/hook"] = "PostSync"
    negative_cases.append(("bucket Job not a Sync hook", c))

    c = copy.deepcopy(base)
    c[2]["metadata"]["annotations"]["argocd.argoproj.io/hook-delete-policy"] = "HookSucceeded"
    negative_cases.append(("bucket Job without BeforeHookCreation", c))

    c = copy.deepcopy(base)
    c[2]["metadata"]["annotations"]["argocd.argoproj.io/sync-wave"] = "5"
    negative_cases.append(("bucket Job ordered after the Cluster", c))

    c = copy.deepcopy(base)
    ids = json.loads(c[3]["data"]["identities.json"])
    ids["identities"][0]["actions"].append("Admin:beluga-postgres-backups")
    c[3]["data"]["identities.json"] = json.dumps(ids)
    negative_cases.append(("backup writer holds Admin", c))

    c = copy.deepcopy(base)
    ids = json.loads(c[3]["data"]["identities.json"])
    ids["identities"][1]["actions"] = ["Read:beluga-postgres-backups"]
    c[3]["data"]["identities.json"] = json.dumps(ids)
    negative_cases.append(("no identity can create the bucket", c))

    # Review round 2 (mutation-proven gaps)
    c = copy.deepcopy(base)
    ids = json.loads(c[3]["data"]["identities.json"])
    ids["identities"][1]["actions"].append("Admin")
    c[3]["data"]["identities.json"] = json.dumps(ids)
    negative_cases.append(("provisioner holds unnamed global Admin", c))

    c = copy.deepcopy(base)
    ids = json.loads(c[3]["data"]["identities.json"])
    ids["identities"][1]["actions"].append("Read:beluga-postgres-backups")
    c[3]["data"]["identities.json"] = json.dumps(ids)
    negative_cases.append(("provisioner has extra actions", c))

    c = copy.deepcopy(base)
    ids = json.loads(c[3]["data"]["identities.json"])
    ids["identities"][1]["actions"].append("Admin:beluga-lake")
    c[3]["data"]["identities.json"] = json.dumps(ids)
    negative_cases.append(("provisioner holds Admin on a non-backup bucket", c))

    c = copy.deepcopy(base)
    c[4]["spec"]["template"]["spec"]["initContainers"][0]["args"] = [
        "sed -e s|__POSTGRES_BACKUP_ADMIN_ACCESS_KEY__|a|g in"]
    negative_cases.append(("init container misses SECRET placeholder substitution", c))

    c = copy.deepcopy(base)
    c[4]["spec"]["template"]["spec"]["initContainers"] = []
    negative_cases.append(("init container missing entirely", c))

    c = copy.deepcopy(base)
    del c[6]
    negative_cases.append(("Job egress NetworkPolicy removed", c))

    c = copy.deepcopy(base)
    c[6]["spec"]["podSelector"]["matchLabels"] = {"app": "other"}
    negative_cases.append(("egress NetworkPolicy no longer selects the Job pods", c))

    c = copy.deepcopy(base)
    c[6]["spec"]["egress"][0]["ports"][0]["port"] = 9999
    negative_cases.append(("egress NetworkPolicy wrong port", c))

    c = copy.deepcopy(base)
    del c[7]
    negative_cases.append(("DNS egress allow removed", c))

    c = copy.deepcopy(base)
    del c[2]["spec"]["activeDeadlineSeconds"]
    negative_cases.append(("Job without activeDeadlineSeconds", c))

    for desc, fixture in negative_cases:
        try:
            validate_postgres_backup(fixture)
            raise AssertionError(f"Negative fixture '{desc}' unexpectedly passed")
        except ValueError:
            pass

    return len(negative_cases)


def main() -> int:
    try:
        rejected_count = self_test()
        print(
            f"Postgres backup config self-test: {rejected_count} negative fixtures rejected; positive fixtures passed.",
            file=sys.stderr,
        )

        all_summaries = {}
        for profile, extra_args in PROFILES.items():
            cmd = ["helm", "template", str(CHART_PATH)] + extra_args
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=True,
                env={**os.environ, "KUBECONFIG": os.devnull},
            )
            resources = parse_manifests(proc.stdout)
            summary = validate_postgres_backup(resources)
            all_summaries[profile] = summary

        print(
            "OK: CloudNativePG postgres-main backup configuration verified across all profiles."
        )
        print(json.dumps(all_summaries, indent=2))
        return 0

    except subprocess.CalledProcessError as exc:
        print(f"FAIL: helm template exited {exc.returncode}\n{exc.stderr}", file=sys.stderr)
        return 1
    except (ValueError, KeyError, TypeError, AssertionError, yaml.YAMLError) as exc:
        print(f"FAIL: postgres backup config validation: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
