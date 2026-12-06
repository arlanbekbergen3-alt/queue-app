import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.events import notify_changed
from core.metrics import metrics
from repositories.queue import QueueRepository
from services.protocol_calls import cancel_open_submissions, session_ids_by_code

logger = logging.getLogger(__name__)

# pg_advisory_lock keys: with several processes only one runs each background job.
REAPER_LOCK = 724_001
RETENTION_LOCK = 724_002
PAUSE_LOCK = 724_003


@asynccontextmanager
async def single_runner(factory: async_sessionmaker[AsyncSession], key: int) -> AsyncIterator[bool]:
    """Yields True in the one process that got the lock; it is held on its own connection
    for the whole job, so jobs that commit in batches stay exclusive."""
    async with factory() as db:
        conn = await db.connection()
        mine = bool(await conn.scalar(text("SELECT pg_try_advisory_lock(:k)"), {"k": key}))
        try:
            yield mine
        finally:
            if mine:
                await conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})


async def close_idle_sessions(
    factory: async_sessionmaker[AsyncSession], hours: float, *, now: datetime | None = None
) -> list[str]:
    moment = now or datetime.now(UTC)
    cutoff = moment - timedelta(hours=hours)
    async with factory() as db:
        codes = await QueueRepository(db).close_idle_sessions(cutoff, moment)
        await cancel_open_submissions(db, await session_ids_by_code(db, codes))
        await db.commit()
    for code in codes:
        notify_changed(code)
        metrics.inc("sessions_auto_closed_total")
    if codes:
        logger.info("Auto-closed %d idle sessions: %s", len(codes), ", ".join(codes))
    return codes


async def reaper_loop(
    factory: async_sessionmaker[AsyncSession], hours: float, interval_seconds: float
) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            async with single_runner(factory, REAPER_LOCK) as mine:
                if mine:
                    await close_idle_sessions(factory, hours)
        except Exception:
            logger.exception("Idle session cleanup failed")


async def release_expired_pauses(
    factory: async_sessionmaker[AsyncSession], *, now: datetime | None = None
) -> list[str]:
    """ "Back in N minutes" ends by itself (DECISIONS.md, item 57). Calling the next student
    does the same for its session, so this only keeps pages and the order current between calls."""
    async with factory() as db:
        codes = await QueueRepository(db).release_expired_pauses(now or datetime.now(UTC))
        await db.commit()
    for code in codes:
        notify_changed(code)
    return codes


async def pause_loop(factory: async_sessionmaker[AsyncSession], interval_seconds: float) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            async with single_runner(factory, PAUSE_LOCK) as mine:
                if mine:
                    await release_expired_pauses(factory)
        except Exception:
            logger.exception("Releasing expired pauses failed")
