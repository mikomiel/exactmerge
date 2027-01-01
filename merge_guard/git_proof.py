"""What the commits of a clone prove about a pull request.

These functions read a clone and answer. They read no forge, write nothing and move no
ref. ``docs/git-proof.md`` says what each answer means.

Only ``is_clean_refresh`` is used by the gate, behind ``[review] allow_clean_refresh = true``.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from .forge import record_call, template_path
from .policy import valid_sha

GIT_TIMEOUT_SECONDS = 60
MAX_CLEAN_REFRESH_MERGES = 64
MAX_SHARED_ORDINARY_BLOBS = 64
MAX_SHARED_ORDINARY_BLOB_BYTES = 1024 * 1024
MAX_SHARED_ORDINARY_TOTAL_BYTES = 4 * 1024 * 1024
#: The only GIT_* variables of the caller that a fetch keeps. Without them git can fail behind
#: a proxy with authentication or with a private certificate authority.
TRANSPORT_GIT_VARIABLES = frozenset({"GIT_HTTP_PROXY_AUTHMETHOD", "GIT_SSL_CAINFO",
                                     "GIT_SSL_CAPATH"})
_REGULAR_MODES = frozenset({"100644", "100755"})
_IDENTITY = {f"GIT_{role}_{field}": value for role in ("AUTHOR", "COMMITTER")
             for field, value in (("NAME", "merge-guard"), ("EMAIL", "refresh@example.invalid"))}
#: For each git call that reads commits or trees. A replace ref or a graft of the clone would
#: change the history that git shows. A partial clone would fetch a missing object.
_REAL_HISTORY = {"GIT_NO_REPLACE_OBJECTS": "1", "GIT_GRAFT_FILE": os.devnull,
                 "GIT_NO_LAZY_FETCH": "1"}
_GIT_OPTS_WITH_VALUE = frozenset({
    "-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--config-env", "--attr-source"})


def _git_subcommand(args: Sequence[str]) -> str:
    """Return the sanitized git subcommand from ``args``, skipping global options."""
    skip = False
    for arg in args:
        if skip or arg in _GIT_OPTS_WITH_VALUE:
            skip = not skip
        elif arg == "--":
            break
        elif not arg.startswith("-"):
            return template_path(arg)
    return ""


def _remaining(deadline: float | None) -> float | None:
    if deadline is None:
        return None
    left = deadline - time.monotonic()
    if left <= 0:
        raise subprocess.TimeoutExpired(["git"], 0)
    return min(GIT_TIMEOUT_SECONDS, left)


def run_git(args: Sequence[str], *, env: Mapping[str, str],
            input: bytes | None = None,
            timeout: float | None = None) -> subprocess.CompletedProcess[bytes]:
    """Run ``git`` with *args* and record the call under any active I/O recorder."""
    sub, started, status = _git_subcommand(args), time.perf_counter(), "error"
    try:
        if timeout is not None and timeout <= 0:
            raise subprocess.TimeoutExpired(["git", *args], 0)
        limit = GIT_TIMEOUT_SECONDS if timeout is None else min(GIT_TIMEOUT_SECONDS, timeout)
        done = subprocess.run(["git", *args], input=input, capture_output=True,
                              timeout=limit, check=False, env=env)
        status = "ok" if done.returncode == 0 else "error"
        return done
    except subprocess.TimeoutExpired:
        status = "timeout"
        raise
    finally:
        record_call("git", sub, sub, status, (time.perf_counter() - started) * 1000.0)


def git(repository: Path, *args: str, stdin: bytes | None = None,
        timeout: float | None = None, **settings: str) -> tuple[int, bytes]:
    """Run git. A GIT_* variable of the caller could name another repository."""
    inherited = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    done = run_git(("-C", str(repository), *args), env={**inherited, **settings},
                   input=stdin, timeout=timeout)
    return done.returncode, done.stdout


def _contains(clone: Path, newer: str, older: str) -> bool:
    return git(clone, "merge-base", "--is-ancestor", older, newer, **_REAL_HISTORY)[0] == 0


def _is_whole(clone: Path) -> bool:
    """Whether the clone is not shallow. A shallow clone hides parents of commits."""
    return git(clone, "rev-parse", "--is-shallow-repository") == (0, b"false\n")


def _changes(clone: Path, base: str, head: str) -> bytes:
    """Each changed path with its modes and blobs on both sides, or nothing.

    A rename is two entries, so both names count. The bytes stay bytes: two paths that
    are no valid text must not become the same text. Git quotes a line end in a path.
    """
    status, output = git(clone, "diff-tree", "-r", "--raw", "--no-abbrev",
                         "--ignore-submodules=none", base, head, **_REAL_HISTORY)
    return output if status == 0 else b""


def _parents(path: str) -> set[str]:
    parts = path.split("/")
    return {"/".join(parts[:end]) for end in range(1, len(parts))}


def _diff_paths(clone: Path, left: str, right: str) -> set[str] | None:
    """Changed paths (both sides of renames/copies), or None on error or invalid path."""
    status, output = git(clone, "diff-tree", "-r", "--raw", "-z", "--no-abbrev",
                         "--ignore-submodules=none", "--no-renames", left, right,
                         **_REAL_HISTORY)
    if status != 0 or (output and not output.endswith(b"\0")):
        return None
    parts = output[:-1].split(b"\0") if output else []
    paths: set[str] = set()
    index = 0
    while index < len(parts):
        header = parts[index].split(b" ")
        if len(header) != 5 or not header[0].startswith(b":"):
            return None
        try:
            code = header[4].decode("ascii", "strict")
            count = 2 if code and code[0] in ("R", "C") else 1
            if not code or code[0] not in "AMDTRC" or index + count >= len(parts):
                return None
            decoded = [raw.decode("utf-8", "strict") for raw in parts[index + 1:index + 1 + count]]
        except UnicodeDecodeError:
            return None
        if any(not path or {"", ".", ".."} & set(path.split("/")) for path in decoded):
            return None
        paths.update(decoded)
        index += 1 + count
    return paths


def _tree_entries(clone: Path, commit: str, paths: Sequence[str],
                  deadline: float | None = None) -> dict[str, tuple[str, str, str]] | None:
    entries: dict[str, tuple[str, str, str]] = {}
    for start in range(0, len(paths), 200):
        status, output = git(clone, "ls-tree", "-z", commit, "--", *paths[start:start + 200],
                             timeout=_remaining(deadline), **_REAL_HISTORY, GIT_LITERAL_PATHSPECS="1")
        if status != 0 or (output and not output.endswith(b"\0")):
            return None
        for entry in (output[:-1].split(b"\0") if output else ()):
            meta, sep, raw_path = entry.partition(b"\t")
            fields = meta.split(b" ")
            if not sep or len(fields) != 3:
                return None
            try:
                path = raw_path.decode("utf-8", "strict")
                mode, kind, oid = (f.decode("ascii", "strict") for f in fields)
            except UnicodeDecodeError:
                return None
            if not valid_sha(oid):
                return None
            entries[path] = (mode, kind, oid)
    return entries


def _overlap_paths(clone: Path, *, reviewed_base: str, reviewed_head: str,
                   base: str, head: str, is_ordinary: Callable[[str], bool],
                   deadline: float | None = None) -> list[str] | None:
    pr_paths = _diff_paths(clone, reviewed_base, reviewed_head)
    base_paths = _diff_paths(clone, reviewed_base, base)
    if pr_paths is None or base_paths is None:
        return None
    pr_parents = set().union(*map(_parents, pr_paths)) if pr_paths else set()
    base_parents = set().union(*map(_parents, base_paths)) if base_paths else set()
    overlap = sorted((pr_paths & (base_paths | base_parents)) | (base_paths & (pr_paths | pr_parents)))
    if not overlap or not all(is_ordinary(path) is True for path in overlap):
        return None
    per_commit = [_tree_entries(clone, c, overlap, deadline)
                  for c in (reviewed_base, reviewed_head, base, head)]
    if any(entries is None for entries in per_commit):
        return None
    for path in overlap:
        found = {(entries.get(path) or (None, None, None))[:2]
                 for entries in per_commit if entries is not None}
        if len(found) != 1 or not all(mode in _REGULAR_MODES and kind == "blob" for mode, kind in found):
            return None
    return overlap


def _structural_chain(clone: Path, *, reviewed_base: str, reviewed_head: str,
                      base: str, head: str) -> tuple[list[tuple[str, str, str]], bytes] | None:
    if not all(map(valid_sha, (reviewed_base, reviewed_head, base, head))):
        return None
    # With an older common ancestor, a change that the base branch made and took back
    # could return without a new review.
    if (not _is_whole(clone)
            or git(clone, "merge-base", "--all", reviewed_head, base,
                   **_REAL_HISTORY) != (0, f"{reviewed_base}\n".encode())):
        return None
    chain = _merge_chain(clone, reviewed_head, base, head)
    if chain is None:
        return None
    reviewed = _changes(clone, reviewed_base, reviewed_head)
    return None if reviewed == b"" else (chain, reviewed)


def can_check_shared_ordinary(clone: Path, *, reviewed_base: str, reviewed_head: str,
                              base: str, head: str,
                              is_ordinary: Callable[[str], bool],
                              deadline: float | None = None) -> bool:
    """Tree-only precheck for the shared-ordinary slow path (safe on blobless clones)."""
    try:
        return (_structural_chain(clone, reviewed_base=reviewed_base,
                                  reviewed_head=reviewed_head, base=base, head=head) is not None
                and _overlap_paths(clone, reviewed_base=reviewed_base,
                                   reviewed_head=reviewed_head, base=base, head=head,
                                   is_ordinary=is_ordinary, deadline=deadline) is not None)
    except (OSError, subprocess.TimeoutExpired):
        return False


def shared_ordinary_blob_oids(clone: Path, *, reviewed_base: str, reviewed_head: str,
                              base: str, head: str, is_ordinary: Callable[[str], bool],
                              deadline: float | None = None) -> tuple[str, ...] | None:
    """Missing blob OIDs needed for shared-ordinary ``merge-tree``, or None if disallowed."""
    try:
        found = _structural_chain(clone, reviewed_base=reviewed_base,
                                  reviewed_head=reviewed_head, base=base, head=head)
        if found is None:
            return None
        chain, _ = found
        overlap = _overlap_paths(clone, reviewed_base=reviewed_base,
                                 reviewed_head=reviewed_head, base=base, head=head,
                                 is_ordinary=is_ordinary, deadline=deadline)
        if overlap is None:
            return None
        commits = {reviewed_base, reviewed_head, base, head, *(x for link in chain for x in link)}
        for _, p1, p2 in chain:
            st, out = git(clone, "merge-base", "--all", p1, p2,
                          timeout=_remaining(deadline), **_REAL_HISTORY)
            bases = out.decode("ascii", "replace").split()
            if st != 0 or not bases or not all(map(valid_sha, bases)):
                return None
            commits.update(bases)
        if len(commits) > MAX_CLEAN_REFRESH_MERGES * 4 + 4:
            return None
        attr_paths = {".gitattributes", *(f"{d}/.gitattributes" for p in overlap for d in _parents(p))}
        needed_paths = sorted(set(overlap) | attr_paths)
        oids: set[str] = set()
        for commit in sorted(commits):
            entries = _tree_entries(clone, commit, needed_paths, deadline)
            if entries is None:
                return None
            for mode, kind, oid in entries.values():
                if mode not in _REGULAR_MODES or kind != "blob":
                    return None
                oids.add(oid)
                if len(oids) > MAX_SHARED_ORDINARY_BLOBS:
                    return None
        if not oids:
            return ()
        sorted_oids = sorted(oids)
        st, out = git(clone, "cat-file", "--batch-check",
                      stdin=("\n".join(sorted_oids) + "\n").encode(),
                      timeout=_remaining(deadline), **_REAL_HISTORY)
        lines = out.decode("ascii", "replace").splitlines()
        if st != 0 or len(lines) != len(sorted_oids):
            return None
        missing: list[str] = []
        present_bytes = 0
        for oid, line in zip(sorted_oids, lines):
            if line == f"{oid} missing":
                missing.append(oid)
            else:
                fields = line.split(" ")
                if (len(fields) != 3 or fields[0] != oid or fields[1] != "blob"
                        or not fields[2].isdigit()):
                    return None
                size = int(fields[2])
                present_bytes += size
                if size > MAX_SHARED_ORDINARY_BLOB_BYTES or present_bytes > MAX_SHARED_ORDINARY_TOTAL_BYTES:
                    return None
        return tuple(missing)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _merge_tree_equals(scratch: Path, settings: Mapping[str, str], *, attr_source: str,
                       left: str, right: str, expected_commit: str,
                       merge_base: str | None = None,
                       deadline: float | None = None) -> bool:
    st, raw = git(scratch, "rev-parse", "--verify", f"{expected_commit}^{{tree}}",
                  timeout=_remaining(deadline), **settings)
    expected = raw.decode("ascii", "replace").removesuffix("\n")
    if st != 0 or not valid_sha(expected):
        return False
    mb = (f"--merge-base={merge_base}",) if merge_base is not None else ()
    st, raw = git(scratch, f"--attr-source={attr_source}", "merge-tree", "--write-tree",
                  *mb, left, right, timeout=_remaining(deadline), **settings)
    return st == 0 and raw.decode("ascii", "replace").removesuffix("\n") == expected


def _verify_merge_trees(clone: Path, *, chain: Sequence[tuple[str, str, str]],
                        reviewed_base: str, reviewed_head: str, base: str, head: str,
                        deadline: float | None = None) -> bool:
    st, out = git(clone, "rev-parse", "--path-format=absolute",
                  "--is-shallow-repository", "--git-path", "objects",
                  timeout=_remaining(deadline), **_REAL_HISTORY)
    shallow, _, objects = out.decode("utf-8", "replace").removesuffix("\n").partition("\n")
    if st != 0 or shallow != "false" or not objects or "\n" in objects:
        return False
    with tempfile.TemporaryDirectory(prefix="merge-guard-refresh-") as tmpdir:
        scratch = Path(tmpdir)
        settings = {**_REAL_HISTORY, **_IDENTITY, "HOME": str(scratch),
                    "XDG_CONFIG_HOME": str(scratch), "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_ATTR_NOSYSTEM": "1",
                    "GIT_TERMINAL_PROMPT": "0"}
        if git(scratch, "-c", f"core.hooksPath={os.devnull}", "init", "--quiet",
               "--bare", "--object-format=sha1", "--template=",
               timeout=_remaining(deadline), **settings)[0] != 0:
            return False
        alternates = scratch / "objects/info/alternates"
        alternates.parent.mkdir(parents=True, exist_ok=True)
        alternates.write_text(f"{objects}\n", encoding="utf-8")
        return (all(_merge_tree_equals(scratch, settings, attr_source=p1, left=p1,
                                       right=p2, expected_commit=c, deadline=deadline)
                    for c, p1, p2 in chain)
                and _merge_tree_equals(scratch, settings, attr_source=base, left=base,
                                       right=reviewed_head, merge_base=reviewed_base,
                                       expected_commit=head, deadline=deadline))


def is_clean_refresh(clone: Path, *, reviewed_base: str, reviewed_head: str,
                     base: str, head: str,
                     allow_shared_ordinary: bool = False,
                     is_ordinary: Callable[[str], bool] | None = None,
                     deadline: float | None = None) -> bool:
    """Whether ``head`` only merges the base branch into the reviewed commit.

    False also when git cannot tell. A wrong False costs one more review, and a wrong True
    merges a change that nobody read.
    """
    try:
        found = _structural_chain(clone, reviewed_base=reviewed_base,
                                  reviewed_head=reviewed_head, base=base, head=head)
        if found is None:
            return False
        chain, reviewed = found
        if _changes(clone, base, head) == reviewed:
            return True
        if not allow_shared_ordinary or is_ordinary is None:
            return False
        if _overlap_paths(clone, reviewed_base=reviewed_base, reviewed_head=reviewed_head,
                          base=base, head=head, is_ordinary=is_ordinary, deadline=deadline) is None:
            return False
        return _verify_merge_trees(clone, chain=chain, reviewed_base=reviewed_base,
                                   reviewed_head=reviewed_head, base=base, head=head,
                                   deadline=deadline)
    except (OSError, subprocess.TimeoutExpired):
        return False


def _merge_chain(clone: Path, reviewed_head: str, base: str,
                 head: str) -> list[tuple[str, str, str]] | None:
    """Ordered first-parent merge links from ``head`` to ``reviewed_head``, or None."""
    if not _contains(clone, head, base):
        return None
    status, output = git(clone, "rev-list", "--parents",
                         f"--max-count={MAX_CLEAN_REFRESH_MERGES + 1}",
                         head, f"^{reviewed_head}", f"^{base}", **_REAL_HISTORY)
    rows = [line.split() for line in output.decode("ascii", "replace").splitlines()]
    if (status != 0 or not rows or len(rows) > MAX_CLEAN_REFRESH_MERGES
            or any(len(row) != 3 or not all(map(valid_sha, row)) for row in rows)):
        return None
    # A first parent leads to another of these merges and in the end to the reviewed head.
    line_of_the_review = {reviewed_head, *(row[0] for row in rows)}
    if any(first not in line_of_the_review for _, first, _ in rows):
        return None
    # A merged commit that the base branch does not contain is printed here.
    status, output = git(clone, "rev-list", "--max-count=1", *(second for *_, second in rows),
                         f"^{base}", **_REAL_HISTORY)
    if status != 0 or output != b"":
        return None
    by_commit = {commit: (first, second) for commit, first, second in rows}
    chain: list[tuple[str, str, str]] = []
    current = head
    while current != reviewed_head:
        parents = by_commit.get(current)
        if parents is None or len(chain) >= len(rows):
            return None
        first, second = parents
        chain.append((current, first, second))
        current = first
    return chain if len(chain) == len(rows) else None


def _only_merges_base(clone: Path, reviewed_head: str, base: str, head: str) -> bool:
    """Each added commit merges a commit of the base branch into the line of the review."""
    return _merge_chain(clone, reviewed_head, base, head) is not None


def run_base_proof(clone: Path, *, recorded_base: str, run_base: str, main_tip: str) -> str:
    """Whether a CI run used a state of the base branch from the recorded base to the tip.

    ``proven``, ``refused``, or ``unknown`` when the clone cannot prove it: it does not have
    the tip, or it is shallow.
    """
    if not (valid_sha(recorded_base) and valid_sha(main_tip)):
        return "unknown"
    try:
        if (not _is_whole(clone)
                or git(clone, "cat-file", "-e", f"{main_tip}^{{commit}}", **_REAL_HISTORY)[0]):
            return "unknown"
        # A commit from inside a merged branch was never the state of the base branch.
        status, output = git(clone, "rev-list", "--first-parent", main_tip, f"^{recorded_base}",
                             **_REAL_HISTORY)
        states = [recorded_base, *output.decode("ascii", "replace").split()]
        within = (status == 0 and run_base in states
                  and _contains(clone, run_base, recorded_base)
                  and _contains(clone, main_tip, recorded_base))
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    return "proven" if within else "refused"
