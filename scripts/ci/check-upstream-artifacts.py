#!/usr/bin/env python3
"""#103: 업스트림 아티팩트 검증 우회를 오프라인에서 차단한다 (stdlib 전용, 네트워크 없음).

1) configs/upstream-artifacts.sha256 형식(64 hex + https URL, 중복 금지)
2) scripts/와 csp/ 아래 셸(백슬래시 이어쓰기를 합친 논리 줄)이 원격 내용을 검증 없이 실행/적용하거나
   (remote-exec) 파일·압축 해제로 내려받지(file-download) 않음 — fetch_verified를 거친다(D-UPS-4/5)
3) fetch_verified URL과 k3s 설치 스크립트·Helm tarball URL이 모두 잠금 파일에 존재(D-UPS-6)
4) Dockerfile: RUN의 각 명령 조각마다 Python 패키지 설치는 --require-hashes, 원격 실행/다운로드 금지,
   ADD URL은 --checksum=sha256 필수(D-UPS-4/5)
5) k3s 채널 설치(INSTALL_K3S_CHANNEL)는 문서화된 예외로만(D16, D-UPS-3)
6) VERSIONS.md의 Helm CLI·k3s 설치 스크립트 행이 잠금 파일의 버전과 일치(D-UPS-6)
7) scripts/common/verified-fetch.sh의 fail-closed 동작을 file:// URL로 실측(음성 fixture)

D1/D-UPS-5: 남은 검증 공백은 EXCEPTIONS에 (규칙 id, 경로, 줄 조각)과 owner·reason·issue로만 허용하며,
예외를 받는 규칙은 EXCEPTABLE뿐이다(현재 k3s-channel). 다른 규칙에 대한 예외, 빈 필드, 더 이상 어떤
줄과도 맞지 않는(stale) 예외는 실패한다. 이 게이트는 줄 단위 휴리스틱이다: 변수에 담긴 URL로 셸을 실행하는
경우(예: `bash "$INSTALLER"`)나 Python urllib 같은 언어 내부 다운로드는 잡지 못한다.
"""
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCK = REPO_ROOT / "configs" / "upstream-artifacts.sha256"
HELPER = REPO_ROOT / "scripts" / "common" / "verified-fetch.sh"
SHA = re.compile(r"[0-9a-f]{64}")
URL = re.compile(r"https://[^\s\"']+")
# 가변 참조(브랜치/별칭)로 읽는 URL은 해시가 맞아도 재현 불가하므로 태그/커밋만 허용한다.
MUTABLE_REF = re.compile(r"/(?:main|master|HEAD|latest|stable|release-[^/]*)/|/releases/latest/")
DL = r"(?:curl|wget)"
SHELL = r"(?:(?:ba|z|da|k|c)?sh)"
BINPATH = r"(?:/[\w.-]+)*/?"  # optional absolute path: /bin/bash, /usr/bin/env
SUDO = r"(?:sudo\b(?:\s+(?:--\S+|-[A-Za-z]+(?:\s+(?!-)[^\s|]+)?))*\s+)?"  # sudo [-E] [-u root] ...
ENV = rf"(?:{BINPATH}env\b(?:\s+-\S+)*\s+)?"
# Remote URL that is not loopback (localhost/127.x/[::1] only when followed by a port, path or the end).
REMOTE_URL = r"https?://(?!(?:localhost|127(?:\.\d{1,3}){3}|\[::1\])(?=[:/\s\"']|$))"
REDIRECT = r"\s1?>{1,2}\s*(?!/dev/null\b|&)\S"
# D-UPS-5: every rule has an id. Only rules in EXCEPTABLE accept an exception, so a documented
# exception for one rule can never satisfy another (a k3s channel exception does not let
# `curl ... | sh` back in).
RULES = {
    # remote content executed or applied without fetch_verified
    "remote-exec": [
        # downloader piped (through any filters) into a shell, optionally via sudo/env/VAR=value
        re.compile(rf"\b{DL}\b[^\n]*\|\s*{SUDO}{ENV}(?:\w+=\S*\s+)*{BINPATH}{SHELL}\b"),
        # ... or into an interpreter reading its program from stdin (not `-c`/`-m`, which parse data)
        re.compile(rf"\b{DL}\b[^\n]*\|\s*{SUDO}{ENV}(?:\w+=\S*\s+)*{BINPATH}(?:python[0-9.]*|perl|ruby|node)\b(?!\s+-[cm]\b)"),
        re.compile(rf"\b{DL}\b[^\n]*\|\s*{SUDO}{BINPATH}kubectl\b"),
        # process substitution, or command substitution executed by a shell/eval/source
        re.compile(rf"<\(\s*{SUDO}{DL}\b"),
        re.compile(rf"\b(?:{SHELL}\s+-c|eval|source)\b[^\n]*(?:\$\(|`)\s*{SUDO}{DL}\b"),
        # kubectl apply/create/replace from a URL: -f URL, -f=URL, --filename URL, --filename=URL
        re.compile(r"\bkubectl\b[^\n]*\s(?:-f|--filename)(?:=|\s+)[\"']?https?://"),
    ],
    # downloaded bytes written somewhere (file, unpacker) without fetch_verified. Needs a literal remote
    # URL: a variable URL or loopback test traffic (127.0.0.1/localhost) is a documented limit, not a hit.
    "file-download": [
        re.compile(rf"\bcurl\b(?=[^\n]*{REMOTE_URL})[^\n|]*(?:\s-o\s*(?!/dev/null\b)[^\s-]|\s-[A-Za-z]*o(?:\s+|(?=[/.~$\"']))(?!/dev/null\b)\S"
                   r"|\s-[A-Za-z]*O\b|\s--remote-name(?:-all)?\b|\s--output-dir\b"
                   rf"|\s--output(?:=|\s+)(?!/dev/null\b)\S|{REDIRECT})"),
        re.compile(rf"\bwget\b(?=[^\n]*{REMOTE_URL})[^\n|]*{REDIRECT}"),
        re.compile(rf"\b{DL}\b(?=[^\n]*{REMOTE_URL})[^\n]*\|[^\n]*{REDIRECT}"),
        re.compile(rf"\bwget\b(?=[^\n]*{REMOTE_URL})(?![^\n]*(?:--spider\b|\s-[A-Za-z]*O\s*-(?=\s|$)|\s-O\s*/dev/null\b"
                   r"|--output-document(?:=|\s+)(?:-|/dev/null)\b))"),
        re.compile(rf"\b{DL}\b(?=[^\n]*{REMOTE_URL})[^\n]*\|\s*{SUDO}{BINPATH}(?:tar|unzip|gunzip|bunzip2|xz|zcat|install|tee|dd|cpio)\b"),
    ],
    # k3s binary resolved by a channel instead of an exact, hashed version
    "k3s-channel": [re.compile(r"\bINSTALL_K3S_CHANNEL=")],
}
EXCEPTABLE = {"k3s-channel"}
# The verified download implementation itself is the one place allowed to write curl output to a file.
IMPLEMENTATION_FILES = {"scripts/common/verified-fetch.sh"}
# (rule id, repo-relative path, line fragment) -> owner, reason, issue.
EXCEPTIONS = {
    ("k3s-channel", "scripts/cluster/02-k8s-init.sh", "INSTALL_K3S_CHANNEL="): {
        "owner": "dasomel",
        "reason": "k3s binary resolved by the approved release channel (D16); the pinned installer "
                  "(D-UPS-3) checks it against that release's sha256sum file, not a hash in this repo",
        "issue": "#103",
    },
}
# Installer URLs that must be lock-pinned wherever they appear (download or probe), so the bootstrap
# and the Kakao egress probe cannot drift apart (D-UPS-6).
PINNED_URL = re.compile(r"https://(?:raw\.githubusercontent\.com/k3s-io/k3s/[^\s\"']+/install\.sh"
                        r"|get\.helm\.sh/helm-[^\s\"']+\.tar\.gz)")
