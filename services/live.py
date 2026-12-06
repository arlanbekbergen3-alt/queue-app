import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.config import settings
from core.events import add_listener, remove_listener
from core.exceptions import OverloadedError
from db.database import AsyncSessionLocal
from models.entry import EntryStatus
from repositories.queue import QueueRepository
from schemas.queue import MyEntryOut, TeacherEntryOut, TeacherQueueOut
from services import entry_index
from services.live_bus import PostgresBus, asyncpg_dsn
from services.queue import QueueFlags, build_student_view

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = (EntryStatus.DONE, EntryStatus.LEFT)


@dataclass(frozen=True)
class EntryInfo:
    id: str
    ticket: int
    name: str
    status: str
    joined_at: datetime
    called_at: datetime | None
    not_ready: bool = False
    not_ready_count: int = 0
    ready_now: bool = False
    not_ready_until: datetime | None = None


@dataclass(frozen=True)
class Snapshot:
    code: str
    title: str
    group: str | None
    status: str
    avg_service_seconds: int
    entries: tuple[EntryInfo, ...]
    position: dict[str, int] = field(default_factory=dict)
    called: EntryInfo | None = None
    join_open: bool = True
    flags: QueueFlags = field(default_factory=QueueFlags)
    served_count: int = 0
    # Index for student_view: each subscribed student looks up its own entry on every
    # refresh, so a linear scan made one refresh O(students²).
    by_id: dict[str, EntryInfo] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        if not self.by_id and self.entries:
            object.__setattr__(self, "by_id", {e.id: e for e in self.entries})

    @classmethod
    def build(
        cls,
        code: str,
        title: str,
        group: str | None,
        status: str,
        avg_service_seconds: int,
        entries: list,
        join_open: bool = True,
        flags: QueueFlags | None = None,
        served_count: int = 0,
    ) -> "Snapshot":
        infos = tuple(
            EntryInfo(
                e.id,
                e.ticket,
                e.name,
                e.status,
                e.joined_at,
                e.called_at,
                e.not_ready,
                e.not_ready_count,
                e.ready_now,
                e.not_ready_until,
            )
            for e in entries
        )
        waiting = [e for e in infos if e.status == EntryStatus.WAITING]
        called = next((e for e in infos if e.status == EntryStatus.CALLED), None)
        return cls(
            code=code,
            title=title,
            group=group,
            status=status,
            avg_service_seconds=avg_service_seconds,
            entries=infos,
            position={e.id: i + 1 for i, e in enumerate(waiting)},
            called=called,
            join_open=flags.join_open if flags else join_open,
            flags=replace(flags, waiting_count=len(waiting))
            if flags
            else QueueFlags(join_open=join_open, waiting_count=len(waiting)),
            served_count=served_count,
        )

    def student_view(self, entry_id: str) -> MyEntryOut | None:
        entry = self.by_id.get(entry_id)
        if entry is None:
            return None
        position = self.position.get(entry_id)
        return build_student_view(
            ticket=entry.ticket,
            name=entry.name,
            status=entry.status,
            waiting_before=(position - 1) if position is not None else 0,
            called_ticket=self.called.ticket if self.called else None,
            called_name=self.called.name if self.called else None,
            avg_service_seconds=self.avg_service_seconds,
            session_status=self.status,
            not_ready=entry.not_ready,
            not_ready_count=entry.not_ready_count,
            not_ready_until=entry.not_ready_until,
            ready_now=entry.ready_now,
            flags=self.flags,
            called_at=self.called.called_at if self.called else None,
            served_count=self.served_count,
        )

    def teacher_view(self) -> TeacherQueueOut:
        return TeacherQueueOut(
            code=self.code,
            title=self.title,
            group=self.group,
            status=self.status,
            avg_service_seconds=self.avg_service_seconds,
            waiting_count=len(self.position),
            entries=[
                TeacherEntryOut(
                    id=e.id,
                    ticket=e.ticket,
                    name=e.name,
                    status=e.status,
                    joined_at=e.joined_at,
                    called_at=e.called_at,
                    not_ready=e.not_ready,
                    not_ready_count=e.not_ready_count,
                    not_ready_until=e.not_ready_until if e.not_ready else None,
                    ready_now=e.ready_now,
                )
                for e in self.entries
            ],
            join_open=self.join_open,
            not_ready_max=settings.NOT_READY_MAX_PER_SESSION,
            show_student_names=self.flags.show_names,
            order_mode=self.flags.order_mode,
            ready_priority=self.flags.ready_priority,
            ready_bonus_points=self.flags.ready_bonus_points,
            ready_skip_questions=self.flags.ready_skip_questions,
            lottery_done=self.flags.lottery_done,
            session_mode=self.flags.session_mode,
            quick_max_points=self.flags.quick_max_points,
            assignment_id=self.flags.assignment_id,
        )


