"""Request rate limits."""
import ipaddress
import time
import weakref
from functools import lru_cache

from starlette.exceptions import HTTPException

_PERIODS = {"second": 1, "minute": 60, "hour": 3600, "day": 86400}


_limits = weakref.WeakSet()


def reset_limits():
    """Forget all counts, so that tests don't affect each other."""
    for limit in _limits:
        limit._window = None


def client_key(request) -> str:
    """Identify a client: the logged-in user, or else the network address.

    The address is the direct peer. Behind a proxy, configure the ASGI server
    (uvicorn --forwarded-allow-ips) so that it reports the real client.
    """
    if request.user.is_authenticated:
        return f"user:{request.user.pk}"
    host = request.client.host if request.client else ""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return f"host:{host}"
    if address.version == 6 and not address.ipv4_mapped:
        # One customer usually controls a whole /64, so count it as one client.
        return f"ip:{ipaddress.ip_network((address, 64), strict=False)}"
    return f"ip:{getattr(address, 'ipv4_mapped', None) or address}"


class RateLimit:
    """Allow ``"10/minute"`` per client. Views sharing an instance share the count.

    Counts live in this process's memory: with N worker processes the real limit
    is up to N times higher, and restarting clears it.
    """

    def __init__(self, rate: str):
        try:
            count, period = rate.split("/")
            self.limit, self.period = int(count), _PERIODS[period]
        except (ValueError, KeyError):
            raise ValueError(f'Invalid rate {rate!r}: use a form like "10/minute"')
        self._window = None
        self._counts = {}
        _limits.add(self)

    def check(self, request):
        now = time.monotonic()
        window = int(now // self.period)
        if window != self._window:  # forget the previous window, so memory stays bounded
            self._window, self._counts = window, {}
        key = client_key(request)
        self._counts[key] = self._counts.get(key, 0) + 1
        if self._counts[key] > self.limit:
            wait = int((window + 1) * self.period - now) + 1
            raise HTTPException(
                429, detail="Too many requests", headers={"Retry-After": str(wait)}
            )


@lru_cache
def default_limit(rate: str) -> RateLimit:
    return RateLimit(rate)
