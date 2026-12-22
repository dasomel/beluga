#!/usr/bin/env python3
"""D-UPS-25 (#103): helm value overrides cannot replace a chart's images unseen.

A `helm install`, `helm upgrade` or `helm template` (the bootstrap pipes `helm template` into `kubectl apply`) in the
scanned shell, Makefile and Python text may override an image-ish value (a key path segment image, images,
repository, registry, tag, digest or containing `image`; not imagePullPolicy/pullPolicy/imagePullSecrets/pullSecrets)
only with a literal `repo:tag@sha256:<64 hex>`, which the bootstrap image lock then checks against VERSIONS.md like a
`--image=`. Tag-only, repository-only, digest-only, split and non-literal image overrides, `--set-file`/`--set-json`
on image fields, `--post-renderer`, `--reuse-values`, stdin/URL/process-substitution/variable/missing values files,
unresolvable array and Python splices and a shell variable word after the chart fail closed. A repository values
file is read as YAML with the same rule (an image equal to its deployed VERSIONS.md pin needs no extra record).

Evidence class: static only. Nothing is rendered, pulled or applied.
"""
import importlib.util
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("pin_enforcement_helm", ROOT / "scripts/ci/check-pin-enforcement.py")
pin = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = pin
SPEC.loader.exec_module(pin)
VERSIONS = (ROOT / "VERSIONS.md").read_text(encoding="utf-8")
BUSYBOX = "busybox:1.38@sha256:850f8d5ddea5167d5818f023fbbf809d9dcffc9d3c844e597e26b27b401ab7d5"
OTHER_DIGEST = "busybox:1.38@sha256:" + "0" * 64
DIGEST = "sha256:" + "1" * 64
DEPLOYED = "{}:{}@{}".format(*re.search(r"`(grafana/grafana):([^@`]+)@(sha256:[0-9a-f]{64})`", VERSIONS).groups())
REL = {"sh": "scripts/ops/h.sh", "py": "scripts/ops/h.py", "mk": "Makefile"}
PY = "import subprocess, sys\n"
WRAP = PY + "def helm(*a):\n    return subprocess.run(['helm', *a], check=True)\n"
UP = "helm upgrade --install x repo/c --version 1.2.3"
VALUES = {
    "vals/ok.yaml": "baseDomain: example.internal\nsso:\n  host: flink\n",
    "vals/tag.yaml": "image:\n  tag: v2\n",
    "vals/repo.yaml": "controller:\n  image:\n    repository: evil.example/controller\n",
    "vals/tagonly.yaml": "sidecarImage: busybox:1.38\n",
    "vals/null.yaml": "image: null\n",
    "vals/bad.yaml": "image: [unclosed\n",
    "vals/pinned.yaml": f"image: {BUSYBOX}\npullPolicy: IfNotPresent\n",
    "vals/deployed.yaml": f"grafana:\n  image: {DEPLOYED}\n",
    "vals/policy.yaml": "image:\n  pullPolicy: Always\nimagePullSecrets:\n  - name: regcred\n",
    "img.txt": "busybox:1.38\n",
}


def make_root() -> Path:
    root = Path(tempfile.mkdtemp(prefix="helm-override-lock-"))
    for rel, text in VALUES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text, encoding="utf-8")
    return root


def lock_errors(kind: str, text: str, root: Path) -> list[str]:
    """Scanner errors plus record-check errors for one file recorded with the pinned busybox image."""
    rel = REL[kind]
    if kind == "sh":
        refs, errors = pin.shell_image_refs(rel, text, root=root)
    elif kind == "py":
        refs, errors = pin.python_image_refs(rel, text, None, root)
    else:
        refs, errors = pin.helm_override_refs(rel, text, root)
    records, record_errors = pin.load_image_records(f"| `{rel} IMAGE {BUSYBOX}` |\n")
    errors += record_errors + pin.evaluate_bootstrap_lock({rel: refs} if refs else {}, records,
                                                          pin.load_versions_pins(VERSIONS))
    return [e for e in errors if "stale" not in e]


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = make_root()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.root, True)

    def assertAllFail(self, kind: str, cases: dict[str, str]) -> None:
        for label, text in cases.items():
            with self.subTest(label):
                self.assertTrue(lock_errors(kind, text, self.root), f"{label} passed the gate:\n{text}")

    def assertAllPass(self, kind: str, cases: dict[str, str]) -> None:
        for label, text in cases.items():
            with self.subTest(label):
                self.assertEqual(lock_errors(kind, text, self.root), [], f"{label}:\n{text}")


