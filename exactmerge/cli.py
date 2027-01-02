"""The ExactMerge command line: the consumer contract.

``docs/cli.md`` documents the modes, the JSON envelope, the exit codes and the
policy schema; ``tests/test_contract.py`` pins them. Changing any of them is a
breaking change, not a cleanup.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tomllib
from pathlib import Path
from typing import Any

from . import __version__, reasons
from . import policy as mg
from .doctor import run_doctor
from .engine import (
    ApiError,
    MergeRunFailed,
    run_advance,
    run_batch,
    run_explain,
    run_merge,
    run_review,
    trusted_context,
    trusted_context_problem,
)
from .forgejo import Forgejo
from .github import GitHub

MODES = ("status", "review", "merge", "advance", "batch", "explain", "doctor")
#: The modes that never write, and how each one refuses ``--apply``.
READ_ONLY = {"status": "status_is_read_only", "batch": "batch_is_read_only",
             "explain": "explain_is_read_only", "doctor": "doctor_is_read_only"}

#: The run completed. It does NOT mean the verdict was positive: the verdict is
#: in the JSON ``result`` and in the forge status. Never gate on this code.
EXIT_OK = 0
#: An operation failed after the inputs were accepted (API, postcondition).
EXIT_OPERATIONAL = 1
#: The inputs are unusable, or a write was attempted outside a trusted context.
EXIT_UNUSABLE = 2


HELP_DESCRIPTION = (
    "Check whether a pull request may merge under a repository policy.\n"
    "ExactMerge binds review and CI evidence to the exact head commit, and can\n"
    "publish the gate status, merge one eligible pull request, or update a behind\n"
    "branch. Only review, merge and advance can write, and only with --apply."
)

MODES_HELP = (
    "modes:\n"
    "  status   compute review verdicts (read-only)\n"
    "  review   compute review verdicts; publishes the gate status with --apply\n"
    "  merge    decide open pull requests; merges at most one with --apply\n"
    "  advance  check approved behind pull requests on GitHub; updates one with --apply\n"
    "  batch    preview which open pull requests could land together (read-only)\n"
    "  explain  list every blocker for one pull request with --pr (read-only)\n"
    "  doctor   check GitHub repository settings against the policy (read-only)"
)


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="exactmerge",
        description=HELP_DESCRIPTION,
        epilog=MODES_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    result.add_argument("mode", choices=MODES,
                        help="operation to run; see modes below")
    result.add_argument("--policy", default=".github/exactmerge.toml",
                        help="TOML policy file (default: %(default)s; see docs/cli.md)")
    result.add_argument("--forge", choices=mg.FORGES,
                        help="the forge, when the policy file does not name it")
    result.add_argument("--apply", action="store_true",
                        help="publish, merge or update; trusted default-branch workflow only")
    result.add_argument("--json", action="store_true",
                        help="machine output; already the default, accepted explicitly")
    result.add_argument("--pr", type=int, metavar="N",
                        help="explain: the number of the pull request")
    result.add_argument("--text", action="store_true",
                        help="explain, doctor: a short text for a person instead of JSON")
    result.add_argument("--version", action="version",
                        version=f"exactmerge {__version__}")
    return result


def read_policy(path: str) -> mg.Policy:
    data = tomllib.loads(Path(path).read_text(encoding="utf-8-sig"))
    return mg.load_policy(data)


def _texts(item: dict[str, Any]) -> list[str]:
    texts = (("Cause", item["cause"]), ("Next", item["next_action"]))
    return [f"   {label}: {text}" for label, text in texts if text]


def _needs(items: list[dict[str, Any]]) -> str:
    seen = dict.fromkeys(
        part.strip()
        for item in items
        if item["needs"]
        for part in item["needs"].split(",")
        if part.strip()
    )
    return ", ".join(seen)


def checkup(result: dict[str, Any]) -> str:
    """The result of ``doctor`` for a person."""
    passed = [item["check"] for item in result["checks"] if item["state"] == "ok"]
    counts = f"Problems: {result['problems']}. Not checked: {result['not_checked']}."
    lines = [f"{counts} OK: {', '.join(passed) or 'none'}."]
    unread: dict[tuple[str, tuple[str, ...]], list[dict[str, Any]]] = {}
    for item in result["checks"]:
        if item["state"] == "problem":
            names = ", ".join(map(_printable, item["names"]))
            lines += ["", f"Problem in {item['check']}: {item['code']} ({names})"]
            lines += _texts(item)
        elif item["state"] == "not_checked":
            about = ((f"HTTP {item['http_status']}",) if "http_status" in item
                     else tuple(map(_printable, item.get("names") or ())))
            unread.setdefault((item["code"], about), []).append(item)
    for (code, about), items in unread.items():
        checks = ", ".join(item["check"] for item in items)
        lines += ["", f"Not checked, {checks}: {code}" + (f" ({', '.join(about)})" if about else "")]
        needs = _needs(items)
        lines += [f"   Token needs: {needs}"] if needs else []
        lines += _texts(items[0])
    return "\n".join(lines)


def _printable(name: str) -> str:
    """A name from a workflow of the pull request, with no character that acts on a terminal."""
    return "".join(char if char.isprintable() else ascii(char)[1:-1] for char in name)


def _encodable(text: str, stream: Any) -> str:
    """Escape characters that *stream*'s encoding cannot represent."""
    encoding = getattr(stream, "encoding", None)
    if not encoding:
        return text
    try:
        text.encode(encoding)
    except LookupError:
        return text
    except UnicodeEncodeError:
        return text.encode(encoding, errors="backslashreplace").decode(encoding)
    return text


