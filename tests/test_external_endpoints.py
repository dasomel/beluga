#!/usr/bin/env python3
"""Regression tests for scripts/ci/check-external-endpoints.py (Issue #36 static slice).

Fixtures are tiny temp repositories; image refs are injected so no helm is needed.
Negative cases: new host, new phase for a known host, stale entry, malformed baseline,
undocumented host. Extraction cases: comments/echo/internal/templated hosts are ignored.
Non-URL (#45, D-NET-1): NTP endpoints derived from a fixture time policy; missing row, wrong
port/protocol, a source not in the policy, wrong scope, undocumented row and a broken policy fail.
"""
import importlib.util
import shutil
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "ci" / "check-external-endpoints.py"
spec = importlib.util.spec_from_file_location("check_external_endpoints", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


# A fixture time-source policy (same shape as configs/time-sync/policy.yaml) with one external pool and one
# link-local server in two managed environments, and one unmanaged environment that yields no endpoint.
TIME_POLICY = """schema: beluga-time-sync/v1
daemon: chrony
installed_path: /etc/chrony/sources.d/beluga.sources
environments:
  lab:
    managed: true
    sources_file: configs/time-sync/lab.sources
    approved:
      - pool ntp.example.org iburst maxsources 4
    node_prep_callers: [scripts/up.sh]
  cloud:
    managed: true
    sources_file: configs/time-sync/cloud.sources
    approved:
      - server 169.254.169.123 prefer iburst
    node_prep_callers: [scripts/cloud-up.sh]
  laptop:
    managed: false
    reason: outside provisioning
thresholds_seconds:
  steady_state_offset: 0.1
  tracing: 0.2
  audit_correlation: 1
  security_correlation: 1
  sla_measurement: 1
  gross_failure: 120
"""
NTP_OK = [("ntp.example.org", "udp", 123, "lab", "external"), ("169.254.169.123", "udp", 123, "cloud", "link-local")]


def network_text(network):
    if not network:
        return "network_endpoints: []\n"
    return "network_endpoints:\n" + "".join(
        f"- host: '{h}'\n  protocol: {pr}\n  port: {po}\n  environment: {e}\n  scope: {sc}\n  reason: \"r\"\n"
        for h, pr, po, e, sc in network)


def network_rows(network):
    return "".join(f"| `{h}` | {pr}/{po} | `{e}` | {sc} | kind |\n" for h, pr, po, e, sc in network)


def network_table(rel, network, rows=None):
    """The doc's network-endpoint table: its header (English or Korean per doc), delimiter and rows."""
    header = mod.NETWORK_TABLE_HEADERS[rel]
    return (f"| {' | '.join(header)} | Kind |\n|---|---|---|---|---|\n"
            + (network_rows(network) if rows is None else rows) + "\n")


def baseline_text(*entries, network=tuple(NTP_OK)):
    return "endpoints:\n" + "".join(
        f"- host: {h}\n  phase: {p}\n  reason: \"r\"\n" for h, p in entries) + network_text(network)


class Fixture:
    """A temp repo whose docs mention every baseline host unless `docs` overrides."""

    def __init__(self, files, entries, docs=None, fill_roots=True, network=tuple(NTP_OK), policy=TIME_POLICY,
                 doc_network=None, doc_table=None):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        if fill_roots:  # the gate fails closed on a missing/empty source root, so give each a quiet file
            files = {"scripts/.fill.sh": "", "gitops/apps/fill.yaml": "", "gitops/charts/fill.yaml": "",
                     "demo/fill/Dockerfile": "", **files}
        if policy is not None:
            files = {mod.TIME_POLICY: policy, **files}
        for rel, text in files.items():
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        self.baseline = self.root / "baseline.yaml"
        self.baseline.write_text(baseline_text(*entries, network=network), encoding="utf-8")
        doc = docs if docs is not None else " ".join(f"`{h}`" for h, _ in entries)
        for rel in mod.DOCS:  # doc_table(rel) -> the whole network section, to write malformed docs
            table = (doc_table(rel) if doc_table is not None
                     else network_table(rel, network if doc_network is None else doc_network))
            path = self.root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(doc + "\n\n" + table, encoding="utf-8")

    def run(self, refs=()):
        try:
            errors, _ = mod.evaluate(self.root, self.baseline, list(refs))
        finally:
            self.tmp.cleanup()
        return errors


# Built from parts so check-dependency-integrity.py does not read this fixture as a real unpinned install.
PIP_INSTALL = "pip" + " install"
SCRIPT_OK = {"scripts/cluster/a.sh": "curl -sfL https://get.example.com/install | sh\n"}
ENTRY_OK = [("get.example.com", "host-install")]


class ExtractionTest(unittest.TestCase):
    def hosts(self, rel, text):
        return {(h, p) for h, p, _ in mod.scan_text(rel, text)}

    def test_literal_url_and_phase_from_path(self):
        self.assertEqual(self.hosts("scripts/gitops/x.sh", "curl https://a.example.org/x\n"),
                         {("a.example.org", "deploy-bootstrap")})
        self.assertEqual(self.hosts("gitops/apps/x.yaml", "repoURL: https://a.example.org/r.git\n"),
                         {("a.example.org", "gitops-sync")})
        self.assertEqual(self.hosts("gitops/charts/c/t.yaml", "curl https://a.example.org/x\n"),
                         {("a.example.org", "pod-runtime")})

    def test_ignored_lines(self):
        text = "\n".join([
            "# curl https://comment.example.org/x",
            "  # indented https://comment2.example.org/x",
            'echo "see https://echo.example.org/doc"',
            'log_error "install: https://log.example.org/doc"',
            "run_it  # https://trailing.example.org",
            "curl http://svc.ns.svc.cluster.local:8080",
            "curl http://trino:8080 http://localhost:1 http://127.0.0.1:2 http://sso.local.beluga.internal",
            'curl https://sso.{{ .Values.baseDomain }}/x https://${HOST}/y https://sso.${D}/z https://x.<name>/',
            "curl https://kubernetes.default.svc",
        ])
        self.assertEqual(self.hosts("scripts/a.sh", text), set())

    def test_alert_runbook_is_metadata_not_runtime_egress(self):
        rel = "gitops/charts/beluga-platform/files/observability/rules/cdc-wal.yml"
        link = "  runbook_url: https://github.com/dasomel/beluga/blob/main/docs/runbooks/cdc-slot-wal-retention.md\n"
        self.assertEqual(self.hosts(rel, link), set())
        coverage = link.replace('runbooks/cdc-slot-wal-retention', 'monitoring-alerting-coverage')
        self.assertEqual(self.hosts(rel, coverage), set())
        lifecycle = link.replace('runbooks/cdc-slot-wal-retention', 'certificate-lifecycle')
        self.assertEqual(self.hosts(rel, lifecycle), set())
        self.assertEqual(self.hosts(rel, lifecycle.replace('.md', '-ko.md')), {('github.com', 'pod-runtime')})
        # D-ALERT-36: only the exact section anchor of the GitOps-state runbook is metadata.
        gitops = link.replace('cdc-slot-wal-retention.md', 'gitops-state-recovery.md#symptoms-and-alerts')
        self.assertEqual(self.hosts(rel, gitops), set())
        self.assertEqual(self.hosts(rel, gitops.replace('#symptoms-and-alerts', '')), {('github.com', 'pod-runtime')})
        self.assertEqual(self.hosts(rel, gitops.replace('#symptoms-and-alerts', '#other')), {('github.com', 'pod-runtime')})
        self.assertEqual(self.hosts('scripts/a.sh', coverage), {('github.com', 'host-install')})
        # The exception is only the declared annotation, never a fetch in that file
        # or a similarly named key in an executable/bootstrap source.
        self.assertEqual(self.hosts(rel, link + "url: https://egress.example.net/x\n"),
                         {("egress.example.net", "pod-runtime")})
        self.assertEqual(self.hosts("scripts/gitops/a.sh", link),
                         {("github.com", "deploy-bootstrap")})

    def test_implicit_endpoints(self):
        self.assertEqual(self.hosts("gitops/charts/c/t.yaml", '"' + PIP_INSTALL + ' pkg"\n'),
                         {("pypi.org", "pod-runtime"), ("files.pythonhosted.org", "pod-runtime")})
        self.assertEqual(self.hosts("scripts/a.sh", "sudo apt-get install -y -qq dnsmasq\n"),
                         {("apt-os-mirrors", "host-install")})
        # D-NP-ORCH-2: --no-index on the install's own command (no find-links) is offline; anything else counts.
        pypi = {("pypi.org", "pod-runtime"), ("files.pythonhosted.org", "pod-runtime")}
        self.assertEqual(self.hosts("gitops/charts/c/t.yaml",
                                    "  " + PIP_INSTALL + " --no-index --require-hashes -r /pylock/a.txt && \\\n"), set())
        for line in (PIP_INSTALL + " --no-index --find-links https://w.example.org/ pkg\n",
                     PIP_INSTALL + " --no-index -fhttps://w.example.org/ pkg\n",
                     PIP_INSTALL + " -r /pylock/a.txt && echo --no-index\n",
                     PIP_INSTALL + " --no-index -r a.txt; uv " + PIP_INSTALL + " pkg\n"):
            with self.subTest(line=line):
                self.assertTrue(pypi <= self.hosts("gitops/charts/c/t.yaml", line))
        self.assertEqual(self.hosts("Vagrantfile", "  config.vm.box = box_name\n"),
                         {("app.vagrantup.com", "host-install")})
        # D-UPS-13: with a box_url the box comes from that catalog, not Vagrant Cloud; the catalog host is
        # inventoried from configs/cluster.env (host-install).
        self.assertEqual(self.hosts("Vagrantfile", "  config.vm.box = box_name\n  config.vm.box_url = box_url\n"), set())
        self.assertEqual(self.hosts("configs/cluster.env", 'BOX_URL="https://boxes.example.org/b.json"\n'),
                         {("boxes.example.org", "host-install")})
        self.assertEqual(self.hosts("demo/x/Dockerfile", "FROM python:3.12-slim AS b\nFROM b\nFROM ghcr.io/o/i:1\n"),
                         {("docker.io", "demo-build"), ("ghcr.io", "demo-build")})

    def test_userinfo_ftp_ssh_and_git_forms(self):
        self.assertEqual(self.hosts("scripts/a.sh", "curl https://user:pw@evil5.example.net/x\n"),
                         {("evil5.example.net", "host-install")})
        self.assertEqual(self.hosts("scripts/a.sh", "curl ftp://f.example.net/x ssh://git@s.example.net/r\n"),
                         {("f.example.net", "host-install"), ("s.example.net", "host-install")})
        self.assertEqual(self.hosts("scripts/a.sh", "git clone git@git.example.net:o/r.git\n"),
                         {("git.example.net", "host-install")})
        self.assertEqual(self.hosts("scripts/a.sh", "curl https://user@localhost/x https://u@svc.ns.svc/y\n"), set())
        self.assertEqual(self.hosts("scripts/a.sh", "curl https://a.example.org?mail=x@y.example.net\n"),
                         {("a.example.org", "host-install")})
        # the last `@` of the authority delimits userinfo; an empty userinfo must not hide the host
        self.assertEqual(self.hosts("scripts/a.sh", "curl https://a@b@evil8.example.net/x\n"),
                         {("evil8.example.net", "host-install")})
        self.assertEqual(self.hosts("scripts/a.sh", "curl https://@evil7.example.net/x\n"),
                         {("evil7.example.net", "host-install")})
        self.assertEqual(self.hosts("scripts/a.sh", "curl https://a.example.org/p@q.example.net\n"),
                         {("a.example.org", "host-install")})

    def test_registry_of(self):
        self.assertEqual(mod.registry_of("flink:1.20"), "docker.io")
        self.assertEqual(mod.registry_of("apache/airflow:3"), "docker.io")
        self.assertEqual(mod.registry_of("quay.io/keycloak/keycloak:26"), "quay.io")
        self.assertEqual(mod.registry_of("registry.example.org:5000/a/b:1"), "registry.example.org")
        self.assertEqual(mod.registry_of("localhost:5000/a:1"), "localhost")


class RatchetTest(unittest.TestCase):
    def test_matching_baseline_passes(self):
        self.assertEqual(Fixture(SCRIPT_OK, ENTRY_OK).run(), [])

    def test_new_host_fails(self):
        files = {**SCRIPT_OK, "scripts/cluster/b.sh": "wget https://new.example.net/f\n"}
        errors = Fixture(files, ENTRY_OK).run()
        self.assertEqual(len(errors), 1)
        self.assertIn("NEW external endpoint new.example.net", errors[0])
        self.assertIn("scripts/cluster/b.sh:1", errors[0])

    def test_host_hidden_behind_userinfo_fails(self):
        files = {**SCRIPT_OK, "scripts/cluster/b.sh": "wget https://user@evil5.example.net/x\n"}
        errors = Fixture(files, ENTRY_OK).run()
        self.assertEqual(len(errors), 1)
        self.assertIn("NEW external endpoint evil5.example.net (phase host-install)", errors[0])

    def test_missing_or_empty_source_root_fails_explicitly(self):
        for root in ("scripts", "gitops/apps", "gitops/charts", "demo"):
            fx = Fixture(SCRIPT_OK, ENTRY_OK)
            shutil.rmtree(fx.root / root)
            if root == "demo":  # empty (not missing) root: dir present, no Dockerfile
                (fx.root / root).mkdir()
            with self.assertRaises(ValueError) as ctx:
                try:
                    mod.evaluate(fx.root, fx.baseline, [])
                finally:
                    fx.tmp.cleanup()
            self.assertIn(f"source root {root}/ is missing or yields zero files", str(ctx.exception))

    def test_known_host_in_new_phase_fails(self):
        files = {**SCRIPT_OK, "gitops/charts/c/t.yaml": "curl https://get.example.com/x\n"}
        errors = Fixture(files, ENTRY_OK).run()
        self.assertEqual(len(errors), 1)
        self.assertIn("get.example.com (phase pod-runtime)", errors[0])

    def test_removed_host_is_stale_failure(self):
        errors = Fixture({"scripts/cluster/a.sh": "echo none\n"}, ENTRY_OK).run()
        self.assertEqual(len(errors), 1)
        self.assertIn("STALE baseline entry get.example.com", errors[0])

    def test_new_image_registry_fails(self):
        entries = ENTRY_OK
        errors = Fixture(SCRIPT_OK, entries).run(refs=["quay.io/x/y:1", "flink:1.20"])
        self.assertEqual(sorted(e.split()[3] for e in errors), ["docker.io", "quay.io"])

    def test_listed_image_registry_passes(self):
        entries = ENTRY_OK + [("quay.io", "image-registry")]
        self.assertEqual(Fixture(SCRIPT_OK, entries).run(refs=["quay.io/x/y:1"]), [])

    def test_undocumented_host_fails(self):
        errors = Fixture(SCRIPT_OK, ENTRY_OK, docs="nothing here").run()
        self.assertEqual(len(errors), 2)
        self.assertTrue(all("get.example.com" in e and "not documented" in e for e in errors))


class NetworkEndpointTest(unittest.TestCase):
    """#45 follow-up: NTP endpoints derive from the time policy; the inventory must equal that set."""

    def test_derived_set(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "configs/time-sync").mkdir(parents=True)
            (root / mod.TIME_POLICY).write_text(TIME_POLICY, encoding="utf-8")
            self.assertEqual(set(mod.ntp_endpoints(root)),
                             {("ntp.example.org", "udp", 123, "lab"), ("169.254.169.123", "udp", 123, "cloud")})

    def test_matching_inventory_passes(self):
        self.assertEqual(Fixture(SCRIPT_OK, ENTRY_OK).run(), [])

    def test_missing_ntp_row_fails(self):
        errors = Fixture(SCRIPT_OK, ENTRY_OK, network=NTP_OK[1:]).run()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("MISSING network endpoint ntp.example.org udp/123 (environment lab, NTP)", errors[0])

    def test_empty_network_list_fails_for_every_source(self):
        errors = Fixture(SCRIPT_OK, ENTRY_OK, network=()).run()
        self.assertEqual(sorted(e.split()[3] for e in errors), ["169.254.169.123", "ntp.example.org"])

    def test_wrong_port_or_protocol_fails(self):
        for host_proto_port in (("ntp.example.org", "udp", 124), ("ntp.example.org", "tcp", 123)):
            network = [(*host_proto_port, "lab", "external"), NTP_OK[1]]
            errors = Fixture(SCRIPT_OK, ENTRY_OK, network=network).run()
            self.assertEqual(len(errors), 2, errors)
            self.assertTrue(any("WRONG protocol/port for NTP endpoint ntp.example.org" in e
                                and f"{host_proto_port[1]}/{host_proto_port[2]}" in e for e in errors), errors)
            self.assertTrue(any("MISSING network endpoint ntp.example.org udp/123" in e for e in errors), errors)

    def test_source_not_in_policy_fails(self):
        stale = ("time.stale.example.net", "udp", 123, "lab", "external")
        errors = Fixture(SCRIPT_OK, ENTRY_OK, network=[*NTP_OK, stale]).run()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("UNDERIVED network endpoint time.stale.example.net udp/123 (environment lab)", errors[0])

    def test_source_in_wrong_environment_fails(self):
        moved = ("ntp.example.org", "udp", 123, "cloud", "external")
        errors = Fixture(SCRIPT_OK, ENTRY_OK, network=[moved, NTP_OK[1]]).run()
        self.assertTrue(any("UNDERIVED network endpoint ntp.example.org udp/123 (environment cloud)" in e for e in errors))
        self.assertTrue(any("MISSING network endpoint ntp.example.org udp/123 (environment lab" in e for e in errors))

    def test_unmanaged_environment_yields_no_endpoint(self):
        extra = ("ntp.example.org", "udp", 123, "laptop", "external")
        errors = Fixture(SCRIPT_OK, ENTRY_OK, network=[*NTP_OK, extra]).run()
        self.assertEqual(len(errors), 1, errors)
        self.assertIn("UNDERIVED", errors[0])

    def test_wrong_scope_is_rejected(self):
        for network in ([NTP_OK[0], ("169.254.169.123", "udp", 123, "cloud", "external")],
                        [("ntp.example.org", "udp", 123, "lab", "link-local"), NTP_OK[1]]):
            fx = Fixture(SCRIPT_OK, ENTRY_OK, network=network)
            with self.assertRaises(ValueError) as ctx:
                fx.run()
            self.assertIn("does not match the address", str(ctx.exception))

    def test_link_local_scope_covers_ipv4_and_ipv6(self):
        self.assertEqual(mod.address_scope("169.254.0.1"), "link-local")
        self.assertEqual(mod.address_scope("fe80::1"), "link-local")
        self.assertEqual(mod.address_scope("169.255.0.1"), "external")
        self.assertEqual(mod.address_scope("ntp.example.org"), "external")

    def test_non_canonical_policy_host_says_why(self):
        for spelled, fragment in (("ntp.example.org.", "policy host `ntp.example.org.` is not canonical: trailing dot"),
                                  ("FE80:0::0001", "policy host `fe80:0::0001` is not canonical: non-canonical IP literal "
                                                   "(write `fe80::1`)")):
            policy = TIME_POLICY.replace("pool ntp.example.org iburst", f"pool {spelled} iburst")
            fx = Fixture(SCRIPT_OK, ENTRY_OK, policy=policy)
            with self.assertRaises(ValueError) as ctx:
                fx.run()
            self.assertIn(fragment, str(ctx.exception))
            self.assertIn("could never match", str(ctx.exception))

    def test_uppercase_policy_host_folds_to_lowercase(self):
        policy = TIME_POLICY.replace("pool ntp.example.org iburst", "pool NTP.Example.ORG iburst")
        self.assertEqual(Fixture(SCRIPT_OK, ENTRY_OK, policy=policy).run(), [])


class NetworkDocTableTest(unittest.TestCase):
    """#668 review: the doc rows are parsed as a Markdown table (found by its header) and compared cell for cell."""

    def errors_for(self, rows=None, table=None, en_only=False):
        def doc_table(rel):
            if en_only and rel != mod.DOCS[0]:
                return network_table(rel, NTP_OK)
            return table(rel) if table is not None else network_table(rel, NTP_OK, rows)
        return Fixture(SCRIPT_OK, ENTRY_OK, doc_table=doc_table).run()

    def assert_both_docs(self, errors, fragment, count=1):
        self.assertEqual(len(errors), 2 * count, errors)
        for doc in mod.DOCS:
            self.assertTrue(any(e.startswith(doc + ":") and fragment in e for e in errors), (doc, fragment, errors))

    def test_korean_header_is_required_in_the_korean_doc(self):
        self.assertEqual(mod.NETWORK_TABLE_HEADERS[mod.DOCS[1]][:2], ("호스트", "프로토콜/포트"))
        english_everywhere = self.errors_for(table=lambda rel: network_table(mod.DOCS[0], NTP_OK))
        self.assertEqual(len(english_everywhere), 1, english_everywhere)
        self.assertIn(f"{mod.DOCS[1]}: expected exactly one network endpoint table", english_everywhere[0])

    def test_missing_row_fails(self):
        self.assert_both_docs(self.errors_for(rows=network_rows(NTP_OK[1:])),
                              "network endpoint `ntp.example.org` udp/123 for `lab` has no row")

    def test_port_is_an_exact_cell_not_a_substring(self):
        rows = network_rows(NTP_OK).replace("| udp/123 | `lab`", "| udp/1234 | `lab`")
        errors = self.errors_for(rows=rows)
        self.assert_both_docs(errors, "row `ntp.example.org` udp/1234 for `lab` is not in", count=2)
        self.assertTrue(any("`ntp.example.org` udp/123 for `lab` has no row" in e for e in errors), errors)

    def test_wrong_scope_cell_fails(self):
        rows = network_rows(NTP_OK).replace("`cloud` | link-local", "`cloud` | external")
        self.assert_both_docs(self.errors_for(rows=rows), "has scope external; the baseline says link-local")

    def test_wrong_environment_cell_fails(self):
        rows = network_rows(NTP_OK).replace("`cloud` |", "`lab` |")
        self.assert_both_docs(self.errors_for(rows=rows), "row `169.254.169.123` udp/123 for `lab` is not in", count=2)

    def test_duplicate_row_fails(self):
        self.assert_both_docs(self.errors_for(rows=network_rows(NTP_OK + NTP_OK[:1])), "duplicates line")

    def test_extra_ntp_row_fails(self):
        extra = ("time.extra.example.net", "udp", 123, "lab", "external")
        self.assert_both_docs(self.errors_for(rows=network_rows([*NTP_OK, extra])),
                              "row `time.extra.example.net` udp/123 for `lab` is not in")

    def test_malformed_row_fails(self):
        rows = network_rows(NTP_OK) + "| ntp.example.org | udp/123 | lab | external | unquoted |\n"
        self.assert_both_docs(self.errors_for(rows=rows), "malformed network endpoint row")

    def test_escaped_pipe_stays_inside_its_cell(self):
        rows = network_rows(NTP_OK).replace("| kind |", "| a \\| b |")
        self.assertEqual(self.errors_for(rows=rows), [])
        rows = network_rows(NTP_OK).replace("| `cloud` | link-local |", "| `cloud` \\| x | link-local |")
        self.assert_both_docs(self.errors_for(rows=rows), "malformed network endpoint row", count=2)

    def test_prose_does_not_count(self):
        def table(rel):
            return (network_table(rel, NTP_OK[1:])
                    + "We reach `ntp.example.org` over udp/123 for `lab` (prose, not a row).\n"
                    + "| `ntp.example.org` | udp/123 | `lab` | external | a row outside the table |\n")
        self.assert_both_docs(self.errors_for(table=table), "`ntp.example.org` udp/123 for `lab` has no row")

    def test_rows_in_html_comments_do_not_count(self):
        hidden = network_rows(NTP_OK[:1]).rstrip("\n")
        for wrap in (f"<!-- {hidden} -->\n", f"<!--\n{hidden}\n-->\n"):
            def table(rel, wrap=wrap):
                return network_table(rel, NTP_OK, rows=network_rows(NTP_OK[1:]) + wrap)
            self.assert_both_docs(self.errors_for(table=table), "`ntp.example.org` udp/123 for `lab` has no row")

    def test_rows_in_code_fences_do_not_count(self):
        for fence in ("```", "~~~~"):
            def table(rel, fence=fence):  # a whole table, header included, inside a fence
                return f"{fence}markdown\n" + network_table(rel, NTP_OK) + f"{fence}\n"
            self.assert_both_docs(self.errors_for(table=table), "expected exactly one network endpoint table")

    def test_table_in_a_comment_does_not_count_and_two_tables_fail(self):
        self.assert_both_docs(self.errors_for(table=lambda rel: "<!--\n" + network_table(rel, NTP_OK) + "-->\n"),
                              "found 0")
        self.assert_both_docs(self.errors_for(table=lambda rel: network_table(rel, NTP_OK) * 2), "found 2")

    def test_only_the_english_doc_broken_reports_only_it(self):
        errors = self.errors_for(rows=network_rows(NTP_OK[1:]), en_only=True)
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(errors[0].startswith(mod.DOCS[0] + ":"), errors)

    def test_markdown_table_parser(self):
        tables = mod.markdown_tables("| A | B |\n|:--|--:|\n| `x` | y \\| z |\n\nnot a row\n")
        self.assertEqual(tables, [(["A", "B"], [(3, ["`x`", "y | z"])])])


    def test_missing_or_broken_policy_fails_closed(self):
        for policy, fragment in ((None, "missing"), ("environments: [", "invalid YAML"),
                                 (TIME_POLICY.replace("schema: beluga-time-sync/v1", "schema: x"), "not a valid time-source policy"),
                                 (TIME_POLICY.replace("      - pool ntp.example.org iburst maxsources 4\n", "      []\n")
                                  .replace("    approved:\n      []", "    approved: []"), "no approved time source")):
            fx = Fixture(SCRIPT_OK, ENTRY_OK, policy=policy)
            with self.assertRaises(ValueError) as ctx:
                fx.run()
            self.assertIn(fragment, str(ctx.exception))


class MalformedBaselineTest(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.yaml"
            path.write_text(text, encoding="utf-8")
            return mod.load_baseline(path)

    def assert_rejected(self, text, fragment):
        with self.assertRaises(ValueError) as ctx:
            self.load(text)
        self.assertIn(fragment, str(ctx.exception))

    def test_reserved_implicit_placeholder_is_accepted(self):
        self.assertIn(("apt-os-mirrors", "host-install"), self.load(baseline_text(("apt-os-mirrors", "host-install"))))

    def test_valid(self):
        self.assertEqual(set(self.load(baseline_text(*ENTRY_OK))), set(ENTRY_OK))

    def test_rejections(self):
        self.assert_rejected("- host: a.example.org\n", "mapping")
        self.assert_rejected("endpoints: []\nnetwork_endpoints: []\n", "empty")
        self.assert_rejected("endpoints: x\nnetwork_endpoints: []\n", "mapping")
        self.assert_rejected(baseline_text(*ENTRY_OK).split("network_endpoints")[0], "network_endpoints")
        net = "network_endpoints: []\n"
        self.assert_rejected("endpoints:\n- host: a.example.org\n  phase: host-install\n" + net, "exactly host, phase, reason")
        self.assert_rejected("endpoints:\n- host: a.example.org\n  phase: nowhere\n  reason: r\n" + net, "unknown phase")
        for bad in ("apt-os-mirrors2", "localhost", "not a host", "a..b.org", "-a.org", "evil"):
            self.assert_rejected(f"endpoints:\n- host: '{bad}'\n  phase: host-install\n  reason: r\n" + net, "invalid host")
        self.assert_rejected("endpoints:\n- host: A_B\n  phase: host-install\n  reason: r\n" + net, "invalid host")
        self.assert_rejected("endpoints:\n- host: a.example.org\n  phase: host-install\n  reason: ' '\n" + net, "empty reason")
        self.assert_rejected(baseline_text(*ENTRY_OK, *ENTRY_OK), "duplicate")
        self.assert_rejected("endpoints: [", "invalid YAML")


class MalformedNetworkBaselineTest(unittest.TestCase):
    def assert_rejected(self, network, fragment):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.yaml"
            path.write_text("endpoints:\n- host: a.example.org\n  phase: host-install\n  reason: r\n" + network,
                            encoding="utf-8")
            with self.assertRaises(ValueError) as ctx:
                mod.load_network_baseline(path)
        self.assertIn(fragment, str(ctx.exception))

    def entry(self, **over):
        fields = {"host": "'ntp.example.org'", "protocol": "udp", "port": "123", "environment": "lab",
                  "scope": "external", "reason": "r", **over}
        return "network_endpoints:\n- " + "\n  ".join(f"{k}: {v}" for k, v in fields.items() if v is not None) + "\n"

    def test_valid_entry_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "b.yaml"
            path.write_text(baseline_text(*ENTRY_OK), encoding="utf-8")
            self.assertEqual(set(mod.load_network_baseline(path)), {k[:4] for k in NTP_OK})

    def test_rejections(self):
        self.assert_rejected(self.entry(scope=None), "exactly host, protocol, port")
        self.assert_rejected(self.entry(extra="x"), "exactly host, protocol, port")
        self.assert_rejected(self.entry(port="'123'"), "port must be an integer")
        self.assert_rejected(self.entry(port="true"), "port must be an integer")
        self.assert_rejected(self.entry(port="70000"), "port must be an integer")
        self.assert_rejected(self.entry(protocol="sctp"), "unknown protocol")
        self.assert_rejected(self.entry(scope="internal"), "unknown scope")
        self.assert_rejected(self.entry(host="'not a host'"), "not a dotted hostname or IP literal")
        # Hosts compare exactly, so a non-canonical spelling is rejected with the reason (#668 review).
        self.assert_rejected(self.entry(host="'ntp.example.org.'"), "host `ntp.example.org.` is not canonical: trailing dot")
        self.assert_rejected(self.entry(host="'NTP.example.org'"), "uppercase letters (write `ntp.example.org`)")
        self.assert_rejected(self.entry(host="'FE80:0:0::0001'", scope="link-local"),
                             "non-canonical IP literal (write `fe80::1`)")
        self.assert_rejected(self.entry(environment="' '"), "empty environment or reason")
        self.assert_rejected(self.entry(reason="' '"), "empty environment or reason")
        dup = self.entry()
        self.assert_rejected(dup + dup.split("\n", 1)[1], "duplicate network endpoint")


class RealRepoTest(unittest.TestCase):
    def test_real_baseline_loads_and_hosts_are_documented(self):
        baseline = mod.load_baseline(mod.BASELINE_PATH)
        self.assertEqual(mod.check_docs(mod.REPO_ROOT, baseline), [])

    def test_real_ntp_inventory_matches_the_time_policy(self):
        network = mod.load_network_baseline(mod.BASELINE_PATH)
        derived = mod.ntp_endpoints(mod.REPO_ROOT)
        self.assertEqual(mod.compare_network(derived, network), [])
        self.assertEqual(mod.check_network_docs(mod.REPO_ROOT, network), [])
        self.assertIn(("169.254.169.123", "udp", 123, "kakao"), derived)
        self.assertEqual(network[("169.254.169.123", "udp", 123, "kakao")]["scope"], "link-local")


if __name__ == "__main__":
    unittest.main(verbosity=1)
