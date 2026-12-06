import json

import pytest
from playwright.sync_api import expect

from services.webpush import generate_keys
from tests.e2e.test_pages import SLOW, student_join
from tests.test_webpush import AUTH

pytestmark = pytest.mark.e2e

# The push service itself (FCM, Mozilla, Apple) is out of reach in a test: the browser's
# PushManager is replaced by one that hands out a subscription with real keys, and the
# notification permission is granted.
FAKE_PUSH = """
(subscription) => {
  window.__pushCalls = [];
  // Headless Chromium answers "granted" to requestPermission but keeps reporting "denied".
  Object.defineProperty(Notification, "permission", { get: () => "granted" });
  Notification.requestPermission = async () => "granted";
  const fake = { endpoint: subscription.endpoint, toJSON: () => subscription };
  let current = null;
  PushManager.prototype.getSubscription = async function () { return current; };
  PushManager.prototype.subscribe = async function (options) {
    window.__pushCalls.push(options.userVisibleOnly);
    current = fake;
    return fake;
  };
}
"""


def test_a_student_turns_on_notifications_and_the_server_keeps_the_subscription(
    browser, live_server, open_session, api
):
    teacher = open_session("Зачёт")
    subscription = {
        "endpoint": "https://127.0.0.1:9/push/e2e",
        "keys": {"p256dh": generate_keys()[1], "auth": AUTH},
    }
    context = browser.new_context(base_url=live_server)
    page = context.new_page()
    page.add_init_script(f"({FAKE_PUSH})({json.dumps(subscription)})")
    student_join(page, teacher["code"], "Анна Иванова")

    expect(page.locator("#push-row")).to_be_visible(timeout=SLOW)
    page.check("#push-on")
    expect(page.locator("#push-note")).to_contain_text("Включено", timeout=SLOW)
    assert page.evaluate("window.__pushCalls") == [True]

    page.reload()
    expect(page.locator("#push-on")).to_be_checked(timeout=SLOW)
    page.uncheck("#push-on")
    expect(page.locator("#push-note")).to_contain_text("выключены", timeout=SLOW)
    page.reload()
    expect(page.locator("#push-on")).not_to_be_checked(timeout=SLOW)
    context.close()


def test_without_permission_the_page_explains_what_to_do(browser, live_server, open_session):
    teacher = open_session("Зачёт")
    context = browser.new_context(base_url=live_server)
    page = context.new_page()
    page.add_init_script("Notification.requestPermission = async () => 'denied';")
    student_join(page, teacher["code"], "Борис Орлов")
    expect(page.locator("#push-row")).to_be_visible(timeout=SLOW)
    page.click("#push-on")
    expect(page.locator("#push-note")).to_contain_text("запретил", timeout=SLOW)
    expect(page.locator("#push-on")).not_to_be_checked()
    context.close()
