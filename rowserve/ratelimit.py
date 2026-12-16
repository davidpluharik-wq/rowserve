"""Deterministic fixed-window per-client rate limiter."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from typing import Callable, Dict, Optional, Tuple

from rowserve.errors import InputError


@dataclass(frozen=True)
class RateDecision:
    allowed: bool
    retry_after: int
    remaining: int


def validate_rate(limit: object, window: object) -> Tuple[int, int]:
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        raise InputError("rate limit must be a non-negative integer")
    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        raise InputError("rate window must be a positive integer")
    return limit, window


class RateLimiter:
    """Allow at most ``limit`` requests per client in each fixed ``window``."""

    def __init__(
        self,
        limit: int,
        window: int,
        clock: Optional[Callable[[], float]] = None,
    ) -> None:
        limit, window = validate_rate(limit, window)
        self.limit = limit
        self.window = window
        self._clock = clock if clock is not None else time.time
        self._lock = threading.Lock()
        self._windows: Dict[str, Tuple[int, int]] = {}

    def check(self, client: str, now: Optional[float] = None) -> RateDecision:
        if self.limit == 0:
            return RateDecision(True, 0, 0)
        moment = float(self._clock()) if now is None else float(now)
        start = int(math.floor(moment / self.window)) * self.window
        with self._lock:
            stale = [key for key, state in self._windows.items() if state[0] != start]
            for key in stale:
                del self._windows[key]
            _, count = self._windows.get(client, (start, 0))
            if count >= self.limit:
                retry = max(1, int(math.ceil(start + self.window - moment)))
                return RateDecision(False, retry, 0)
            count += 1
            self._windows[client] = (start, count)
            return RateDecision(True, 0, self.limit - count)
