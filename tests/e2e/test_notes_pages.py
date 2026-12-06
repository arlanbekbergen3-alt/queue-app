import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_pages import SLOW, teacher_login

pytestmark = pytest.mark.e2e


def call_first(page: Page, code: str) -> None:
    page.get_by_role("button", name=code).click()
    page.click("#next-btn")
    expect(page.locator("#work-card")).to_be_visible(timeout=SLOW)


def test_a_note_from_one_lesson_shows_up_when_the_student_is_called_next_time(
    page: Page, api, open_session
):
    first = open_session("Лаб 2", group="ИВТ-21", session_mode="queue_only")
    join = {"name": "Анна Иванова", "token": "a" * 20}
    assert api.post(f"/sessions/{first['code']}/join", json=join).status_code == 200

    teacher_login(page, first["username"], first["password"])
    call_first(page, first["code"])
    page.fill("#work-notes input", "Обещала доделать пункт 3")
    page.keyboard.press("Enter")
    expect(page.locator("#work-notes .note")).to_contain_text("пункт 3", timeout=SLOW)
    page.click("#work-card button:has-text('Сдал'), #entries button:has-text('Сдал')")

    second = api.post(
        "/sessions",
        json={"title": "Лаб 3", "group": "ИВТ-21", "session_mode": "queue_only"},
        headers=first["headers"],
    ).json()
    again = {"name": "Анна Иванова", "token": "b" * 20}
    assert api.post(f"/sessions/{second['code']}/join", json=again).status_code == 200
    page.reload()
    expect(page.locator("#app-view")).to_be_visible(timeout=SLOW)
    call_first(page, second["code"])
    note = page.locator("#work-notes .note")
    expect(note).to_contain_text("Обещала доделать пункт 3", timeout=SLOW)
    expect(note).to_contain_text("Лаб 2 · ИВТ-21")

    note.get_by_role("button", name="Выполнено").click()
    expect(page.locator("#work-notes .note")).to_have_count(0, timeout=SLOW)

    page.goto("/students")
    page.locator("#students > div", has_text="Анна Иванова").first.click()
    expect(page.locator("#c-notes")).to_contain_text("✓ Обещала доделать пункт 3", timeout=SLOW)
    page.fill("#c-note", "Спросить про тесты")
    page.click("#c-note-add")
    expect(page.locator("#c-notes")).to_contain_text("📝 Спросить про тесты", timeout=SLOW)
