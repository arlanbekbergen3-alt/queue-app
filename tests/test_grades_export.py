import csv
import io
from datetime import UTC, datetime

import pytest

from services.grades_export import GradeRow, render_grades_csv, safe_cell
from tests.test_protocol import API, call_next, full_scores


def parse(text: str) -> list[list[str]]:
    assert text.startswith("﻿")
    return list(csv.reader(io.StringIO(text[1:]), delimiter=";"))


async def export(client, ctx, headers=None):
    return await client.get(
        f"{API}/sessions/{ctx['code']}/grades.csv", headers=headers or ctx["headers"]
    )


@pytest.mark.asyncio
async def test_the_owner_downloads_completed_grades_with_names_and_criteria(client, setup):
    ctx = await setup("export_owner", students=2)
    for points in (4, 2):
        sub = await call_next(client, ctx)
        r = await client.post(
            f"{API}/submissions/{sub['id']}/complete",
            headers=ctx["headers"],
            json=full_scores(ctx, points),
        )
        assert r.status_code == 200, r.text

    response = await export(client, ctx)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert f"grades-{ctx['code']}.csv" in response.headers["content-disposition"]
    rows = parse(response.text)
    assert rows[0] == [
        "Талон",
        "Имя",
        "Попытка",
        "Код",
        "Защита",
        "Бонус",
        "Итог",
        "Максимум",
        "Завершена (UTC)",
        "Комментарий",
    ]
    assert [row[:4] + row[4:8] for row in rows[1:]] == [
        ["1", "export_owner-s0", "1", "4", "4", "0", "8", "10"],
        ["2", "export_owner-s1", "1", "2", "2", "0", "4", "10"],
    ]
    assert rows[1][9] == "ok"


@pytest.mark.asyncio
async def test_open_and_cancelled_submissions_are_not_exported(client, setup):
    ctx = await setup("export_open")
    await call_next(client, ctx)

    rows = parse((await export(client, ctx)).text)

    assert rows[1:] == []


@pytest.mark.asyncio
async def test_another_teacher_gets_404(client, setup, make_teacher):
    ctx = await setup("export_owner2")
    stranger = await make_teacher("export_stranger")

    response = await export(client, ctx, headers=stranger)

    assert response.status_code == 404
    assert response.json()["code"] == "session_not_found"


@pytest.mark.asyncio
async def test_export_requires_a_token(client, setup):
    ctx = await setup("export_anon")

    response = await client.get(f"{API}/sessions/{ctx['code']}/grades.csv")

    assert response.status_code == 401


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('=HYPERLINK("x")', '\'=HYPERLINK("x")'),
        ("+7", "'+7"),
        ("-1", "'-1"),
        ("@SUM(A1)", "'@SUM(A1)"),
        ("Анна", "Анна"),
        (None, ""),
    ],
)
def test_cells_that_spreadsheets_would_run_as_formulas_are_neutralised(value, expected):
    assert safe_cell(value) == expected


def test_a_missing_criterion_score_leaves_an_empty_cell_and_semicolons_are_quoted():
    rows = [
        GradeRow(
            ticket=3,
            name="Ким; Алина",
            attempt=2,
            ended_at=datetime(2026, 12, 1, 9, 5, tzinfo=UTC),
            total=5,
            max_points=10,
            bonus=1,
            comment="",
            points={"a": 5},
        )
    ]

    parsed = parse(render_grades_csv([("a", "Код"), ("b", "Защита")], rows))

    assert parsed[1] == ["3", "Ким; Алина", "2", "5", "", "1", "5", "10", "2026-12-01 09:05", ""]
