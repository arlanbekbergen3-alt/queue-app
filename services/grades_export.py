import csv
import io
from dataclasses import dataclass, field
from datetime import datetime

FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


@dataclass
class GradeRow:
    ticket: int
    name: str
    attempt: int
    ended_at: datetime | None
    total: int | None
    max_points: int | None
    bonus: int
    comment: str
    points: dict[str, int] = field(default_factory=dict)


def safe_cell(value: object) -> str:
    text = "" if value is None else str(value)
    if text.startswith(FORMULA_START):
        return "'" + text
    return text


def render_grades_csv(columns: list[tuple[str, str]], rows: list[GradeRow]) -> str:
    out = io.StringIO()
    writer = csv.writer(out, delimiter=";", lineterminator="\r\n")
    writer.writerow(
        ["Талон", "Имя", "Попытка"]
        + [safe_cell(name) for _, name in columns]
        + ["Бонус", "Итог", "Максимум", "Завершена (UTC)", "Комментарий"]
    )
    for row in rows:
        writer.writerow(
            [row.ticket, safe_cell(row.name), row.attempt]
            + [row.points.get(key, "") for key, _ in columns]
            + [
                row.bonus,
                "" if row.total is None else row.total,
                "" if row.max_points is None else row.max_points,
                row.ended_at.strftime("%Y-%m-%d %H:%M") if row.ended_at else "",
                safe_cell(row.comment),
            ]
        )
    return "﻿" + out.getvalue()
