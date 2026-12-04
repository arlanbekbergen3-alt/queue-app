import hashlib
import random
import secrets
from collections.abc import Callable, Mapping, Sequence

READY_BAND = 1_000_000
BAND_LIMIT = -READY_BAND // 2
TICKET_PARK = 10_000_000
ORDER_PARK = 1_500_000_000


def is_banded(sort_order: int) -> bool:
    return sort_order < BAND_LIMIT


def banded(sort_order: int) -> int:
    return sort_order if is_banded(sort_order) else sort_order - READY_BAND


def unbanded(sort_order: int) -> int:
    return sort_order + READY_BAND if is_banded(sort_order) else sort_order


def draw_order(
    ids: Sequence[str],
    rng: random.Random | None = None,
    key: Callable[[str], str] | None = None,
) -> list[str]:
    if key is not None:
        return sorted(ids, key=key)
    order = list(ids)
    (rng or random.SystemRandom()).shuffle(order)
    return order


# Verifiable lottery (DECISIONS.md, item 55). The session gets a secret seed when it is
# created and shows sha256(seed) from the start. The draw mixes the seed with the join
# tickets of everyone taking part, and each group is sorted by sha256(final:ticket). After
# the draw the seed is published, so anyone can recompute the order; changing it would
# need a seed with the same hash.


def new_lottery_seed() -> str:
    return secrets.token_hex(32)


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def lottery_commitment(seed: str) -> str:
    return _sha256(seed)


def lottery_final(seed: str, tickets: Sequence[int]) -> str:
    return _sha256(seed + ":" + ",".join(str(t) for t in sorted(tickets)))


def ticket_key(final: str, ticket: int) -> str:
    return _sha256(f"{final}:{ticket}")


def verify_lottery(seed: str, commitment: str, groups: Sequence[Sequence[int]]) -> bool:
    """True when the seed matches the hash shown before the draw and every group is in the
    order the seed gives."""
    if lottery_commitment(seed) != commitment:
        return False
    final = lottery_final(seed, [t for group in groups for t in group])
    return all(list(group) == sorted(group, key=lambda t: ticket_key(final, t)) for group in groups)


def lottery_plan(
    groups: Sequence[Sequence[str]],
    rest: Sequence[str],
    rng: random.Random | None = None,
    *,
    seed: str | None = None,
    tickets: Mapping[str, int] | None = None,
) -> tuple[list[list[str]], dict[str, int]]:
    key = None
    if seed is not None and tickets is not None:
        final = lottery_final(seed, [tickets[i] for group in groups for i in group])
        key = lambda entry_id: ticket_key(final, tickets[entry_id])  # noqa: E731
    drawn = [draw_order(group, rng, key) for group in groups]
    numbers: dict[str, int] = {}
    ticket = 0
    for group in drawn:
        for entry_id in group:
            ticket += 1
            numbers[entry_id] = ticket
    for entry_id in rest:
        ticket += 1
        numbers[entry_id] = ticket
    return drawn, numbers
