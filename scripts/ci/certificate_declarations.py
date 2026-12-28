"""Owner/purpose declarations for the certificate inventory (policies/certificate-inventory.yaml, #47).

Merges the declarations with the rendered cert-manager Certificates into one row per certificate and renders the
Markdown form. Declared state only; no cluster access.
"""
import re

RENDERED_FIELDS = ("certificate", "class", "owner", "purpose")
DECLARED_FIELDS = (*RENDERED_FIELDS, "issuer", "sans", "lifetime_renewal", "consumers", "expiry_source")
CLASSES = ("C1", "C2", "C3", "C4", "C5", "C6", "C7")
# Rendered resources whose operator issues certificates: every one needs these declared entries.
OPERATOR_CERTIFICATES = {"Cluster": ("ca", "server", "replication"), "Kafka": ("cluster-ca", "clients-ca")}
OPERATOR_GROUPS = {"Cluster": "postgresql.cnpg.io", "Kafka": "kafka.strimzi.io"}
# Operator and cluster certificates that no rendered resource stands for, so only this list notices a deleted entry.
REQUIRED_DECLARED = (
    "cert-manager/cert-manager-webhook-ca",
    "cert-manager/cert-manager-webhook-serving",
    "cnpg-system/barman-cloud-client",
    "cnpg-system/barman-cloud-server",
    "cnpg-system/cnpg-ca-secret",
    "cnpg-system/cnpg-webhook-cert",
    "kube-system/cilium-ca",
    "kube-system/hubble-server-certs",
    "kube-system/k3s-api-certificates",
    "kube-system/k3s-serving",
    "metallb-system/metallb-webhook-cert",
    "metallb-system/frr-k8s-webhook-server-cert",
)
PLACEHOLDER_WORD = re.compile(r"\b(todo|tbd|fixme|xxx)\b", re.IGNORECASE)
PLACEHOLDER_VALUES = ("n/a", "na", "none", "unknown", "placeholder", "x")
SCOPE_NOTE = ("Declared state only: generated from the charts and policies/certificate-inventory.yaml. No cluster, "
              "Secret or certificate was read, so nothing here shows that a certificate exists, is valid or when it "
              "expires. `Expiry source` says where the live expiry is read. Completeness is enforced only for rendered "
              "cert-manager Certificates, rendered CNPG Cluster and Kafka resources, and a fixed list of ids in "
              "scripts/ci/certificate_declarations.py; certificates of other operators are not detected.")


def _text(value):
    """A non-empty string that says something: no placeholder word, bare placeholder value or punctuation only."""
    return (isinstance(value, str) and any(c.isalnum() for c in value) and not PLACEHOLDER_WORD.search(value)
            and value.strip().lower().rstrip(".") not in PLACEHOLDER_VALUES)


def _strings(value):
    return isinstance(value, list) and bool(value) and all(_text(v) for v in value)


def _cn_only(common_name):
    return f"none (CN only, no SAN: {common_name})"


def _check_entry(entry, section, required, optional, roles, errors):
    if not isinstance(entry, dict):
        errors.append(f"{section}: entry must be a mapping, got {entry!r}")
        return False
    label = f"{section} {entry.get('certificate', '<no certificate>')}"
    before = len(errors)
    for field in required:
        value = entry.get(field)
        if field == "consumers":
            valid = _strings(value)
        elif field == "sans":
            valid = value == "operator-managed" or _strings(value) or (value == "none" and "common_name" in entry)
        else:
            valid = _text(value)
        if not valid:
            errors.append(f"{label}: missing or invalid field {field!r}")
    for field in sorted(set(entry) - set(required) - set(optional)):
        errors.append(f"{label}: unknown field {field!r}")
    if len(errors) == before:
        if entry["class"] not in CLASSES:
            errors.append(f"{label}: class {entry['class']!r} is not one of {list(CLASSES)}")
        if entry["owner"] not in roles:
            errors.append(f"{label}: owner {entry['owner']!r} is not an owner role {sorted(roles)}")
    if "common_name" in optional and "common_name" in entry and (entry.get("sans") != "none"
                                                                 or not _text(entry["common_name"])):
        errors.append(f"{label}: invalid field 'common_name' (only with sans: none)")
    for field in ("consumers", "declared_by"):
        if field in optional and field in entry:
            value = entry[field]
            if not (_strings(value) if field == "consumers" else isinstance(value, str) and value.count("/") == 2):
                errors.append(f"{label}: invalid field {field!r}")
    return len(errors) == before


def _chart_rows(profiles):
    """One row per rendered Certificate over all profiles; consumers are the union."""
    rows = {}
    for profile in sorted(profiles):
        for cert in profiles[profile]["certificates"]:
            name = cert["certificate"].split("/", 1)[1]
            row = {"issuer": cert["issuer"], "sans": cert["dnsNames"] or _cn_only(cert["commonName"]),
                   "lifetimeRenewal": f"cert-manager: duration {cert['duration']}, renewBefore {cert['renewBefore']}"}
            seen = rows.setdefault(name, {**row, "consumers": set(), "profiles": []})
            if any(seen[key] != value for key, value in row.items()):
                raise ValueError(f"Certificate {name}: issuer, SANs or lifetime differ between profiles")
            seen["profiles"].append(profile)
            seen["consumers"].update(f"{c['resource']} {c['field']}" for c in cert["consumers"])
    return rows