SHELL_FAIL = {
    "--set image.tag": f"{UP} --set image.tag=v2\n",
    "--set image.repository": f"{UP} --set image.repository=evil.example/x\n",
    "--set image tag-only": f"{UP} --set image=busybox:1.38\n",
    "--set image digest-only": f"{UP} --set image.digest={DIGEST}\n",
    "--set split repository+tag+digest": f"{UP} --set image.repository=busybox,image.tag=1.38,image.digest={DIGEST}\n",
    "--set image variable": f'{UP} --set image="$IMG"\n',
    "--set image.override variable": f'{UP} --set "operator.image.override=${{X}}"\n',
    "--set pinned, other digest": f"{UP} --set image={OTHER_DIGEST}\n",
    "--set-string tag": f"{UP} --set-string controller.image.tag=v1\n",
    "--set-literal tag-only": f"{UP} --set-literal image=busybox:1.38\n",
    "--set second pair": f"{UP} --set a=b,image.tag=v2\n",
    "--set= form": f"{UP} --set=image.tag=v2\n",
    "--set non-literal key": f'{UP} --set "$KEY=v"\n',
    "--set whole variable": f'{UP} --set "$OVERRIDES"\n',
    "--set-file image": f"{UP} --set-file image=img.txt\n",
    "--set-json image": f"{UP} --set-json 'image={{\"tag\":\"v2\"}}'\n",
    "--set-json nested image": f"{UP} --set-json 'controller={{\"image\":\"busybox:1.38\"}}'\n",
    "--set-json variable": f'{UP} --set-json "a=$J"\n',
    "--post-renderer": f"{UP} --post-renderer ./kustomize.sh\n",
    "--post-renderer=": f"{UP} --post-renderer=./kustomize.sh\n",
    "--post-renderer-args": f"{UP} --post-renderer-args x\n",
    "--reuse-values": f"{UP} --reuse-values\n",
    "--reset-then-reuse-values": f"{UP} --reset-then-reuse-values\n",
    "-f stdin": f"{UP} -f -\n",
    "-f URL": f"{UP} -f https://example.com/values.yaml\n",
    "-f process substitution": f"{UP} -f <(echo 'image: busybox:1.38')\n",
    "-f absolute": f"{UP} -f /etc/beluga/values.yaml\n",
    "-f environment path": f'{UP} -f "$VALUES"\n',
    "-f FETCH_DIR path": f'{UP} -f "${{FETCH_DIR}}/values.yaml"\n',
    "-f missing file": f"{UP} -f vals/missing.yaml\n",
    "-f outside the repository": f"{UP} -f ../values.yaml\n",
    "-f image.tag file": f"{UP} -f vals/tag.yaml\n",
    "-f image.repository file": f"{UP} -f vals/repo.yaml\n",
    "-f tag-only sidecarImage file": f"{UP} -f vals/tagonly.yaml\n",
    "-f null image": f"{UP} -f vals/null.yaml\n",
    "-f unparsable YAML": f"{UP} -f vals/bad.yaml\n",
    "--values= form": f"{UP} --values=vals/tag.yaml\n",
    "-f attached": f"{UP} -fvals/tag.yaml\n",
    "-f= attached": f"{UP} -f=vals/tag.yaml\n",
    "-f comma list": f"{UP} -f vals/ok.yaml,vals/tag.yaml\n",
    "-if cluster": "helm upgrade x repo/c --version 1.2.3 -if vals/tag.yaml\n",
    "array with --set": f"A=(--set image.tag=v2)\n{UP} \"${{A[@]}}\"\n",
    "array appended in a branch": f"A=()\nif [ -n \"$V\" ]; then\n  A+=(-f \"$V\")\nfi\n{UP} \"${{A[@]}}\"\n",
    "array of arrays": f"B=(--set image.tag=v2)\nA=(\"${{B[@]}}\")\n{UP} \"${{A[@]}}\"\n",
    "array never assigned": f"{UP} \"${{B[@]}}\"\n",
    "array rebound by read": f"A=()\nread -ra A <<<\"$X\"\n{UP} \"${{A[@]}}\"\n",
    "array item assignment": f"A=(--namespace x)\nA[2]=--set\n{UP} \"${{A[@]}}\"\n",
    "array [*]": f"A=(--set image.tag=v2)\n{UP} ${{A[*]}}\n",
    '"$@"': f'{UP} "$@"\n',
    "unquoted variable after the chart": f"{UP} $EXTRA\n",
    "command substitution after the chart": f"{UP} $(cat flags.txt)\n",
    "template piped to kubectl": "helm template x gitops/charts/c --set image.tag=v2 | kubectl apply -f -\n",
    "install": "helm install x repo/c --version 1.2.3 --set image.tag=v2\n",
    "sudo helm": f"sudo {UP} --set image.tag=v2\n",
    "global flag first": "helm --kube-context k upgrade --install x repo/c --version 1.2.3 --set image.tag=v2\n",
    "absolute helm path": "/usr/local/bin/helm upgrade --install x repo/c --version 1.2.3 --set image.tag=v2\n",
    "after &&": f"true && {UP} --set image.tag=v2\n",
    "continuation lines": f"{UP} \\\n  --namespace x \\\n  --set image.tag=v2\n",
    "upper-case key": f"{UP} --set Image.Tag=v2\n",
    "sidecarImage": f"{UP} --set sidecarImage=busybox:1.38\n",
    "images[0]": f"{UP} --set images[0]=busybox:1.38\n",
    "global.imageRegistry": f"{UP} --set global.imageRegistry=evil.example\n",
    "registry segment": f"{UP} --set global.registry=evil.example\n",
    "--set list value": f"{UP} --set image={{busybox:1.38}}\n",
    "unparsable helm line": f"{UP} --set 'image.tag=v2\n",
    "heredoc fed to a shell": f"bash <<'EOF'\n{UP} --set image.tag=v2\nEOF\n",
    # review of 4cda3e6, M1: helm inside backticks, `sh -c`/`bash -c` scripts and `eval`
    "backticks": f"out=`helm template x repo/c --version 1.2.3 --set image.tag=evil`\n",
    "backticks in double quotes": f'out="`helm template x repo/c --version 1.2.3 --set image.tag=evil`"\n',
    "bash -c": f"bash -c '{UP} --set image.tag=evil'\n",
    "sh -c double quotes": f'sh -c "{UP} --set image.tag=evil"\n',
    "bash -ec": f"bash -ec '{UP} --set image.tag=evil'\n",
    "/bin/sh -c after sudo": f"sudo /bin/sh -c '{UP} -f -'\n",
    "eval": f"eval \"{UP} --set image.tag=evil\"\n",
    "nested sh -c in backticks": f"x=`sh -c '{UP} --set image.tag=evil'`\n",
    # M2: --set-json is decoded
    "--set-json escaped image key": f"{UP} --set-json 'controller={{\"im\\u0061ge\":\"evil:1\"}}'\n",
    "--set-json nested repository": f"{UP} --set-json 'controller={{\"img\":{{\"repository\":\"evil\"}}}}'\n",
    "--set-json image key, object value": f"{UP} --set-json 'sidecar.image={{\"tag\":\"v2\"}}'\n",
    "--set-json second pair": f"{UP} --set-json 'a=1,image=\"busybox:1.38\"'\n",
    "--set-json undecodable": f"{UP} --set-json 'a={{bad'\n",
    "--set-json trailing text": f"{UP} --set-json 'a=1 x'\n",
    "--set-json key only": f"{UP} --set-json 'a'\n",
    # Lows a: a variable among more than two positionals
    "variable before the release": "helm upgrade --install $EXTRA x repo/c --version 1.2.3\n",
    "variable between release and chart": "helm upgrade x $EXTRA repo/c --version 1.2.3\n",
    # re-review of c69bc9f, N1: strvals reads a backslash as escaping any next character in a key
    "escaped image key": f"{UP} --set 'controller.ima\\ge=evil:1'\n",
    "escaped top-level image key": f"{UP} --set 'ima\\ge=evil'\n",
    "escaped repository key": f"{UP} --set 'controller.re\\pository=evil'\n",
    "escaped tag key, --set-string": f"{UP} --set-string 'ta\\g=evil'\n",
    "escaped image key, --set-json": f"{UP} --set-json 'controller.ima\\ge=\"evil:1\"'\n",
    # N2: shell strings with options before -c, substitutions, here-strings; the backstop for the rest
    "bash -euo pipefail -c": f"bash -euo pipefail -c '{UP} --set image.tag=evil'\n",
    "bash -o pipefail -c": f"bash -o pipefail -c '{UP} --set image.tag=evil'\n",
    "bash --norc -c": f"bash --norc -c '{UP} --set image.tag=evil'\n",
    "bash -c --": f"bash -c -- '{UP} --set image.tag=evil'\n",
    "bash -c in $( ) in double quotes": f"echo \"$(bash -c '{UP} --set image.tag=evil')\"\n",
    "line-leading $(sh -c)": f'$(sh -c "{UP} --set image.tag=evil")\n',
    "helm in $( )": f"out=$({UP} --set image.tag=evil)\n",
    "helm in $( ) in double quotes": f'out="$({UP} --set image.tag=evil)"\n',
    "here-string, double quotes": f'bash <<< "{UP} --set image.tag=evil"\n',
    "here-string, single quotes": f"bash <<<'{UP} --set image.tag=evil'\n",
    "string piped to bash (backstop)": f"echo '{UP} --set image.tag=evil' | bash\n",
    "vagrant ssh -c (backstop)": f"vagrant ssh master -c '{UP} --set image.tag=evil'\n",
    "ssh command string (backstop)": f'ssh node "{UP} -f /tmp/v.yaml"\n',
    "helm command in a message (backstop)": 'log_info "helm upgrade --install x --set image.tag=v2"\n',
    # D-UPS-25 follow-up: backstop flag words (glued, stdin, short bundles, newer long flags) and helm in a variable
    "glued -f value piped to bash (backstop)": f"echo '{UP} -f/tmp/evil.yaml' | bash\n",
    "-f- piped to bash (backstop)": f"echo '{UP} -f-' | bash\n",
    "-if bundle piped to bash (backstop)": f"echo '{UP} -if /tmp/v.yaml' | bash\n",
    "-fi bundle piped to bash (backstop)": f"echo 'helm upgrade -fi /tmp/v.yaml x repo/c' | bash\n",
    "--reset-then-reuse-values piped to bash (backstop)": f"echo '{UP} --reset-then-reuse-values' | bash\n",
    "--post-renderer-args piped to bash (backstop)": f"echo '{UP} --post-renderer-args x' | bash\n",
    "$HELM command word": "$HELM upgrade --install x repo/c --set image.tag=evil\n",
    "quoted ${HELM} command word": '"${HELM}" upgrade --install x repo/c -f /tmp/v.yaml\n',
    "${HELM:-helm} command word": "${HELM:-helm} template x gitops/charts/c --set image.tag=v2 | kubectl apply -f -\n",
    "$HELM after &&": "cd /tmp && $H install x repo/c -f/tmp/v.yaml\n",
    # D-UPS-25 follow-up: helm reached through a command substitution, variable words, global flags first
    "$(which helm) command word": "$(which helm) upgrade x c --set image.tag=v2\n",
    "backtick which helm command word": "`which helm` upgrade x c --set image.tag=v2\n",
    "quoted $(command -v helm) command word": '"$(command -v helm)" upgrade x c -f /tmp/v.yaml\n',
    "$(type -P helm) command word": "$(type -P helm) install x c --set image.tag=v2\n",
    "$HELM then ${SETS} after the chart": "$HELM upgrade x c ${SETS}\n",
    "$HELM then unquoted $SETS after the chart": "$HELM upgrade x c $SETS\n",
    "$(which helm) passes $@": '"$(which helm)" upgrade x c "$@"\n',
    "$HELM -n ns before the subcommand": "$HELM -n ns upgrade x c --set image.tag=v2\n",
    "$HELM --namespace ns before the subcommand": "$HELM --namespace ns upgrade x c -f /tmp/v.yaml\n",
    "$(which helm) --debug before the subcommand": "$(which helm) --debug upgrade x c --set image.tag=v2\n",
    "$HELM -n ns then a variable after the chart": "$HELM -n ns upgrade x c $EXTRA\n",
    "$HELM with an unresolved array": '$HELM upgrade x c "${A[@]}"\n',
    # D-UPS-25 follow-up: a backtick word after the chart, a positional parameter as the command word, prefixes
    "backtick word after the chart": "helm upgrade x c `printf -- '--%s image.tag=v2' set`\n",
    "$(which helm) then a backtick word": "$(which helm) upgrade x c `printf -- '--%s image.tag=v2' set`\n",
    "quoted backtick word after the chart": "helm upgrade x c \"`printf -- '--%s image.tag=v2' set`\"\n",
    "backtick inside a word after the chart": "helm upgrade x c pre`printf x`\n",
    "backtick word on a continuation line": "helm upgrade x c \\\n  `printf -- '--%s image.tag=v2' set`\n",
    "quoted $1 command word": '"$1" upgrade x c --set image.tag=v2\n',
    "${1} command word": "${1} upgrade x c --set image.tag=v2\n",
    "$1 command word": "$1 install x c --set image.tag=v2\n",
    "quoted $@ command word": '"$@" upgrade x c --set image.tag=v2\n',
    "$* command word": "$* upgrade x c -f /tmp/v.yaml\n",
    "$1 then a variable after the chart": "$1 upgrade x c $EXTRA\n",
    "$(which helm) --kube-context=a before the subcommand": "$(which helm) --kube-context=a upgrade x c --set image.tag=v2\n",
    "line continuation": "helm upgrade x c \\\n  --set image.tag=v2\n",
    "$(which helm) with line continuation": "$(which helm) upgrade x c \\\n  --set image.tag=v2\n",
    "sudo prefix": "sudo helm upgrade x c --set image.tag=v2\n",
    "env prefix": "env FOO=1 helm upgrade x c --set image.tag=v2\n",
    "sudo $HELM": "sudo $HELM upgrade x c --set image.tag=v2\n",
    "env then $(which helm)": "env FOO=1 $(which helm) upgrade x c --set image.tag=v2\n",
}
SHELL_PASS = {
    "Cilium bootstrap line": 'helm upgrade --install cilium "${FETCH_DIR}/cilium-1.20.0.tgz" --namespace kube-system '
                             '--version 1.20.0 --set ipam.mode=kubernetes --set kubeProxyReplacement=true '
                             '--set k8sServiceHost="${MASTER_IP}" --set k8sServicePort=6443\n',
    "Flink operator line": 'helm upgrade --install flink-kubernetes-operator '
                           '"${FETCH_DIR}/flink-kubernetes-operator-1.16.1-helm.tgz" --version 1.16.1 '
                           '--namespace streaming --set webhook.create=false\n',
    "pull policy and pull secrets": f"{UP} --set image.pullPolicy=Always --set imagePullSecrets[0].name=regcred\n",
    "imagePullPolicy": f"{UP} --set imagePullPolicy=IfNotPresent\n",
    "pinned and recorded --set": f"{UP} --set image={BUSYBOX}\n",
    "pinned and recorded --set-literal": f"{UP} --set-literal image={BUSYBOX}\n",
    "pinned and recorded --set-string": f"{UP} --set-string sidecar.image={BUSYBOX}\n",
    "--set-file on another key": f"{UP} --set-file config=img.txt\n",
    "--set-json without image fields": f"{UP} --set-json 'resources={{\"limits\":{{\"cpu\":\"1\"}}}}'\n",
    "-f repository file": f"{UP} -f vals/ok.yaml\n",
    "-f ROOT path": f'{UP} -f "${{BELUGA_ROOT}}/vals/ok.yaml"\n',
    "-f pinned and recorded image": f"{UP} -f vals/pinned.yaml\n",
    "-f deployed pin": f"{UP} -f vals/deployed.yaml\n",
    "-f pull policy only": f"{UP} -f vals/policy.yaml\n",
    "literal array": 'A=(-f vals/ok.yaml --set "baseDomain=${D:-local.beluga.internal}")\n'
                     'helm template x "${BELUGA_ROOT}/gitops/charts/c" "${A[@]}" --namespace ns | kubectl apply -f -\n',
    "literal array appended": 'A=(-f vals/ok.yaml)\nif [ -n "$FULL" ]; then\n  A+=(-f vals/pinned.yaml)\nfi\n'
                              'helm template x gitops/charts/c "${A[@]}"\n',
    "local template to a file": "helm template gitops/charts/c --set lakekeeper.openfga.enabled=true > \"$TMP/on.yaml\"\n",
    "template with stderr redirect": "helm template x gitops/charts/c 2>&1 | grep -q kind\n",
    "release and chart variables": 'helm template "${chart}" "${BELUGA_ROOT}/gitops/charts/${chart}" '
                                   '--show-only templates/x.yaml | kubectl apply -f -\n',
    "-- ends the options": f"{UP} -- --set\n",
    "helm mentioned without a command": 'log_info "helm value overrides (--set, -f) are checked"\n',
    "helm in a chart file name": 'fetch "${D}/op-1.16.1-helm.tgz" -f\n',
    "helm lint": "helm lint gitops/charts/c --set image.tag=v2\n",
    "kubectl -f after the pipe": "helm template x gitops/charts/c | kubectl apply -f -\n",
    "backticks, other key": "out=`helm template x gitops/charts/c --set webhook.create=false`\n",
    "bash -c, recorded pin": f"bash -c '{UP} --set image={BUSYBOX}'\n",
    "bash -c without helm": "bash -c 'echo image.tag=v2'\n",
    "--set-json without image keys, escaped": f"{UP} --set-json 'resources={{\"l\\u0069mits\":{{\"cpu\":\"1\"}}}}'\n",
    "--set-json pinned and recorded": f"{UP} --set-json 'sidecar={{\"image\":\"{BUSYBOX}\"}}'\n",
    "--set-json two non-image pairs": f"{UP} --set-json 'a=1,b={{\"c\":[1,2]}}'\n",
    # D-UPS-25 follow-up: flag words without f, or with two dashes, do not trip the backstop
    "string piped to bash, --force and -n": f"echo '{UP} --force -n ns --wait' | bash\n",
    "string piped to bash, -i bundle without f": f"echo '{UP} -ia' | bash\n",
    "$HELM without overrides": '"${HELM:-helm}" upgrade --install x repo/c --version 1.2.3 -n ns --wait\n',
    "$HELM lint with -f": "$HELM lint gitops/charts/c -f vals/ok.yaml\n",
    "$HELM -n ns without overrides": "$HELM -n ns upgrade --install x repo/c --wait\n",
    "$(which helm) --debug without overrides": "$(which helm) --debug upgrade --install x repo/c --version 1.2.3\n",
    "quoted $(command -v helm) template to a file": '"$(command -v helm)" template x gitops/charts/c > /tmp/out.yaml\n',
    "$HELM release and chart variables": '$HELM upgrade "$REL" "$CHART" --wait\n',
    "backtick which helm version": "`which helm` version\n",
    "literal array after $HELM": 'A=(-n ns --wait)\n$HELM upgrade x c "${A[@]}"\n',
    "backtick release, two positionals": "helm upgrade `echo x` c --wait\n",
    "quoted $1 without overrides": '"$1" upgrade --install x repo/c --version 1.2.3 --wait\n',
    "single-quoted backticks in a value": f"{UP} --description '`a` b'\n",
    "escaped backticks in a value": f'{UP} --description "\\`a\\` b"\n',
}


