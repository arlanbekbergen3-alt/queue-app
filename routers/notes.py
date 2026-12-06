from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from core.dependencies import CurrentTeacher, DbSession
from schemas.notes import EntryNotesOut, NoteIn, NoteOut, NoteStateIn
from services.notes import NotesService

router = APIRouter(tags=["Notes"])


async def get_notes_service(db: DbSession) -> NotesService:
    return NotesService(db)


NotesServiceDep = Annotated[NotesService, Depends(get_notes_service)]


@router.get("/students/{student_id}/notes", response_model=list[NoteOut])
async def list_notes(student_id: str, teacher: CurrentTeacher, service: NotesServiceDep):
    return await service.list(teacher.id, student_id)


@router.post(
    "/students/{student_id}/notes", response_model=NoteOut, status_code=status.HTTP_201_CREATED
)
async def add_note(
    student_id: str, data: NoteIn, teacher: CurrentTeacher, service: NotesServiceDep
):
    return await service.add(teacher.id, student_id, data.text)


@router.patch("/notes/{note_id}", response_model=NoteOut)
async def change_note(
    note_id: str, data: NoteStateIn, teacher: CurrentTeacher, service: NotesServiceDep
):
    return await service.set_resolved(teacher.id, note_id, data.resolved)


@router.delete("/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_note(note_id: str, teacher: CurrentTeacher, service: NotesServiceDep):
    await service.delete(teacher.id, note_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sessions/{code}/entries/{entry_id}/notes", response_model=EntryNotesOut)
async def entry_notes(code: str, entry_id: str, teacher: CurrentTeacher, service: NotesServiceDep):
    return await service.for_entry(teacher.id, code, entry_id)


@router.post(
    "/sessions/{code}/entries/{entry_id}/notes",
    response_model=NoteOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_entry_note(
    code: str, entry_id: str, data: NoteIn, teacher: CurrentTeacher, service: NotesServiceDep
):
    return await service.add_for_entry(teacher.id, code, entry_id, data.text)
