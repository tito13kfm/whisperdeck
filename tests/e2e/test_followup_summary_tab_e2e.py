"""Browser-driven e2e tests for the Follow-up session on the Summary tab
(issue #253, docs/plans/14-followup-session.md).

Driven through the real served page (rack.min.js via static/index.html).
Jobs are seeded straight into the live server's database, the same way
tests/e2e/test_voice_dump_review_tab_e2e.py does, so no LLM call is made.

Tests 2-5 share ONE seeded transcript and build on each other in file order
(draft -> saved draft -> review -> saved review -> finalized). Do not shuffle.
"""
import http.cookiejar
import json
import urllib.error
import urllib.request

import pytest

pytestmark = pytest.mark.e2e

USER = ("e2e_followup_test_user", "e2e_followup_pass_123")

PRIVACY_NOTE = (
    "Private items are excluded from the follow-up rewrite, so the model is never asked to "
    "restate or expand them. This is not end-to-end privacy: the meeting transcript is sent to "
    "your configured provider by every LLM feature, and both follow-up phases include a "
    "transcript excerpt."
)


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


def _login(page):
    page.fill("input[name='username'], #username, input[type='text']", USER[0])
    page.fill("input[type='password']", USER[1])
    page.click("button[type='submit'], button:has-text('Sign'), button:has-text('Log')")
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)


def _watch_errors(page):
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
    return errors


def _seed_meeting(title, kind="meeting", with_summary=True):
    """A completed transcript plus a Summary row. Returns (transcript_id,
    snapshot) where snapshot is the real summary_snapshot() of that row."""
    import app as app_module
    from database import Summary, Transcript, User
    from services.followups import summary_snapshot

    session = app_module.SessionLocal()
    try:
        user = session.query(User).filter(User.username == USER[0]).first()
        assert user is not None, "register the test user before seeding"
        t = Transcript(user_id=user.id, title=title, filename="f.mp3",
                       status="completed", full_text="x", segments=[], kind=kind)
        session.add(t)
        session.commit()
        snapshot = None
        if with_summary:
            s = Summary(
                transcript_id=t.id, short_summary="Weekly sync.",
                key_points=["Login is slow on mobile"],
                action_items=["Dana fixes login"],
                decisions=["Ship on Friday"],
                model="m", provider="local_llm",
            )
            session.add(s)
            session.commit()
            snapshot = summary_snapshot(s)
        return t.id, snapshot
    finally:
        session.close()


def _seed_job(transcript_id, result_json, status="completed"):
    import app as app_module
    from database import LlmJob, User

    session = app_module.SessionLocal()
    try:
        user = session.query(User).filter(User.username == USER[0]).first()
        job = LlmJob(user_id=user.id, transcript_id=transcript_id, kind="followup",
                     status=status, provider="local_llm", model="m", result_json=result_json)
        session.add(job)
        session.commit()
        return job.id
    finally:
        session.close()


def _set_job(job_id, **fields):
    import app as app_module
    from database import LlmJob

    session = app_module.SessionLocal()
    try:
        job = session.get(LlmJob, job_id)
        for name, value in fields.items():
            setattr(job, name, value)
        session.commit()
    finally:
        session.close()


def _generate_result(snapshot, questions=("Which login?", "By when?")):
    """A completed generate job's result_json: real seeds, with the action
    item flagged and given clarifying questions."""
    from services.followups import seed_items_from_summary

    seeds, truncated = seed_items_from_summary(snapshot)
    assert [s["key"] for s in seeds] == ["a0", "d0", "k0"]
    seeds[0] = {**seeds[0], "needs_clarification": True, "reason": "No deadline given",
                "questions": list(questions)}
    return {"phase": "generate", "summary_snapshot": snapshot, "items": seeds, "truncated": truncated}


def _apply_result(snapshot, generate_job_id):
    def entry(key, bucket, text, item_type, private=False, answers=()):
        return {"key": key, "source_bucket": bucket, "source_index": 0, "source_text": text,
                "type": item_type, "owner": "", "due": None, "private": private, "answers": list(answers)}

    def proposal(key, bucket, text, item_type, changed, note=""):
        return {"key": key, "source_bucket": bucket, "source_index": 0, "text": text, "type": item_type,
                "owner": "", "due": None, "confidence": None, "changed": changed, "note": note}

    return {
        "phase": "apply", "generate_job_id": generate_job_id, "summary_snapshot": snapshot,
        "input": [
            entry("a0", "action_items", "Dana fixes login", "action_item",
                  answers=[{"question": "By when?", "answer": "Friday"}]),
            entry("d0", "decisions", "Ship on Friday", "decision"),
            entry("k0", "key_points", "Login is slow on mobile", "reference"),
        ],
        "proposals": [
            proposal("a0", "action_items", "Dana fixes the mobile login by Friday.", "action_item", True),
            proposal("d0", "decisions", "Ship on Friday", "decision", False),
            proposal("k0", "key_points", "Login is slow on mobile", "reference", False),
        ],
    }