Loader = Callable[[str], Awaitable[Snapshot | None]]


class Subscriber:
    def __init__(self) -> None:
        self.wake = asyncio.Event()
        self.closed = False


@dataclass
class _SessionState:
    subscribers: set[Subscriber] = field(default_factory=set)
    snapshot: Snapshot | None = None
    dirty: bool = False
    # publish() bumps version; a snapshot is current only if it was loaded after the last bump.
    version: int = 0
    snapshot_version: int = -1
    task: asyncio.Task | None = None
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class Hub:
    def __init__(self, loader: Loader, *, coalesce_seconds: float, max_per_session: int):
        self._loader = loader
        self._coalesce = coalesce_seconds
        self._max = max_per_session
        self._states: dict[str, _SessionState] = {}
        self.refreshes = 0
        self.rejected = 0

    def count(self, code: str | None = None) -> int:
        if code is not None:
            state = self._states.get(code)
            return len(state.subscribers) if state else 0
        return sum(len(s.subscribers) for s in self._states.values())

    def snapshot(self, code: str) -> Snapshot | None:
        state = self._states.get(code)
        return state.snapshot if state else None

    def current_snapshot(self, code: str) -> Snapshot | None:
        """The snapshot only if no change was published after it was loaded."""
        state = self._states.get(code)
        if state is None or state.snapshot_version != state.version:
            return None
        return state.snapshot

    def check_capacity(self, code: str) -> None:
        if self.count(code) >= self._max:
            self.rejected += 1
            raise OverloadedError(
                "Too many live connections for this session", code="too_many_streams"
            )

    async def subscribe(self, code: str) -> Subscriber:
        self.check_capacity(code)
        state = self._states.setdefault(code, _SessionState())
        subscriber = Subscriber()
        state.subscribers.add(subscriber)
        try:
            async with state.lock:
                if state.snapshot is None:
                    version = state.version
                    state.snapshot = await self._loader(code)
                    state.snapshot_version = version
        except BaseException:
            self.unsubscribe(code, subscriber)
            raise
        return subscriber

    def unsubscribe(self, code: str, subscriber: Subscriber) -> None:
        state = self._states.get(code)
        if state is None:
            return
        state.subscribers.discard(subscriber)
        if not state.subscribers:
            if state.task is not None:
                state.task.cancel()
            del self._states[code]

    def publish(self, code: str) -> None:
        state = self._states.get(code)
        if state is None or not state.subscribers:
            return
        state.dirty = True
        state.version += 1
        if state.task is None or state.task.done():
            state.task = asyncio.get_running_loop().create_task(self._refresh_loop(code, state))

    def publish_all(self) -> None:
        for code in list(self._states):
            self.publish(code)

    async def _refresh_loop(self, code: str, state: _SessionState) -> None:
        while state.dirty:
            state.dirty = False
            delay = self._coalesce
            version = state.version
            try:
                snapshot = await self._loader(code)
            except Exception:
                logger.exception("Could not refresh live snapshot for %s", code)
                state.dirty = True
                delay = max(delay, 1.0)
            else:
                self.refreshes += 1
                state.snapshot = snapshot
                state.snapshot_version = version
                for subscriber in list(state.subscribers):
                    subscriber.wake.set()
            await asyncio.sleep(delay)

    async def close(self) -> None:
        for state in list(self._states.values()):
            if state.task is not None:
                state.task.cancel()
            for subscriber in list(state.subscribers):
                subscriber.closed = True
                subscriber.wake.set()


def _sse(event: str, data: str) -> str:
    return f"event: {event}\ndata: {data}\n\n"


Rendered = tuple[str, bool]


async def _stream(
    hub: Hub,
    code: str,
    render: Callable[[Snapshot], Rendered | None],
    on_missing: Callable[[], Awaitable[Rendered | None]],
    heartbeat: float,
) -> AsyncIterator[str]:
    try:
        subscriber = await hub.subscribe(code)
    except OverloadedError:
        yield _sse("end", '{"reason": "too many live connections"}')
        return
    last: str | None = None
    try:
        while True:
            subscriber.wake.clear()
            snapshot = hub.snapshot(code)
            rendered = render(snapshot) if snapshot is not None else None
            if rendered is None:
                rendered = await on_missing()
                if rendered is None or rendered[1]:
                    if rendered is not None:
                        yield _sse("entry", rendered[0])
                    yield _sse("end", "{}")
                    return
            payload, finished = rendered
            if payload != last:
                last = payload
                yield _sse("entry", payload)
                if finished:
                    yield _sse("end", "{}")
                    return
            try:
                await asyncio.wait_for(subscriber.wake.wait(), heartbeat)
            except TimeoutError:
                yield ": ping\n\n"
            if subscriber.closed:
                yield _sse("end", '{"reason": "server shutdown"}')
                return
    finally:
        hub.unsubscribe(code, subscriber)