VERSIONS = REPO_ROOT / "VERSIONS.md"
VERSION_ROWS = {
    "Helm CLI (bootstrap)": re.compile(r"https://get\.helm\.sh/helm-(v[0-9][^-/]*)-linux-[a-z0-9]+\.tar\.gz"),
    "k3s installer script": re.compile(r"https://raw\.githubusercontent\.com/k3s-io/k3s/([^/]+)/install\.sh"),
}
DOCKER_ADD_URL = re.compile(r"^\s*ADD\b(?![^\n]*--checksum=sha256:[0-9a-f]{64})[^\n]*\bhttps?://", re.I)
PIP_INSTALL = re.compile(r"\b(?:pip[0-9.]*|python[0-9.]*\s+-m\s+pip|uv\s+pip)\s+install\b")


def load_lock(path: Path) -> dict[str, str]:
    entries: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) != 2 or not SHA.fullmatch(parts[0]) or not parts[1].startswith("https://"):
            raise ValueError(f"{path}:{number}: expected '<64 hex sha256>  https://<url>'")
        if MUTABLE_REF.search(parts[1]):
            raise ValueError(f"{path}:{number}: mutable ref (branch/latest) in pinned URL: {parts[1]}")
        if parts[1] in entries:
            raise ValueError(f"{path}:{number}: duplicate entry for {parts[1]}")
        entries[parts[1]] = parts[0]
    if not entries:
        raise ValueError(f"{path}: empty lock file")
    return entries


