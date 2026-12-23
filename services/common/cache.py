"""A small in-memory cache for tool results."""

import time
from collections.abc import Awaitable, Callable, Hashable
from typing import Any


class TtlCache:
    """Keeps results for a few seconds: agents often repeat a question. Errors are not kept."""

    def __init__(self, seconds: float, size: int = 256) -> None:
        """Forget results after `seconds`, and the oldest ones beyond `size`."""
        self._seconds, self._size = seconds, size
        self._items: dict[Hashable, tuple[float, Any]] = {}

    async def get[T](self, key: Hashable, load: Callable[[], Awaitable[T]]) -> T:
        """The kept result, or a new one."""
        now = time.monotonic()
        if (item := self._items.get(key)) and now - item[0] < self._seconds:
            result: T = item[1]
            return result
        result = await load()
        self._items.pop(key, None)
        self._items[key] = (time.monotonic(), result)
        while len(self._items) > self._size:
            del self._items[next(iter(self._items))]
        return result
