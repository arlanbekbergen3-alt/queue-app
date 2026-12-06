"""Notes about a student for the next time (DECISIONS.md, item 58).

Only the teacher who owns the student sees and changes them. A note is open until the
teacher marks it done; the work card on /teacher shows the open ones when the student is
called, the student card on /students shows all of them.
"""

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from core.exceptions import ConflictError, NotFoundError
from models.entry import EntryORM
from models.note import StudentNoteORM
from models.queue_session import QueueSessionORM
from models.student import StudentORM
from schemas.notes import EntryNotesOut, NoteOut
from services.identity import resolve_student
from services.queue import normalize_code

MAX_NOTES_PER_STUDENT = 100


class NotesService:
    def __init__(self, db: AsyncSession):
        self.db = db

    async def _student(self, teacher_id: str, student_id: str) -> StudentORM:
        student = await self.db.get(StudentORM, student_id)
        if student is None or student.teacher_id != teacher_id:
            raise NotFoundError("Студент не найден", code="student_not_found")
        return await resolve_student(self.db, student)

    async def _note(self, teacher_id: str, note_id: str) -> StudentNoteORM:
        note = await self.db.get(StudentNoteORM, note_id)
        if note is None or note.teacher_id != teacher_id:
            raise NotFoundError("Заметка не найдена", code="note_not_found")
        return note

    async def _notes(self, student_id: str, *, open_only: bool) -> list[NoteOut]:
        stmt = select(StudentNoteORM).where(StudentNoteORM.student_id == student_id)
        if open_only:
            stmt = stmt.where(StudentNoteORM.resolved_at.is_(None))
        stmt = stmt.order_by(
            StudentNoteORM.resolved_at.is_not(None), StudentNoteORM.created_at.desc()
        )
        return [NoteOut.model_validate(n) for n in (await self.db.execute(stmt)).scalars()]

    async def _add(
        self, teacher_id: str, student_id: str, text: str, context: str | None
    ) -> NoteOut:
        count = await self.db.scalar(
            select(func.count()).where(StudentNoteORM.student_id == student_id)
        )
        if (count or 0) >= MAX_NOTES_PER_STUDENT:
            raise ConflictError(
                "У студента слишком много заметок, удалите старые", code="notes_limit"
            )
        note = StudentNoteORM(
            student_id=student_id, teacher_id=teacher_id, text=text, context=context
        )
        self.db.add(note)
        await self.db.commit()
        return NoteOut.model_validate(note)

    async def list(self, teacher_id: str, student_id: str) -> list[NoteOut]:
        student = await self._student(teacher_id, student_id)
        return await self._notes(student.id, open_only=False)

    async def add(self, teacher_id: str, student_id: str, text: str) -> NoteOut:
        student = await self._student(teacher_id, student_id)
        return await self._add(teacher_id, student.id, text, None)

    async def set_resolved(self, teacher_id: str, note_id: str, resolved: bool) -> NoteOut:
        note = await self._note(teacher_id, note_id)
        if resolved and note.resolved_at is None:
            note.resolved_at = datetime.now(UTC)
        elif not resolved:
            note.resolved_at = None
        await self.db.commit()
        return NoteOut.model_validate(note)

    async def delete(self, teacher_id: str, note_id: str) -> None:
        await self.db.delete(await self._note(teacher_id, note_id))
        await self.db.commit()

    async def _entry_student(
        self, teacher_id: str, code: str, entry_id: str
    ) -> tuple[QueueSessionORM, StudentORM | None]:
        session = await self.db.scalar(
            select(QueueSessionORM).where(QueueSessionORM.code == normalize_code(code))
        )
        if session is None or session.teacher_id != teacher_id:
            raise NotFoundError("Session not found", code="session_not_found")
        entry = await self.db.get(EntryORM, entry_id)
        if entry is None or entry.session_id != session.id:
            raise NotFoundError("Entry not found", code="entry_not_found")
        if entry.student_id is None:
            return session, None
        student = await self.db.get(StudentORM, entry.student_id)
        return session, await resolve_student(self.db, student) if student else None

    async def for_entry(self, teacher_id: str, code: str, entry_id: str) -> EntryNotesOut:
        _, student = await self._entry_student(teacher_id, code, entry_id)
        if student is None:
            return EntryNotesOut(student_id=None, notes=[])
        return EntryNotesOut(
            student_id=student.id, notes=await self._notes(student.id, open_only=True)
        )

    async def add_for_entry(self, teacher_id: str, code: str, entry_id: str, text: str) -> NoteOut:
        session, student = await self._entry_student(teacher_id, code, entry_id)
        if student is None:
            raise ConflictError("Эта запись не связана со студентом", code="entry_without_student")
        day = session.created_at.astimezone(UTC).strftime("%d.%m.%Y")
        title = " · ".join(part for part in (session.title, session.group_name) if part)
        context = f"{title}, {day}"
        return await self._add(teacher_id, student.id, text, context[:200])