def _open_summary(page, transcript_id, title, wait_for="#followup-head"):
    # navigate() does not await loadTranscriptDetail, so wait on the title.
    page.evaluate(f"navigate('detail', {transcript_id})")
    page.wait_for_function(
        "(title) => { const el = document.querySelector('#page-detail .t-title'); "
        "return el && el.textContent === title; }",
        arg=title, timeout=5000,
    )
    page.click("[data-tab='summary']")
    page.wait_for_selector(wait_for, timeout=5000)


def _followup_rows(page, transcript_id):
    return page.evaluate(f"api('/api/transcripts/{transcript_id}/followup-items').then(r => r.items)")


@pytest.fixture(scope="module")
def flow(registered_user):
    """The one transcript tests 2-5 walk through the whole follow-up."""
    transcript_id, snapshot = _seed_meeting("Follow-up flow")
    job_id = _seed_job(transcript_id, _generate_result(snapshot))
    return {"id": transcript_id, "snapshot": snapshot, "generate_job_id": job_id, "title": "Follow-up flow"}


# ── 1. the chrome is offered for completed meetings only ─────────────────


def test_followup_offered_for_meetings_only(page, registered_user):
    _login(page)
    errors = _watch_errors(page)

    meeting_id, _ = _seed_meeting("Offer check meeting")
    dictation_id, _ = _seed_meeting("Offer check dictation", kind="dictation")

    _open_summary(page, meeting_id, "Offer check meeting")
    assert page.locator("[data-dact='followup-start']").count() == 1
    assert page.locator("#followup-stale").count() == 0

    # The start route refuses anything but a meeting, so the UI must not
    # offer it there. The summary cards themselves still render.
    _open_summary(page, dictation_id, "Offer check dictation", wait_for="#detail-body .unit")
    assert page.locator("#followup-head").count() == 0
    assert page.locator("[data-dact='followup-start']").count() == 0

    assert errors == []


def test_unconfirmed_meeting_explains_why_followup_is_missing(page, registered_user):
    """A meeting whose mode detection failed has no follow-up yet. The tab
    says why and points at the Mode button, instead of showing nothing."""
    import app as app_module
    from database import Transcript

    _login(page)
    meeting_id, _ = _seed_meeting("Unconfirmed mode meeting")
    session = app_module.SessionLocal()
    try:
        session.get(Transcript, meeting_id).classification_status = "failed"
        session.commit()
    finally:
        session.close()

    _open_summary(page, meeting_id, "Unconfirmed mode meeting")
    hint = page.locator("#followup-head").inner_text()
    assert "Available once the mode is confirmed" in hint
    # One press moves off Meeting, so the hint has to say the button cycles.
    assert "cycles through the modes" in hint
    assert page.locator("[data-dact='followup-start']").count() == 0
    assert "Auto-detect failed" in page.locator("#page-detail").inner_text()

    # While detection is still running there is nothing to press, so the hint only says to wait.
    session = app_module.SessionLocal()
    try:
        session.get(Transcript, meeting_id).classification_status = "pending"
        session.commit()
    finally:
        session.close()
    _open_summary(page, meeting_id, "Unconfirmed mode meeting")
    waiting = page.locator("#followup-head").inner_text()
    assert "Available once mode detection finishes" in waiting
    assert "Press the Mode button" not in waiting


# ── 2. draft: question cards first, the rest collapsed ───────────────────


def test_draft_shows_question_cards_and_collapses_the_rest(page, flow):
    _login(page)
    errors = _watch_errors(page)
    _open_summary(page, flow["id"], flow["title"])

    cards = page.locator("div.unit[data-fu-item]")
    assert cards.count() == 1, "only the item with questions is a full card"
    assert cards.locator("[data-ffield='answer']").count() == 2
    assert "Dana fixes login" in cards.inner_text()

    rest = page.locator("#followup-rest")
    assert rest.count() == 1
    assert rest.evaluate("el => el.open") is False
    assert rest.locator("[data-fu-item]").count() == 2

    # The privacy sentence is the plan's, verbatim, on every Private control.
    titles = page.locator("label:has([data-ffield='private'])").evaluate_all("els => els.map(e => e.title)")
    assert titles and set(titles) == {PRIVACY_NOTE}

    assert errors == []


