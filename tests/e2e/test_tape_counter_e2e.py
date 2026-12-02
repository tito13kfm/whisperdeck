"""Browser-driven checks for the Deck A tape counter.

The digit math is unit-tested in tests_js/tape_counter.test.js. This covers
the wiring: the wheels follow a running job, hold when it stops, and the
Reset key zeroes them from the keyboard.
"""
import http.cookiejar
import json
import urllib.error
import urllib.request

import pytest

pytestmark = pytest.mark.e2e

USER = ("e2e_counter_user", "e2e_counter_pass_1234")

# Each wheel is a strip of ten digits moved up by 24px per digit (TC_DIGIT_PX).
READ = """() => [...document.querySelectorAll('#tape-counter .tc-strip')]
    .map(s => Math.round(-parseFloat(s.style.transform.match(/-?[\\d.]+/)[0]) / 24)).join('')"""


@pytest.fixture(scope="module")
def registered_user(live_server):
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    token = json.loads(opener.open(live_server + "/api/csrf-token", timeout=5).read()).get("token")
    req = urllib.request.Request(
        live_server + "/api/register",
        data=json.dumps({"username": USER[0], "password": USER[1]}).encode(),
        headers={"Content-Type": "application/json", "X-CSRF-Token": token},
        method="POST",
    )
    try:
        opener.open(req, timeout=5).read()
    except urllib.error.HTTPError as e:
        if e.code != 409:
            raise
    return USER


def test_counter_follows_a_run_holds_and_resets(page, registered_user):
    page.fill("#auth-user", registered_user[0])
    page.fill("#auth-pass", registered_user[1])
    page.click("#auth-form button:has-text('Power on')")
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)
    page.click("button[data-nav='transcribe']")
    page.wait_for_selector("#tape-counter", timeout=10000)

    assert page.locator("#tape-counter .tc-wheel").count() == 4
    assert page.evaluate(READ) == "0000"

    # A job that started 75 seconds ago reads 01 15.
    page.evaluate("() => { S.running = true; S.jobStartedAt = Date.now() - 75400; syncTranscribe(); }")
    assert page.evaluate(READ) == "0115"
    assert page.locator("#tape-counter").get_attribute("aria-label") == "Tape counter: 1 min 15 s"

    # Stopping holds the value, as a mechanical counter does.
    page.evaluate("() => { S.running = false; syncTranscribe(); }")
    assert page.evaluate(READ) == "0115"

    reset = page.locator("button#tape-counter-reset")
    assert reset.inner_text().strip().lower() == "reset"
    reset.focus()
    page.keyboard.press("Enter")
    assert page.evaluate(READ) == "0000"