class ShellTests(Base):
    def test_shell_overrides_fail_closed(self):
        self.assertAllFail("sh", SHELL_FAIL)

    def test_shell_overrides_that_pass(self):
        self.assertAllPass("sh", SHELL_PASS)

    def test_pinned_override_is_a_checked_reference(self):
        refs, errors = pin.shell_image_refs(REL["sh"], f"{UP} --set image={BUSYBOX}\n", root=self.root)
        self.assertEqual(errors, [])
        self.assertEqual(refs, [(1, "helm --set image", BUSYBOX)])
        unrecorded = pin.evaluate_bootstrap_lock({REL["sh"]: refs}, {}, {})
        self.assertTrue(any("not recorded in VERSIONS.md" in e for e in unrecorded), unrecorded)


MAKE_FAIL = {
    "recipe --set tag": "deploy:\n\thelm upgrade --install x repo/c --version 1.2.3 --set image.tag=v2\n",
    "recipe make variable": "deploy:\n\thelm upgrade --install x repo/c --version 1.2.3 --set image.tag=$(TAG)\n",
    "recipe @ prefix, template piped": "apply:\n\t@helm template x gitops/charts/c --set image.tag=v2 | kubectl apply -f -\n",
    "recipe values variable": "deploy:\n\thelm upgrade --install x repo/c --version 1.2.3 -f $(VALUES)\n",
    "recipe post-renderer": "deploy:\n\thelm template x gitops/charts/c --post-renderer ./p.sh\n",
    "recipe string piped to sh (backstop)": "deploy:\n\techo 'helm upgrade x c --set image.tag=v2' | sh\n",
    "recipe glued -f piped to sh (backstop)": "deploy:\n\techo 'helm upgrade x c -f/tmp/v.yaml' | sh\n",
    "recipe $(HELM) command word": "deploy:\n\t$(HELM) upgrade --install x repo/c -f $(VALUES)\n",
    "recipe $(HELM) then $(SETS) after the chart": "deploy:\n\t$(HELM) upgrade --install x repo/c $(SETS)\n",
    "recipe $$(which helm) command word": "deploy:\n\t$$(which helm) upgrade x c --set image.tag=v2\n",
    "recipe backtick word after the chart": "deploy:\n\thelm upgrade x c `printf -- '--%s image.tag=v2' set`\n",
}
MAKE_PASS = {
    "make validate render": "validate:\n\thelm template gitops/charts/beluga-platform > /dev/null\n",
    "recipe other key": "deploy:\n\thelm upgrade --install x repo/c --version 1.2.3 --set webhook.create=false\n",
    "recipe repository values": "deploy:\n\thelm upgrade --install x repo/c --version 1.2.3 -f vals/ok.yaml\n",
    "recipe message": "validate:\n\t@echo \"Checking helm value overrides (--set, -f, --post-renderer)...\"\n",
    "recipe $(HELM) -n ns without overrides": "deploy:\n\t$(HELM) -n ns upgrade --install x repo/c --wait\n",
}