# ── 3. save draft keeps answers aligned to their questions ───────────────


def test_answering_only_the_second_question_survives_reload(page, flow):
    _login(page)
    errors = _watch_errors(page)
    _open_summary(page, flow["id"], flow["title"])

    card = page.locator("div.unit[data-fu-item]")
    card.locator("[data-ffield='answer'][data-fq='1']").fill("Friday")
    card.locator("[data-ffield='type']").select_option("decision")
    card.locator("[data-ffield='owner']").fill("Dana")
    card.locator("[data-ffield='private']").check()

    page.click("[data-dact='followup-save-draft']")
    page.wait_for_selector("text=Draft saved", timeout=5000)

    page.reload()
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)
    _open_summary(page, flow["id"], flow["title"])

    card = page.locator("div.unit[data-fu-item]")
    # The bug this guards: posting pair-form answers drops the unanswered
    # first question, and the reload then shows "Friday" under question 0.
    assert card.locator("[data-ffield='answer'][data-fq='0']").input_value() == ""
    assert card.locator("[data-ffield='answer'][data-fq='1']").input_value() == "Friday"
    assert card.locator("[data-ffield='type']").input_value() == "decision"
    assert card.locator("[data-ffield='owner']").input_value() == "Dana"
    assert card.locator("[data-ffield='private']").is_checked() is True

    assert errors == []


# ── 4. review: original above an editable rewrite, edits are savable ─────


def test_review_shows_proposals_and_saves_edits(page, flow):
    _login(page)
    errors = _watch_errors(page)
    _seed_job(flow["id"], _apply_result(flow["snapshot"], flow["generate_job_id"]))
    _open_summary(page, flow["id"], flow["title"])

    cards = page.locator("div.unit[data-fu-item]")
    assert cards.count() == 3
    first = cards.nth(0)
    assert first.locator("[data-ffield='text']").input_value() == "Dana fixes the mobile login by Friday."
    assert "Dana fixes login" in first.inner_text(), "the original line is shown above the rewrite"
    assert "REWRITTEN" in first.inner_text().upper()
    assert "UNCHANGED" in cards.nth(1).inner_text().upper()
    assert page.locator("[data-dact='followup-apply']").count() == 0, "review must not offer a second apply"

    first.locator("[data-ffield='text']").fill("Dana ships the mobile login fix by Friday.")
    cards.nth(2).locator("[data-ffield='discarded']").check()
    assert "2 of 3 will be kept" in page.locator("#followup-detail").inner_text()

    page.click("[data-dact='followup-save-draft']")
    page.wait_for_selector("text=Draft saved", timeout=5000)
    page.reload()
    page.wait_for_selector("#app-shell", state="visible", timeout=10000)
    _open_summary(page, flow["id"], flow["title"])

    cards = page.locator("div.unit[data-fu-item]")
    assert cards.nth(0).locator("[data-ffield='text']").input_value() == "Dana ships the mobile login fix by Friday."
    assert cards.nth(2).locator("[data-ffield='discarded']").is_checked() is True

    assert errors == []


# ── 5. finalize closes the card and writes the rows ──────────────────────


def test_finalize_shows_finalized_list_and_creates_rows(page, flow):
    _login(page)
    errors = _watch_errors(page)
    _open_summary(page, flow["id"], flow["title"])

    page.click("[data-dact='followup-finalize']")
    page.wait_for_selector("#styled-confirm-ok", timeout=5000)
    page.click("#styled-confirm-ok")
    # Finalize changes neither the job id nor its status, so this only
    # passes if the handler invalidates the cached review itself.
    page.wait_for_function(
        "() => { const h = document.querySelector('#followup-head'); "
        "return h && /finalized · 2 items/i.test(h.textContent); }",
        timeout=5000,
    )
    assert page.locator("[data-ffield]").count() == 0, "the finalized list is read-only"
    body = page.locator("#detail-body").inner_text()
    assert "Dana ships the mobile login fix by Friday." in body
    assert "Login is slow on mobile" in body, "the original summary cards stay"

    rows = _followup_rows(page, flow["id"])
    assert [r["text"] for r in rows] == ["Dana ships the mobile login fix by Friday.", "Ship on Friday"]

    assert errors == []


