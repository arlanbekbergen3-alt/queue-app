import pytest
from playwright.sync_api import Page, expect

from tests.e2e.test_pages import SLOW, student_join

pytestmark = pytest.mark.e2e

# Records every tone the page plays instead of making noise; reports a running context,
# as a real one is after the "join" click.
FAKE_AUDIO = """
window.__tones = [];
class FakeContext {
  constructor() { this.state = "running"; this.currentTime = 0; this.destination = {}; }
  resume() { this.state = "running"; return Promise.resolve(); }
  createGain() { return { gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} },
                          connect(node) { return node; } }; }
  createOscillator() {
    const osc = { type: "", frequency: { value: 0 }, connect(node) { return node; },
                  start() { window.__tones.push(osc.frequency.value); }, stop() {} };
    return osc;
  }
}
window.AudioContext = FakeContext;
"""


def tones(page: Page) -> list[int]:
    return page.evaluate("window.__tones")


def test_the_student_hears_and_sees_next_and_called(page: Page, api, open_session):
    teacher = open_session("Зачёт")
    page.add_init_script(FAKE_AUDIO)
    student_join(page, teacher["code"], "Анна Иванова")

    expect(page).to_have_title("Вы следующий — Очередь на сдачу", timeout=SLOW)
    assert tones(page) == [660]
    expect(page.locator("#sound-on")).to_be_checked()

    called = api.post(f"/sessions/{teacher['code']}/next", headers=teacher["headers"])
    assert called.status_code == 200, called.text

    expect(page.locator("#status-badge")).to_have_text("Вас вызвали", timeout=SLOW)
    expect(page).to_have_title("Вас вызвали — Очередь на сдачу")
    assert tones(page) == [660, 880, 1175, 880, 1175]

    entry_id = called.json()["id"]
    done = api.post(
        f"/sessions/{teacher['code']}/entries/{entry_id}/done", headers=teacher["headers"]
    )
    assert done.status_code == 200, done.text
    expect(page.locator("#status-badge")).to_have_text("Сдано", timeout=SLOW)
    expect(page).to_have_title("Очередь на сдачу")


def test_sound_can_be_switched_off_and_stays_off(page: Page, api, open_session):
    teacher = open_session("Зачёт")
    page.add_init_script(FAKE_AUDIO)
    page.add_init_script("try { localStorage.setItem('queue-sound', 'off'); } catch (e) {}")
    student_join(page, teacher["code"], "Борис Орлов")

    expect(page).to_have_title("Вы следующий — Очередь на сдачу", timeout=SLOW)
    expect(page.locator("#sound-on")).not_to_be_checked()
    api.post(f"/sessions/{teacher['code']}/next", headers=teacher["headers"])
    expect(page.locator("#status-badge")).to_have_text("Вас вызвали", timeout=SLOW)
    assert tones(page) == []

    page.check("#sound-on")
    assert tones(page) == [880]
