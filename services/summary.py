"""Summary of one session after the lesson (DECISIONS.md, item 55).

Grades are analysed on /protocol; this page answers the questions about the queue itself:
how many came and were heard, how long it took, and who has to come back next time.
"""

from datetime import datetime
from statistics import median

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from models.entry import EntryORM, EntryStatus
from models.protocol import SubmissionORM, SubmissionStatus
from models.queue_session import QueueSessionORM
from repositories.queue import QueueRepository
from schemas.queue import SummaryGradesOut, SummaryOut, SummaryPersonOut, SummaryTimesOut
from services.identity import name_key

# A student who left or was skipped and later came back and finished is not "unserved".
UNSERVED = (EntryStatus.WAITING, EntryStatus.CALLED, EntryStatus.SKIPPED, EntryStatus.LEFT)


def _seconds(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None:
        return None
    return max(0, round((end - start).total_seconds()))


def _times(values: list[int]) -> SummaryTimesOut:
    if not values:
        return SummaryTimesOut()
    return SummaryTimesOut(
        count=len(values),
        mean=round(sum(values) / len(values)),
        median=round(median(values)),
        max=max(values),
    )


def build_summary(
    session: QueueSessionORM,
    entries: list[EntryORM],
    submissions: list[SubmissionORM],
    undo_count: int = 0,
) -> SummaryOut:
    count = {status: 0 for status in EntryStatus}
    for entry in entries:
        count[EntryStatus(entry.status)] += 1
    finished = {name_key(e.name) for e in entries if e.status == EntryStatus.DONE}
    unserved = sorted(
        (e for e in entries if e.status in UNSERVED and name_key(e.name) not in finished),
        key=lambda e: e.ticket,
    )
    seen: set[str] = set()
    people = []
    for entry in unserved:
        key = name_key(entry.name)
        if key in seen:
            continue
        seen.add(key)
        people.append(SummaryPersonOut(ticket=entry.ticket, name=entry.name, status=entry.status))

    done = [e for e in entries if e.status == EntryStatus.DONE]
    answer = [s for e in done if (s := _seconds(e.called_at, e.finished_at)) is not None]
    wait = [s for e in entries if (s := _seconds(e.joined_at, e.called_at)) is not None]
    calls = [e.called_at for e in entries if e.called_at is not None]
    ends = [e.finished_at for e in done if e.finished_at is not None]
    first_call = min(calls) if calls else None
    last_finish = max(ends) if ends else None
    working = _seconds(first_call, last_finish)
    per_hour = round(len(done) * 3600 / working, 1) if working and working >= 60 else None

    graded = [
        s
        for s in submissions
        if s.status == SubmissionStatus.COMPLETED and s.total_points is not None
    ]
    grades = None
    if session.assignment_id is not None:
        totals = [s.total_points or 0 for s in graded]
        grades = SummaryGradesOut(
            completed=len(graded),
            mean_points=round(sum(totals) / len(totals), 1) if totals else None,
            max_points=max((s.max_points or 0 for s in graded), default=None),
        )

    return SummaryOut(
        code=session.code,
        title=session.title,
        group=session.group_name,
        status=session.status,
        created_at=session.created_at,
        closed_at=session.closed_at,
        first_call_at=first_call,
        last_finish_at=last_finish,
        joined=len({name_key(e.name) for e in entries}),
        entries=len(entries),
        done=count[EntryStatus.DONE],
        skipped=count[EntryStatus.SKIPPED],
        left=count[EntryStatus.LEFT],
        waiting=count[EntryStatus.WAITING] + count[EntryStatus.CALLED],
        not_ready_marks=sum(e.not_ready_count for e in entries),
        undo_count=undo_count,
        answer_seconds=_times(answer),
        wait_seconds=_times(wait),
        per_hour=per_hour,
        deadline_at=session.deadline_at,
        unserved=people,
        grades=grades,
    )


async def session_summary(db: AsyncSession, session: QueueSessionORM) -> SummaryOut:
    repo = QueueRepository(db)
    entries = await repo.session_entries(session.id)
    submissions = list(
        (
            await db.execute(select(SubmissionORM).where(SubmissionORM.session_id == session.id))
        ).scalars()
    )
    undo_count = sum(1 for e in await repo.list_events(session.id) if e.kind == "undo")
    return build_summary(session, entries, submissions, undo_count)
