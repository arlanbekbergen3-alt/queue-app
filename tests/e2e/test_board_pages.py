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


def test_the_board_opens_from_the_teacher_page_and_follows_the_queue(
    page: Page, api, open_session, shot
):
    teacher = open_session("Зачёт")
    login_as(page, teacher)
    page.goto("/teacher")
    page.get_by_role("button", name=teacher["code"]).click()
    with page.expect_popup() as popup:
        page.click("#board-btn")
    board = popup.value

    expect(board.locator("#code")).to_have_text(teacher["code"], timeout=SLOW)
    expect(board.locator("#note")).to_contain_text("Очередь пуста")

    for name in ("Анна Иванова", "Борис Орлов", "Вера Лебедева"):
        join(api, teacher["code"], name)
    expect(board.locator("#next li")).to_have_text(["№ 1", "№ 2", "№ 3"], timeout=SLOW)
    expect(board.locator("body")).not_to_contain_text("Анна")

    called = api.post(f"/sessions/{teacher['code']}/next", headers=teacher["headers"])
    assert called.status_code == 200, called.text
    expect(board.locator("#now")).to_have_text("№ 1", timeout=SLOW)
    expect(board.locator("#next li")).to_have_text(["№ 2", "№ 3"])
    expect(board.locator("#waiting")).to_have_text("Ждут: 2")
    board.set_viewport_size({"width": 1280, "height": 720})
    shot(board, "teacher-board")


def test_names_appear_on_the_board_only_when_the_teacher_shows_them(page: Page, api, open_session):
    teacher = open_session("Зачёт")
    shown = api.put(
        f"/sessions/{teacher['code']}/settings",
        headers=teacher["headers"],
        json={"show_student_names": True},
    )
    assert shown.status_code == 200, shown.text
    join(api, teacher["code"], "Анна Иванова")
    login_as(page, teacher)
    page.goto(f"/board?code={teacher['code']}")

    expect(page.locator("#next li")).to_contain_text(["Анна Иванова"], timeout=SLOW)


def test_the_board_without_a_teacher_token_explains_how_to_open_it(page: Page, open_session):
    teacher = open_session("Зачёт")
    page.goto(f"/board?code={teacher['code']}")

    expect(page.locator("#note")).to_contain_text("рабочем экране преподавателя")
    expect(page.locator("#now")).to_have_text("—")


def test_the_board_shows_the_lottery_fingerprint_while_students_sign_up(
    page: Page, api, open_session
):
    teacher = open_session("Зачёт", order_mode="lottery")
    join(api, teacher["code"], "Анна Иванова")
    commitment = api.get(f"/sessions/{teacher['code']}").json()["lottery_commitment"]
    login_as(page, teacher)
    page.goto("/teacher")
    page.get_by_role("button", name=teacher["code"]).click()
    with page.expect_popup() as popup:
        page.click("#board-btn")
    board = popup.value

    expected = " ".join(commitment[i : i + 4] for i in range(0, 16, 4))
    expect(board.locator("#lottery-hash")).to_have_text(expected, timeout=SLOW)
    shuffled = api.post(f"/sessions/{teacher['code']}/lottery", headers=teacher["headers"])
    assert shuffled.status_code == 200, shuffled.text
    expect(board.locator("#lottery")).to_be_hidden(timeout=SLOW)
