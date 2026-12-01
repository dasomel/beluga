#!/usr/bin/env python3
"""#103: 업스트림 아티팩트 검증 우회를 오프라인에서 차단한다 (stdlib 전용, 네트워크 없음).

1) configs/upstream-artifacts.sha256 형식(64 hex + https URL, 중복 금지)
2) scripts/와 csp/ 아래 셸이 원격 내용을 검증 없이 실행/적용(kubectl -f URL, curl | sh|kubectl)하거나
   파일로 내려받지(curl -o, wget) 않음 — 내려받는 실행 콘텐츠는 fetch_verified를 거친다(D-UPS-4)
3) fetch_verified 리터럴 URL이 모두 잠금 파일에 존재
4) Dockerfile의 Python 패키지 설치는 --require-hashes(D-UPS-4)
5) k3s 채널 설치(INSTALL_K3S_CHANNEL)는 문서화된 예외로만(D16, D-UPS-3)
6) scripts/common/verified-fetch.sh의 fail-closed 동작을 file:// URL로 실측(음성 fixture)

D1/D-UPS-4: 남은 검증 공백은 EXCEPTIONS에 owner·reason·issue와 함께만 허용한다. 필드가 비었거나
더 이상 어떤 줄과도 맞지 않는(stale) 예외는 실패한다. 탈출구는 해당 줄을 고치고 항목을 지우는 것이다.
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
REMOTE_APPLY = re.compile(r"\bkubectl\b[^\n]*\s-f\s+\"?https?://")
# 파일로 내려받는 curl/wget (출력이 /dev/null인 연결 확인은 제외). fetch_verified 줄은 위에서 먼저 처리된다.
RAW_DOWNLOAD = re.compile(
    r"\bcurl\b(?=[^\n]*https?://)(?=[^\n]*(?:\s-o\s+(?!/dev/null)\S|\s-[A-Za-z]*O\b|\s--output(?:=|\s+)(?!/dev/null)\S|\s-[A-Za-z]*o\s+(?!/dev/null)\S))"
    r"|\bwget\b(?=[^\n]*https?://)(?![^\n]*(?:--spider|-O\s*/dev/null))")
K3S_CHANNEL = re.compile(r"\bINSTALL_K3S_CHANNEL=")
DOCKER_PIP = re.compile(r"^\s*RUN\b.*\bpip3?\s+install\b")
PIPE_EXEC = re.compile(r"\bcurl\b[^\n]*\|\s*(?:\w+=\S+\s+)*(?:ba)?sh\b|\bcurl\b[^\n]*\|\s*(?:sed\b[^|]*\|\s*)?kubectl\b")
# (저장소 상대 경로, 줄 부분 문자열) -> owner·reason·issue. 검증이 아직 저장소 밖에 있는 경우만.
EXCEPTIONS = {
    ("scripts/cluster/02-k8s-init.sh", "INSTALL_K3S_CHANNEL="): {
        "owner": "dasomel",
        "reason": "k3s binary resolved by the approved release channel (D16); the pinned installer "
                  "(D-UPS-3) checks it against that release's sha256sum file, not a hash in this repo",
        "issue": "#103",
    },
}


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


def excepted(rel: str, code: str, exceptions, used: set) -> bool:
    for key in exceptions:
        if key[0] == rel and key[1] in code:
            used.add(key)
            return True
    return False


def scan_script(rel: str, text: str, lock: dict[str, str], exceptions=None, used=None) -> list[str]:
    exceptions = EXCEPTIONS if exceptions is None else exceptions
    used = set() if used is None else used
    errors = []
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        code = line
        if "fetch_verified" in code:
            for url in URL.findall(code):
                if url not in lock:
                    errors.append(f"{rel}:{number}: fetch_verified URL not pinned in lock: {url}")
            continue
        if REMOTE_APPLY.search(code) or PIPE_EXEC.search(code):
            if not excepted(rel, code, exceptions, used):
                errors.append(f"{rel}:{number}: unverified remote artifact use (use fetch_verified): {code.strip()}")
        elif RAW_DOWNLOAD.search(code):
            if not excepted(rel, code, exceptions, used):
                errors.append(f"{rel}:{number}: unverified download to a file (use fetch_verified): {code.strip()}")
        if K3S_CHANNEL.search(code) and not excepted(rel, code, exceptions, used):
            errors.append(f"{rel}:{number}: k3s installed by channel without a documented exception: {code.strip()}")
    return errors


def scan_dockerfile(rel: str, text: str) -> list[str]:
    errors = []
    for number, line in enumerate(text.replace("\\\n", " ").splitlines(), 1):
        if DOCKER_PIP.search(line) and "--require-hashes" not in line:
            errors.append(f"{rel}:{number}: Python package install lacks --require-hashes: {line.strip()}")
        if re.search(r"\b(curl|wget)\b[^\n]*\|\s*(?:ba)?sh\b", line):
            errors.append(f"{rel}:{number}: remote script piped to a shell: {line.strip()}")
    return errors


def check_exceptions(exceptions, used: set) -> list[str]:
    errors = []
    for key, meta in exceptions.items():
        for field in ("owner", "reason", "issue"):
            if not str((meta or {}).get(field, "")).strip():
                errors.append(f"exception {key}: missing {field}")
        if key not in used:
            errors.append(f"exception {key}: stale (matches no line)")
    return errors


SHELL_ROOTS = ("scripts", "csp")
# Fixture text only; assembled so check-dependency-integrity.py does not read it as a real install line.
PIP_CMD = " ".join(("pip", "install"))


def scan_repo(lock: dict[str, str]) -> list[str]:
    errors, used = [], set()
    for root in SHELL_ROOTS:
        for path in sorted((REPO_ROOT / root).rglob("*.sh")):
            if "/terraform/" in str(path) or "/.terraform/" in str(path):
                continue
            errors += scan_script(str(path.relative_to(REPO_ROOT)), path.read_text(encoding="utf-8"), lock,
                                  EXCEPTIONS, used)
    for path in sorted(REPO_ROOT.rglob("Dockerfile*")):
        if any(part in {"node_modules", ".git", ".claude"} for part in path.parts):
            continue
        errors += scan_dockerfile(str(path.relative_to(REPO_ROOT)), path.read_text(encoding="utf-8"))
    errors += check_exceptions(EXCEPTIONS, used)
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

    lock = {"https://example.com/ok.yaml": "a" * 64}
    negatives = {
        "kubectl apply from URL": "kubectl apply -f https://example.com/x.yaml\n",
        "curl piped to kubectl": "curl -sL https://example.com/x.yaml | kubectl apply -f -\n",
        "curl piped to bash": "curl -sfL https://example.com/i.sh | bash\n",
        "curl piped to env-prefixed sh": "curl -sfL https://example.com/i | FOO=1 sh -\n",
        "unpinned fetch_verified": "fetch_verified https://example.com/new.yaml /tmp/x\n",
        "curl download to a file": "curl -fsSL https://example.com/tool.tgz -o /tmp/tool.tgz\n",
        "curl -sLo to a file": "curl -sLo /usr/local/bin/tool https://example.com/tool\n",
        "curl -O": "curl -fsSLO https://example.com/tool.tgz\n",
        "wget download": "wget https://example.com/tool.tgz\n",
        "k3s by channel without exception": "INSTALL_K3S_CHANNEL=v1.36 sh /tmp/install.sh\n",
    }
    for name, text in negatives.items():
        if not scan_script("scripts/x.sh", text, lock):
            raise AssertionError(f"self-test '{name}' was not rejected")
    if scan_script("scripts/x.sh", "fetch_verified https://example.com/ok.yaml /tmp/x\n", lock):
        raise AssertionError("self-test: pinned fetch_verified was rejected")
    for ok in ("curl -fsS -o /dev/null --max-time 20 https://example.com\n",
               "# curl -sfL https://example.com/i.sh | bash\n",
               "wget --spider https://example.com\n"):
        if scan_script("scripts/x.sh", ok, lock):
            raise AssertionError(f"self-test: harmless line rejected: {ok!r}")
    exc = {("scripts/x.sh", "INSTALL_K3S_CHANNEL="): {"owner": "o", "reason": "r", "issue": "#1"}}
    used: set = set()
    if scan_script("scripts/x.sh", "INSTALL_K3S_CHANNEL=v1 sh /tmp/i.sh\n", lock, exc, used) or not used:
        raise AssertionError("self-test: documented exception not honoured")
    if not check_exceptions(exc, set()):
        raise AssertionError("self-test: stale exception accepted")
    if not check_exceptions({("a", "b"): {"owner": "o", "reason": "", "issue": "#1"}}, {("a", "b")}):
        raise AssertionError("self-test: exception without a reason accepted")
    for name, text in {
        "docker pip without hashes": f"RUN {PIP_CMD} --no-cache-dir -r requirements.txt\n",
        "docker pip continued without hashes": f"RUN {PIP_CMD} \\\n    -r requirements.txt\n",
        "docker curl | sh": "RUN curl -fsSL https://example.com/i.sh | sh\n",
    }.items():
        if not scan_dockerfile("Dockerfile", text):
            raise AssertionError(f"self-test '{name}' was not rejected")
    if scan_dockerfile("Dockerfile", f"RUN {PIP_CMD} --no-cache-dir --require-hashes -r r.txt \\\n    && true\n"):
        raise AssertionError("self-test: hashed Python package install rejected")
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