class LiveGateway:
    def __init__(self) -> None:
        self.session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal

    async def load_snapshot(self, code: str) -> Snapshot | None:
        async with self.session_factory() as db:
            repo = QueueRepository(db)
            session = await repo.get_session(code)
            if session is None:
                return None
            entries = await repo.list_open_entries(session.id)
            return Snapshot.build(
                session.code,
                session.title,
                session.group_name,
                session.status,
                session.avg_service_seconds,
                entries,
                session.join_open,
                QueueFlags.of(session),
                await repo.count_served(session.id),
            )

    async def student_view_by_entry(self, entry_id: str) -> MyEntryOut | None:
        async with self.session_factory() as db:
            service_row = await QueueRepository(db).student_view_by_entry(entry_id)
        if service_row is None:
            return None
        return build_student_view(
            ticket=service_row.ticket,
            name=service_row.name,
            status=service_row.status,
            waiting_before=service_row.waiting_before,
            called_ticket=service_row.called_ticket,
            called_name=service_row.called_name,
            avg_service_seconds=service_row.avg_service_seconds,
            session_status=service_row.session_status,
            not_ready=service_row.not_ready,
            not_ready_count=service_row.not_ready_count,
            not_ready_until=service_row.not_ready_until,
            ready_now=service_row.ready_now,
            called_at=service_row.called_at,
            served_count=service_row.served_count,
            flags=QueueFlags(
                order_mode=service_row.order_mode,
                lottery_done=service_row.lottery_at is not None,
                ready_priority=service_row.ready_priority,
                ready_bonus_points=service_row.ready_bonus_points,
                ready_skip_questions=service_row.ready_skip_questions,
                join_open=service_row.join_open,
                waiting_count=service_row.waiting_total,
                show_names=service_row.show_student_names,
            ),
        )


gateway = LiveGateway()
hub = Hub(
    gateway.load_snapshot,
    coalesce_seconds=settings.SSE_COALESCE_SECONDS,
    max_per_session=settings.SSE_MAX_PER_SESSION,
)


def _student_rendered(view: MyEntryOut) -> Rendered:
    return view.model_dump_json(), view.status in TERMINAL_STATUSES


def student_stream(code: str, entry_id: str, heartbeat: float | None = None) -> AsyncIterator[str]:
    def render(snapshot: Snapshot) -> Rendered | None:
        view = snapshot.student_view(entry_id)
        return _student_rendered(view) if view is not None else None

    async def on_missing() -> Rendered | None:
        view = await gateway.student_view_by_entry(entry_id)
        return _student_rendered(view) if view is not None else None

    return _stream(hub, code, render, on_missing, heartbeat or settings.SSE_HEARTBEAT_SECONDS)


def teacher_stream(code: str, heartbeat: float | None = None) -> AsyncIterator[str]:
    async def on_missing() -> Rendered | None:
        return None

    return _stream(
        hub,
        code,
        lambda snapshot: (snapshot.teacher_view().model_dump_json(), False),
        on_missing,
        heartbeat or settings.SSE_HEARTBEAT_SECONDS,
    )


add_listener(hub.publish)


def cached_student_view(code: str, token_hash: str) -> MyEntryOut | None:
    """GET /me without a query: the entry is known and its session has a current snapshot.

    Only sessions someone follows live (the teacher page, students on SSE) have a snapshot;
    otherwise, or right after a change, the caller reads the database as before.
    """
    if not settings.ME_FROM_SNAPSHOT:
        return None
    entry_id = entry_index.lookup(code, token_hash)
    if entry_id is None:
        return None
    snapshot = hub.current_snapshot(code)
    if snapshot is None:
        return None
    return snapshot.student_view(entry_id)


class LiveBusControl:
    """Starts the PostgreSQL bus when LIVE_BUS=postgres (several processes)."""

    def __init__(self) -> None:
        self.bus: PostgresBus | None = None

    def start(self) -> None:
        if settings.LIVE_BUS != "postgres" or self.bus is not None:
            return
        self.bus = PostgresBus(asyncpg_dsn(settings.DATABASE_URL), hub.publish, hub.publish_all)
        add_listener(self.bus.send)
        self.bus.start()

    async def stop(self) -> None:
        if self.bus is None:
            return
        remove_listener(self.bus.send)
        await self.bus.stop()
        self.bus = None


live_bus = LiveBusControl()
