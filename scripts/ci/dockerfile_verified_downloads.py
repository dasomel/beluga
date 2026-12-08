"""D-UPS-14 (#103): fail-closed structure of downloads verified inside a Dockerfile `RUN` (stdlib only, offline).

The Flink image (`images/flink/Dockerfile`) bakes connector jars with `curl -o <file> <url>` and checks them with
`printf '%s\\n' '<sha256>  <file>' ... | sha256sum -c -` in the same `RUN`. The image build enforces the hashes, but
only the path-filtered Flink Image workflow builds it. This module lets the always-on gate
(`check-upstream-artifacts.py`, `make validate`) and the release SBOM (`generate_sbom.py`) read that structure from
one parser and reject any shape in which a substituted file could survive the build:

* every `RUN` that mentions `curl`/`wget` is a download `RUN` and must be fully parseable: only `;`, `&&` and the one
  verification pipe; no `||`, `&`, subshells, redirections, `$`/backtick expansion, comments, heredocs or exec form;
* it starts with `set` enabling errexit (`-e`, `-eu`, `-o errexit`) and never disables it (`+e`, `+o errexit`);
* each download is `curl` (`-f` required; flags from `-fsSL`) or `wget` with exactly one output and one URL; the URL is
  `https`, from an allowed host (gate: `repo1.maven.org`), without userinfo, port, query, fragment or `..`, and the
  output is a normalized absolute path whose basename equals the URL basename;
* exactly one `printf '%s\\n' '<64 hex>  <path>' ... | sha256sum -c|--check [-]` pipeline, after every download,
  standing alone between `;` separators (so `&& x`, `|| true` or a later pipe stage cannot mask its status); no
  `--ignore-missing`; every download has exactly one hash line and every hash line names a download (no orphan, no
  duplicate);
* only reviewed commands may appear (`set`, `curl`, `wget`, `printf`, `sha256sum`, `mkdir`, `chown`, `chmod`), so no
  `true`/`:`/`exit`/`mv`/`cp` can neutralise the check or replace a file; no download after the verification;
* the download `RUN` is in the final stage, the file has no `SHELL` instruction and no `# escape=` directive, and no
  later `RUN`, `COPY` or `ADD` writes into a verified directory (a destination that is the directory, inside it, an
  ancestor of it, relative, or built from a variable fails; a later `RUN` that names the directory, an ancestor other
  than `/`, or a relative `lib/...`-style path fails); a later `ADD` from a URL fails.

It is a static check of the Dockerfile text, not of the image: the bytes are checked by `sha256sum -c` when the
image is built, and a different image digest is not detected here. A later `RUN` that reaches the directory through
`cd` plus a path built at run time is a known heuristic limit (review remains the control).
"""
import posixpath
import re
import shlex
from dataclasses import dataclass, field
from urllib.parse import urlsplit

ALLOWED_HOSTS = frozenset({"repo1.maven.org"})
DOWNLOADERS = ("curl", "wget")
ALLOWED_COMMANDS = frozenset({"set", "curl", "wget", "printf", "sha256sum", "mkdir", "chown", "chmod"})
# Commands allowed after the verification: they change ownership/mode, never bytes.
POST_VERIFY_COMMANDS = frozenset({"chown", "chmod", "mkdir"})
DL_WORD = re.compile(r"(?<![\w.-])(?:curl|wget)(?![\w.-])")
SHA_ENTRY = re.compile(r"([0-9a-f]{64})  (/\S+)")
PRINTF_FORMAT = "%s\\n"
CURL_SHORT = set("fsSL")
CURL_LONG = {"--fail", "--silent", "--show-error", "--location"}
WGET_FLAGS = {"-q", "--quiet", "--https-only"}
SHA_ARGS = {"-c", "--check", "-", "--strict", "--quiet", "--status"}
ALLOWED_OPS = {";", "&&", "|"}
INSTRUCTION = re.compile(r"^\s*([A-Za-z]+)(?:\s+(.*))?$", re.S)
KNOWN = {"FROM", "RUN", "CMD", "LABEL", "MAINTAINER", "EXPOSE", "ENV", "ADD", "COPY", "ENTRYPOINT", "VOLUME", "USER",
         "WORKDIR", "ARG", "ONBUILD", "STOPSIGNAL", "HEALTHCHECK", "SHELL"}
