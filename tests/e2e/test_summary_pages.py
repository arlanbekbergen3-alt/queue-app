import secrets

import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_pages import SLOW
from tests.e2e.test_protocol_pages import login_as

pytestmark = pytest.mark.e2e


def join(api, code: str, name: str) -> dict:
    response = api.post(
        f"/sessions/{code}/join", json={"name": name, "token": secrets.token_urlsafe(24)}
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_the_summary_opens_from_the_teacher_page_and_lists_who_has_to_come_back(
    page: Page, api, open_session, shot
):
    teacher = open_session("Лабораторная 3", group="ИС-22")
    code = teacher["code"]
    for name in ("Анна Иванова", "Борис Орлов", "Вера Лебедева"):
        join(api, code, name)
    called = api.post(f"/sessions/{code}/next", headers=teacher["headers"]).json()
    api.post(f"/sessions/{code}/entries/{called['id']}/done", headers=teacher["headers"])
    queue = api.get(f"/sessions/{code}/queue", headers=teacher["headers"]).json()
    boris = next(e for e in queue["entries"] if e["name"] == "Борис Орлов")
    api.post(f"/sessions/{code}/entries/{boris['id']}/skip", headers=teacher["headers"])

    login_as(page, teacher)
    page.goto("/teacher")
    page.get_by_role("button", name=code).click()
    with page.expect_popup() as popup:
        page.click("#summary-btn")
    summary = popup.value

    expect(summary.locator("#title")).to_contain_text("Лабораторная 3", timeout=SLOW)
    expect(summary.locator("#t-joined")).to_have_text("3")
    expect(summary.locator("#t-done")).to_have_text("1")
    expect(summary.locator("#unserved tr")).to_have_count(2)
    expect(summary.locator("#unserved")).to_contain_text("пропущен")
    expect(summary.locator("#unserved")).to_contain_text("Вера Лебедева")
    summary.set_viewport_size({"width": 900, "height": 900})
    shot(summary, "teacher-summary")


def test_the_summary_without_a_teacher_token_explains_how_to_open_it(page: Page, open_session):
    teacher = open_session("Зачёт")
    page.goto(f"/summary?code={teacher['code']}")
    expect(page.locator("#err")).to_contain_text("кнопкой на рабочем экране")
