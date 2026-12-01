"""Browser-driven checks for keyboard access and accessible names.

Covers the controls that used to be mouse-only or unnamed: the Signal path
buttons on Transcribe, the Service panel credential inputs and toggles, the
rail's current-page marker, and the autofill attributes that keep a saved
login out of the search box and the key fields.
"""
import http.cookiejar
import json
import urllib.error
import urllib.request

import pytest

pytestmark = pytest.mark.e2e

USER = ("e2e_a11y_user", "e2e_a11y_pass_1234")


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


def _login(page, user):
    page.fill("#auth-user", user[0])
    page.fill("#auth-pass", user[1])
    page.click("#auth-form button:has-text('Power on')")
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)


def test_signal_path_is_keyboard_operable(page, registered_user):
    _login(page, registered_user)
    page.click("button[data-nav='transcribe']")
    mode = page.locator("#mfd-leftcol button[data-cat='mode']")
    mode.wait_for(timeout=5000)
    assert mode.get_attribute("aria-label") == "Mode: Auto"

    mode.focus()
    page.keyboard.press("Enter")
    # The column is rebuilt on every press; focus has to survive that.
    assert page.evaluate("document.activeElement.dataset.cat") == "mode"
    assert mode.get_attribute("aria-pressed") == "true"

    page.locator("button#mfd-btn-down").focus()
    page.keyboard.press("Enter")
    page.locator("button#mfd-btn-ok").focus()
    page.keyboard.press("Enter")
    assert mode.get_attribute("aria-label") == "Mode: Meeting"
    assert mode.get_attribute("aria-pressed") == "false"


def test_names_state_and_autofill_attributes(page, registered_user):
    _login(page, registered_user)
    assert page.locator("main.main-col").count() == 1
    assert page.locator("#toast-wrap").get_attribute("aria-live") == "polite"
    assert page.locator(".rail-btn[aria-current='page']").get_attribute("data-nav") == "dashboard"

    page.click("button[data-nav='transcripts']")
    page.wait_for_selector("#bank-search", timeout=5000)
    assert page.locator(".rail-btn[aria-current='page']").get_attribute("data-nav") == "transcripts"
    assert page.locator("#bank-search").get_attribute("autocomplete") == "off"
    for sel in ("#bank-search", "#bank-batch-filter", "#bank-sort"):
        assert page.locator(sel).get_attribute("aria-label")

    page.click("button[data-nav='settings']")
    page.wait_for_selector("#jack-input-groq", timeout=5000)
    jacks = page.locator("[id^='jack-input-']")
    assert jacks.count() >= 5
    for i in range(jacks.count()):
        assert jacks.nth(i).get_attribute("aria-label")
        expected = "new-password" if jacks.nth(i).get_attribute("type") == "password" else "off"
        assert jacks.nth(i).get_attribute("autocomplete") == expected

    for sel in ("#cleanup-denoise", "#audio-autocorrect"):
        tog = page.locator(sel)
        assert page.evaluate("s => document.querySelector(s).labels.length", sel) == 1
        before = tog.get_attribute("aria-pressed")
        assert before in ("true", "false")
        tog.click()
        assert tog.get_attribute("aria-pressed") == ("false" if before == "true" else "true")
        tog.click()
