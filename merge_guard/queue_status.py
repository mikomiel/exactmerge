"""The status text of each pull request in a merge queue, and how it is published.

A status is only information: it permits no merge, and a failed write does not end the
pass. ``docs/queue-status.md`` has the text form and the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Collection, Mapping
from typing import Any

from .queue_parks import HOLD_PARK_REASONS, parked_run_id
from .queue_state import parked_details
from .queue_turn import RepositoryTurn, failure_record

LOGGER = logging.getLogger(__name__)

#: The last text of a pull request that left the queue.
QUEUE_DONE = "queue=done reason=- owner=- pos=-"
#: The text while a deploy hold stops every pass.
QUEUE_HELD = "queue=held reason=deploy_in_progress owner=operator pos=-"
#: Added during a deploy hold to the text of a ``ci_failed`` park that names its run.
DEPLOY_HELD_SUFFIX = " held=deploy_in_progress"


def is_held_status(text: str) -> bool:
    """Whether ``text`` shows a deploy hold."""
    return text == QUEUE_HELD or text.endswith(DEPLOY_HELD_SUFFIX)


def staging_prs(row: Mapping[str, Any], listed: Collection[int] | None = None) -> set[int]:
    """Return staging pull request numbers from ``listed`` and an open batch record."""
    staging = set(listed or ())
    if isinstance(batch := row.get("batch"), Mapping) and type(batch.get("pr")) is int:
        staging.add(batch["pr"])
    return staging


def descriptions(row: Mapping[str, Any], queued: list[int], active_reason: str,
                 eligible_reasons: Mapping[int, str] | None = None) -> dict[int, tuple[str, str | None]]:
    """The text and the parked head, else ``None``, of each pull request in ``queued``.

    The active pull request has position 1. The others that are not parked follow in the
    order of ``queued``.
    """
    active = row["active"]
    active_pr = active["pr"] if active is not None else None
    batch = row.get("batch")
    staging = staging_prs(row)
    batch_members = (
        {m["pr"] for m in batch.get("members", ()) if isinstance(m, Mapping) and type(m.get("pr")) is int}
        if isinstance(batch, Mapping) else set()
    )
    position = 1 if active_pr is not None else 0
    described: dict[int, tuple[str, str | None]] = {}
    for pr in queued:
        if pr in staging:
            continue
        parked = row["parked"].get(str(pr))
        if pr == active_pr:
            described[pr] = (f"queue=active reason={active_reason} owner=queue pos=1", None)
        elif parked is not None:
            details = parked_details(parked, row.get("consented", {}).get(str(pr)))
            consent = (f" consented={details['consented_head']} hold={details['hold_label']}"
                       if "consented_head" in details else "")
            # A hold stays on every head, so its text is bound to none.
            head = None if parked["reason"] in HOLD_PARK_REASONS else parked["head"]
            run_id = parked_run_id(parked) if details["reason"] == "ci_failed" else None
            run = f" run={run_id}" if run_id is not None else ""
            text = f"queue=parked reason={details['reason']} owner={details['owner']} pos=-{consent}{run}"
            described[pr] = (text, head)
        else:
            position += 1
            reason = (eligible_reasons or {}).get(pr, "batch_waiting" if pr in batch_members else "-")
            described[pr] = (f"queue=eligible reason={reason} owner=queue pos={position}", None)
    return described


def publish(turn: RepositoryTurn, row: dict[str, Any], described: dict[int, tuple[str, str | None]],
            *, reassert_held: bool = False, retain_published: Collection[int] = (),
            drop_published: Collection[int] = ()) -> bool:
    """Publish the changed texts. True when every write is proven. A failure is only logged.

    ``reassert_held`` writes each held text again. ``retain_published`` are pull requests
    that have no new text but are still in the queue. ``drop_published`` are records
    dropped silently without emitting ``QUEUE_DONE`` (for example, staging pull requests).
    """
    before = row.get("published", {})
    retained = {str(pr) for pr in retain_published}
    dropped = {str(pr) for pr in drop_published}
    described = {pr: pair for pr, pair in described.items() if str(pr) not in dropped}
    preserved = {key: pair for key, pair in before.items()
                 if key in retained and key not in dropped and int(key) not in described}
    finished = [int(key) for key in before
                if int(key) not in described and key not in retained and key not in dropped]
    # The last text goes to the recorded head: a reused branch can have a newer one.
    described = {**described, **{pr: (QUEUE_DONE, before[str(pr)][0]) for pr in finished}}
    if not described:
        row["published"] = preserved
        return True
    # After a lost release the record cannot prove that a held text is still shown.
    held = {pr for pr, (text, _) in described.items() if reassert_held and is_held_status(text)}
    known = {key: pair for key, pair in before.items() if int(key) not in held}
    result: dict[str, Any]
    try:
        result = turn.gate.queue_status(turn.name, described, known)
    except Exception as exc:  # noqa: BLE001 - the pass must still save its state
        result = {"ok": False, "code": failure_record(0, exc)["reason"]}
    if not result.get("ok"):
        # Nothing was attempted, so the record stays for the next pass.
        LOGGER.warning("automerge queue status not published: %s %s", turn.name, result.get("code"))
        return False
    # Only an answer for the pull request itself proves its write.
    written = {str(pr): result["published"].get(str(pr)) for pr in described}
    failed = sorted((pr for pr, pair in written.items() if pair is None), key=int)
    # A finished pull request leaves the record even when its last write failed.
    published = {**preserved, **{pr: pair for pr, pair in written.items()
                                 if pair is not None and int(pr) not in finished}}
    for pr in failed:
        previous = before.get(pr)
        # A held text that may still show must stay known, so that it is released later.
        if int(pr) not in finished and previous is not None and is_held_status(previous[1]):
            published[pr] = previous
    if failed:
        LOGGER.warning("automerge queue status not published: %s#%s", turn.name, ",".join(failed))
    row["published"] = published
    return not failed
