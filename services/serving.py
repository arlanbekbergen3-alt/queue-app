from datetime import UTC, datetime

from models.entry import EntryORM, EntryStatus
from models.queue_session import QueueSessionORM
from repositories.queue import QueueRepository

MIN_SERVICE_SECONDS = 30
MAX_SERVICE_SECONDS = 3600
AVERAGE_SMOOTHING = 0.3


def _spent(entry: EntryORM, now: datetime) -> float | None:
    if entry.called_at is None:
        return None
    spent = (now - entry.called_at).total_seconds()
    return min(max(spent, MIN_SERVICE_SECONDS), MAX_SERVICE_SECONDS)


def average_before(average: int, entry: EntryORM) -> int:
    """The session average before this entry was finished: mark_entry_done run backwards."""
    if entry.finished_at is None:
        return average
    spent = _spent(entry, entry.finished_at)
    if spent is None:
        return average
    before = (average - AVERAGE_SMOOTHING * spent) / (1 - AVERAGE_SMOOTHING)
    return round(min(max(before, MIN_SERVICE_SECONDS), MAX_SERVICE_SECONDS))


async def mark_entry_done(repo: QueueRepository, session: QueueSessionORM, entry: EntryORM) -> None:
    now = datetime.now(UTC)
    entry.status = EntryStatus.DONE
    entry.finished_at = now
    spent = _spent(entry, now)
    if spent is not None:
        average = round(
            (1 - AVERAGE_SMOOTHING) * session.avg_service_seconds + AVERAGE_SMOOTHING * spent
        )
        await repo.set_average(session.id, average)