def logical_lines(text: str):
    """Join backslash continuations; drop whole-line comments. Yields (first line number, code)."""
    buffer, start = [], 0
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        if not buffer:
            start = number
        if line.rstrip().endswith("\\"):
            buffer.append(line.rstrip()[:-1])
            continue
        buffer.append(line)
        yield start, " ".join(part.strip() for part in buffer)
        buffer = []
    if buffer:
        yield start, " ".join(part.strip() for part in buffer)


CHECKSUM_RUN = re.compile(r"\bsha(?:256|512)sum\s+(?:-c|--check)\b|\bshasum\s+-a\s+(?:256|512)\s+(?:-c|--check)\b")
OUTPUT_TARGET = re.compile(r"\s(?:-o|--output)(?:=|\s*)[\"']?([^\s\"';]+)")
HASHED_TARGET = re.compile(r"\b(?:[0-9a-f]{64}|[0-9a-f]{128})\s+[\"']?([^\s\"';]+)")


def inline_verified(code: str) -> bool:
    """A download is verified in place when every file it writes is checked against a literal hash in
    the same command with sha256sum/sha512sum -c (the Flink image pattern)."""
    if not CHECKSUM_RUN.search(code):
        return False
    targets = set(OUTPUT_TARGET.findall(code)) - {"/dev/null"}
    return bool(targets) and targets <= set(HASHED_TARGET.findall(code))


def excepted(rule: str, rel: str, code: str, exceptions, used: set) -> bool:
    if rule not in EXCEPTABLE:
        return False
    for key in exceptions:
        if key[0] == rule and key[1] == rel and key[2] in code:
            used.add(key)
            return True
    return False


def scan_script(rel: str, text: str, lock: dict[str, str], exceptions=None, used=None) -> list[str]:
    exceptions = EXCEPTIONS if exceptions is None else exceptions
    used = set() if used is None else used
    errors = []
    for number, code in logical_lines(text):
        for url in PINNED_URL.findall(code):
            if url not in lock:
                errors.append(f"{rel}:{number}: installer URL not pinned in lock: {url}")
        if "fetch_verified" in code:
            for url in URL.findall(code):
                if url not in lock:
                    errors.append(f"{rel}:{number}: fetch_verified URL not pinned in lock: {url}")
            continue
        for rule, patterns in RULES.items():
            if rule == "file-download" and rel in IMPLEMENTATION_FILES:
                continue
            if rule == "file-download" and inline_verified(code):
                continue
            if any(pattern.search(code) for pattern in patterns) and not excepted(rule, rel, code, exceptions, used):
                errors.append(f"{rel}:{number}: [{rule}] unverified remote artifact (use fetch_verified): {code.strip()}")
    return errors


