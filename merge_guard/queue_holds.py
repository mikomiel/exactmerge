"""Park the pull requests that a label holds, and keep the consent that ends a Renovate hold.

It runs before the queue selects, so a held pull request costs no refresh and no review.
The functions change one row and record results. They write nothing to the forge.
``docs/queue-holds.md`` has the rules.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .operations import OperationRefused
from .queue_evidence import RENOVATE_HOLD_REASONS
from .queue_order import HOLD_LABELS_UNKNOWN, RENOVATE_LABELS_UNKNOWN, ListingFacts
from .queue_parks import _OMIT, HOLD_PARK_REASONS, park_record
from .queue_state import CONSENT_REASONS, SHA
from .queue_turn import RepositoryTurn

LOGGER = logging.getLogger(__name__)
#: These holds end with the label. The end of a Renovate hold also needs consent.
LABEL_HOLD_REASONS = HOLD_PARK_REASONS - RENOVATE_HOLD_REASONS
_UNREAD_LABELS = frozenset({RENOVATE_LABELS_UNKNOWN, HOLD_LABELS_UNKNOWN})
_LEFT_THE_QUEUE = frozenset({"closed", "merged"})


def queue_candidate_clear(turn: RepositoryTurn, row: dict[str, Any], pr: int,
                          inspected: Mapping[str, Any] | None = None) -> None:
    """Note that the merge-candidate mark of ``pr`` must go. A later step does the write."""
    if not turn.rules.evidence.marks_candidates:
        return
    if inspected is not None and inspected.get("merge_candidate") is not True:
        return
    pending = row.setdefault("clear_candidates", [])
    if pr not in pending:
        pending.append(pr)


def forget_consent(row: dict[str, Any], key: str) -> None:
    consents = row.get("consented", {})
    consents.pop(key, None)
    if not consents:
        row.pop("consented", None)


def observe_hold(turn: RepositoryTurn, row: dict[str, Any], pr: int, record: dict[str, Any],
                 inspected: Mapping[str, Any] | None = None, *, withdraw: bool = True) -> None:
    """Park ``pr`` for a hold. An active one loses its place, and its mark waits to be cleared."""
    # The consent goes first: it stays withdrawn when the note of the mark fails.
    if withdraw:
        forget_consent(row, str(pr))
    active = row["active"]
    if active is not None and active["pr"] == pr:
        row["active"] = None
        queue_candidate_clear(turn, row, pr, inspected)
    row["parked"][str(pr)] = record


@dataclass
class _HoldPass:
    """The hold rules of one row. A step that returns a bool gives True for an integrity stop."""

    turn: RepositoryTurn
    row: dict[str, Any]
    numbers: list[int]
    queued: list[int]
    facts: ListingFacts
    skipped: set[int] | None
    consents: dict[str, list[str]]
    consented_now: set[str] = field(default_factory=set)

    def run(self) -> bool:
        self.end_label_holds()
        return self.take_consents() or self.check_consents() or self.park_listed_holds()

    def skip(self, pr: int) -> None:
        """No turn in this pass, also not for the active one: nothing proved its head."""
        self.numbers.remove(pr)
        self.queued.remove(pr)
        if self.skipped is not None:
            self.skipped.add(pr)
        if self.row["active"] is not None and self.row["active"]["pr"] == pr:
            self.row["active"] = None

    def unreadable(self, pr: int, inspected: Mapping[str, Any]) -> bool:
        """Record a failed read and skip ``pr``."""
        if self.turn.record({"pr": pr, "outcome": "retained",
                             "reason": str(inspected.get("code") or "INSPECT_FAILED")}):
            return True
        self.skip(pr)
        return False

    def end_label_holds(self) -> None:
        for key, parked in list(self.row["parked"].items()):
            if parked["reason"] in LABEL_HOLD_REASONS and int(key) not in self.facts.holds:
                del self.row["parked"][key]

    def take_consents(self) -> bool:
        """Bind a removed Renovate hold label to the head that the pull request has now."""
        for key, parked in list(self.row["parked"].items()):
            reason, pr = parked["reason"], int(key)
            if (reason not in RENOVATE_HOLD_REASONS or pr in self.facts.holds
                    or pr not in self.facts.renovate or key in self.consents):
                continue
            if reason == "renovate_consent_missing":
                continue  # no label went away in this pass, so nobody consented
            if reason == RENOVATE_LABELS_UNKNOWN:
                # Nobody removed a label here. A later check of the history can park it again.
                del self.row["parked"][key]
                continue
            inspected = self.turn.inspect(pr)
            if not inspected.get("ok") or not SHA.fullmatch(str(inspected.get("head_sha") or "")):
                if self.unreadable(pr, inspected):
                    return True
                continue  # still parked: a consent needs the head that it is for
            if inspected.get("pr_state") in _LEFT_THE_QUEUE:
                continue
            self.consents[key] = [str(inspected["head_sha"]), reason]
            self.consented_now.add(key)
            del self.row["parked"][key]
            LOGGER.info("automerge: renovate consent %s#%s %s on %s removed_by=%s", self.turn.name, key,
                        reason, inspected["head_sha"], inspected.get("hold_removed_by"))
        return False

    def check_consents(self) -> bool:
        """Compare each older consent with the head of now."""
        # Each consent is unpacked before any skip, so a damaged one always fails the pass.
        for key, (head, reason) in list(self.consents.items()):
            pr = int(key)
            if key in self.consented_now or pr not in self.numbers or pr in self.facts.holds:
                continue
            if pr not in self.facts.renovate:  # the listing did not show whose it is
                self.skip(pr)
                continue
            inspected = self.turn.inspect(pr)
            if not inspected.get("ok"):
                if self.unreadable(pr, inspected):
                    return True
                continue
            if inspected.get("pr_state") in _LEFT_THE_QUEUE:
                continue
            if inspected.get("head_sha") == head:
                self.end_renovate_park(key)
            else:
                self.judge_moved_head(key, head, reason, inspected)
        return False

    def end_renovate_park(self, key: str) -> None:
        parked = self.row["parked"].get(key)
        if parked is not None and parked["reason"] in RENOVATE_HOLD_REASONS:
            del self.row["parked"][key]

    def judge_moved_head(self, key: str, head: str, reason: str, inspected: Mapping[str, Any]) -> None:
        """Move the consent to a head that is proven equal, or park the pull request again."""
        pr = int(key)
        parked = self.row["parked"].get(key)
        # The proof is expensive, so each head gets one try. An unpark allows another one.
        if (parked is not None and parked["reason"] == reason
                and parked["head"] == inspected.get("head_sha")
                and parked.get("code") == "RENOVATE_CONSENT_STALE"):
            return
        commits = [str(sha or "") for sha in (head, inspected.get("head_sha"), inspected.get("base_sha"))]
        preserved = False
        # A malformed SHA or a refusal proves nothing, and one pull request must not end the
        # pass. Any other error of the adapter passes, so it does not use up the one try.
        if all(map(SHA.fullmatch, commits)):
            try:
                preserved = self.turn.gate.consent_preserved(self.turn.name, pr, *commits)
            except OperationRefused as exc:
                LOGGER.info("automerge: renovate consent not proven %s#%s %s",
                            self.turn.name, pr, exc.code)
        if preserved is True:
            self.consents[key][0] = str(inspected["head_sha"])
            self.end_renovate_park(key)
            LOGGER.info("automerge: renovate consent preserved %s#%s %s -> %s basis=clean_refresh",
                        self.turn.name, pr, head, inspected["head_sha"])
            return
        active = self.row["active"]
        if active is not None and active["pr"] == pr:
            self.row["active"] = None
            queue_candidate_clear(self.turn, self.row, pr, inspected)
        self.row["parked"][key] = park_record(
            inspected, reason, self.turn.now, review=[None, None], code="RENOVATE_CONSENT_STALE")
        self.turn.record({"pr": pr, "outcome": "retained", "reason": "RENOVATE_CONSENT_STALE",
                          "code": reason.upper()})

    def renovate_label_hold(self, pr: int) -> bool:
        """Whether a Renovate hold label is there, also when the hold of the author hides it."""
        return self.facts.holds.get(pr) in CONSENT_REASONS or self.facts.renovate_holds.get(pr) in CONSENT_REASONS

    def park_listed_holds(self) -> bool:
        unlisted = (self.facts.holds.keys() | self.facts.renovate_holds.keys()) - set(self.numbers)
        for pr in [number for number in self.numbers if number in self.facts.holds]:
            parked = self.row["parked"].get(str(pr))
            if parked is None:
                if self.park_held(pr):
                    return True
                continue
            if self.renovate_label_hold(pr):
                self.consents.pop(str(pr), None)
            # Unread labels do not replace a Renovate hold: its removal must still be a consent.
            # A park that is no hold keeps its own reason.
            if (parked["reason"] in HOLD_PARK_REASONS
                    and not (self.facts.holds[pr] in _UNREAD_LABELS
                             and parked["reason"] in RENOVATE_HOLD_REASONS)):
                parked["reason"] = self.facts.holds[pr]
        for pr in unlisted:  # a new label withdraws the consent also of one with no turn now
            if self.renovate_label_hold(pr):
                self.consents.pop(str(pr), None)
        return False

    def park_held(self, pr: int) -> bool:
        """Park a held pull request that has no park yet."""
        reason, withdraw = self.facts.holds[pr], self.renovate_label_hold(pr)
        active = self.row["active"]
        was_active = active is not None and active["pr"] == pr
        inspected: Mapping[str, Any] = {}
        if was_active:
            kw: dict[str, Any] = {"head": active["head"], "base": active["base"], "run": active["run"]}
        else:
            inspected = self.turn.inspect(pr)
            if inspected.get("ok"):
                # Only a merged or closed one can lack a commit. It needs no park, and the state takes none.
                if not (SHA.fullmatch(str(inspected.get("head_sha") or ""))
                        and SHA.fullmatch(str(inspected.get("base_sha") or ""))):
                    if withdraw:
                        self.consents.pop(str(pr), None)
                    self.numbers.remove(pr)
                    self.queued.remove(pr)
                    return False
                kw = {}
            else:
                if self.unreadable(pr, inspected):
                    return True
                if not withdraw:
                    return False
                # The label alone withdraws the consent, so it parks without a known head.
                known = (self.consents.get(str(pr)) or [None])[0]
                inspected, kw = {}, {"head": known or "0" * 40, "base": _OMIT, "run": [None, None]}
        record = park_record(inspected, reason, self.turn.now, review=[None, None], claim_sha=_OMIT, **kw)
        observe_hold(self.turn, self.row, pr, record, withdraw=withdraw)
        self.turn.record({"pr": pr, "outcome": "retained", "reason": reason.upper()})
        return False


def park_holds(turn: RepositoryTurn, row: dict[str, Any], numbers: list[int], queued: list[int],
               facts: ListingFacts, *, skipped: set[int] | None = None) -> bool:
    """Apply the holds of the listing to ``row``. True for an integrity stop.

    A pull request that cannot be read goes from ``numbers`` and ``queued`` to ``skipped``.
    """
    consents = row.setdefault("consented", {})
    try:
        return _HoldPass(turn, row, numbers, queued, facts, skipped, consents).run()
    finally:
        if not consents:
            row.pop("consented", None)