# ── 6. an all-discarded finalize is valid and closes with zero items ─────


def test_all_discarded_finalize_closes_with_no_items(page, registered_user):
    _login(page)
    errors = _watch_errors(page)
    transcript_id, snapshot = _seed_meeting("Discard all")
    gen_id = _seed_job(transcript_id, _generate_result(snapshot))
    _seed_job(transcript_id, _apply_result(snapshot, gen_id))
    _open_summary(page, transcript_id, "Discard all")

    for box in page.locator("[data-ffield='discarded']").all():
        box.check()
    page.click("[data-dact='followup-finalize']")
    page.wait_for_selector("#styled-confirm-ok", timeout=5000)
    page.click("#styled-confirm-ok")
    page.wait_for_function(
        "() => { const h = document.querySelector('#followup-head'); "
        "return h && /finalized · 0 items/i.test(h.textContent); }",
        timeout=5000,
    )
    assert "No items were kept" in page.locator("#followup-head").inner_text()
    assert _followup_rows(page, transcript_id) == []

    assert errors == []


# ── 7. stale notice compares the snapshot, and survives the apply job ────


def test_stale_notice_when_summary_was_rerun(page, registered_user):
    _login(page)
    errors = _watch_errors(page)
    transcript_id, snapshot = _seed_meeting("Stale check")
    old = {**snapshot, "created_at": "2020-01-01T00:00:00"}
    gen_id = _seed_job(transcript_id, _generate_result(old))
    _seed_job(transcript_id, _apply_result(old, gen_id))
    _open_summary(page, transcript_id, "Stale check")

    assert page.locator("#followup-stale").count() == 1
    # It is a notice, not a gate.
    assert page.locator("[data-dact='followup-finalize']").is_enabled()

    assert errors == []


# ── 8. a failed apply keeps the draft and offers Apply again ─────────────


def test_failed_apply_keeps_answers_editable(page, registered_user):
    _login(page)
    errors = _watch_errors(page)
    transcript_id, snapshot = _seed_meeting("Apply failed")
    gen_id = _seed_job(transcript_id, _generate_result(snapshot))
    failed = {k: v for k, v in _apply_result(snapshot, gen_id).items() if k != "proposals"}
    _seed_job(transcript_id, failed, status="failed")
    _open_summary(page, transcript_id, "Apply failed")

    card = page.locator("div.unit[data-fu-item]")
    assert card.count() == 1
    assert card.locator("[data-ffield='answer']").input_value() == "Friday"
    assert page.locator("[data-dact='followup-apply']").text_content() == "Apply again"

    assert errors == []


# ── 8b. what Start and Apply actually send ───────────────────────────────
# The seeded tests above never click Start or Apply (that would run a real
# LLM job). These intercept the two POSTs and pin the request shape. They
# use page_no_sw because the service worker reissues /api/* fetches from its
# own scope, where page.route() never sees them.


def test_start_posts_the_picked_provider_and_model(page_no_sw, registered_user):
    page = page_no_sw
    _login(page)
    errors = _watch_errors(page)
    transcript_id, _ = _seed_meeting("Start request")
    _open_summary(page, transcript_id, "Start request")

    sent = []

    def handle(route):
        sent.append(route.request.post_data or "")
        route.fulfill(status=200, content_type="application/json", body='{"job": null}')

    page.route(f"**/api/transcripts/{transcript_id}/followup", handle)
    page.click("[data-dact='followup-start']")
    page.wait_for_selector("#followup-go", timeout=5000)
    # The stored default is the local provider: nothing is preselected that
    # would send the transcript off this machine.
    assert page.locator("#followup-provider").input_value() == "local_llm"
    page.locator("#followup-model-text").fill("stub-model")
    page.click("#followup-go")
    page.wait_for_selector("text=Follow-up queued", timeout=5000)

    assert len(sent) == 1
    assert 'name="provider"\r\n\r\nlocal_llm' in sent[0]
    assert 'name="model"\r\n\r\nstub-model' in sent[0]
    assert errors == []