def strip_shell_comment(body: str) -> str:
    return re.sub(r"(^|\s)#.*$", "", body)


def scan_dockerfile(rel: str, text: str) -> list[str]:
    errors = []
    for number, code in logical_lines(text):
        if DOCKER_ADD_URL.search(code):
            errors.append(f"{rel}:{number}: [docker-add-url] ADD from a URL without --checksum: {code.strip()}")
        if not re.match(r"^\s*RUN\b", code, re.I):
            continue
        body = strip_shell_comment(re.sub(r"^\s*RUN\s+", "", code, flags=re.I))
        for rule in ("remote-exec", "file-download"):
            if rule == "file-download" and inline_verified(body):
                continue
            if any(pattern.search(body) for pattern in RULES[rule]):
                errors.append(f"{rel}:{number}: [{rule}] unverified remote artifact in RUN: {code.strip()}")
        for segment in re.split(r"&&|\|\||;|\|", body):
            if PIP_INSTALL.search(segment) and "--require-hashes" not in segment:
                errors.append(f"{rel}:{number}: [docker-pip] Python package install lacks --require-hashes: "
                              f"{segment.strip()}")
    return errors


def check_exceptions(exceptions, used: set) -> list[str]:
    errors = []
    for key, meta in exceptions.items():
        if len(key) != 3:
            errors.append(f"exception {key}: expected (rule, path, fragment)")
            continue
        if key[0] not in EXCEPTABLE:
            errors.append(f"exception {key}: rule '{key[0]}' does not accept exceptions")
        for field in ("owner", "reason", "issue"):
            if not str((meta or {}).get(field, "")).strip():
                errors.append(f"exception {key}: missing {field}")
        if key not in used:
            errors.append(f"exception {key}: stale (matches no line)")
    return errors


def check_version_rows(lock: dict[str, str], versions_text: str) -> list[str]:
    errors = []
    for component, pattern in VERSION_ROWS.items():
        pinned = {m.group(1) for url in lock for m in [pattern.fullmatch(url)] if m}
        row = next((line for line in versions_text.splitlines() if line.startswith(f"| {component} |")), None)
        if row is None:
            errors.append(f"VERSIONS.md: missing row '{component}'")
            continue
        declared = row.split("|")[2].strip().split()[0]
        if pinned != {declared}:
            errors.append(f"VERSIONS.md: '{component}' is {declared} but the lock pins {sorted(pinned) or 'nothing'}")
    return errors


SHELL_ROOTS = ("scripts", "csp")
SKIP_PARTS = {"terraform", ".terraform", "node_modules", ".git", ".claude"}
# Fixture text only; assembled so check-dependency-integrity.py does not read it as a real install line.
PIP_CMD = " ".join(("pip", "install"))


def scan_repo(lock: dict[str, str]) -> list[str]:
    errors, used = [], set()
    for root in SHELL_ROOTS:
        for path in sorted((REPO_ROOT / root).rglob("*.sh")):
            rel = path.relative_to(REPO_ROOT)
            if SKIP_PARTS.intersection(rel.parts):
                continue
            errors += scan_script(str(rel), path.read_text(encoding="utf-8"), lock, EXCEPTIONS, used)
    for path in sorted(REPO_ROOT.rglob("Dockerfile*")):
        rel = path.relative_to(REPO_ROOT)
        if SKIP_PARTS.intersection(rel.parts):
            continue
        errors += scan_dockerfile(str(rel), path.read_text(encoding="utf-8"))
    errors += check_exceptions(EXCEPTIONS, used)
    errors += check_version_rows(lock, VERSIONS.read_text(encoding="utf-8"))
    return errors


