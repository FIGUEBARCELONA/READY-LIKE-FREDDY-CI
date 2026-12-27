"""B02-09: DomainThrottle, interval mínim per host amb jitter (per defecte 5 s). Només es pot fer més lent."""
from __future__ import annotations

import random
import time
from typing import Any, Callable

from shared.rlf_core.exit_contract import make_result

DEFAULT_MIN_INTERVAL_SECONDS = 5.0
DEFAULT_JITTER_SECONDS = 1.0


class DomainThrottle:
    """Cortesia per host. Rellotge, son i aleatori injectables per provar sense esperes reals."""

    def __init__(self, *, min_interval: float = DEFAULT_MIN_INTERVAL_SECONDS, jitter: float = DEFAULT_JITTER_SECONDS,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 rand: Callable[[], float] = random.random) -> None:
        self._base = float(min_interval)
        self._jitter = float(jitter)
        self._clock, self._sleep, self._rand = clock, sleep, rand
        self._last: dict[str, float] = {}
        self._interval: dict[str, float] = {}

    def interval_for(self, host: str) -> float:
        """Args: host. Returns: interval mínim vigent en segons."""
        return self._interval.get(host.lower(), self._base)

    def slow_down(self, host: str, *, factor: float = 2.0) -> dict[str, Any]:
        """Args: host i factor >1. Returns: nou interval; mai redueix la cortesia (§3.3.16)."""
        if not isinstance(factor, (int, float)) or factor <= 1:
            return make_result('REJECT', reason='THROTTLE_CAN_ONLY_SLOW_DOWN')
        new = self.interval_for(host) * factor
        self._interval[host.lower()] = new
        return make_result('SUCCESS', data={'host': host.lower(), 'min_interval': new})

    def wait(self, host: str) -> dict[str, Any]:
        """Args: host al qual es farà la petició. Returns: segons esperats."""
        if not isinstance(host, str) or not host:
            return make_result('REJECT', reason='HOST_INVALID')
        key = host.lower()
        now = self._clock()
        last = self._last.get(key)
        waited = 0.0
        if last is not None:
            target = last + self.interval_for(key) + self._rand() * self._jitter
            if target > now:
                waited = target - now
                self._sleep(waited)
        self._last[key] = self._clock()
        return make_result('SUCCESS', data={'host': key, 'waited_seconds': waited})