REMOTE_SOURCE = re.compile(r"^(?:https?://|git@|git://|ssh://)", re.I)


@dataclass(frozen=True)
class Finding:
    code: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.line}: [{self.code}] {self.message}"


@dataclass(frozen=True)
class Download:
    output: str
    url: str


@dataclass
class VerifiedRun:
    line: int
    downloads: list = field(default_factory=list)  # list[Download]
    entries: list = field(default_factory=list)    # list[(digest, path)] in Dockerfile order
    ok: bool = False

    @property
    def directories(self) -> set:
        return {posixpath.dirname(d.output) for d in self.downloads}


@dataclass
class Report:
    runs: list = field(default_factory=list)      # list[VerifiedRun]
    findings: list = field(default_factory=list)  # list[Finding]

    def hash_by_output(self) -> dict:
        return {path: digest for run in self.runs for digest, path in run.entries}


def instructions(text: str):
    """Yield (first line number, keyword, arguments) the way `check-upstream-artifacts.logical_lines` joins them:
    whole-line comments are dropped, backslash continuations joined with one space."""
    buffer, start = [], 0
    for number, line in enumerate(text.splitlines(), 1):
        if line.lstrip().startswith("#"):
            continue
        if not buffer:
            if not line.strip():
                continue
            start = number
        if line.rstrip().endswith("\\"):
            buffer.append(line.rstrip()[:-1])
            continue
        buffer.append(line)
        yield _split(start, buffer)
        buffer = []
    if buffer:
        yield _split(start, buffer)


def _split(start: int, buffer: list):
    code = " ".join(part.strip() for part in buffer).strip()
    match = INSTRUCTION.match(code)
    if not match:
        return start, "", code
    return start, match.group(1).upper(), (match.group(2) or "").strip()


def _tokens(body: str):
    lexer = shlex.shlex(body, posix=True, punctuation_chars=True)
    lexer.commenters = ""
    lexer.whitespace_split = True
    return list(lexer)


def _commands(tokens: list):
    """Split tokens into [(words, operator_before, operator_after)]; operators are returned separately."""
    commands, words, ops = [], [], []
    for token in tokens:
        if token and set(token) <= set("();<>|&"):
            ops.append(token)
            commands.append(words)
            words = []
        else:
            words.append(token)
    commands.append(words)
    return commands, ops


def _check_url(url: str, output: str, line: int, allowed_hosts, findings: list) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https":
        findings.append(Finding("download-url", line, f"download URL is not https: {url}"))
        return
    if parts.username or parts.password or parts.port or parts.query or parts.fragment or "?" in url or "#" in url:
        findings.append(Finding("download-url", line, f"download URL has userinfo, port, query or fragment: {url}"))
    if allowed_hosts is not None and parts.hostname not in allowed_hosts:
        findings.append(Finding("download-host", line,
                                f"download host {parts.hostname!r} is not in {sorted(allowed_hosts)}: {url}"))
    if ".." in parts.path.split("/") or not parts.path or parts.path.endswith("/"):
        findings.append(Finding("download-url", line, f"download URL path is not a plain file path: {url}"))
    if not output.startswith("/") or posixpath.normpath(output) != output:
        findings.append(Finding("download-output", line, f"download output is not a normalized absolute path: {output}"))
    elif posixpath.basename(output) != posixpath.basename(parts.path):
        findings.append(Finding("download-output", line,
                                f"output name {posixpath.basename(output)!r} does not match URL basename "
                                f"{posixpath.basename(parts.path)!r}"))


def _parse_curl(words: list, line: int, findings: list):
    outputs, urls, has_fail = [], [], False
    rest = words[1:]
    i = 0
    while i < len(rest):
        word = rest[i]
        if word in ("-o", "--output"):
            if i + 1 >= len(rest):
                findings.append(Finding("download-shape", line, "curl -o without a file"))
                return None
            outputs.append(rest[i + 1])
            i += 2
            continue
        if word.startswith("--output="):
            outputs.append(word.split("=", 1)[1])
        elif word in CURL_LONG:
            has_fail = has_fail or word == "--fail"
        elif re.fullmatch(r"-[A-Za-z]+", word) and set(word[1:]) <= CURL_SHORT:
            has_fail = has_fail or "f" in word
        elif word.startswith("-"):
            findings.append(Finding("download-shape", line, f"curl flag {word!r} is not allowed in a verified download"))
            return None
        else:
            urls.append(word)
        i += 1
    if len(outputs) != 1 or len(urls) != 1:
        findings.append(Finding("download-shape", line,
                                f"curl must have exactly one -o file and one URL: {' '.join(words)}"))
        return None
    if not has_fail:
        findings.append(Finding("download-shape", line, f"curl without -f/--fail: {' '.join(words)}"))
    return Download(outputs[0], urls[0])