class MakefileTests(Base):
    def test_makefile_overrides_fail_closed(self):
        self.assertAllFail("mk", MAKE_FAIL)

    def test_makefile_overrides_that_pass(self):
        self.assertAllPass("mk", MAKE_PASS)

    def test_makefile_and_demo_are_scanned(self):
        root = make_root()
        self.addCleanup(shutil.rmtree, root, True)
        (root / "Makefile").write_text(MAKE_FAIL["recipe --set tag"], encoding="utf-8")
        (root / "demo").mkdir()
        (root / "demo" / "up.sh").write_text(SHELL_FAIL["--set image.tag"], encoding="utf-8")
        (root / "manager").mkdir()
        (root / "manager" / "ops.mk").write_text(MAKE_FAIL["recipe values variable"], encoding="utf-8")
        errors = pin.scan_bootstrap_images(root, VERSIONS, (0, 0))
        for rel in ("Makefile", "demo/up.sh", "manager/ops.mk"):
            self.assertTrue(any(e.startswith(f"{rel}:") and "D-UPS-25" in e for e in errors), (rel, errors))


PY_FAIL = {
    "command list --set": PY + "subprocess.run(['helm', 'upgrade', '--install', 'x', 'repo/c', '--set', 'image.tag=v2'])\n",
    "command list f-string value": PY + "v = sys.argv[1]\n"
                                   "subprocess.run(['helm', 'install', 'x', 'repo/c', '--set', f'image.tag={v}'])\n",
    "command list argv value": PY + "subprocess.run(['helm', 'install', 'x', 'repo/c', '--set', "
                               "'image=' + sys.argv[1]])\n",
    "command list opaque splice": PY + "subprocess.run(['helm', 'upgrade', '--install', 'x', 'repo/c', *sys.argv[1:]])\n",
    "command list -f stdin": PY + "subprocess.run(['helm', 'template', 'x', 'c', '-f', '-'], input=b'')\n",
    "command list post-renderer": PY + "subprocess.run(['helm', 'template', 'x', 'c', '--post-renderer', './p'])\n",
    "command list values file": PY + "subprocess.run(['helm', 'upgrade', '--install', 'x', 'repo/c', '-f', "
                                "'vals/tag.yaml'])\n",
    "folded list": PY + "cmd = ['helm', 'upgrade', '--install', 'x', 'repo/c']\ncmd += ['--set', 'image.tag=v2']\n"
                   "subprocess.run(cmd)\n",
    "shell string": PY + "subprocess.run('helm upgrade --install x repo/c --set image.tag=v2', shell=True)\n",
    "wrapper call --set": WRAP + "helm('upgrade', '--install', 'x', 'repo/c', '--set', 'image.tag=v2')\n",
    "wrapper call opaque splice": WRAP + "helm('upgrade', '--install', 'x', 'repo/c', *sys.argv[1:])\n",
    "wrapper call -f stdin": WRAP + "helm('install', 'x', 'repo/c', '-f', '-')\n",
    # review Low b: a bare trailing variable in a Python helm list
    "command list trailing variable": PY + "t = sys.argv[1]\nsubprocess.run(['helm', 'upgrade', 'x', 'c', t])\n",
    "command list trailing expression": PY + "subprocess.run(['helm', 'upgrade', 'x', 'c', sys.argv[1]])\n",
    "wrapper call trailing variable": WRAP + "t = sys.argv[1]\nhelm('upgrade', '--install', 'x', 'repo/c', t)\n",
}
PY_PASS = {
    "render with appended arguments": PY + "def render(chart, extra=None):\n"
                                      "    command = ['helm', 'template', chart, 'gitops/charts/' + chart]\n"
                                      "    if extra:\n        command.extend(extra)\n"
                                      "    return subprocess.run(command, capture_output=True)\n",
    "render with a starred splice": PY + "def render(chart, *extra):\n"
                                    "    return subprocess.run(['helm', 'template', chart, *extra])\n",
    "render with -f in a loop": PY + "def render(values):\n"
                                "    command = ['helm', 'template', 'd', 'gitops/charts/d', '--namespace', 'ns']\n"
                                "    for value in values:\n        command += ['-f', str(value)]\n"
                                "    return command\n",
    "error message": PY + "chart, err = 'c', 'e'\nraise SystemExit(f'helm template {chart} failed: {err}')\n",
    "other key": PY + "subprocess.run(['helm', 'upgrade', '--install', 'x', 'repo/c', '--set', 'webhook.create=false'])\n",
    "pinned and recorded": PY + f"subprocess.run(['helm', 'install', 'x', 'repo/c', '--set', 'image={BUSYBOX}'])\n",
    "wrapper call read": WRAP + "helm('version', '--short')\n",
    "command list chart variable": PY + "chart = sys.argv[1]\nsubprocess.run(['helm', 'template', 'x', chart])\n",
}


