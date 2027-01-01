"""Fixtures that more than one test file uses."""

from __future__ import annotations

import pytest

from merge_guard import queue_land, queue_turn


@pytest.fixture(autouse=True)
def no_inherited_token_file(monkeypatch):
    """A test that sets ``FORGEJO_TOKEN`` must not also see the token file of the caller."""
    monkeypatch.delenv("FORGEJO_TOKEN_FILE", raising=False)


@pytest.fixture
def unchecked_reads(monkeypatch):
    """Let a damaged read through, to test that each later step is safe with it too.

    ``test_queue_damaged.py`` tests the check of the read.
    """
    for module in (queue_turn, queue_land):
        monkeypatch.setattr(module, "usable_read", dict)
