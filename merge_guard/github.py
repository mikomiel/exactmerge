"""The GitHub adapter: the forge port over the GitHub REST API, through ``gh``.

The class moved here from ``engine.py`` unchanged, apart from its ``name``, the
check that the policy does not name another forge, and ``comment``. Its
requests, its refusal codes and its postconditions are the ones the engine had.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import selectors
import subprocess
import tempfile
import time
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import quote

from . import git_proof
from . import policy as mg
from .forge import (
    ApiError,
    MergeLanded,
    record_call,
    status_class,
    strip_line_end,
    template_path,
)

MAX_RESPONSE_BYTES = 4 * 1024 * 1024
MAX_SHARED_ORDINARY_SECONDS = 30.0
MAX_SHARED_ORDINARY_BLOB_RESPONSE_BYTES = git_proof.MAX_SHARED_ORDINARY_BLOB_BYTES * 4 // 3 + 65536
_MAX_STDERR_BYTES = 64 * 1024
#: One page only. A longer list is refused rather than followed: every page is
#: another transport timeout, and cleanup must leave the job time to report a merge.
MAX_CLOSING_PAGES = 1
MAX_PAGES = 10
#: Reviews per GraphQL page. With MAX_PAGES this reads as many reviews as the
#: REST list can return (``pages``), so a pull request that the REST read
#: accepts is not refused by the edit-state read for its size alone.
REVIEW_EDIT_PAGE_SIZE = 100
#: The three fields that the engine reads from the pull list. ``gh`` drops the
#: rest, descriptions included, so the size of a page does not depend on what
#: authors write. A field that cannot be read becomes null, so that the engine
#: still sees the entry. An answer that is not a list stays as it is and is refused.
PULL_LIST_FIELDS = ('if type == "array" then map({number: (try .number catch null), '
                    "head: {sha: (try .head.sha catch null), "
                    "repo: {full_name: (try .head.repo.full_name catch null)}}}) else . end")
#: What ``gh --include`` writes before the answer.
HEADERS = re.compile(r"HTTP/\S+ (\d{3})\b.*?\n\n", re.DOTALL)
#: GitHub writes the second one when it moves a pull request itself, because its
#: base branch was merged and deleted. There is then no ``base_ref_changed``.
BASE_CHANGE_EVENTS = frozenset({"base_ref_changed", "automatic_base_change_succeeded"})
BOT_CREATOR = ("github-actions[bot]", "Bot")


def _database_id(value: Any) -> int | None:
    """A review's id as GraphQL gives it, or None when it is not one.

    ``fullDatabaseId`` is a ``BigInt``, which GraphQL serialises as a decimal
    string; an integer is read the same way. Anything else, and a string that is
    not the canonical decimal form of a positive number, is not an id.
    """
    if type(value) is int:
        return value if value >= 1 else None
    if (isinstance(value, str) and value.isascii() and value.isdigit()
            and len(value) <= 18 and value[0] != "0"):
        return int(value)
    return None


def _run_bounded(command: list[str], *, timeout: float,
                 max_bytes: int) -> subprocess.CompletedProcess[str]:
    """Stream stdout/stderr via selectors, killing the child past ``max_bytes`` or ``timeout``."""
    if timeout <= 0:
        raise subprocess.TimeoutExpired(command, 0)
    deadline = time.monotonic() + timeout
    out, err = bytearray(), bytearray()
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        assert proc.stdout is not None and proc.stderr is not None
        with selectors.DefaultSelector() as sel:
            sel.register(proc.stdout, selectors.EVENT_READ, ("out", max_bytes + 1))
            sel.register(proc.stderr, selectors.EVENT_READ, ("err", _MAX_STDERR_BYTES))
            try:
                while sel.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    for key, _ in sel.select(remaining):
                        stream, limit = key.data
                        chunk = os.read(key.fd, 65536 if stream == "err"
                                        else min(65536, max(1, limit - len(out))))
                        if not chunk:
                            sel.unregister(key.fileobj)
                            continue
                        if stream == "out":
                            out.extend(chunk)
                            if len(out) > max_bytes:
                                proc.kill()
                                proc.wait(timeout=5)
                                return subprocess.CompletedProcess(
                                    command, 0, out.decode("utf-8", "surrogateescape"),
                                    err.decode("utf-8", "surrogateescape"))
                        elif len(err) < limit:
                            err.extend(chunk[:limit - len(err)])
                rc = proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except BaseException:
                proc.kill()
                proc.wait(timeout=5)
                raise
    return subprocess.CompletedProcess(
        command, rc, out.decode("utf-8", "surrogateescape"),
        err.decode("utf-8", "surrogateescape"))


def _gh(command: list[str], body: Any = None, timeout: float = 30,
        max_bytes: int | None = None) -> subprocess.CompletedProcess[str]:
    """Run ``gh``. Bytes that are not UTF-8 stay in the text, and ``_read`` refuses them."""
    if max_bytes is not None and body is None:
        return _run_bounded(command, timeout=timeout, max_bytes=max_bytes)
    return subprocess.run(
        command, input=json.dumps(body) if body is not None else None, encoding="utf-8",
        errors="surrogateescape", capture_output=True, timeout=timeout, check=False)


def _too_large(text: str) -> bool:
    return len(text.encode(errors="surrogateescape")) > MAX_RESPONSE_BYTES


def _read(text: str) -> Any:
    """The JSON of an answer, or a ValueError or a RecursionError.

    ValueError covers bytes that are not UTF-8, a decode error and an integer
    longer than Python's digit limit; RecursionError a body nested past the
    recursion limit.
    """
    text.encode()
    return json.loads(text)


def _failed(code: str, cause: subprocess.CompletedProcess[str] | Exception,
            headers: re.Match[str] | None = None) -> ApiError:
    """The refusal for a ``gh`` call that failed, with what is known about the failure."""
    if isinstance(cause, Exception):
        timeout = isinstance(cause, subprocess.TimeoutExpired)
        return ApiError(code, error_class="timeout" if timeout else "no_status")
    if cause.returncode == 0:
        return ApiError(code, error_class="too_large")
    # gh ends its error line with the status, when GitHub answered at all. The
    # line is only the status when the body held no message that gh could read.
    stderr = cause.stderr or ""
    status = (re.search(r"\(HTTP (\d{3})\)$", stderr, re.MULTILINE)
              or re.search(r"^gh: HTTP (\d{3})$", stderr, re.MULTILINE))
    if status is None and headers is not None and headers[1] >= "400":
        # With a filter, gh ends on a body that is not JSON before it names the status.
        status = headers
    return ApiError(code, int(status[1]) if status else None, "no_status")


class GitHub:
    name = "github"

    def __init__(self, policy: mg.Policy, apply: bool = False) -> None:
        # A policy written before the forge key existed names no forge; one
        # that names another forge must never be read through this adapter.
        if policy.forge not in (None, "github"):
            raise mg.Unusable("policy_forge_conflict")
        self.policy = policy
        self.apply = apply

    def request(self, path: str, method: str = "GET", body: Any = None,
                jq: str | None = None, timeout: float | None = None,
                max_bytes: int | None = None) -> Any:
        return self.call(f"repos/{self.policy.repository}/{path}", method, body, jq,
                         timeout=timeout, max_bytes=max_bytes)

    def call(self, path: str, method: str = "GET", body: Any = None,
             jq: str | None = None, timeout: float | None = None,
             max_bytes: int | None = None) -> Any:
        """One request to a path that is not inside the repository's own.

        With ``jq``, ``gh`` applies that filter before the answer is captured.
        """
        if method != "GET" and not self.apply:
            raise ApiError("write_disabled")
        command = ["gh", "api", "--hostname", "github.com", "--method", method, path]
        if body is not None:
            command += ["--input", "-"]
        if jq is not None:
            command += ["--include", "--jq", jq]
        started, endpoint = time.perf_counter(), template_path(path)
        try:
            if timeout is None and max_bytes is None:
                result = _gh(command, body)
            else:
                result = _gh(command, body, timeout=30 if timeout is None else timeout,
                             max_bytes=max_bytes)
        except (OSError, subprocess.TimeoutExpired) as exc:
            status = "timeout" if isinstance(exc, subprocess.TimeoutExpired) else "error"
            record_call("forge", method, endpoint, status, (time.perf_counter() - started) * 1000.0)
            raise _failed("github_transport_unavailable", exc) from exc
        headers = HEADERS.match(result.stdout) if jq is not None else None
        limit = MAX_RESPONSE_BYTES if max_bytes is None else min(MAX_RESPONSE_BYTES, max_bytes)
        if result.returncode != 0 or len(result.stdout.encode(errors="surrogateescape")) > limit:
            error = _failed("github_api_failed", result, headers)
            record_call("forge", method, endpoint, status_class(error.status), (time.perf_counter() - started) * 1000.0)
            raise error
        record_call("forge", method, endpoint, status_class(int(headers[1])) if headers else "2xx", (time.perf_counter() - started) * 1000.0)
        try:
            return _read(result.stdout[headers.end() if headers else 0:])
        except (ValueError, RecursionError) as exc:
            raise ApiError("github_response_unreadable") from exc

    def _each_page(self, path: str, **options: str) -> Iterator[list[Any]]:
        """The pages of a list in order. A list longer than MAX_PAGES ends in a refusal."""
        for page in range(1, MAX_PAGES + 1):
            chunk = self.request(
                f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}", **options)
            if not isinstance(chunk, list):
                raise ApiError("github_page_unreadable")
            yield chunk
            if len(chunk) < 100:
                return
        raise ApiError("github_pagination_exhausted")

    def pages(self, path: str, **options: str) -> list[Any]:
        return [item for chunk in self._each_page(path, **options) for item in chunk]

    def pulls(self) -> list[dict[str, Any]]:
        """The number, the head and the head repository of each open pull request into the base branch.

        A list of more than one page is read twice, and it is refused when the two
        reads differ.
        """
        path = f"pulls?state=open&base={quote(self.policy.base_branch, safe='')}"
        listing = self.pages(path, jq=PULL_LIST_FIELDS)
        # An entry that leaves between two pages moves the others up.
        if len(listing) >= 100 and self.pages(path, jq=PULL_LIST_FIELDS) != listing:
            raise ApiError("github_pull_listing_changed")
        return listing

    def pull(self, number: int) -> dict[str, Any]:
        if type(number) is not int or number < 1:
            raise ApiError("pull_number_unusable")
        return self.request(f"pulls/{number}")

    def reviews(self, number: int) -> list[dict[str, Any]]:
        return self.pages(f"pulls/{number}/reviews")

    def base_changed_at(self, number: int) -> str | None:
        return mg.newest_base_change(self.pages(f"issues/{number}/events"), "event",
                                     BASE_CHANGE_EVENTS)

    def _git_token(self) -> str | None:
        token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
        if token is None:
            started, status = time.perf_counter(), "error"
            try:
                completed = _gh(["gh", "auth", "token", "--hostname", "github.com"])
                status = "ok" if completed.returncode == 0 else "error"
            except subprocess.TimeoutExpired:
                status = "timeout"
                raise
            finally:
                record_call("forge", "AUTH", "auth/token", status, (time.perf_counter() - started) * 1000.0)
            if completed.returncode != 0:
                return None
            token = completed.stdout.rstrip("\r\n")
        else:
            token = strip_line_end(token)
        if not token or any(ch in token for ch in ("\r", "\n", "\0")):
            return None
        return token

    def _hydrate_shared_ordinary_blobs(self, repo: Path, env: Mapping[str, str],
                                       blob_oids: Sequence[str], deadline: float) -> bool:
        if len(blob_oids) > git_proof.MAX_SHARED_ORDINARY_BLOBS:
            return False
        total = 0
        max_b64 = ((git_proof.MAX_SHARED_ORDINARY_BLOB_BYTES + 2) // 3) * 4
        for oid in blob_oids:
            if not mg.valid_sha(oid) or (remaining := deadline - time.monotonic()) <= 0:
                return False
            try:
                data = self.request(f"git/blobs/{oid}", timeout=min(30.0, remaining),
                                    max_bytes=MAX_SHARED_ORDINARY_BLOB_RESPONSE_BYTES)
            except ApiError:
                return False
            if (not isinstance(data, dict) or data.get("sha") != oid
                    or data.get("encoding") != "base64"):
                return False
            size, encoded = data.get("size"), data.get("content")
            if (type(size) is not int or size < 0 or size > git_proof.MAX_SHARED_ORDINARY_BLOB_BYTES
                    or total + size > git_proof.MAX_SHARED_ORDINARY_TOTAL_BYTES
                    or not isinstance(encoded, str) or len(encoded) > MAX_RESPONSE_BYTES):
                return False
            compact = encoded.replace("\n", "").replace("\r", "")
            if len(compact) > max_b64:
                return False
            try:
                content = base64.b64decode(compact, validate=True)
            except (binascii.Error, ValueError):
                return False
            if len(content) != size or (remaining := deadline - time.monotonic()) <= 0:
                return False
            total += size
            stored = git_proof.run_git(
                ["-C", str(repo), "-c", f"core.hooksPath={os.devnull}",
                 "hash-object", "-w", "--stdin"],
                env=env, input=content, timeout=remaining,
            )
            if (stored.returncode != 0
                    or stored.stdout.decode("ascii", "replace").removesuffix("\n") != oid):
                return False
        return True

    def prove_clean_refresh(self, reviewed_base: str, reviewed_head: str,
                            base: str, head: str) -> bool:
        """Prove a clean base-branch merge using a temporary blobless bare repository.

        Fails closed returning False on invalid SHAs, missing or invalid auth,
        any git error, timeout, or unexpected exception.
        """
        if not all(mg.valid_sha(sha) for sha in (reviewed_base, reviewed_head, base, head)):
            return False
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.policy.repository):
            return False
        try:
            token = self._git_token()
            if token is None:
                return False
            inherited = {
                key: value
                for key, value in os.environ.items()
                if (not key.startswith("GIT_") or key in git_proof.TRANSPORT_GIT_VARIABLES)
                and key not in ("GH_TOKEN", "GITHUB_TOKEN")
            }
            init_env = {
                **inherited,
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_TERMINAL_PROMPT": "0",
            }
            refspecs = (f"+{base}:refs/refresh/base", f"+{head}:refs/refresh/head")
            url = f"https://github.com/{self.policy.repository}.git"
            with tempfile.TemporaryDirectory(prefix="merge-guard-proof-") as tmpdir:
                root = Path(tmpdir)
                repo = root / "repo.git"
                init = git_proof.run_git(
                    ["-c", f"core.hooksPath={os.devnull}",
                     "init", "--bare", "--object-format=sha1", str(repo)],
                    env=init_env,
                )
                if init.returncode != 0:
                    return False
                askpass = root / "askpass.sh"
                askpass.write_text(
                    "#!/bin/sh\n"
                    'case "$1" in\n'
                    "  *Username*) printf '%s\\n' 'x-access-token' ;;\n"
                    '  *Password*) printf \'%s\\n\' "$MERGE_GUARD_GIT_TOKEN" ;;\n'
                    "  *) exit 1 ;;\n"
                    "esac\n",
                    encoding="utf-8",
                )
                askpass.chmod(0o700)
                fetch_env = {
                    **init_env,
                    "GIT_ALLOW_PROTOCOL": "https",
                    "GIT_ASKPASS": str(askpass),
                    "MERGE_GUARD_GIT_TOKEN": token,
                }
                fetch_prefix = ["-C", str(repo), "-c", "http.followRedirects=false",
                                "-c", f"core.hooksPath={os.devnull}", "-c", "fetch.fsckObjects=true",
                                "fetch"]
                fetch_tail = ["--no-tags", "--no-write-fetch-head", "--no-auto-maintenance",
                              url, *refspecs]
                fetch = git_proof.run_git([*fetch_prefix, "--filter=blob:none", *fetch_tail],
                                          env=fetch_env)
                if fetch.returncode != 0:
                    return False
                proof_args = {"reviewed_base": reviewed_base, "reviewed_head": reviewed_head,
                              "base": base, "head": head}
                if git_proof.is_clean_refresh(repo, **proof_args):
                    return True
                if not self.policy.allow_clean_refresh_shared_ordinary:
                    return False
                deadline = time.monotonic() + MAX_SHARED_ORDINARY_SECONDS
                is_ordinary = lambda path: mg.ordinary(path, self.policy)
                blob_oids = git_proof.shared_ordinary_blob_oids(
                    repo, **proof_args, is_ordinary=is_ordinary, deadline=deadline)
                if (blob_oids is None
                        or not self._hydrate_shared_ordinary_blobs(
                            repo, init_env, blob_oids, deadline)):
                    return False
                return git_proof.is_clean_refresh(
                    repo, **proof_args, allow_shared_ordinary=True,
                    is_ordinary=is_ordinary, deadline=deadline)
        except Exception:  # noqa: BLE001 - fail closed on any git proof error
            return False

    def check_runs(self, sha: str) -> list[dict[str, Any]]:
        if not mg.valid_sha(sha):
            raise ApiError("invalid_head")
        latest: list[dict[str, Any]] = []
        total: int | None = None
        for page in range(1, MAX_PAGES + 1):
            data = self.request(
                f"commits/{sha}/check-runs?filter=latest&per_page=100&page={page}")
            if not isinstance(data, dict) or not isinstance(data.get("check_runs"), list):
                raise ApiError("github_check_runs_unreadable")
            page_total = data.get("total_count")
            if type(page_total) is not int or page_total < 0:
                raise ApiError("github_check_runs_total_unusable")
            if total is None:
                total = page_total
            elif page_total != total:
                raise ApiError("github_check_runs_total_changed")
            latest.extend(data["check_runs"])
            if len(data["check_runs"]) < 100:
                break
        if total is None or len(latest) != total:
            raise ApiError("github_check_runs_incomplete")
        self._name_workflows(sha, latest)
        return latest

    def _name_workflows(self, sha: str, runs: list[Any]) -> None:
        """Add ``workflow_id`` to the Actions runs where the policy needs it.

        A check run names its suite but not its workflow. The workflow matters
        only when runs of one name are in more than one suite and one of them is
        not a success, so any other head costs no extra read. A workflow that
        cannot be read stays absent: the policy then lets no run of another
        suite replace that run, so a failed read can refuse but never admit.
        """
        actions: list[tuple[dict[str, Any], int]] = []
        suites: dict[str, set[int]] = {}
        unsettled: set[str] = set()
        for run in runs:
            try:
                run.pop("workflow_id", None)  # Only the read below may name a workflow.
                name, app, suite = run["name"], run["app"]["id"], run["check_suite"]["id"]
            except (AttributeError, KeyError, TypeError):
                continue  # The policy judges a record without these fields.
            if app != mg.ACTIONS_APP_ID or type(name) is not str or type(suite) is not int:
                continue
            actions.append((run, suite))
            suites.setdefault(name, set()).add(suite)
            if run.get("conclusion") != "success":
                unsettled.add(name)
        if not any(len(suites[name]) > 1 for name in unsettled):
            return
        workflows: dict[int, int] = {}
        try:
            for page in range(1, MAX_PAGES + 1):
                chunk = self.request(
                    f"actions/runs?head_sha={sha}&per_page=100&page={page}")["workflow_runs"]
                workflows.update((item["check_suite_id"], item["workflow_id"]) for item in chunk)
                if len(chunk) < 100:
                    break
        except (ApiError, KeyError, TypeError):
            pass
        for run, suite in actions:
            if suite in workflows:
                run["workflow_id"] = workflows[suite]

    def statuses(self, sha: str) -> list[dict[str, Any]]:
        return self.pages(f"commits/{sha}/statuses")

    def compare(self, base: str, head: str) -> dict[str, Any]:
        return self.request(f"compare/{base}...{head}")

    def commit_time(self, sha: str) -> str:
        """The committer date the commit itself carries, read from that commit.

        The date is part of the commit and cannot move, unlike a review's
        ``commit_id``, which the forge may reassign after the fact.
        """
        if not mg.valid_sha(sha):
            raise ApiError("invalid_head")
        data = self.request(f"commits/{sha}")
        if not isinstance(data, dict) or data.get("sha") != sha:
            raise ApiError("commit_time_unusable")
        commit = data.get("commit")
        committer = commit.get("committer") if isinstance(commit, dict) else None
        date = committer.get("date") if isinstance(committer, dict) else None
        if not isinstance(date, str) or not date:
            raise ApiError("commit_time_unusable")
        return date

    def branch_head(self, branch: str) -> str:
        answer = self.request(f"git/ref/heads/{quote(branch)}")
        target = answer.get("object") if isinstance(answer, dict) else None
        sha = target.get("sha") if isinstance(target, dict) else None
        if not mg.valid_sha(sha):
            raise ApiError("invalid_head")
        return sha

    def _gate_status(self, sha: str) -> dict[str, Any] | None:
        """The newest status of the gate's own context, or None when none was found.

        GitHub lists the newest status first, so the first page that holds one
        is enough. None also covers a head with more statuses than MAX_PAGES
        holds: ``publish`` then writes, and never takes that for unchanged.
        """
        try:
            for chunk in self._each_page(f"commits/{sha}/statuses"):
                if any(not isinstance(status, dict) or type(status.get("id")) is not int
                       or not isinstance(status.get("context"), str) or not status["context"]
                       for status in chunk):
                    raise ApiError("github_status_unusable")
                own = [status for status in chunk if status["context"] == self.policy.gate_context]
                if own:
                    return max(own, key=lambda status: status["id"])
        except ApiError as exc:
            if str(exc) != "github_pagination_exhausted":
                raise
        return None

    def publish(self, sha: str, state: str, description: str) -> None:
        """Publish unless the newest gate status already says exactly this.

        Only this workflow's own bot identity counts as unchanged; a status
        written by anything else is replaced rather than trusted.
        """
        current = self._gate_status(sha)
        if current is not None:
            creator = current.get("creator") if isinstance(current.get("creator"), dict) else {}
            if (current.get("state") == state and current.get("description") == description[:140]
                    and (creator.get("login"), creator.get("type")) == BOT_CREATOR):
                return
        self.request(f"statuses/{sha}", "POST", {
            "state": state, "context": self.policy.gate_context, "description": description[:140],
        })

    def update_branch(self, number: int, expected_head: str) -> None:
        """Request an asynchronous base-branch update for ``expected_head``.

        ``PUT pulls/{number}/update-branch`` is asynchronous: ``202 Accepted``
        with a non-empty JSON ``message`` confirms scheduling only, not
        completion. GitHub's REST API documents ``202`` rather than ``204``,
        and empty or malformed bodies fail closed.
        """
        if (not self.apply or type(number) is not int or number < 1
                or not mg.valid_sha(expected_head)):
            raise ApiError("advance_write_refused")
        try:
            result = self.request(f"pulls/{number}/update-branch", "PUT",
                                  {"expected_head_sha": expected_head})
        except ApiError as exc:
            if str(exc) == "github_api_failed" and exc.status in (403, 409, 422):
                raise ApiError("advance_update_refused", exc.status, exc.error_class) from exc
            raise
        if (not isinstance(result, dict) or not isinstance(result.get("message"), str)
                or not result["message"]):
            raise ApiError("advance_update_unproven")

    def merge(self, number: int, sha: str, title: str, message: str) -> None:
        method = self.policy.merge_method
        if (not self.apply or type(number) is not int or not mg.valid_sha(sha)
                or method not in mg.MERGE_METHODS):
            raise ApiError("merge_write_refused")
        result = self.request(f"pulls/{number}/merge", "PUT",
                              {"sha": sha, "merge_method": method,
                               # An empty message is sent too: GitHub writes its own
                               # text for one that is left out.
                               "commit_title": title, "commit_message": message})
        if (not isinstance(result, dict) or result.get("merged") is not True
                or not mg.valid_sha(result.get("sha"))):
            raise ApiError("merge_not_confirmed")
        try:
            after = self.pull(number)
        except ApiError as exc:
            raise MergeLanded(str(exc), exc.status, exc.error_class) from exc
        if not isinstance(after, dict):
            raise MergeLanded("merge_postcondition_unproven")
        now, into = after.get("head"), after.get("base")
        if (after.get("merged") is not True or after.get("state") != "closed"
                or not isinstance(now, dict) or now.get("sha") != sha
                or not isinstance(into, dict) or into.get("ref") != self.policy.base_branch
                or after.get("merge_commit_sha") != result["sha"]):
            raise ApiError("merge_postcondition_unproven")

    def comment(self, number: int, body: str) -> None:
        if (not self.apply or type(number) is not int or number < 1
                or not isinstance(body, str) or not body):
            raise ApiError("comment_write_refused")
        created = self.request(f"issues/{number}/comments", "POST", {"body": body})
        if not isinstance(created, dict) or type(created.get("id")) is not int:
            raise ApiError("comment_not_confirmed")

    def close_issue(self, number: int) -> None:
        """Close one issue.

        GitHub closes a pull request's linked issues itself once the merging
        identity holds ``issues: write``; this is the engine's repeat of that
        close for anything GitHub left open.
        """
        if not self.apply or type(number) is not int or number < 1:
            raise ApiError("issue_close_refused")
        closed = self.request(f"issues/{number}", "PATCH", {"state": "closed"})
        if not isinstance(closed, dict) or closed.get("state") != "closed":
            raise ApiError("issue_close_unproven")

    def closing_issues(self, number: int) -> list[int]:
        """GitHub's own answer to "which issues does this pull request close?".

        ``closingIssuesReferences`` is parsed by GitHub itself, so a reference
        hidden in code, an HTML comment or a link title is GitHub's problem, and
        its list is authoritative. GitHub also skips its own auto-close when the
        merging identity lacks ``issues: write``, which is why the engine repeats
        the close from this list instead of guessing from the body.

        The list is paginated and bounded: a pull request that names more
        references than the bound allows is refused as an incomplete read rather
        than closed from a partial list.
        """
        if type(number) is not int or number < 1:
            raise ApiError("pull_number_unusable")
        owner, _, name = self.policy.repository.partition("/")
        if not owner or not name:
            raise ApiError("repository_unusable")
        numbers: list[int] = []
        cursor: str | None = None
        for _ in range(MAX_CLOSING_PAGES):
            references = self._closing_page(owner, name, number, cursor)
            nodes = references.get("nodes")
            if not isinstance(nodes, list):
                raise ApiError("closing_issues_unusable")
            for node in nodes:
                value = node.get("number") if isinstance(node, dict) else None
                repository = node.get("repository") if isinstance(node, dict) else None
                owner_name = repository.get("nameWithOwner") if isinstance(repository, dict) else None
                if type(value) is not int or value < 1 or not isinstance(owner_name, str) or not owner_name:
                    raise ApiError("closing_issues_unusable")
                if owner_name != self.policy.repository:
                    # Another repository's issue: its number means nothing here, and
                    # closing this repository's issue of the same number would be a lie.
                    continue
                numbers.append(value)
            info = references.get("pageInfo")
            more = info.get("hasNextPage") if isinstance(info, dict) else None
            if more is False:
                return numbers
            next_cursor = info.get("endCursor") if isinstance(info, dict) else None
            if more is not True or not isinstance(next_cursor, str) or not next_cursor:
                raise ApiError("closing_issues_unusable")
            cursor = next_cursor
        raise ApiError("closing_issues_incomplete")

    @staticmethod
    def _graphql(query: str, owner: str, name: str, number: int, cursor: str | None,
                 *, unreadable: str, unusable: str) -> dict[str, Any]:
        """Run one pull-request GraphQL query and return its error-free JSON object."""
        command = ["gh", "api", "graphql", "--hostname", "github.com",
                   "-f", f"query={query}", "-f", f"owner={owner}", "-f", f"name={name}",
                   "-F", f"number={number}"]
        if cursor is not None:
            command += ["-f", f"after={cursor}"]
        started = time.perf_counter()

        def _rec(st: str) -> None:
            record_call("forge", "GRAPHQL", "graphql", st, (time.perf_counter() - started) * 1000.0)

        try:
            completed = _gh(command)
        except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
            _rec("timeout" if isinstance(exc, subprocess.TimeoutExpired) else "error")
            # ValueError: the cursor of an answer cannot be an argument.
            raise _failed(unreadable, exc) from exc
        if completed.returncode != 0 or _too_large(completed.stdout):
            _rec("error")
            raise _failed(unreadable, completed)
        try:
            payload = _read(completed.stdout)
        except (ValueError, RecursionError) as exc:
            _rec("error")
            raise ApiError(unreadable) from exc
        if not isinstance(payload, dict) or payload.get("errors"):
            _rec("error")
            # An answer that carries errors is partial at best: never read it.
            raise ApiError(unusable)
        _rec("ok")
        return payload

    def _closing_page(self, owner: str, name: str, number: int,
                      cursor: str | None) -> dict[str, Any]:
        """One page of ``closingIssuesReferences``, as GitHub answers it."""
        query = ("query($owner:String!,$name:String!,$number:Int!,$after:String){"
                 "repository(owner:$owner,name:$name){pullRequest(number:$number){"
                 "closingIssuesReferences(first:50,after:$after){"
                 "pageInfo{hasNextPage endCursor}"
                 "nodes{number repository{nameWithOwner}}}}}}")
        payload = self._graphql(query, owner, name, number, cursor,
                                unreadable="closing_issues_unreadable",
                                unusable="closing_issues_unusable")
        data = payload.get("data")
        repository = data.get("repository") if isinstance(data, dict) else None
        pull = repository.get("pullRequest") if isinstance(repository, dict) else None
        references = pull.get("closingIssuesReferences") if isinstance(pull, dict) else None
        if not isinstance(references, dict):
            # A missing structure is a broken read, not "this merge closes nothing".
            raise ApiError("closing_issues_unusable")
        return references

    def review_edit_state(self, number: int) -> dict[int, dict[str, Any]]:
        """The body and the edit state of every review, read together, by review id.

        REST gives a review no edit time, and anyone with write access can edit
        a review, so the gate reads each review's raw Markdown ``body`` and its
        ``lastEditedAt`` from one node of one GraphQL answer: no edit can fall
        between two reads. ``lastEditedAt`` is null only for a review that was
        never edited. The gate reads that field and never ``userContentEdits``,
        which also holds the original content once a review has been edited.

        The reviews are paginated, with the same bound as the REST read. Every
        failure is one refusal, ``review_edit_state_unusable``: a read that
        failed, timed out or was too large, an answer of another shape, a review
        named twice, and a list that does not end within the bound. The caller
        joins the answer to the REST reviews by id, and a missing record is
        never read as an unedited review.
        """
        if type(number) is not int or number < 1:
            raise ApiError("pull_number_unusable")
        owner, _, name = self.policy.repository.partition("/")
        if not owner or not name:
            raise ApiError("repository_unusable")
        states: dict[int, dict[str, Any]] = {}
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            reviews = self._review_edit_page(owner, name, number, cursor)
            nodes = reviews.get("nodes")
            if not isinstance(nodes, list):
                raise ApiError("review_edit_state_unusable")
            for node in nodes:
                identity, record = self._edit_record(node)
                if identity in states:
                    raise ApiError("review_edit_state_unusable")
                states[identity] = record
            info = reviews.get("pageInfo")
            more = info.get("hasNextPage") if isinstance(info, dict) else None
            if more is False:
                return states
            next_cursor = info.get("endCursor") if isinstance(info, dict) else None
            if more is not True or not isinstance(next_cursor, str) or not next_cursor:
                raise ApiError("review_edit_state_unusable")
            cursor = next_cursor
        raise ApiError("review_edit_state_unusable")

    @staticmethod
    def _edit_record(node: Any) -> tuple[int, dict[str, Any]]:
        """One review node as ``(id, {"body", "last_edited_at"})``, or a refusal.

        A node without ``lastEditedAt`` is refused rather than read as unedited:
        the query always asks for the field, so a response without it is not the
        answer that was asked for.
        """
        identity = _database_id(node.get("fullDatabaseId")) if isinstance(node, dict) else None
        if identity is None or "lastEditedAt" not in node or not isinstance(node.get("body"), str):
            raise ApiError("review_edit_state_unusable")
        edited = node["lastEditedAt"]
        if edited is not None and (not isinstance(edited, str) or not edited):
            raise ApiError("review_edit_state_unusable")
        return identity, {"body": node["body"], "last_edited_at": edited}

    def _review_edit_page(self, owner: str, name: str, number: int,
                          cursor: str | None) -> dict[str, Any]:
        """One page of the pull request's reviews, as GitHub answers it."""
        query = ("query($owner:String!,$name:String!,$number:Int!,$after:String){"
                 "repository(owner:$owner,name:$name){pullRequest(number:$number){"
                 "reviews(first:" + str(REVIEW_EDIT_PAGE_SIZE) + ",after:$after){"
                 "pageInfo{hasNextPage endCursor}"
                 "nodes{fullDatabaseId body lastEditedAt}}}}}")
        payload = self._graphql(query, owner, name, number, cursor,
                                unreadable="review_edit_state_unusable",
                                unusable="review_edit_state_unusable")
        data = payload.get("data")
        repository = data.get("repository") if isinstance(data, dict) else None
        pull = repository.get("pullRequest") if isinstance(repository, dict) else None
        reviews = pull.get("reviews") if isinstance(pull, dict) else None
        if not isinstance(reviews, dict):
            raise ApiError("review_edit_state_unusable")
        return reviews