def explanation(result: dict[str, Any], error: str | None) -> str:
    """The result of ``explain`` for a person."""
    head = f" at {result['head'][:12]}" if result["head"] else ""
    verdict = "would merge it" if result["eligible"] else "would not merge it"
    lines = [f"Pull request {result['number']}{head}: the gate {verdict}."]
    for count, item in enumerate(result["blockers"], 1):
        state = item.get("mergeability") or item.get("state")
        state = f" ({state})" if state else ""
        lines += ["", f"{count}. {item['code']}{state}"]
        if "checks" in item:
            lines.append(f"   Checks: {', '.join(map(_printable, item['checks']))}")
        lines += _texts(item)
    if error:
        lines += ["", f"A read failed ({error}), so there can be more blockers."]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    known = parser()
    args = known.parse_args(argv)

    def envelope(result: Any, **extra: Any) -> str:
        if args.text:
            text = (checkup(result) if args.mode == "doctor"
                    else explanation(result, extra.get("error")))
            return _encodable(text, sys.stdout)
        return json.dumps({"mode": args.mode, "apply": args.apply, "result": result, **extra},
                          sort_keys=True)

    def refuse(error: object, code: int = EXIT_UNUSABLE, *, prefix: str = "exactmerge_refused: ",
               result: Any = None, reason: str | None = None, **detail: Any) -> int:
        """Print the refusal for a program and for a person. Text needs a result.

        ``reason`` is the code to look up when ``error`` holds the text of the system.
        """
        texts = reasons.describe([{"code": reason or str(error).partition(":")[0]}])[0]
        del texts["code"]
        if result is not None or not args.text:
            print(envelope(result, error=str(error), **texts, **detail))
        print(f"{prefix}{error}", file=sys.stderr)
        if detail:
            print("exactmerge_detail:", *(f"{name}={value}" for name, value
                                           in detail.items()), file=sys.stderr)
        if texts["next_action"]:
            print(f"exactmerge_next: {texts['next_action']}", file=sys.stderr)
        return code

    if args.apply and args.mode in READ_ONLY:
        return refuse(READ_ONLY[args.mode])
    if args.mode == "explain":
        if args.pr is None or args.pr < 1:
            known.error("explain needs --pr with the number of a pull request")
    else:
        if args.pr is not None:
            known.error("--pr belongs to explain")
        if args.text and args.mode != "doctor":
            known.error("--text belongs to explain and doctor")
    try:
        policy = read_policy(args.policy)
    except UnicodeDecodeError:
        return refuse("policy_not_utf8", policy=args.policy)
    except OSError as exc:
        return refuse(exc, reason="policy_file_unreadable", policy=args.policy)
    except tomllib.TOMLDecodeError as exc:
        return refuse(exc, reason="policy_not_toml", policy=args.policy)
    except mg.Unusable as exc:
        return refuse(exc)
    try:
        policy = mg.require_forge(policy, args.forge)
    except mg.Unusable as exc:
        return refuse(exc)
    # The trusted context is a GitHub workflow context. A Forgejo write needs a
    # trust argument of its own, which this release does not define, so no
    # context makes one: that is its own code, not the trusted-context refusal.
    if args.apply and policy.forge == "forgejo":
        return refuse("forgejo_write_unsupported")
    if args.mode == "doctor" and policy.forge != "github":
        return refuse("doctor_forge_unsupported")
    if args.apply and not trusted_context(policy, args.mode):
        return refuse("write_refused_outside_trusted_workflow", prefix="",
                      check=trusted_context_problem(policy, args.mode))
    try:
        api = (GitHub(policy, apply=args.apply) if policy.forge == "github"
               else Forgejo.from_environment(policy, apply=args.apply))
    except mg.Unusable as exc:
        return refuse(exc)
    try:
        if args.mode == "review":
            result = run_review(api, policy, args.apply, os.environ.get("EVENT_HEAD"))
        elif args.mode == "merge":
            result = run_merge(api, policy, args.apply)
        elif args.mode == "advance":
            result = run_advance(api, policy, args.apply)
        elif args.mode == "batch":
            result = run_batch(api, policy)
        elif args.mode == "explain":
            result = run_explain(api, policy, args.pr)
        elif args.mode == "doctor":
            result = run_doctor(api, policy)
        else:
            result = run_review(api, policy, False, None)
    except (ApiError, mg.Unusable) as exc:
        detail = exc.detail if isinstance(exc, ApiError) else {}
        decided = exc.decisions if isinstance(exc, MergeRunFailed) else None
        return refuse(exc, EXIT_OPERATIONAL, result=decided, **detail)
    print(envelope(result))
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
