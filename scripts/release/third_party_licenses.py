#!/usr/bin/env python3
"""Generate the release THIRD-PARTY-LICENSES file (Issue #100).

Two declared sources, both already gated elsewhere:
1. Platform components: the release license inventory built from VERSIONS.md (license column),
   NOTICE and policies/license-policy.yaml (the same function the bundle's
   release-license-inventory.{json,md} uses).
2. Beluga Manager npm production dependencies: manager/package-lock.json, selected with the same
   rule as the manager audit tooling (manager/scripts/ci/check-license-policy.mjs
   getProductionDependencies: `node_modules/` entries that are not `dev`, not `link` and not
   `@beluga-manager/` workspaces). The license is the lockfile's `license` field (what npm recorded
   from each package.json), checked against manager/policies/license-policy.json with the same
   OR/AND rule as isLicenseApproved.

Offline and deterministic: no network, no node_modules, no timestamp. Fail closed: an unparsable
input, a missing license field or an unapproved license aborts. Reviewed exceptions of the manager
policy are NOT honoured here (they expire, which would make the output time-dependent): a release
needs every shipped production dependency on the approved list.

Scope: license identifiers as declared, not full license texts and not transitive packages inside
upstream images. Upstream images keep their own LICENSE/NOTICE files (see NOTICE).
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
MANAGER_LOCK = "manager/package-lock.json"
MANAGER_POLICY = "manager/policies/license-policy.json"
WORKSPACE_SCOPE = "@beluga-manager/"


class ThirdPartyError(ValueError):
    pass


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / rel)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _read_json(path: Path, what: str):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ThirdPartyError(f"cannot read {what} {path}: {exc}") from exc


def load_manager_policy(path: Path) -> set[str]:
    data = _read_json(path, "manager license policy")
    approved = data.get("approvedLicenses") if isinstance(data, dict) else None
    if (not isinstance(approved, list) or not approved
            or any(not isinstance(item, str) or not item.strip() for item in approved)):
        raise ThirdPartyError("manager license policy needs a non-empty approvedLicenses string list")
    return set(approved)


def is_approved(expression: str, approved: set[str]) -> bool:
    """Same rule as manager/scripts/ci/check-license-policy.mjs isLicenseApproved."""
    if expression in approved:
        return True

    def unparen(text: str) -> str:  # JS: s.replace(/^\(|\)$/g, '')
        text = text[1:] if text.startswith("(") else text
        return text[:-1] if text.endswith(")") else text

    clean = unparen(expression).strip()
    if " OR " in clean:
        return any(unparen(p.strip()) in approved for p in clean.split(" OR "))
    if " AND " in clean:
        return all(unparen(p.strip()) in approved for p in clean.split(" AND "))
    return False


def manager_production_entries(lock_path: Path):
    """Yield (lock key, entry) for each Manager npm production dependency in lockfile order.

    The selection rule shared by THIRD-PARTY-LICENSES and the release SBOM (generate_sbom.py):
    `node_modules/` entries that are not `dev`, not `link` and not `@beluga-manager/` workspaces
    (manager/scripts/ci/check-license-policy.mjs getProductionDependencies). Lazy, so a malformed
    entry fails at the same point of the walk as before the helper existed.
    """
    lock = _read_json(lock_path, "manager lockfile")
    packages = lock.get("packages") if isinstance(lock, dict) else None
    if not isinstance(packages, dict):
        raise ThirdPartyError(f"{lock_path}: missing packages mapping (lockfileVersion >= 2 required)")
    for key, data in packages.items():
        if not key.startswith("node_modules/"):
            continue
        if not isinstance(data, dict):
            raise ThirdPartyError(f"{lock_path}: entry {key!r} is not an object")
        name = key[len("node_modules/"):]
        if data.get("dev") or data.get("link") or name.startswith(WORKSPACE_SCOPE):
            continue
        yield key, data


def manager_dependencies(lock_path: Path, policy_path: Path) -> list[dict]:
    approved = load_manager_policy(policy_path)
    deps = []
    for key, data in manager_production_entries(lock_path):
        name = key[len("node_modules/"):]
        version, license_ = data.get("version"), data.get("license")
        if not isinstance(version, str) or not version.strip():
            raise ThirdPartyError(f"{lock_path}: {name} has no version")
        if not isinstance(license_, str) or not license_.strip():
            raise ThirdPartyError(f"{lock_path}: {name}@{version} has no license field")
        if not is_approved(license_.strip(), approved):
            raise ThirdPartyError(f"unapproved manager production dependency license: {name}@{version} {license_!r}")
        deps.append({"package": name, "version": version, "license": license_.strip()})
    if not deps:
        raise ThirdPartyError(f"{lock_path}: no production dependencies found")
    return sorted(deps, key=lambda d: (d["package"], d["version"]))


def render(versions_md: Path, notice: Path, policy: Path, manager_lock: Path, manager_policy: Path) -> str:
    inv_mod = _load("release_license_inventory", "scripts/generate_release_license_inventory.py")
    components = inv_mod.build_inventory(versions_md, notice, policy)  # raises on unapproved license
    deps = manager_dependencies(manager_lock, manager_policy)
    rule = "=" * 80
    lines = [
        "Beluga Data Platform - Third-Party Licenses",
        "",
        "Generated by scripts/release/third_party_licenses.py from VERSIONS.md (license column),",
        "NOTICE, policies/license-policy.yaml, manager/package-lock.json and",
        "manager/policies/license-policy.json at the release commit.",
        "",
        "Scope: license identifiers as declared by those sources. Full license texts are not",
        "reproduced; upstream container images keep their own LICENSE/NOTICE files. Packages inside",
        "upstream images are not listed (no image-content scan). Beluga's own license: LICENSE.",
        "",
        rule,
        f"1. Platform components deployed or referenced by Beluga ({len(components)}, source: VERSIONS.md)",
        rule,
    ]
    for item in components:
        lines += ["",
                  f"{item['component']} {item['version']}",
                  f"  Image / chart:  {item['image_chart']}",
                  f"  License:        {item['license']}",
                  f"  Classification: {item['license_policy_classification']}",
                  f"  Obligation:     {item['notice_obligation']}"]
    lines += ["",
              rule,
              f"2. Beluga Manager npm production dependencies ({len(deps)}, source: {MANAGER_LOCK})",
              "   Built into the Beluga Manager images (ghcr.io/dasomel/beluga-manager-*).",
              rule,
              ""]
    width = max(len(f"{d['package']}@{d['version']}") for d in deps)
    for dep in deps:
        ident = f"{dep['package']}@{dep['version']}"
        lines.append(f"{ident.ljust(width)}  {dep['license']}")
    return "\n".join(lines) + "\n"


def render_from_root(root: Path, versions_md: Path | None = None, notice: Path | None = None,
                     policy: Path | None = None) -> str:
    return render(versions_md or root / "VERSIONS.md", notice or root / "NOTICE",
                  policy or root / "policies/license-policy.yaml",
                  root / MANAGER_LOCK, root / MANAGER_POLICY)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, help="write here (default: stdout)")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    args = parser.parse_args()
    try:
        text = render_from_root(args.repo_root)
    except (OSError, UnicodeError, ValueError, KeyError, ImportError) as exc:
        print(f"THIRD-PARTY-LICENSES FAIL: {exc}", file=sys.stderr)
        return 1
    if args.out:
        args.out.write_text(text, encoding="utf-8")
        print(f"THIRD-PARTY-LICENSES PASS (output: {args.out})")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
