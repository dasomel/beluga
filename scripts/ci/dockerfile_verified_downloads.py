"""D-UPS-14 (#103): fail-closed structure of downloads verified inside a Dockerfile `RUN` (stdlib only, offline).

The Flink image (`images/flink/Dockerfile`) bakes connector jars with `curl -o <file> <url>` and checks them with
`printf '%s\\n' '<sha256>  <file>' ... | sha256sum -c -` in the same `RUN`. The image build enforces the hashes, but
only the path-filtered Flink Image workflow builds it. This module lets the always-on gate
(`check-upstream-artifacts.py`, `make validate`) and the release SBOM (`generate_sbom.py`) read that structure from
one parser and reject any shape in which a substituted file could survive the build.

Lines and instructions follow BuildKit's rules as far as this module enforces them: the file is decoded as strict
UTF-8 (a leading BOM is dropped, as BuildKit does), lines are split on `\n` only (one line-final `\r` is dropped, so
CRLF works), blank and comment lines are recognised after trimming Go's `unicode.IsSpace` set (as BuildKit does), a
trailing backslash (optionally followed by space/tab) continues the instruction, the next line is appended as is (no
separator), and comment lines and blank lines inside a continuation are skipped rather than ending it. Because Python
and BuildKit disagree on other line breaks and whitespace, every scanned Dockerfile must not contain a control
character other than tab, newline and a line-final `\r` (C0, DEL, C1), any other Go whitespace character (U+0085,
U+00A0, U+1680, U+2000-U+200A, U+2028, U+2029, U+202F, U+205F, U+3000) or a U+FEFF other than the leading BOM, and a
Dockerfile with a download `RUN` must be plain ASCII. Every scanned Dockerfile also rejects the `escape` and `check`
parser directives, a `syntax` directive other than `docker/dockerfile:1`, and a non-ASCII instruction keyword. Within
those rules the parsers agree; outside them the file is
rejected.

A download `RUN` is any `RUN` whose text mentions `curl`/`wget`, also after removing shell quotes and backslashes
(`c'u'rl`, `c\\url`). One form is exempt: a `RUN` that is only `apk add --no-cache name=version-rN ...` (exact
versions, no other flag, command or operator), because apk verifies signed packages (#777). Rules for each download `RUN`:

* fully parseable: only `;`, `&&` and the one verification pipe; no `||`, `&`, subshells, redirections,
  `$`/backtick expansion, comments, heredocs or exec form;
* it starts with `set` enabling errexit (`-e`, `-eu`, `-o errexit`) and never disables it (`+e`, `+o errexit`);
  `pipefail` is not required because `sha256sum` must be the last stage of the only pipeline;
* each download is `curl` (`-f` required; flags from `-fsSL`) or `wget` with exactly one output and one URL; the URL is
  `https`, from an allowed host (gate: `repo1.maven.org`), without userinfo, port, query, fragment or `..`, and the
  output is a normalized absolute path whose basename equals the URL basename;
* exactly one `printf '%s\\n' '<64 hex>  <path>' ... | sha256sum -c|--check [-]` pipeline, after every download,
  standing alone between `;` separators (so `&& x`, `|| true` or a later pipe stage cannot mask its status); no
  `--ignore-missing`; every download has exactly one hash line and every hash line names a download (no orphan, no
  duplicate, no output downloaded by two RUNs);
* only reviewed commands (`set`, `curl`, `wget`, `printf`, `sha256sum`, `mkdir`, `chown`, `chmod`); after the
  verification only `chown`, `chmod`, `mkdir`.

File-level allowlist (when the file has a download `RUN`): exactly one stage, whose `FROM` is a literal
`image@sha256:<64 hex>` (no variables); besides it only `ARG` (names in ALLOWED_ARGS, because build arguments become
environment variables of `RUN`, e.g. `PATH`), `LABEL`, `USER` and download `RUN`s. Any other instruction (`ENV`,
`COPY`, `ADD`, `WORKDIR`, another `RUN`, `ONBUILD`, `SHELL`, `HEALTHCHECK`, `VOLUME`, ...), a heredoc (`<<`) anywhere,
and a parser directive (`# syntax=`, `# escape=`, `# check=`) fail: the gate must be extended in a reviewed change.
For a file that also passes the line and character rules above, no instruction is left that could place a shim
before the download (a fake `sha256sum`, `PATH`, a `.curlrc`, a jar copied in first) or write into the verified
directory after it.

It is a static check of the Dockerfile text, not of the image: the bytes are checked by `sha256sum -c` when the
image is built, and a different image digest is not detected here. A downloader name assembled at run time
(`c${x}url`) or a download from another language is not recognised as a download `RUN`; in a file that has a
recognised download `RUN`, such a `RUN` still fails the allowlist.
"""
import json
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
INSTRUCTION = re.compile(r"^[ \t]*([A-Za-z]+)(?:[ \t]+(.*))?$", re.S)
# File-level allowlist for a Dockerfile with verified downloads; extend only in a reviewed change.
ALLOWED_INSTRUCTIONS = frozenset({"FROM", "ARG", "LABEL", "USER", "RUN"})
ALLOWED_ARGS = frozenset({"VCS_REF"})
PINNED_FROM = re.compile(r"^(?:--platform=[A-Za-z0-9_/.-]+\s+)?[A-Za-z0-9][A-Za-z0-9._/:-]*@sha256:[0-9a-f]{64}"
                         r"(?:\s+[Aa][Ss]\s+[A-Za-z][A-Za-z0-9_.-]*)?$")