def test_apply_posts_pair_form_answers_with_the_jobs_provider(page_no_sw, registered_user):
    page = page_no_sw
    _login(page)
    errors = _watch_errors(page)
    transcript_id, snapshot = _seed_meeting("Apply request")
    _seed_job(transcript_id, _generate_result(snapshot))
    _open_summary(page, transcript_id, "Apply request")

    sent = []

    def handle(route):
        sent.append(json.loads(route.request.post_data))
        route.fulfill(status=200, content_type="application/json", body='{"job": null}')

    page.route(f"**/api/transcripts/{transcript_id}/followup/apply", handle)
    page.locator("div.unit[data-fu-item] [data-ffield='answer'][data-fq='1']").fill("Friday")
    page.click("[data-dact='followup-apply']")
    page.wait_for_selector("text=Follow-up rewrite queued", timeout=5000)

    assert len(sent) == 1
    body = sent[0]
    assert (body["provider"], body["model"]) == ("local_llm", "m")
    assert [it["key"] for it in body["items"]] == ["a0", "d0", "k0"]
    first = body["items"][0]
    assert first["answers"] == [{"question": "By when?", "answer": "Friday"}]
    assert (first["source_bucket"], first["source_index"]) == ("action_items", 0)
    assert errors == []


# ── 8c. a failed first step can be retried on a different model ──────────


def test_failed_generate_offers_retry_with_another_model(page_no_sw, registered_user):
    page = page_no_sw
    _login(page)
    errors = _watch_errors(page)
    transcript_id, snapshot = _seed_meeting("Generate failed")
    job_id = _seed_job(transcript_id, _generate_result(snapshot), status="failed")
    _set_job(job_id, error="model returned no JSON - use a non-reasoning model, see docs/LEMONADE.md")
    _open_summary(page, transcript_id, "Generate failed")

    head = page.locator("#followup-head")
    assert "FOLLOW-UP FAILED" in head.inner_text().upper()
    assert "non-reasoning model" in head.inner_text()
    assert page.locator("[data-fu-item]").count() == 0, "a failed first step has no draft to show"

    sent = []

    def handle(route):
        sent.append(route.request.post_data or "")
        route.fulfill(status=200, content_type="application/json", body='{"job": null}')

    page.route(f"**/api/transcripts/{transcript_id}/followup", handle)
    # The error says to use another model, so the failed state must let you.
    page.click("[data-dact='followup-model']")
    page.wait_for_selector("#followup-model-text", state="visible", timeout=5000)
    assert page.locator("#followup-provider").input_value() == "local_llm"
    page.locator("#followup-model-text").fill("plain-model")
    page.click("[data-dact='followup-retry']")
    page.wait_for_selector("text=Follow-up queued", timeout=5000)

    assert len(sent) == 1
    assert 'name="model"\r\n\r\nplain-model' in sent[0]
    assert errors == []


# ── 8d. a running job shows progress, then the draft, with no reload ─────


def test_running_job_turns_into_the_draft_without_reload(page, registered_user):
    _login(page)
    errors = _watch_errors(page)
    transcript_id, snapshot = _seed_meeting("Running to draft")
    result = {**_generate_result(snapshot), "truncated": True}
    job_id = _seed_job(transcript_id, result, status="running")
    _open_summary(page, transcript_id, "Running to draft", wait_for="#job-followup")

    assert "FOLLOW-UP RUNNING" in page.locator("#job-followup").inner_text().upper()
    assert page.locator("[data-fu-item]").count() == 0

    _set_job(job_id, status="completed")
    # No reload: the 2.5s detail poll has to notice the job left "active".
    page.wait_for_selector("div.unit[data-fu-item]", timeout=15000)
    assert page.locator("#job-followup").count() == 0
    assert "extra items were left out" in page.locator("#detail-body").inner_text()

    assert errors == []


# ── 9. the detail poll schedules for a running follow-up job alone ───────


def test_detail_poll_schedules_when_only_followup_job_is_running(page, registered_user):
    _login(page)
    gate = page.evaluate(
        """() => {
            const hook = window.__testDetailPoll;
            if (!hook) return { error: 'window.__testDetailPoll missing' };
            const out = {};
            for (const s of ['running', 'completed', null]) {
                hook.setDetailData({ id: 1, followup_job: s === null ? null : { status: s } });
                hook.setPage('detail');
                hook.clear();
                hook.schedule();
                out[String(s)] = hook.scheduled();
                hook.clear();
            }
            hook.setDetailData(null);
            return out;
        }"""
    )
    assert gate == {"running": True, "completed": False, "null": False}, gate
