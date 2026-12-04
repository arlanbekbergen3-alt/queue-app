"""Live-update bus between processes: PostgreSQL LISTEN/NOTIFY.

With one process (LIVE_BUS=memory) notify_changed() calls the local hub directly and this
module is idle. With several, every process also sends the session code to the channel,
and every other process refreshes its own hub when the code arrives. The payload carries
the sender's id, so a process ignores its own messages (its hub was already told).
"""

import asyncio
import contextlib
import logging
import secrets
from collections.abc import Callable

import asyncpg
from sqlalchemy.engine import make_url

logger = logging.getLogger(__name__)

CHANNEL = "queue_changed"
APPLICATION_NAME = "queue-live-bus"
HEALTH_CHECK_SECONDS = 15.0
RECONNECT_MAX_SECONDS = 30.0
QUEUE_MAX = 10_000
_LOST = ""  # put into the outbox when the connection drops, to reconnect at once


def asyncpg_dsn(database_url: str) -> str:
    return make_url(database_url).set(drivername="postgresql").render_as_string(hide_password=False)


class PostgresBus:
    def __init__(
        self,
        dsn: str,
        on_remote: Callable[[str], None],
        on_reconnect: Callable[[], None],
    ) -> None:
        self._dsn = dsn
        self._on_remote = on_remote
        self._on_reconnect = on_reconnect
        self.origin = secrets.token_hex(4)
        self._outbox: asyncio.Queue[str] = asyncio.Queue(maxsize=QUEUE_MAX)
        self._task: asyncio.Task[None] | None = None
        self.connected = asyncio.Event()
        self.sent = 0
        self.received = 0
        self.dropped = 0

    def start(self) -> None:
        self._task = asyncio.get_running_loop().create_task(self._run())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    def send(self, code: str) -> None:
        if not code:
            return
        try:
            self._outbox.put_nowait(code)
        except asyncio.QueueFull:
            self.dropped += 1

    def _received(self, _conn: object, _pid: int, _channel: str, payload: str) -> None:
        origin, _, code = payload.partition(":")
        if origin == self.origin or not code:
            return
        self.received += 1
        self._on_remote(code)

    async def _run(self) -> None:
        delay = 1.0
        while True:
            conn = None
            try:
                conn = await asyncpg.connect(
                    self._dsn, server_settings={"application_name": APPLICATION_NAME}
                )
                await conn.add_listener(CHANNEL, self._received)
                conn.add_termination_listener(lambda _conn: self._outbox.put_nowait(_LOST))
                self.connected.set()
                delay = 1.0
                # Anything sent while we were not listening is lost: refresh everything.
                self._on_reconnect()
                while True:
                    try:
                        code = await asyncio.wait_for(self._outbox.get(), HEALTH_CHECK_SECONDS)
                    except TimeoutError:
                        await conn.execute("SELECT 1")  # notices a silently dead connection
                        continue
                    if code == _LOST:
                        raise ConnectionError("the live bus connection was closed")
                    await conn.execute("SELECT pg_notify($1, $2)", CHANNEL, f"{self.origin}:{code}")
                    self.sent += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning("Live bus connection lost, reconnecting in %.0f s", delay)
                self.connected.clear()
                await asyncio.sleep(delay)
                delay = min(delay * 2, RECONNECT_MAX_SECONDS)
            finally:
                self.connected.clear()
                if conn is not None:
                    with contextlib.suppress(Exception):
                        await asyncio.wait_for(conn.close(), 5)