class PythonTests(Base):
    def test_python_overrides_fail_closed(self):
        self.assertAllFail("py", PY_FAIL)

    def test_python_overrides_that_pass(self):
        self.assertAllPass("py", PY_PASS)


BOOT = "scripts/gitops/01-argocd-bootstrap.sh"
T19 = "tests/19-kakao-overlay-static.sh"
BOOT_LINE = 'PLATFORM_EXTRA_VALUES+=(-f "${BELUGA_PLATFORM_VALUES_EXTRA}")'
BOOT_TEXT = ('PLATFORM_EXTRA_VALUES=(-f "${BELUGA_ROOT}/gitops/values/sso.yaml")\n'
             'if [[ -n "${BELUGA_PLATFORM_VALUES_EXTRA:-}" ]]; then\n  ' + BOOT_LINE + "\nfi\n"
             'helm template beluga-platform "${BELUGA_ROOT}/gitops/charts/beluga-platform" \\\n'
             '  "${PLATFORM_EXTRA_VALUES[@]}" \\\n  --namespace platform-system | kubectl apply -f - || true\n')
T19_TEXT = 'render_stale_sso_data() {\n  helm template gitops/charts/beluga-data -f "$1"\n}\n'
EXCEPTIONS = (ROOT / "scripts/ci/helm-values-exceptions.yaml").read_text(encoding="utf-8")


