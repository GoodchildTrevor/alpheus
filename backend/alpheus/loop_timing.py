"""The pause between two collection cycles, measured on the real clock.

A pause counted as a sum of short sleeps stops counting while the computer sleeps: after a
night the next cycle would still wait out the rest of the hour. Measured on the wall clock,
the pause ends at once after waking when the interval has passed.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable


def wall_clock() -> float:
    """Return the current wall-clock time; it goes on while the computer sleeps.

    :return: Seconds since the epoch.
    """
    return time.time()


async def wait_interval(
    interval_seconds: float,
    check_seconds: float,
    check: Callable[[], Awaitable[object]],
) -> None:
    """Wait until ``interval_seconds`` of real time have passed, running ``check`` meanwhile.

    :param interval_seconds: Length of the pause.
    :param check_seconds: Pause between two checks; the last step is shorter when needed.
    :param check: Step run after each short sleep, for example a check for new sources;
        the caller handles its errors.
    """
    deadline = wall_clock() + interval_seconds
    while (remaining := deadline - wall_clock()) > 0:
        await asyncio.sleep(min(check_seconds, remaining))
        await check()
