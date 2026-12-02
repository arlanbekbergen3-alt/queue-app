"""Which entry a student token belongs to, remembered in memory.

GET /me can then be answered from the live snapshot (services.live) without a query.
Kept apart from services.live and services.queue so both can use it without a cycle.
"""

from collections import OrderedDict

MAX_ENTRIES = 50_000

_entries: OrderedDict[tuple[str, str], str] = OrderedDict()


def remember(code: str, token_hash: str, entry_id: str) -> None:
    key = (code, token_hash)
    _entries[key] = entry_id
    _entries.move_to_end(key)
    while len(_entries) > MAX_ENTRIES:
        _entries.popitem(last=False)


def lookup(code: str, token_hash: str) -> str | None:
    return _entries.get((code, token_hash))


def clear() -> None:
    _entries.clear()
