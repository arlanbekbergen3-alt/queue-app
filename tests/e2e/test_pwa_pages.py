import pytest
from playwright.sync_api import expect

from tests.e2e.test_pages import SLOW

pytestmark = pytest.mark.e2e


def controlled(page) -> None:
    page.wait_for_function(
        "navigator.serviceWorker && navigator.serviceWorker.controller", timeout=SLOW * 2
    )


def test_the_installed_page_opens_without_a_connection_and_says_so(
    browser, live_server, open_session
):
    teacher = open_session("Зачёт")
    context = browser.new_context(base_url=live_server)
    page = context.new_page()
    page.goto("/")
    page.wait_for_function("navigator.serviceWorker.ready.then(() => true)")
    page.reload()
    controlled(page)

    context.set_offline(True)
    page.goto(f"/?code={teacher['code']}")
    expect(page.locator("#join-btn")).to_be_visible(timeout=SLOW)
    page.fill("#name", "Анна Иванова")
    page.click("#join-btn")
    expect(page.locator("#join-err")).to_contain_text("Нет связи", timeout=SLOW)

    context.set_offline(False)
    page.click("#join-btn")
    expect(page.locator("#status-badge")).to_have_text("В очереди", timeout=SLOW)
    context.close()


def test_the_install_button_appears_only_when_the_browser_offers_installation(page):
    page.goto("/")
    expect(page.locator("#install-box")).to_be_hidden()
    page.evaluate(
        """() => {
            const event = new Event("beforeinstallprompt");
            event.prompt = () => { window.__prompted = true; };
            event.userChoice = Promise.resolve({ outcome: "accepted" });
            window.dispatchEvent(event);
        }"""
    )
    expect(page.locator("#install-btn")).to_be_visible()
    page.click("#install-btn")
    expect(page.locator("#install-box")).to_be_hidden()
    assert page.evaluate("window.__prompted") is True
