"""Text on the Transcribe page must stay clear of the unit ears.

Every rack unit loses 22px on each side to its mounting ears. The Signal
path heading, its note and the arm status used to start inside that strip.
"""
import http.cookiejar
import json
import urllib.error
import urllib.request

import pytest

pytestmark = pytest.mark.e2e

USER = ("e2e_layout_user", "e2e_layout_pass_1234")
EAR = 22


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


def test_transcribe_text_clears_the_unit_ears(page, registered_user):
    page.fill("#auth-user", registered_user[0])
    page.fill("#auth-pass", registered_user[1])
    page.click("#auth-form button:has-text('Power on')")
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)
    page.click("button[data-nav='transcribe']")
    page.wait_for_selector("#tx-arm-text", timeout=10000)
    page.wait_for_function("document.querySelector('#tx-arm-text').textContent.trim().length > 0")

    insets = page.evaluate(
        """() => ['#tx-path-note', '#tx-arm-text'].map(sel => {
            const el = document.querySelector(sel), unit = el.closest('.unit');
            const r = document.createRange(); r.selectNodeContents(el);
            const t = r.getBoundingClientRect(), u = unit.getBoundingClientRect();
            return { sel, left: t.left - u.left, right: u.right - t.right };
        })"""
    )
    for i in insets:
        assert i["left"] >= EAR and i["right"] >= EAR, i


def test_service_panel_has_no_sideways_scroll_in_a_narrow_window(page, registered_user):
    page.set_viewport_size({"width": 820, "height": 900})
    page.fill("#auth-user", registered_user[0])
    page.fill("#auth-pass", registered_user[1])
    page.click("#auth-form button:has-text('Power on')")
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)
    page.click("button[data-nav='settings']")
    page.wait_for_selector("#svc-logout", timeout=10000)
    de = "document.documentElement"
    assert page.evaluate(f"{de}.scrollWidth - {de}.clientWidth") <= 0
