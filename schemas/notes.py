from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class NoteIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)

    @field_validator("text")
    @classmethod
    def not_blank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Заметка пустая")
        return value


class NoteStateIn(BaseModel):
    resolved: bool


class NoteOut(BaseModel):
    id: str
    text: str
    context: str | None
    created_at: datetime
    resolved_at: datetime | None

    model_config = {"from_attributes": True}


class EntryNotesOut(BaseModel):
    """Notes about the student behind a queue entry, for the teacher who calls them."""

    student_id: str | None
    notes: list[NoteOut]
