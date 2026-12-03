"""Real-browser checks for audit findings #483, #484 and #491: state that
must not carry over between accounts or between transcripts, and the deck
auto-correct toggle starting from the saved setting.

One registered user for the whole file: /api/register is rate-limited per
client IP across the e2e session.
"""
import http.cookiejar
import json
import urllib.error
import urllib.request

import pytest

pytestmark = pytest.mark.e2e

_USER = ("e2e_audit_482_user", "e2e_audit_482_pass_123")


@pytest.fixture(scope="module")
def registered_user(live_server):
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    csrf_token = json.loads(opener.open(live_server + "/api/csrf-token", timeout=5).read()).get("token")
    req = urllib.request.Request(
        live_server + "/api/register",
        data=json.dumps({"username": _USER[0], "password": _USER[1]}).encode(),
        headers={"Content-Type": "application/json", "X-CSRF-Token": csrf_token},
        method="POST",
    )
    try:
        opener.open(req, timeout=5).read()
    except urllib.error.HTTPError as e:
        if e.code != 409:
            raise
    return _USER


def _login(page, username, password):
    page.fill("input[name='username'], #username, input[type='text']", username)
    page.fill("input[type='password']", password)
    page.click("button[type='submit'], button:has-text('Sign'), button:has-text('Log')")
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)


def _seed_transcript(username, title):
    import app as app_module
    from database import Transcript, User

    session = app_module.SessionLocal()
    try:
        user = session.query(User).filter(User.username == username).first()
        t = Transcript(
            user_id=user.id, title=title, filename="f.mp3", status="completed",
            full_text="one two three", kind="meeting",
            segments=[{"start": i, "end": i + 1, "text": w, "speaker": "Speaker 1"}
                      for i, w in enumerate(["one", "two", "three"])],
        )
        session.add(t)
        session.commit()
        return t.id
    finally:
        session.close()


def _goto_detail(page, transcript_id, title):
    page.evaluate(f"navigate('detail', {transcript_id})")
    page.wait_for_function(
        "(title) => { const el = document.querySelector('#page-detail .t-title'); "
        "return el && el.textContent === title; }",
        arg=title, timeout=5000,
    )


def test_saved_auto_correct_is_loaded_and_logout_clears_job_inputs(page, registered_user):
    _login(page, *registered_user)
    # #491: the saved setting defaults to on, the deck toggle must agree.
    assert page.evaluate("S.autoCorrect") is True

    page.evaluate("navigate('transcribe')")
    page.wait_for_function("S.providers.length > 0", timeout=10000)
    page.evaluate("S.advTitle = 'first user title'; S.advContext = 'first user context'; "
                  "S.advSpeakerCount = 3; S.advTemperature = 4; S.batchFilter = 'with-batch'")

    page.evaluate("logout()")
    page.wait_for_selector("#page-login", state="visible", timeout=10000)
    # #483: nothing typed by this account is left for the next one.
    assert page.evaluate(
        "[S.advTitle, S.advContext, S.advSpeakerCount, S.advTemperature, S.batchFilter, S.providers.length]"
    ) == ["", "", None, 0, "", 0]

    # The next sign-in gets a fresh provider list and the saved toggle again.
    _login(page, *registered_user)
    assert page.evaluate("S.autoCorrect") is True
    page.evaluate("navigate('transcribe')")
    page.wait_for_function("S.providers.length > 0", timeout=10000)


def test_ticked_lines_do_not_carry_to_another_transcript(page, registered_user):
    first = _seed_transcript(registered_user[0], "Audit 484 first")
    second = _seed_transcript(registered_user[0], "Audit 484 second")
    _login(page, *registered_user)

    _goto_detail(page, first, "Audit 484 first")
    page.click("#select-mode-btn")
    page.check("[data-seg-select='1']")
    assert page.locator("#retag-selected-btn").text_content() == "Re-tag selected (1)"

    _goto_detail(page, second, "Audit 484 second")
    assert page.locator("[data-seg-select]").count() == 0
    assert page.locator("#retag-selected-btn").count() == 0
    assert page.locator("#select-mode-btn").text_content() == "Select lines…"


def _open_bulk_with_a_file(page):
    # The Bulk settings row only renders once a file is loaded.
    page.evaluate("navigate('bulk')")
    page.wait_for_selector("#bulk-file-input", state="attached", timeout=10000)
    page.set_input_files("#bulk-file-input", files=[
        {"name": "a.mp3", "mimeType": "audio/mpeg", "buffer": b"x"}])
    page.wait_for_selector("#bulk-language", timeout=10000)


def test_bulk_language_picker_saves_the_iso_code(page, registered_user):
    """#482: German was saved and sent as "ge"."""
    _login(page, *registered_user)
    _open_bulk_with_a_file(page)
    page.select_option("#bulk-language", label="German")
    assert page.evaluate("S.bulkDefaults.language") == "de"
    # The picker saves on change; wait for the server to hold the new value.
    for _ in range(40):
        if page.evaluate("api('/api/settings').then(s => s.bulk_defaults.language)") == "de":
            break
        page.wait_for_timeout(250)
    else:
        pytest.fail("the server never stored 'de' as the bulk default language")

    page.reload()
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)
    _open_bulk_with_a_file(page)
    assert page.evaluate("document.querySelector('#bulk-language').selectedOptions[0].textContent") == "German"