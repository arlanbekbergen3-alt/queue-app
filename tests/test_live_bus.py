import asyncio

import pytest
from sqlalchemy import text

from core.events import notify_changed
from services import live
from services.live_bus import APPLICATION_NAME, PostgresBus, asyncpg_dsn
from services.maintenance import single_runner
from tests.conftest import TEST_DATABASE_URL, TestingSessionLocal

DSN = asyncpg_dsn(TEST_DATABASE_URL.render_as_string(hide_password=False))


class Process:
    """One app process as the bus sees it: what reached its hub."""

    def __init__(self) -> None:
        self.remote: list[str] = []
        self.reconnects = 0
        self.bus = PostgresBus(DSN, self.remote.append, self._reconnected)

    def _reconnected(self) -> None:
        self.reconnects += 1


async def started(*processes: Process) -> None:
    for p in processes:
        p.bus.start()
    await asyncio.gather(*(asyncio.wait_for(p.bus.connected.wait(), 10) for p in processes))


async def until(condition, timeout: float = 5.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not condition():
        assert asyncio.get_running_loop().time() < deadline, "timed out"
        await asyncio.sleep(0.02)


@pytest.mark.asyncio
async def test_a_change_in_one_process_reaches_the_others_but_not_itself():
    a, b, c = Process(), Process(), Process()
    await started(a, b, c)
    try:
        a.bus.send("ABC123")
        a.bus.send("XYZ789")
        await until(lambda: len(b.remote) == 2 and len(c.remote) == 2)
        await asyncio.sleep(0.2)

        assert b.remote == c.remote == ["ABC123", "XYZ789"]
        assert a.remote == []
        assert (a.bus.sent, b.bus.received) == (2, 2)
        assert a.reconnects == b.reconnects == 1  # the first connect refreshes everything
    finally:
        for p in (a, b, c):
            await p.bus.stop()


@pytest.mark.asyncio
async def test_the_bus_reconnects_and_refreshes_after_losing_its_connection():
    a, b = Process(), Process()
    await started(a, b)
    try:
        async with TestingSessionLocal() as db:
            killed = await db.scalar(
                text(
                    "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND application_name = :name"
                ),
                {"name": APPLICATION_NAME},
            )
        assert killed == 2
        await until(lambda: b.reconnects >= 2, timeout=10)
        await asyncio.wait_for(b.bus.connected.wait(), 10)
        await asyncio.wait_for(a.bus.connected.wait(), 10)

        a.bus.send("AFTER1")
        await until(lambda: "AFTER1" in b.remote, timeout=10)
    finally:
        for p in (a, b):
            await p.bus.stop()


@pytest.mark.asyncio
async def test_with_the_postgres_bus_on_notify_changed_also_goes_to_other_processes(
    monkeypatch,
):
    monkeypatch.setattr(live.settings, "LIVE_BUS", "postgres")
    monkeypatch.setattr(
        live.settings, "DATABASE_URL", DSN.replace("postgresql://", "postgresql+asyncpg://")
    )
    other = Process()
    await started(other)
    live.live_bus.start()
    try:
        await asyncio.wait_for(live.live_bus.bus.connected.wait(), 10)
        notify_changed("QWE456")
        await until(lambda: other.remote == ["QWE456"])
    finally:
        await live.live_bus.stop()
        await other.bus.stop()
    assert live.live_bus.bus is None


@pytest.mark.asyncio
async def test_only_one_process_runs_a_background_job_at_a_time():
    entered = asyncio.Event()
    release = asyncio.Event()
    results = []

    async def job(hold: bool):
        async with single_runner(TestingSessionLocal, 999_001) as mine:
            results.append(mine)
            if hold:
                entered.set()
                await release.wait()

    first = asyncio.create_task(job(hold=True))
    await entered.wait()
    await job(hold=False)
    release.set()
    await first
    await job(hold=False)

    assert results == [True, False, True]