def merge(declarations, roles, profiles, resources, required_declared=REQUIRED_DECLARED):
    """Inventory rows sorted by certificate; ValueError listing every gap between declarations and render."""
    if (not isinstance(declarations, dict) or set(declarations) != {"schema_version", "rendered", "declared"}
            or type(declarations["schema_version"]) is not int or declarations["schema_version"] != 1 or not isinstance(declarations["rendered"], list)
            or not isinstance(declarations["declared"], list)):
        raise ValueError("certificate declarations: expected schema_version 1 with `rendered` and `declared` lists")
    if not _strings(roles):
        raise ValueError("certificate declarations: no owner roles")
    charts = _chart_rows(profiles)
    rendered_ids, operator_resources = set(), {}
    for resource in resources:
        kind, metadata = resource["kind"], resource["metadata"]
        rid = f"{kind}/{metadata.get('namespace', 'default')}/{metadata['name']}"
        rendered_ids.add(rid)
        if kind in OPERATOR_CERTIFICATES and resource["apiVersion"].split("/")[0] == OPERATOR_GROUPS[kind]:
            operator_resources[rid] = kind
    errors, rows, seen = [], [], set()
    for section, required, optional in (("rendered", RENDERED_FIELDS, ("consumers",)),
                                        ("declared", DECLARED_FIELDS, ("declared_by", "common_name"))):
        for entry in declarations[section]:
            if not _check_entry(entry, section, required, optional, roles, errors):
                if isinstance(entry, dict):
                    seen.add(str(entry.get("certificate")))  # do not report it as missing as well
                continue
            name = entry["certificate"]
            if name in seen:
                errors.append(f"{section} {name}: duplicate certificate entry")
                continue
            seen.add(name)
            row = {"certificate": name, "class": entry["class"], "owner": entry["owner"], "purpose": entry["purpose"]}
            if section == "rendered":
                chart = charts.get(name)
                if chart is None:
                    errors.append(f"rendered {name}: no chart renders this Certificate any more")
                    continue
                consumers = sorted(chart["consumers"] | set(entry.get("consumers", [])))
                if not consumers:
                    errors.append(f"rendered {name}: missing or invalid field 'consumers' (none in the render either)")
                row.update(source="chart", issuer=chart["issuer"], sans=chart["sans"],
                           lifetimeRenewal=chart["lifetimeRenewal"], consumers=consumers,
                           expirySource="Certificate.status.notAfter", profiles=chart["profiles"])
            else:
                if name in charts:
                    errors.append(f"declared {name}: the charts render this Certificate; declare it under `rendered`")
                anchor = entry.get("declared_by")
                if anchor is not None and anchor not in rendered_ids:
                    errors.append(f"declared {name}: declared_by {anchor} is not rendered any more")
                sans = _cn_only(entry["common_name"]) if entry["sans"] == "none" else entry["sans"]
                row.update(source="declared", issuer=entry["issuer"], sans=sans,
                           lifetimeRenewal=entry["lifetime_renewal"], consumers=sorted(entry["consumers"]),
                           expirySource=entry["expiry_source"])
                if anchor is not None:
                    row["declaredBy"] = anchor
            rows.append(row)
    for name in sorted(set(charts) - seen):
        errors.append(f"Certificate {name}: rendered without owner/purpose in policies/certificate-inventory.yaml")
    declared = {row["certificate"] for row in rows if row["source"] == "declared"}
    for name in sorted(set(required_declared) - declared - seen):
        errors.append(f"declared {name}: required entry is missing (REQUIRED_DECLARED)")
    anchored = {(row.get("declaredBy"), row["certificate"]) for row in rows}
    for rid, kind in sorted(operator_resources.items()):
        _, namespace, name = rid.split("/")
        for suffix in OPERATOR_CERTIFICATES[kind]:
            if (rid, f"{namespace}/{name}-{suffix}") not in anchored:
                errors.append(f"{rid}: no declared entry {namespace}/{name}-{suffix} with declared_by {rid}")
    if errors:
        raise ValueError("\n".join(errors))
    return sorted(rows, key=lambda row: row["certificate"])


def _cell(value):
    if isinstance(value, list):
        return "<br>".join(_cell(item) for item in value)
    return str(value).replace("|", "\\|").replace("\n", " ")


def render_markdown(rows):
    columns = (("Certificate", "certificate"), ("Class", "class"), ("Source", "source"), ("Owner (proposed)", "owner"),
               ("Purpose", "purpose"), ("Issuer", "issuer"), ("SANs", "sans"),
               ("Lifetime / renewal", "lifetimeRenewal"), ("Consumers", "consumers"), ("Expiry source", "expirySource"))
    lines = ["# Certificate inventory", "", SCOPE_NOTE, "",
             "| " + " | ".join(title for title, _ in columns) + " |", "|" + "---|" * len(columns)]
    lines += ["| " + " | ".join(_cell(row[key]) for _, key in columns) + " |" for row in rows]
    return "\n".join(lines) + "\n"