class ExceptionTests(unittest.TestCase):
    """The reviewed variable `-f` exceptions (scripts/ci/helm-values-exceptions.yaml): exact line only, stale entries
    fail, and every candidate values file is scanned with the image-key rule (the compensating control)."""

    def errors(self, rel: str, text: str, root: Path = ROOT) -> list[str]:
        return pin.shell_image_refs(rel, text, root=root)[1]

    def tree(self, exceptions: str = EXCEPTIONS) -> Path:
        root = make_root()
        self.addCleanup(shutil.rmtree, root, True)
        (root / "scripts/ci").mkdir(parents=True)
        (root / "scripts/ci/helm-values-exceptions.yaml").write_text(exceptions, encoding="utf-8")
        return root

    def test_listed_lines_pass(self):
        self.assertEqual(self.errors(BOOT, BOOT_TEXT), [])
        self.assertEqual(self.errors(T19, T19_TEXT), [])

    def test_unlisted_variable_paths_fail(self):
        cases = {
            "another variable, same file": BOOT_TEXT.replace("BELUGA_PLATFORM_VALUES_EXTRA}\")", "OTHER_VALUES}\")"),
            "listed variable on a changed line": BOOT_TEXT.replace(BOOT_LINE, BOOT_LINE[:-1] + " --set x=y)"),
            "listed line in another file": None,
            "direct helm -f with the listed variable": 'helm template x gitops/charts/c -f "${BELUGA_PLATFORM_VALUES_EXTRA}"\n',
            "tests/19 line piped to kubectl": T19_TEXT.replace('"$1"\n', '"$1" | kubectl apply -f -\n'),
            "tests/19 line with a redirection added": T19_TEXT.replace('"$1"\n', '"$1" >/dev/null\n'),
            "tests/19 line as an upgrade": T19_TEXT.replace("helm template gitops", "helm upgrade --install x gitops"),
        }
        for label, text in cases.items():
            with self.subTest(label):
                rel = T19 if label.startswith("tests/19") else BOOT
                if text is None:
                    rel, text = "scripts/ops/other.sh", BOOT_TEXT
                self.assertTrue(any("D-UPS-25" in e for e in self.errors(rel, text)), label)

    def test_stale_entry_fails(self):
        extra = EXCEPTIONS + ("  - file: scripts/ops/gone.sh\n    line: 'helm template x c -f \"$V\"'\n"
                              "    path: '$V'\n    reason: removed\n    candidates: [vals/ok.yaml]\n")
        errors = pin.scan_bootstrap_images(self.tree(extra), VERSIONS, (0, 0))
        self.assertTrue(any("stale exception scripts/ops/gone.sh" in e for e in errors), errors)

    def test_changed_line_makes_the_entry_stale(self):
        root = self.tree()
        (root / "tests").mkdir()
        (root / T19).write_text(T19_TEXT.replace('"$1"', '"$2"'), encoding="utf-8")
        errors = pin.scan_bootstrap_images(root, VERSIONS, (0, 0))
        self.assertTrue(any(f"stale exception {T19}" in e for e in errors), errors)
        self.assertTrue(any(e.startswith(f"{T19}:2:") and "'$2'" in e for e in errors), errors)

    def test_candidates_are_scanned(self):
        for label, candidate, needle in (("unpinned image", "vals/tag.yaml", "sets image field image.tag"),
                                         ("tag-only image", "vals/tagonly.yaml", "sidecarImage"),
                                         ("missing candidate", "vals/missing.yaml", "not a file in the repository")):
            with self.subTest(label):
                root = self.tree(EXCEPTIONS.replace("gitops/charts/beluga-platform/values-kakao.yaml", candidate))
                errors = self.errors(BOOT, BOOT_TEXT, root)
                self.assertTrue(any(needle in e for e in errors), errors)

    def test_malformed_entries_fail(self):
        for label, text in (
                ("render_only outside tests/", EXCEPTIONS.replace("file: tests/19-kakao-overlay-static.sh",
                                                                  "file: scripts/ops/19.sh")),
                ("render_only with candidates", EXCEPTIONS.replace("candidates: []", "candidates: [vals/ok.yaml]")),
                ("variable candidate", EXCEPTIONS.replace("- gitops/charts/beluga-platform/values-kakao.yaml",
                                                          "- ${X}/values.yaml")),
                ("unknown key", EXCEPTIONS.replace("    render_only: true", "    render_only: true\n    note: x")),
                ("not a list", "exceptions: {}\n"),
                ("no candidates without render_only", EXCEPTIONS.replace("- gitops/charts/beluga-platform/values-kakao.yaml",
                                                                         "[]").replace("candidates:\n      []",
                                                                                       "candidates: []"))):
            with self.subTest(label):
                self.assertTrue(pin.helm_values_exceptions(self.tree(text))[1], label)


class RepositoryTests(unittest.TestCase):
    def test_repository_helm_invocations_pass(self):
        errors = [e for e in pin.scan_bootstrap_images() if "D-UPS-25" in e]
        self.assertEqual(errors, [])
        self.assertEqual(set(pin.helm_values_exceptions()[0]), pin.HELM_EXCEPTIONS_USED, "both exceptions are used")

    def test_repository_invocations_are_seen(self):
        """The bootstrap's helm lines are parsed: the beluga-data render reads the profile values files."""
        text = (ROOT / "scripts/gitops/01-argocd-bootstrap.sh").read_text(encoding="utf-8")
        arrays, rebound, _origins = pin._helm_arrays(text)
        self.assertIn("DATA_PROFILE_VALUES", arrays)
        self.assertNotIn("DATA_PROFILE_VALUES", rebound)
        self.assertIn("${BELUGA_ROOT}/gitops/values/profile-full.yaml", arrays["DATA_PROFILE_VALUES"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