def _parse_wget(words: list, line: int, findings: list):
    outputs, urls = [], []
    rest = words[1:]
    i = 0
    while i < len(rest):
        word = rest[i]
        if word in ("-O", "--output-document"):
            if i + 1 >= len(rest):
                findings.append(Finding("download-shape", line, "wget -O without a file"))
                return None
            outputs.append(rest[i + 1])
            i += 2
            continue
        if word.startswith("--output-document="):
            outputs.append(word.split("=", 1)[1])
        elif word in WGET_FLAGS:
            pass
        elif word.startswith("-"):
            findings.append(Finding("download-shape", line, f"wget flag {word!r} is not allowed in a verified download"))
            return None
        else:
            urls.append(word)
        i += 1
    if len(outputs) != 1 or len(urls) != 1 or outputs[0] == "-":
        findings.append(Finding("download-shape", line,
                                f"wget must have exactly one -O file and one URL: {' '.join(words)}"))
        return None
    return Download(outputs[0], urls[0])


def _check_set(words: list, line: int, findings: list) -> bool:
    errexit = False
    args = words[1:]
    i = 0
    while i < len(args):
        arg = args[i]
        if arg.startswith("+"):
            findings.append(Finding("errexit", line, f"`set {arg}` weakens the shell in a verifying RUN"))
        elif arg == "-o":
            if i + 1 >= len(args):
                findings.append(Finding("errexit", line, "`set -o` without an option"))
                break
            errexit = errexit or args[i + 1] == "errexit"
            i += 1
        elif re.fullmatch(r"-[a-z]+", arg):
            errexit = errexit or "e" in arg
        else:
            findings.append(Finding("errexit", line, f"unexpected `set` argument {arg!r}"))
        i += 1
    return errexit


