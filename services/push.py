"""Push notifications to students (DECISIONS.md, item 56).

The student page subscribes a browser to its queue entry. After any change in a session
(the same notify_changed the live pages follow) the dispatcher looks at who is called and
who is first among the waiting, and notifies their subscriptions once per step. Only the
process that made the change dispatches; the conditional UPDATE on last_kind keeps one
notification per step even if two processes look at the same moment.
"""

import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

import httpx
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from core.config import settings
from core.events import add_listener
from core.exceptions import ConflictError, UnprocessableError
from db.database import AsyncSessionLocal
from models.entry import EntryORM, EntryStatus
from models.push import PushSubscriptionORM
from models.queue_session import SessionStatus
from repositories.queue import QueueRepository
from schemas.queue import PushSubscriptionIn
from services import webpush

logger = logging.getLogger("queue.push")

GONE = (404, 410)
TEXTS = {
    "called": ("Вас вызвали", "Подойдите к преподавателю"),
    "next": ("Вы следующий", "Приготовьтесь: вы первый в очереди"),
}


def enabled() -> bool:
    return bool(settings.VAPID_PRIVATE_KEY and settings.VAPID_PUBLIC_KEY)


def check_keys(data: PushSubscriptionIn) -> None:
    if not data.endpoint.startswith("https://"):
        raise UnprocessableError("Адрес подписки должен быть https", code="push_invalid")
    try:
        p256dh = webpush.b64url_decode(data.keys.p256dh)
        auth = webpush.b64url_decode(data.keys.auth)
    except ValueError as exc:
        raise UnprocessableError("Ключи подписки повреждены", code="push_invalid") from exc
    if len(p256dh) != 65 or p256dh[0] != 4 or len(auth) != 16:
        raise UnprocessableError("Ключи подписки повреждены", code="push_invalid")


async def subscribe(db: AsyncSession, entry_id: str, data: PushSubscriptionIn) -> None:
    check_keys(data)
    existing = await db.scalar(
        select(PushSubscriptionORM).where(
            PushSubscriptionORM.entry_id == entry_id,
            PushSubscriptionORM.endpoint == data.endpoint,
        )
    )
    if existing is not None:
        existing.p256dh, existing.auth = data.keys.p256dh, data.keys.auth
    else:
        count = await db.scalar(
            select(func.count()).where(PushSubscriptionORM.entry_id == entry_id)
        )
        if (count or 0) >= settings.PUSH_MAX_PER_ENTRY:
            raise ConflictError("Слишком много устройств для уведомлений", code="push_limit")
        db.add(
            PushSubscriptionORM(
                entry_id=entry_id,
                endpoint=data.endpoint,
                p256dh=data.keys.p256dh,
                auth=data.keys.auth,
            )
        )
    await db.commit()


async def unsubscribe(db: AsyncSession, entry_id: str, endpoint: str | None) -> None:
    stmt = delete(PushSubscriptionORM).where(PushSubscriptionORM.entry_id == entry_id)
    if endpoint:
        stmt = stmt.where(PushSubscriptionORM.endpoint == endpoint)
    await db.execute(stmt)
    await db.commit()


@dataclass(frozen=True)
class Target:
    id: str
    endpoint: str
    p256dh: str
    auth: str
    kind: str


Sender = Callable[[webpush.Message], Awaitable[int]]