def run_helper(lock_text: str | None, url: str, dest: Path) -> subprocess.CompletedProcess:
    with tempfile.TemporaryDirectory() as tmp:
        lock = Path(tmp) / "lock"
        if lock_text is not None:
            lock.write_text(lock_text, encoding="utf-8")
        return subprocess.run(
            ["bash", "-c", f'source "{HELPER}"; fetch_verified "$1" "$2"', "_", url, str(dest)],
            env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "UPSTREAM_LOCK_FILE": str(lock),
                 "VERIFIED_FETCH_PROTO": "=file" if url.startswith("file:") else "=https"},
            capture_output=True, text=True,
        )


def self_test() -> None:
    import hashlib
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "artifact.yaml"
        src.write_bytes(b"kind: Example\n")
        good = hashlib.sha256(src.read_bytes()).hexdigest()
        url = src.as_uri()
        dest = Path(tmp) / "out.yaml"
        # file:// 은 https 계약 밖이라 helper 단위 테스트에서만 쓴다.
        cases = [
            ("valid pin passes", f"{good}  {url}\n", 0, True),
            ("missing lock entry fails closed", f"{good}  file:///other\n", 1, False),
            ("absent lock file fails closed", None, 1, False),
            ("hash mismatch fails closed and removes file", f"{'0' * 64}  {url}\n", 1, False),
            ("malformed hash fails closed", f"abc123  {url}\n", 1, False),
            ("duplicate entries fail closed", f"{good}  {url}\n{good}  {url}\n", 1, False),
            ("extra field fails closed", f"{good}  {url}  extra\n", 1, False),
            ("malformed unrelated line fails closed", f"{good}  {url}\ngarbage\n", 1, False),
        ]
        for name, lock_text, want_rc, want_file in cases:
            dest.unlink(missing_ok=True)
            result = run_helper(lock_text, url, dest)
            if result.returncode != want_rc or dest.exists() != want_file:
                raise AssertionError(f"self-test '{name}': rc={result.returncode} file={dest.exists()} {result.stderr.strip()}")
        dest.unlink(missing_ok=True)
        if [p for p in Path(tmp).iterdir() if p.name.startswith("out.yaml.")]:
            raise AssertionError("self-test: temp file left behind")
        # 운영 설정(https 전용)에서는 file:// 가 거부돼야 한다.
        proto = subprocess.run(
            ["bash", "-c", f'source "{HELPER}"; fetch_verified "$1" "$2"', "_", url, str(dest)],
            env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "UPSTREAM_LOCK_FILE": str(Path(tmp) / "plock")},
            capture_output=True, text=True)
        if proto.returncode == 0 or dest.exists():
            raise AssertionError("self-test: helper accepted non-https default")
        (Path(tmp) / "plock").write_text(f"{good}  {url}\n", encoding="utf-8")
        proto = subprocess.run(
            ["bash", "-c", f'source "{HELPER}"; fetch_verified "$1" "$2"', "_", url, str(dest)],
            env={"PATH": "/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "UPSTREAM_LOCK_FILE": str(Path(tmp) / "plock")},
            capture_output=True, text=True)
        if proto.returncode == 0 or dest.exists():
            raise AssertionError("self-test: file:// accepted under default https-only proto")
        if run_helper(f"{good}  file:///nonexistent\n", "file:///nonexistent", dest).returncode == 0:
            raise AssertionError("self-test 'download failure fails closed'")

    lock = {"https://example.com/ok.yaml": "a" * 64,
            "https://raw.githubusercontent.com/k3s-io/k3s/v1.0.0+k3s1/install.sh": "b" * 64}
    negatives = {
        "kubectl apply from URL": "kubectl apply -f https://example.com/x.yaml\n",
        "kubectl -f=URL": "kubectl apply -f=https://example.com/x.yaml\n",
        "kubectl --filename=URL": "kubectl apply --filename=https://example.com/x.yaml\n",
        "kubectl --filename URL": "kubectl create --filename https://example.com/x.yaml\n",
        "curl piped to kubectl": "curl -sL https://example.com/x.yaml | kubectl apply -f -\n",
        "curl piped to bash": "curl -sfL https://example.com/i.sh | bash\n",
        "curl piped to env-prefixed sh": "curl -sfL https://example.com/i | FOO=1 sh -\n",
        "curl piped to sudo bash": "curl -sfL https://example.com/i.sh | sudo bash\n",
        "curl piped to sudo -E bash": "curl -sfL https://example.com/i.sh | sudo -E bash -s -- --flag\n",
        "curl piped to env A=1 sh": "curl -sfL https://example.com/i.sh | env A=1 sh\n",
        "curl piped through sed to sh": "curl -sfL https://example.com/i.sh | sed s/a/b/ | sh\n",
        "curl piped to python3 -": "curl -sfL https://example.com/i.py | python3 -\n",
        "curl piped to python3": "curl -sfL https://example.com/i.py | python3\n",
        "wget -qO- piped to sh": "wget -qO- https://example.com/i.sh | sh\n",
        "bash <(curl ...)": "bash <(curl -fsSL https://example.com/i.sh)\n",
        "source <(curl ...)": "source <(curl -fsSL https://example.com/env.sh)\n",
        'sh -c "$(curl ...)"': 'sh -c "$(curl -fsSL https://example.com/i.sh)"\n',
        "eval $(curl ...)": "eval \"$(curl -fsSL https://example.com/env)\"\n",
        "multi-line continuation to bash": "curl -fsSL \\\n  https://example.com/i.sh \\\n  | bash\n",
        "unpinned fetch_verified": "fetch_verified https://example.com/new.yaml /tmp/x\n",
        "curl download to a file": "curl -fsSL https://example.com/tool.tgz -o /tmp/tool.tgz\n",
        "curl -o attached": "curl -fsSL -o/tmp/tool https://example.com/tool\n",
        "curl -sLo to a file": "curl -sLo /usr/local/bin/tool https://example.com/tool\n",
        "curl -O": "curl -fsSLO https://example.com/tool.tgz\n",
        "curl --remote-name": "curl -fsSL --remote-name https://example.com/tool.tgz\n",
        "curl --output=": "curl -fsSL --output=/tmp/tool https://example.com/tool\n",
        "curl > file": "curl -fsSL https://example.com/tool > /usr/local/bin/tool\n",
        "curl >> file": "curl -fsSL https://example.com/tool >> /tmp/tool\n",
        "download with a checksum for a different file": (
            "curl -fsSL -o /tmp/a https://example.com/a; printf '%s\\n' '" + "a" * 64 + "  /tmp/b' | sha256sum -c -\n"),
        "curl piped to tar": "curl -fsSL https://example.com/tool.tgz | tar -xz -C /usr/local/bin\n",
        "wget piped to tar": "wget -qO- https://example.com/tool.tgz | tar xz\n",
        "wget download": "wget https://example.com/tool.tgz\n",
        "wget -O file": "wget -O /tmp/tool https://example.com/tool\n",
        "k3s by channel without exception": "INSTALL_K3S_CHANNEL=v1.36 sh /tmp/install.sh\n",
        "curl piped to /bin/bash": "curl -sfL https://example.com/i.sh | /bin/bash\n",
        "curl piped to /usr/bin/env bash": "curl -sfL https://example.com/i.sh | /usr/bin/env bash\n",
        "curl piped to sudo -u root bash": "curl -sfL https://example.com/i.sh | sudo -u root bash\n",
        "curl 1> file": "curl -fsSL https://example.com/tool 1>/tmp/t\n",
        "wget -qO- > file": "wget -qO- https://example.com/tool > /tmp/t\n",
        "filter then redirect": "curl -fsSL https://example.com/t.gz | gzip -d > /usr/local/bin/t\n",
        "localhost look-alike host": "curl -fsSL https://localhost.example.com/i.sh -o /tmp/i.sh\n",
        "127.0.0.1 look-alike host": "curl -fsSL https://127.0.0.1.example.com/i.sh -o /tmp/i.sh\n",
        "unpinned installer URL in a probe": "curl -o /dev/null https://raw.githubusercontent.com/k3s-io/k3s/v9/install.sh\n",
    }
    for name, text in negatives.items():
        if not scan_script("scripts/x.sh", text, lock):
            raise AssertionError(f"self-test '{name}' was not rejected")
    # The exact revert of D-UPS-3 must fail even though the k3s channel exception exists for this file.
    revert = ('  curl -sfL https://get.k3s.io | INSTALL_K3S_CHANNEL="v${K8S_VERSION}" '
              'K3S_NODE_NAME="${NODE_NAME}" INSTALL_K3S_EXEC="${K3S_EXEC_FLAGS}" sh -\n')
    if not scan_script("scripts/cluster/02-k8s-init.sh", revert, lock, EXCEPTIONS, set()):
        raise AssertionError("self-test: reverting to curl | sh passed through the k3s channel exception")
    positives = (
        "fetch_verified https://example.com/ok.yaml /tmp/x\n",
        "curl -fsS -o /dev/null --max-time 20 https://example.com\n",
        "curl -sS -o /dev/null -w '%{http_code}' https://example.com\n",
        "curl -fsS https://example.com/health 2>/dev/null\n",
        "TOKEN=$(curl -fsS https://example.com/token)\n",
        "curl -fsS https://example.com/api | python3 -c 'import json,sys; print(json.load(sys.stdin))'\n",
        "curl -fsS https://example.com/api | jq .items\n",
        "# curl -sfL https://example.com/i.sh | bash\n",
        "wget --spider https://example.com\n",
        "wget -qO- https://example.com/api | jq .\n",
        'curl -sS -o "${WORKDIR}/read" "http://127.0.0.1:28333/b/o"\n',
        "curl -sS -o /tmp/r http://localhost:8080/health\n",
        "curl -fsS https://example.com/health 2>/tmp/err.log\n",
        "curl -fsSL -o /tmp/a https://example.com/a; printf '%s\\n' '" + "a" * 64 + "  /tmp/a' | sha256sum -c -\n",
        "curl -o /dev/null https://raw.githubusercontent.com/k3s-io/k3s/v1.0.0+k3s1/install.sh\n",
    )
    for ok in positives:
        if scan_script("scripts/x.sh", ok, lock):
            raise AssertionError(f"self-test: harmless line rejected: {ok!r}")
    if scan_script("scripts/common/verified-fetch.sh", 'curl -fsSL "${url}" -o "${tmp}"\n', lock):
        raise AssertionError("self-test: the verified-fetch implementation itself was rejected")
    exc = {("k3s-channel", "scripts/x.sh", "INSTALL_K3S_CHANNEL="): {"owner": "o", "reason": "r", "issue": "#1"}}
    used: set = set()
    if scan_script("scripts/x.sh", "INSTALL_K3S_CHANNEL=v1 sh /tmp/i.sh\n", lock, exc, used) or not used:
        raise AssertionError("self-test: documented exception not honoured")
    if not check_exceptions(exc, set()):
        raise AssertionError("self-test: stale exception accepted")
    key = ("k3s-channel", "a", "b")
    if not check_exceptions({key: {"owner": "o", "reason": "", "issue": "#1"}}, {key}):
        raise AssertionError("self-test: exception without a reason accepted")
    wide = {("remote-exec", "scripts/x.sh", "curl"): {"owner": "o", "reason": "r", "issue": "#1"}}
    if not scan_script("scripts/x.sh", "curl -sfL https://example.com/i.sh | bash\n", lock, wide, set()):
        raise AssertionError("self-test: an exception satisfied a non-exceptable rule")
    if not check_exceptions(wide, set(wide)):
        raise AssertionError("self-test: exception for a non-exceptable rule accepted")
    versions = "| Helm CLI (bootstrap) | v3.16.4 | - |\n| k3s installer script | v1.0.0+k3s1 | - |\n"
    vlock = {"https://get.helm.sh/helm-v3.16.4-linux-arm64.tar.gz": "c" * 64,
             "https://raw.githubusercontent.com/k3s-io/k3s/v1.0.0+k3s1/install.sh": "d" * 64}
    if check_version_rows(vlock, versions):
        raise AssertionError("self-test: matching VERSIONS.md rows rejected")
    if not check_version_rows(vlock, versions.replace("v3.16.4", "v3.17.0")):
        raise AssertionError("self-test: VERSIONS.md drift from the lock accepted")
    for name, text in {
        "docker pip without hashes": f"RUN {PIP_CMD} --no-cache-dir -r requirements.txt\n",
        "docker pip continued without hashes": f"RUN {PIP_CMD} \\\n    -r requirements.txt\n",
        "docker second unhashed pip after &&": f"RUN {PIP_CMD} --require-hashes -r a.txt && {PIP_CMD} foo\n",
        "docker pip hashes only in a comment": f"RUN {PIP_CMD} -r r.txt # --require-hashes\n",
        "docker pip hashes only in a comment line": f"RUN {PIP_CMD} -r r.txt \\\n# --require-hashes\n    && true\n",
        "docker python -m pip": f"RUN python3 -m {PIP_CMD} foo\n",
        "docker curl | sh": "RUN curl -fsSL https://example.com/i.sh | sh\n",
        "docker curl -o": "RUN curl -fsSL https://example.com/tool -o /usr/local/bin/tool\n",
        "docker wget": "RUN wget https://example.com/tool.tgz\n",
        "docker ADD URL": "ADD https://example.com/tool.tgz /tmp/\n",
        "docker ADD URL with a bad checksum flag": "ADD --checksum=sha256:abc https://example.com/t.tgz /tmp/\n",
    }.items():
        if not scan_dockerfile("Dockerfile", text):
            raise AssertionError(f"self-test '{name}' was not rejected")
    for ok in (f"RUN {PIP_CMD} --no-cache-dir --require-hashes -r r.txt \\\n    && true\n",
               f"ADD --checksum=sha256:{'e' * 64} https://example.com/t.tgz /tmp/\n",
               "FROM python:3.12-slim@sha256:" + "f" * 64 + "\n",
               "# ADD https://example.com/x /tmp/\n"):
        if scan_dockerfile("Dockerfile", ok):
            raise AssertionError(f"self-test: harmless Dockerfile line rejected: {ok!r}")
    for bad in ("deadbeef  https://x\n", f"{'a' * 64}  http://x\n", "",
                f"{'a' * 64}  https://h/o/r/main/x.yaml\n", f"{'a' * 64}  https://h/o/r/release-1.30/x.yaml\n",
                f"{'a' * 64}  https://h/o/r/releases/latest/x.yaml\n"):
        with tempfile.NamedTemporaryFile("w", suffix=".lock", delete=False) as handle:
            handle.write(bad)
        try:
            load_lock(Path(handle.name))
        except ValueError:
            continue
        finally:
            Path(handle.name).unlink()
        raise AssertionError(f"self-test: bad lock accepted: {bad!r}")


def main() -> int:
    try:
        lock = load_lock(LOCK)
        errors = scan_repo(lock)
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        self_test()
    except (ValueError, AssertionError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"upstream artifact gate OK: {len(lock)} pinned artifacts, {len(EXCEPTIONS)} documented exception(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