def verify_run(body: str, line: int = 0, allowed_hosts=ALLOWED_HOSTS):
    """Check one download RUN body (text after `RUN`). Returns (VerifiedRun, findings)."""
    run, findings = VerifiedRun(line), []
    if body.lstrip().startswith("["):
        return run, [Finding("run-shape", line, "exec-form RUN with a download cannot be verified; use the shell form")]
    if "<<" in body:
        return run, [Finding("run-shape", line, "heredoc in a download RUN is not parsed; inline the commands")]
    if "$" in body or "`" in body:
        return run, [Finding("run-shape", line, "variable or command expansion in a download RUN (write literals)")]
    try:
        tokens = _tokens(body)
    except ValueError as exc:
        return run, [Finding("run-shape", line, f"download RUN is not parseable: {exc}")]
    commands, ops = _commands(tokens)
    for op in ops:
        if op not in ALLOWED_OPS:
            code = "neutralised" if op == "||" else "run-shape"
            findings.append(Finding(code, line, f"operator {op!r} is not allowed in a verifying RUN"))
    if findings:
        return run, findings
    if any(not words for words in commands):
        return run, [Finding("run-shape", line, "empty command in a download RUN")]
    for words in commands:
        if any(word.startswith("#") for word in words):
            return run, [Finding("run-shape", line, "comment inside a download RUN")]
    names = [words[0] for words in commands]
    for name in names:
        if name not in ALLOWED_COMMANDS:
            findings.append(Finding("run-command", line, f"command {name!r} is not allowed in a verifying RUN "
                                                         f"(allowed: {', '.join(sorted(ALLOWED_COMMANDS))})"))
    if findings:
        return run, findings

    if names[0] != "set" or not _check_set(commands[0], line, findings):
        findings.append(Finding("errexit", line, "a download RUN must start with `set -e` (or `-eu`, `-o errexit`)"))
    for words in commands[1:]:
        if words[0] == "set":
            _check_set(words, line, findings)

    # Locate the verification pipeline: printf ... | sha256sum -c -
    pipes = [i for i, op in enumerate(ops) if op == "|"]
    verify_index = None
    if len(pipes) != 1:
        findings.append(Finding("verify-shape", line,
                                "a download RUN needs exactly one `printf ... | sha256sum -c -` pipeline"))
    else:
        p = pipes[0]
        left, right = commands[p], commands[p + 1]
        before = ops[p - 1] if p > 0 else None
        after = ops[p + 1] if p + 1 < len(ops) else None
        if left[0] != "printf" or right[0] != "sha256sum":
            findings.append(Finding("verify-shape", line, "the only pipe must be `printf ... | sha256sum -c -`"))
        else:
            verify_index = p + 1
            if before not in (None, ";") or after not in (None, ";"):
                findings.append(Finding("neutralised", line,
                                        "the sha256sum pipeline must stand alone between `;` separators "
                                        "(`&&`/`||` around it would hide its exit status)"))
            sha_args = right[1:]
            if not ({"-c", "--check"} & set(sha_args)) or not set(sha_args) <= SHA_ARGS:
                findings.append(Finding("verify-shape", line,
                                        f"sha256sum must run as `sha256sum -c -` (got {' '.join(right)})"))
            if len(left) < 2 or left[1] != PRINTF_FORMAT:
                findings.append(Finding("verify-shape", line, "printf must use the format '%s\\n'"))
            else:
                for entry in left[2:]:
                    match = SHA_ENTRY.fullmatch(entry)
                    if not match:
                        findings.append(Finding("verify-entry", line,
                                                f"hash line is not '<64 lowercase hex>  <absolute path>': {entry!r}"))
                        continue
                    run.entries.append((match.group(1), match.group(2)))
    for name, words in zip(names, commands):
        if name in ("printf", "sha256sum") and verify_index is not None:
            if words is not commands[verify_index] and words is not commands[verify_index - 1]:
                findings.append(Finding("verify-shape", line, f"{name} outside the verification pipeline"))

    download_indexes = []
    for index, words in enumerate(commands):
        if words[0] not in DOWNLOADERS:
            continue
        download_indexes.append(index)
        parsed = (_parse_curl if words[0] == "curl" else _parse_wget)(words, line, findings)
        if parsed is not None:
            _check_url(parsed.url, parsed.output, line, allowed_hosts, findings)
            run.downloads.append(parsed)
    if not download_indexes:
        findings.append(Finding("run-shape", line, "RUN mentions curl/wget but has no parseable download command"))
    if verify_index is not None:
        if any(index > verify_index for index in download_indexes):
            findings.append(Finding("verify-order", line, "download after the sha256sum verification"))
        for words in commands[verify_index + 1:]:
            if words[0] not in POST_VERIFY_COMMANDS:
                findings.append(Finding("verify-order", line,
                                        f"{words[0]!r} after the verification may change verified files"))

    outputs = [d.output for d in run.downloads]
    for output in sorted({o for o in outputs if outputs.count(o) > 1}):
        findings.append(Finding("duplicate-download", line, f"{output} is downloaded more than once"))
    hashed = [path for _, path in run.entries]
    for path in sorted({p for p in hashed if hashed.count(p) > 1}):
        findings.append(Finding("duplicate-hash", line, f"duplicate SHA-256 entry for {path}"))
    for output in outputs:
        if output not in hashed:
            findings.append(Finding("missing-hash", line, f"download without a SHA-256 entry: {output}"))
    for path in hashed:
        if path not in outputs:
            findings.append(Finding("orphan-hash", line, f"SHA-256 entry without a download: {path}"))
    run.ok = not findings
    return run, findings


def _within(path: str, directory: str) -> bool:
    return path == directory or path.startswith(directory.rstrip("/") + "/")


def _copy_destination(args: str):
    """Return (sources, destination) of a COPY/ADD, or None when it cannot be read."""
    stripped = args.strip()
    if stripped.startswith("["):
        import json
        try:
            items = json.loads(stripped)
        except ValueError:
            return None
        if not isinstance(items, list) or len(items) < 2 or not all(isinstance(i, str) for i in items):
            return None
        return items[:-1], items[-1]
    try:
        words = shlex.split(stripped)
    except ValueError:
        return None
    words = [w for w in words if not w.startswith("--")]
    if len(words) < 2:
        return None
    return words[:-1], words[-1]


def _ancestors(directory: str) -> set:
    found, current = set(), directory
    while current not in ("/", ""):
        current = posixpath.dirname(current)
        found.add(current)
    return found


