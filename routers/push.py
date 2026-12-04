from fastapi import APIRouter, Depends, Response, status

from core.config import settings
from core.dependencies import EntryToken, QueueServiceDep
from core.exceptions import ConflictError, NotFoundError
from core.ratelimit import limit_token
from models.entry import EntryORM, EntryStatus
from schemas.queue import PushKeyOut, PushSubscriptionIn, PushUnsubscribeIn
from services import push

router = APIRouter(tags=["Push"])


@router.get("/push/key", response_model=PushKeyOut)
async def push_key():
    if not push.enabled():
        return PushKeyOut(enabled=False)
    return PushKeyOut(enabled=True, public_key=settings.VAPID_PUBLIC_KEY)


@router.put(
    "/sessions/{code}/push",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(limit_token)],
)
async def subscribe(
    code: str, data: PushSubscriptionIn, token: EntryToken, service: QueueServiceDep
):
    if not push.enabled():
        raise NotFoundError("Уведомления на этом сервере не настроены", code="push_disabled")
    session_code, entry_id = await service.live_entry_id(code, token)
    entry = await service.db.get(EntryORM, entry_id)
    if entry is None or entry.status not in (EntryStatus.WAITING, EntryStatus.CALLED):
        raise ConflictError("Вы уже не в очереди", code="not_in_queue")
    await push.subscribe(service.db, entry_id, data)
    push.dispatcher.changed(session_code)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/sessions/{code}/push",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(limit_token)],
)
async def unsubscribe(
    code: str, token: EntryToken, service: QueueServiceDep, data: PushUnsubscribeIn | None = None
):
    _, entry_id = await service.live_entry_id(code, token)
    await push.unsubscribe(service.db, entry_id, data.endpoint if data else None)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