DIRECTIVE = re.compile(r"^\s*#\s*(syntax|escape|check)\s*=", re.I)
# Leading parser-directive block (BuildKit: `# key=value`, key case-insensitive, blanks around `=` allowed).
DIRECTIVE_LINE = re.compile(r"^#[ \t]*([A-Za-z][A-Za-z0-9_-]*)[ \t]*=[ \t]*(.*?)[ \t]*$")
PINNED_APK_ADD = re.compile(r"apk add --no-cache(?:[ \t]+[a-z0-9][a-z0-9+.-]*=[0-9][A-Za-z0-9._]*-r[0-9]+)+")
ALLOWED_SYNTAX = "docker/dockerfile:1"
SLASH_DIRECTIVE = re.compile(r"^//[ \t]*[A-Za-z][A-Za-z0-9_-]*[ \t]*=")
CONTINUATION = re.compile(r"\\[ \t]*$")
DOCKERFILE_GLOBS = ("Dockerfile*", "dockerfile", "dockerfile.*", "*.Dockerfile", "*.dockerfile", "Containerfile*",
                    "containerfile", "containerfile.*", "*.Containerfile", "*.containerfile")  # last two: D-UPS-18
# Go's unicode.IsSpace, which BuildKit uses to trim lines when it decides whether a line is blank or a comment
# (isEmptyContinuationLine / isComment / trimLeadingWhitespace). The parser trims with the same set.
GO_SPACE = ("\t\n\x0b\x0c\r \x85\xa0\u1680" + "".join(chr(c) for c in range(0x2000, 0x200b))
            + "\u2028\u2029\u202f\u205f\u3000")
BLANKS = GO_SPACE
# Rejected in every scanned Dockerfile: Go whitespace other than space, tab, newline and a line-final CR (VT, FF and
# a mid-line CR are control characters and rejected anyway), and U+FEFF anywhere but a leading BOM.
REJECTED_CHARACTERS = frozenset(set(GO_SPACE) - {" ", "\t", "\n", "\r"}) | {"\ufeff"}


def is_dockerfile_name(name: str) -> bool:
    """Dockerfile discovery shared with the gate: Dockerfile*, dockerfile, dockerfile.*, *.Dockerfile, *.dockerfile,
    Containerfile*, containerfile, containerfile.*, *.Containerfile, *.containerfile (not *.dockerignore)."""
    if name.endswith(".dockerignore"):
        return False
    lower = name.lower()
    return (name.startswith("Dockerfile") or name.startswith("Containerfile")
            or lower in ("dockerfile", "containerfile") or lower.startswith(("dockerfile.", "containerfile."))
            or lower.endswith((".dockerfile", ".containerfile")))


def decode_dockerfile(data: bytes) -> str:
    """Strict UTF-8 (UnicodeDecodeError on invalid bytes); a leading BOM is dropped like BuildKit does."""
    text = data.decode("utf-8", errors="strict")
    return text[1:] if text.startswith("\ufeff") else text


def read_dockerfile(path) -> str:
    with open(path, "rb") as handle:
        return decode_dockerfile(handle.read())


def split_lines(text: str) -> list:
    """Split like BuildKit: on `\n` only, dropping one line-final `\r` (CRLF)."""
    if text.startswith("\ufeff"):
        text = text[1:]
    return [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]