def check_dockerfile(text: str, allowed_hosts=ALLOWED_HOSTS) -> Report:
    """Analyse a whole Dockerfile. With no download RUN the report is empty."""
    report = Report()
    parsed = list(instructions(text))
    download_runs = [item for item in parsed if item[1] == "RUN" and DL_WORD.search(item[2])]
    if not download_runs:
        return report
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        if re.match(r"^\s*#\s*escape\s*=", line, re.I):
            report.findings.append(Finding("dockerfile-shape", number, "`# escape=` directive in a Dockerfile with "
                                                                       "verified downloads"))
        if not line.lstrip().startswith("#"):
            break
    for number, keyword, args in parsed:
        if keyword not in KNOWN:
            report.findings.append(Finding("dockerfile-shape", number, f"unparseable instruction: {keyword or args!r}"))
        if keyword == "SHELL":
            report.findings.append(Finding("dockerfile-shape", number,
                                           "SHELL changes how a verifying RUN executes; not allowed here"))
    last_from = max((number for number, keyword, _ in parsed if keyword == "FROM"), default=0)
    protected: set = set()
    first_verified = None
    for number, keyword, args in parsed:
        if keyword == "RUN" and DL_WORD.search(args):
            run, findings = verify_run(args, number, allowed_hosts)
            report.runs.append(run)
            report.findings.extend(findings)
            if number < last_from:
                report.findings.append(Finding("final-stage", number,
                                               "verified downloads must be in the final build stage"))
            if first_verified is not None and run.directories & protected:
                report.findings.append(Finding("after-verify", number,
                                               f"a second download RUN writes into {sorted(run.directories & protected)}"))
            protected |= run.directories
            if first_verified is None:
                first_verified = number
            continue
        if first_verified is None or not protected:
            continue
        ancestors = set().union(*(_ancestors(d) for d in protected))
        if keyword in ("COPY", "ADD"):
            parsed_copy = _copy_destination(args)
            if parsed_copy is None:
                report.findings.append(Finding("after-verify", number, f"{keyword} after the verification is not "
                                                                       f"parseable: {args}"))
                continue
            sources, dest = parsed_copy
            if keyword == "ADD" and any(REMOTE_SOURCE.match(s) for s in sources):
                report.findings.append(Finding("after-verify", number, f"ADD from a URL after verified downloads: {args}"))
            norm = posixpath.normpath(dest) if dest.startswith("/") else None
            if norm is None or "$" in dest or any(_within(norm, d) for d in protected) or norm in ancestors:
                report.findings.append(Finding("after-verify", number,
                                               f"{keyword} destination {dest!r} may write into verified "
                                               f"{sorted(protected)}"))
        elif keyword == "RUN":
            try:
                words = _tokens(args)
            except ValueError:
                words = args.split()
            for word in words:
                path = word.rstrip("/") or word
                rel_bases = {posixpath.basename(d) for d in protected}
                hit = (any(_within(path, d) for d in protected)
                       or (path in ancestors and path != "/")
                       or any(path == b or path.startswith(b + "/") or path in (f"./{b}",) for b in rel_bases))
                if hit:
                    report.findings.append(Finding("after-verify", number,
                                                   f"RUN after the verification touches {word!r} "
                                                   f"(verified {sorted(protected)})"))
                    break
        elif keyword == "WORKDIR":
            if any(_within(posixpath.normpath(args), d) for d in protected):
                report.findings.append(Finding("after-verify", number, f"WORKDIR into verified {args!r}"))
    return report


def sha256sum_check(entries, files_root=None):
    """Python re-implementation of `sha256sum -c` over (digest, path) entries; returns (ok, failures).

    files_root, when given, maps each absolute path under it (`/opt/flink/lib/x.jar` -> `<root>/opt/flink/lib/x.jar`).
    A missing or unreadable file fails, like GNU sha256sum without --ignore-missing."""
    import hashlib
    from pathlib import Path
    failures = []
    for digest, path in entries:
        target = Path(files_root, path.lstrip("/")) if files_root is not None else Path(path)
        try:
            actual = hashlib.sha256(target.read_bytes()).hexdigest()
        except OSError:
            failures.append(f"{path}: FAILED open or read")
            continue
        if actual != digest:
            failures.append(f"{path}: FAILED")
    return not failures and bool(entries), failures
