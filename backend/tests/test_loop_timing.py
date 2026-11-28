"""Tests of the pause between collection cycles, measured on the wall clock."""

from __future__ import annotations

import asyncio

import pytest

from alpheus.collection import loop_timing


def test_pause_runs_the_check_every_step(fake_clock: list[float], monkeypatch: pytest.MonkeyPatch) -> None:
    """Sleep in steps, run the check after each, and end when the interval has passed.

    :param fake_clock: Clock the test moves by hand.
    :param monkeypatch: Pytest helper used to replace ``asyncio.sleep``.
    """
    pauses: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        """Move the clock as a real sleep would.

        :param seconds: Requested pause.
        """
        pauses.append(seconds)
        fake_clock[0] += seconds

    checks: list[float] = []

    async def check() -> None:
        """Record when the check ran."""
        checks.append(fake_clock[0])

    monkeypatch.setattr(loop_timing.asyncio, "sleep", fake_sleep)
    asyncio.run(loop_timing.wait_interval(150, 60, check))

    assert pauses == [60, 60, 30]
    assert len(checks) == 3


def test_pause_ends_at_once_after_the_computer_slept(
    fake_clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    """End the pause right after waking when the interval passed during the sleep.

    :param fake_clock: Clock the test moves by hand.
    :param monkeypatch: Pytest helper used to replace ``asyncio.sleep``.
    """
    pauses: list[float] = []

    async def sleep_through_the_night(seconds: float) -> None:
        """The first short sleep lasts all night, as when the computer sleeps.

        :param seconds: Requested pause.
        """
        pauses.append(seconds)
        fake_clock[0] += 12 * 3600 if len(pauses) == 1 else seconds

    async def check() -> None:
        """Do nothing."""

    monkeypatch.setattr(loop_timing.asyncio, "sleep", sleep_through_the_night)
    asyncio.run(loop_timing.wait_interval(3600, 60, check))

    assert pauses == [60]
