"""The one listing of contracts/ that every scanner reads (#91).

Files that Git ignores do not count; every other file does, tracked or not. No symlink is allowed, ignored or
not, neither in the working tree nor in a compared base revision. Errors are ValueError."""

import os
import subprocess
from pathlib import Path

TOP = "contracts"
SYMLINK = "symlink not allowed under contracts/"


def _git(root, *args):
    # These variables (set inside Git hooks, for example) would point Git at another repository or index.
    env = {k: v for k, v in os.environ.items() if k not in {"GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"}}
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False, env=env)


def _ignored(root):
    # Only a tree that is itself a checkout has ignore rules: a plain directory inside some other repository
    # must not inherit that repository's rules, so there nothing is hidden.
    if not (root / ".git").exists():
        return set()
    listing = _git(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", TOP)
    if listing.returncode:
        raise ValueError(f"{root}: cannot list Git-ignored files under {TOP}/: "
                         f"{listing.stderr.decode('utf-8', 'replace').strip()}")
    return {os.fsdecode(name) for name in listing.stdout.split(b"\0") if name}


def files(root):
    """Repo-relative POSIX paths of every non-directory under contracts/ that Git does not ignore."""
    root = Path(root)
    top = root / TOP
    if top.is_symlink():
        raise ValueError(f"{TOP}: {SYMLINK}")

    def unreadable(exc):
        raise ValueError(f"{TOP}: cannot list {exc.filename}: {exc}") from exc

    if not top.exists():
        return set()
    found = set()
    for directory, dirs, names in os.walk(top, onerror=unreadable):  # never follows a symlinked directory
        for name in sorted(dirs + names):
            path = Path(directory) / name
            rel = path.relative_to(root).as_posix()
            if path.is_symlink():
                raise ValueError(f"{rel}: {SYMLINK}")
            if name in names:
                found.add(rel)
    return found - _ignored(root)


def only_ignored(root, directory, kept):
    """Whether directory holds files and Git ignores every one of them (an empty directory is not)."""
    prefix = directory.relative_to(root).as_posix() + "/"
    return (not any(rel.startswith(prefix) for rel in kept)
            and any(names for _, _, names in os.walk(directory)))


def base_files(root, ref):
    """Paths under contracts/ at a base revision; a symlink (mode 120000) there is rejected."""
    listing = _git(root, "ls-tree", "-r", "-z", ref, "--", TOP)
    if listing.returncode:
        raise ValueError(f"base {ref}: cannot list {TOP}: {listing.stderr.decode('utf-8', 'replace').strip()}")
    paths = []
    for record in filter(None, listing.stdout.split(b"\0")):
        meta, _, name = record.partition(b"\t")
        path = name.decode("utf-8", "surrogateescape")
        if meta.startswith(b"120000 "):
            raise ValueError(f"base {ref}: {path if path.isprintable() else repr(path)}: {SYMLINK}")
        paths.append(path)
    return paths