def character_findings(text: str, ascii_only: bool) -> list:
    """First offending character per line: control characters other than tab (after split_lines removed newlines
    and a line-final CR), DEL, C1, any other Go unicode.IsSpace character (U+0085, U+00A0, U+1680, U+2000-U+200A,
    U+2028, U+2029, U+202F, U+205F, U+3000), U+FEFF (a leading BOM is removed first); with ascii_only also any
    non-ASCII character."""
    findings = []
    for number, line in enumerate(split_lines(text), 1):
        for column, char in enumerate(line, 1):
            code = ord(char)
            if char == "\t":
                continue
            if code < 0x20 or code == 0x7f or 0x80 <= code <= 0x9f or char in REJECTED_CHARACTERS:
                findings.append(Finding("character", number,
                                        f"control, whitespace or BOM character U+{code:04X} at column {column}: "
                                        f"BuildKit and Python split or trim lines differently on these"))
                break
            if ascii_only and code > 0x7e:
                findings.append(Finding("character", number,
                                        f"non-ASCII character U+{code:04X} at column {column} in a Dockerfile with "
                                        f"verified downloads (only ASCII is allowed there)"))
                break
    return findings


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


@dataclass
class Report:
    runs: list = field(default_factory=list)      # list[VerifiedRun]
    findings: list = field(default_factory=list)  # list[Finding]

    def hash_by_output(self) -> dict:
        return {path: digest for run in self.runs for digest, path in run.entries}


def instructions(text: str):
    """Yield (first line number, KEYWORD, arguments) joined like BuildKit: the first line's leading blanks are dropped,
    a trailing backslash (plus blanks) continues, continuation lines are appended unchanged with no separator, and
    comment lines and blank/whitespace-only lines inside a continuation are skipped (they do not end it)."""
    buffer, start = None, 0
    for number, line in enumerate(split_lines(text), 1):
        stripped = line.strip(BLANKS)
        if buffer is None:
            if not stripped or stripped.startswith("#"):
                continue
            start, part = number, line.lstrip(BLANKS)
        else:
            if not stripped or stripped.startswith("#"):
                continue
            part = line
        if CONTINUATION.search(part):
            buffer = (buffer or "") + CONTINUATION.sub("", part)
            continue
        yield _split(start, (buffer or "") + part)
        buffer = None
    if buffer is not None:
        yield _split(start, buffer)


def directive_findings(text: str) -> list:
    """Parser directives in the leading comment block of any scanned Dockerfile: `escape` (BuildKit would join lines on
    another character than this parser) and `check` fail, and `syntax` is allowed only as exactly
    `docker/dockerfile:1`. The scan continues over every leading comment and blank line (BuildKit stops earlier), which
    can only find more. BuildKit's syntax detection also reads `// syntax=<ref>` (optionally after a `#!` line) and a
    file that is a JSON object with a "syntax" key: a leading `//` directive line fails outright, and so does such a
    JSON file (any key spelled "syntax" in any case)."""
    findings = []
    try:
        document = json.loads(text)
    except ValueError:
        document = None
    if isinstance(document, dict) and any(str(key).lower() == "syntax" for key in document):
        findings.append(Finding("directive", 1, "a JSON Dockerfile with a \"syntax\" key selects a frontend; not allowed"))
    for number, line in enumerate(split_lines(text), 1):
        stripped = line.strip(GO_SPACE)
        if not stripped:
            continue
        if stripped.startswith("//"):
            if SLASH_DIRECTIVE.match(stripped):
                findings.append(Finding("directive", number, f"`//` parser directive is not allowed: {stripped!r}"))
            continue
        if not stripped.startswith("#"):
            break
        match = DIRECTIVE_LINE.match(stripped)
        if not match:
            continue
        key, value = match.group(1).lower(), match.group(2)
        if key in ("escape", "check"):
            findings.append(Finding("directive", number, f"`# {key}=` parser directive is not allowed: it changes how "
                                                         f"BuildKit reads the file compared with this gate"))
        elif key == "syntax" and value != ALLOWED_SYNTAX:
            findings.append(Finding("directive", number, f"`# syntax={value}` is not allowed: only "
                                                         f"`# syntax={ALLOWED_SYNTAX}` (a custom frontend parses the "
                                                         f"file its own way)"))
    return findings


def keyword_findings(text: str) -> list:
    """An instruction keyword must be ASCII letters: BuildKit lower-cases keywords with Go's strings.ToLower, which
    folds U+0130 to `i` and U+212A to `k`, so `ONBUİLD` or `WORKDİR` are real instructions to Docker."""
    findings = []
    for number, keyword, args in instructions(text):
        if keyword:
            continue
        token = args.split(None, 1)[0] if args.split() else args
        if not token.isascii():
            findings.append(Finding("keyword", number, f"instruction keyword {token!r} is not plain ASCII"))
    return findings


