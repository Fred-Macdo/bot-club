"""In-memory TTL cache helpers backed by cachetools.TTLCache.

Used only for read-mostly / ephemeral data (e.g., default strategy templates
and short-lived external market quotes). Mutable user state is queried directly
from PostgreSQL.
"""

import logging
import threading
import time
from typing import Any, Optional

from cachetools import TTLCache

logger = logging.getLogger(__name__)

_lock = threading.Lock()
_cache: TTLCache = TTLCache(maxsize=512, ttl=3600)
_expirations: dict[str, float] = {}


async def get_cached(key: str) -> Optional[Any]:
    """Return the cached value for *key*, or None on miss / expiry."""
    with _lock:
        exp = _expirations.get(key)
        if exp is not None and time.monotonic() > exp:
            _cache.pop(key, None)
            _expirations.pop(key, None)
            return None
        return _cache.get(key)


async def set_cached(key: str, data: Any, ttl: int) -> None:
    """Store *data* under *key* for *ttl* seconds."""
    with _lock:
        _cache[key] = data
        _expirations[key] = time.monotonic() + max(ttl, 1)


async def invalidate(*keys: str) -> None:
    """Delete one or more cache keys."""
    if not keys:
        return
    with _lock:
        for k in keys:
            _cache.pop(k, None)
            _expirations.pop(k, None)