@dataclass
class PushDispatcher:
    session_factory: async_sessionmaker[AsyncSession] = AsyncSessionLocal
    sender: Sender | None = None
    sent: int = 0
    failed: int = 0
    _tasks: dict[str, asyncio.Task] = field(default_factory=dict)
    _dirty: set[str] = field(default_factory=set)
    _client: httpx.AsyncClient | None = None

    def changed(self, code: str) -> None:
        if not enabled():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = self._tasks.get(code)
        if task is not None and not task.done():
            self._dirty.add(code)
            return
        self._tasks[code] = loop.create_task(self._run(code))

    async def _run(self, code: str) -> None:
        try:
            while True:
                self._dirty.discard(code)
                await self.dispatch(code)
                if code not in self._dirty:
                    break
        except Exception:
            logger.warning("push dispatch failed for %s", code, exc_info=True)
        finally:
            self._tasks.pop(code, None)

    async def wait(self) -> None:
        """Tests: until every dispatch that has started is finished."""
        while self._tasks:
            await asyncio.gather(*list(self._tasks.values()), return_exceptions=True)

    async def _claim(self, db: AsyncSession, kind: str, entry_id: str) -> list[Target]:
        rows = await db.execute(
            update(PushSubscriptionORM)
            .where(
                PushSubscriptionORM.entry_id == entry_id,
                PushSubscriptionORM.last_kind.is_distinct_from(kind),
            )
            .values(last_kind=kind)
            .returning(
                PushSubscriptionORM.id,
                PushSubscriptionORM.endpoint,
                PushSubscriptionORM.p256dh,
                PushSubscriptionORM.auth,
            )
        )
        return [Target(r.id, r.endpoint, r.p256dh, r.auth, kind) for r in rows]

    async def dispatch(self, code: str) -> list[Target]:
        async with self.session_factory() as db:
            repo = QueueRepository(db)
            session = await repo.get_session(code)
            if session is None or session.status != SessionStatus.OPEN:
                return []
            has_any = await db.scalar(
                select(PushSubscriptionORM.id)
                .join(EntryORM, EntryORM.id == PushSubscriptionORM.entry_id)
                .where(EntryORM.session_id == session.id)
                .limit(1)
            )
            if has_any is None:
                return []
            targets: list[Target] = []
            called = await repo.get_called(session.id)
            if called is not None:
                targets += await self._claim(db, "called", called.id)
            order_known = session.order_mode != "lottery" or session.lottery_at is not None
            first = await repo.next_waiting(session.id) if order_known else None
            next_id = first.id if first is not None and not first.not_ready else None
            if next_id is not None:
                targets += await self._claim(db, "next", next_id)
            # Whoever is no longer first (a pause, "Вперёд" for someone else) is told again
            # when they are first once more.
            waiting = select(EntryORM.id).where(
                EntryORM.session_id == session.id, EntryORM.status == EntryStatus.WAITING
            )
            if next_id is not None:
                waiting = waiting.where(EntryORM.id != next_id)
            await db.execute(
                update(PushSubscriptionORM)
                .where(
                    PushSubscriptionORM.last_kind == "next",
                    PushSubscriptionORM.entry_id.in_(waiting),
                )
                .values(last_kind=None)
            )
            await db.commit()
            title = session.title
        for target in targets:
            await self._deliver(code, title, target)
        return targets

    async def _deliver(self, code: str, title: str, target: Target) -> None:
        head, body = TEXTS[target.kind]
        payload = json.dumps(
            {
                "kind": target.kind,
                "title": head,
                "body": f"{body} · {title}",
                "tag": f"queue-{code}",
                "url": f"/?code={code}",
            },
            ensure_ascii=False,
        ).encode()
        try:
            message = webpush.build_message(
                target.endpoint,
                target.p256dh,
                target.auth,
                payload,
                webpush.private_key_from(settings.VAPID_PRIVATE_KEY),
                settings.VAPID_SUBJECT,
                settings.PUSH_TTL_SECONDS,
            )
            status = await (self.sender or self._post)(message)
        except Exception:
            self.failed += 1
            logger.warning("push to %s failed", target.endpoint[:60], exc_info=True)
            return
        if status in GONE:
            async with self.session_factory() as db:
                await db.execute(
                    delete(PushSubscriptionORM).where(PushSubscriptionORM.id == target.id)
                )
                await db.commit()
        if 200 <= status < 300:
            self.sent += 1
        else:
            self.failed += 1
            logger.info("push service answered %s", status)

    async def _post(self, message: webpush.Message) -> int:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=10)
        response = await self._client.post(
            message.endpoint, content=message.body, headers=message.headers
        )
        return response.status_code

    async def close(self) -> None:
        for task in list(self._tasks.values()):
            task.cancel()
        if self._client is not None:
            await self._client.aclose()
            self._client = None


dispatcher = PushDispatcher()
add_listener(dispatcher.changed)
