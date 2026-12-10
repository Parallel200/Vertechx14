"""Limit how many rejected uploads one client may send."""

import time
from collections import Counter
from collections.abc import Callable
from ipaddress import IPv6Address, ip_address

REJECTED_PER_WINDOW = 20
WINDOW_SECONDS = 60


def _client_key(host: str) -> str:
    """One IPv6 customer controls a whole /64 network, so count it as one client."""
    try:
        address = ip_address(host)
    except ValueError:
        return host
    if isinstance(address, IPv6Address) and address.ipv4_mapped is None:
        return address.exploded[:19]
    return host


class UploadLimiter:
    """Refuse a client for the rest of the minute once too many of its uploads were rejected.

    Accepted uploads are not counted, so centres that share one public address never block each other.
    Counts live in memory and are dropped every minute.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._rejected: Counter[str] = Counter()
        self._window_ends = 0.0

    def retry_after(self, host: str) -> int:
        """Return the seconds this client must wait, or 0 if it may upload now."""
        now = self._clock()
        if now >= self._window_ends:
            self._rejected.clear()
            self._window_ends = now + WINDOW_SECONDS
        if self._rejected[_client_key(host)] < REJECTED_PER_WINDOW:
            return 0
        return int(self._window_ends - now) + 1

    def rejected(self, host: str) -> None:
        self._rejected[_client_key(host)] += 1