def common_findings(text: str) -> list:
    """Rules for every scanned Dockerfile (download files get the stricter ones in check_dockerfile)."""
    return character_findings(text, ascii_only=False) + directive_findings(text) + keyword_findings(text)


def _split(start: int, code: str):
    code = code.strip(BLANKS)
    match = INSTRUCTION.match(code)
    if not match:
        return start, "", code
    return start, match.group(1).upper(), (match.group(2) or "").strip(BLANKS)


def is_download_run(args: str) -> bool:
    """A RUN is a download RUN when curl/wget appears in its text, also after removing shell quoting and backslashes.

    Except a RUN that is nothing but `apk add --no-cache name=version-rN ...` (#777): apk verifies signed packages."""
    if PINNED_APK_ADD.fullmatch(args.strip()):
        return False
    return bool(DL_WORD.search(args) or DL_WORD.search(re.sub(r"[\"'\\]", "", args)))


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


def check_dockerfile(text: str, allowed_hosts=ALLOWED_HOSTS, file_allowlist: bool = True) -> Report:
    """Analyse a whole Dockerfile. With no download RUN the report is empty.

    file_allowlist=False (release SBOM) checks only the download RUNs; the gate always uses the file allowlist."""
    report = Report()
    parsed = list(instructions(text))
    if not any(keyword == "RUN" and is_download_run(args) for _, keyword, args in parsed):
        return report
    seen_outputs: dict = {}
    for number, keyword, args in parsed:
        if keyword == "RUN" and is_download_run(args):
            run, findings = verify_run(args, number, allowed_hosts)
            report.runs.append(run)
            report.findings.extend(findings)
            for download in run.downloads:
                if download.output in seen_outputs and seen_outputs[download.output] != number:
                    report.findings.append(Finding("duplicate-download", number,
                                                   f"{download.output} is already downloaded by the RUN at line "
                                                   f"{seen_outputs[download.output]}"))
                seen_outputs.setdefault(download.output, number)
    if not file_allowlist:
        return report

    report.findings.extend(character_findings(text, ascii_only=True))
    for number, line in enumerate(text.splitlines(), 1):
        if DIRECTIVE.match(line):
            report.findings.append(Finding("dockerfile-shape", number,
                                           "parser directive (`# syntax=`/`# escape=`/`# check=`) in a Dockerfile "
                                           "with verified downloads"))
        if "<<" in line and not line.lstrip().startswith("#"):
            report.findings.append(Finding("dockerfile-shape", number,
                                           "heredoc (`<<`) in a Dockerfile with verified downloads"))
    froms = [(number, args) for number, keyword, args in parsed if keyword == "FROM"]
    if len(froms) != 1:
        report.findings.append(Finding("not-allowed", froms[1][0] if len(froms) > 1 else 1,
                                       "a Dockerfile with verified downloads must have exactly one stage "
                                       "(one FROM, no multi-stage build)"))
    for number, args in froms:
        if not PINNED_FROM.match(args):
            report.findings.append(Finding("not-allowed", number,
                                           f"FROM must be a literal image@sha256:<64 hex> digest: {args!r}"))
    for number, keyword, args in parsed:
        if keyword not in ALLOWED_INSTRUCTIONS:
            report.findings.append(Finding("not-allowed", number,
                                           f"{keyword or args!r} is not allowed in a Dockerfile with verified "
                                           f"downloads (allowed: {', '.join(sorted(ALLOWED_INSTRUCTIONS))}); "
                                           f"extend the gate in a reviewed change"))
        elif keyword == "RUN" and not is_download_run(args):
            report.findings.append(Finding("not-allowed", number,
                                           "only verified-download RUNs are allowed in a Dockerfile with verified "
                                           "downloads; extend the gate in a reviewed change"))
        elif keyword == "ARG":
            try:
                words = shlex.split(args)
            except ValueError:
                words = [args]
            for word in words or [""]:
                name = word.split("=", 1)[0]
                if name not in ALLOWED_ARGS:
                    report.findings.append(Finding("not-allowed", number,
                                                   f"ARG {name!r} is not in {sorted(ALLOWED_ARGS)} (build arguments "
                                                   f"are environment variables of RUN); extend in a reviewed change"))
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
