"""Offline postgres-main memory budget (D-PGMEM-1, D-PGMEM-2).

Measured 2026-12-01: postgres-main was OOMKilled at its 1536Mi limit. About 850MiB of the 1.07GiB
anonymous memory sat in eight idle Lakekeeper backends (60-187MB RssAnon each, only a few MB in
PostgreSQL memory contexts). Lakekeeper's load_tables() aggregates every snapshot of a table into one
row; glibc's dynamic mmap threshold left that transient memory on the brk heap of the pooled backend.
A local reproduction with the same image (9,304 and 20,160 snapshots, the latter = 30 s commits x 7 days)
kept 55-58MB RssAnon after repeated loads by default and 6-7MB with a fixed mmap/trim threshold; the
per-load peak (VmHWM) was 136MB and 235MB either way. Guard:
- the postgres container gets a fixed glibc mmap/trim threshold, so freed memory goes back to the OS,
- Lakekeeper's two pools are capped, since each pooled connection can peak at the same time,
- the memory limit holds the base plus every Lakekeeper connection at its 7-day peak,
- the request covers the measured steady working set, shm still allows the limit, large temp spills are logged.
"""
from pathlib import Path
import subprocess

import yaml

ROOT = Path(__file__).resolve().parents[1]
FULL = ["-f", str(ROOT / "gitops/values/sso.yaml"), "-f", str(ROOT / "gitops/values/profile-full.yaml")]
MI = 1024 * 1024
UNITS = {"Ki": 1024, "Mi": MI, "Gi": 1024 * MI}

BASE_MI = 384               # shared_buffers 128MB + other backends/aux processes (measured ~180MB) + instance manager
LAKEKEEPER_PEAK_MI = 240    # measured per-load VmHWM 235MB at 20,160 snapshots (7-day steady state)
STEADY_WORKING_SET_MI = 1311  # kubectl top max 2026-12-01 15:27-15:37Z, before this fix
LAKEKEEPER_MAX_CONNECTIONS = 6


def render(chart, *extra):
    cmd = ["helm", "template", str(ROOT / "gitops/charts" / chart), *extra]
    return [d for d in yaml.safe_load_all(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout) if d]


def quantity(value):
    value = str(value)
    for suffix, factor in UNITS.items():
        if value.endswith(suffix):
            return int(value[:-len(suffix)]) * factor
    return int(value)


def env_of(container):
    return {e["name"]: e.get("value") for e in container.get("env", [])}


def main():
    data = render("beluga-data", *FULL)
    cluster = next(d for d in data if d["kind"] == "Cluster" and d["metadata"]["name"] == "postgres-main")
    spec = cluster["spec"]

    env = {e["name"]: e.get("value") for e in spec.get("env", [])}
    assert env.get("MALLOC_MMAP_THRESHOLD_") == "131072", env
    assert env.get("MALLOC_TRIM_THRESHOLD_") == "262144", env

    params = spec["postgresql"]["parameters"]
    assert 0 < int(params["log_temp_files"]) <= 16384, params.get("log_temp_files")
    assert params.get("shared_buffers") is None, "budget assumes the 128MB default shared_buffers"

    limit = quantity(spec["resources"]["limits"]["memory"])
    request = quantity(spec["resources"]["requests"]["memory"])
    shm = quantity(spec["ephemeralVolumesSizeLimit"]["shm"])
    assert request >= STEADY_WORKING_SET_MI * MI, request
    assert request <= limit <= shm, (request, limit, shm)

    lakekeeper = next(d for d in data if d["kind"] == "Deployment" and d["metadata"]["name"] == "lakekeeper")
    container = next(c for c in lakekeeper["spec"]["template"]["spec"]["containers"] if c["name"] == "lakekeeper")
    lk = env_of(container)
    pools = int(lk["LAKEKEEPER__PG_READ_POOL_CONNECTIONS"]) + int(lk["LAKEKEEPER__PG_WRITE_POOL_CONNECTIONS"])
    assert 2 <= pools <= LAKEKEEPER_MAX_CONNECTIONS, pools
    assert 0 < int(lk["LAKEKEEPER__PG_CONNECTION_MAX_LIFETIME"]) <= 3600, lk["LAKEKEEPER__PG_CONNECTION_MAX_LIFETIME"]
    replicas = lakekeeper["spec"].get("replicas", 1)

    worst = (BASE_MI + replicas * pools * LAKEKEEPER_PEAK_MI) * MI
    assert worst <= limit, (worst // MI, limit // MI)
    print(f"PASS: postgres-main limit {limit // MI}Mi >= base {BASE_MI}Mi + {replicas}x{pools} Lakekeeper "
          f"connections x {LAKEKEEPER_PEAK_MI}Mi = {worst // MI}Mi; request {request // MI}Mi")


if __name__ == "__main__":
    main()
