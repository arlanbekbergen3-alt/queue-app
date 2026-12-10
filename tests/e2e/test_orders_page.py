import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_mobile_layout import assert_fits
from tests.e2e.test_protocol_pages import login_as

pytestmark = pytest.mark.e2e


def test_teacher_takes_a_test_payment_by_qr_and_sees_it_paid(
    page: Page, base_url, teacher_api, shot
):
    teacher = teacher_api()
    login_as(page, teacher)
    page.goto(f"{base_url}/orders")

    page.fill("#o-name", "Анна Иванова")
    page.fill("#o-desc", "Пересдача лабораторной 2")
    page.fill("#o-amount", "1 500,50")
    page.click("#o-create")
    order = page.locator("#orders .order").first
    expect(order).to_contain_text("Анна Иванова")
    expect(order.locator("[data-status]")).to_have_text("ждёт оплаты")

    order.locator("[data-action='qr']").click()
    expect(page.locator("#pay-qr")).to_be_visible()
    expect(page.locator("#pay-link")).to_contain_text("/mock-provider/pay/tp_")
    expect(page.locator("#pay-qr")).to_have_js_property("complete", True)
    assert page.locator("#pay-qr").evaluate("img => img.naturalWidth") > 0
    shot(page, "orders-qr")
    expect(order.locator("[data-status]")).to_have_text("ждёт оплаты")

    pay_url = page.locator("#pay-link").get_attribute("href")
    assert pay_url
    student = page.context.new_page()
    student.goto(pay_url)
    expect(student.locator("text=1500.50 KZT")).to_be_visible()
    student.click("button:has-text('Оплатить')")
    expect(student.locator("#result")).to_have_attribute("data-status", "paid")
    student.close()

    expect(order.locator("[data-status]")).to_have_text("оплачен", timeout=10_000)
    expect(order.locator("[data-action='qr']")).to_have_count(0)


def test_declined_payment_keeps_the_order_open_and_the_page_fits_a_phone(
    page: Page, base_url, teacher_api, api
):
    teacher = teacher_api()
    made = api.post(
        "/orders",
        headers=teacher["headers"],
        json={
            "student_name": "Студент с очень длинной фамилией Константинопольский",
            "description": "Пересдача контрольной работы по базам данных, вариант 7",
            "amount": "2000",
        },
    )
    assert made.status_code == 201, made.text
    page.set_viewport_size({"width": 360, "height": 740})
    login_as(page, teacher)
    page.goto(f"{base_url}/orders")
    order = page.locator("#orders .order").first
    order.locator("[data-action='link']").click()
    expect(page.locator("#pay-link")).to_contain_text("/mock-provider/pay/tp_")
    expect(page.locator("#pay-qr")).to_be_hidden()
    pay_url = page.locator("#pay-link").get_attribute("href")
    assert pay_url
    assert_fits(page)

    student = page.context.new_page()
    student.set_viewport_size({"width": 360, "height": 740})
    student.goto(pay_url)
    assert_fits(student)
    student.click("button:has-text('Отклонить')")
    expect(student.locator("#result")).to_have_attribute("data-status", "failed")
    student.close()

    expect(page.locator("#pay-state")).to_contain_text("отклонена", timeout=10_000)
    expect(order.locator("[data-status]")).to_have_text("ждёт оплаты")
    order.locator("[data-action='link']").click()
    expect(page.locator("#pay-link")).not_to_have_attribute("href", pay_url)
