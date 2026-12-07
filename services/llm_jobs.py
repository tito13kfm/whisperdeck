"""Background LLM jobs — correction and summary runs against transcripts.

Mirrors the transcription queue's shape (pending rows claimed by a worker
loop, commit-before-await) but runs in its own loop so a minutes-long
correction can't starve chunk dispatch. Each job executes in its own DB
session; the only cross-session signal is the status column (cancel flips
it, the runner re-reads it between batches).
"""
import asyncio
import datetime

from sqlalchemy import func

from database import LlmJob, Transcript, VoiceProfile, utcnow_naive
from services.audio_prep import extract_clips_concat, extract_segment_clips
from services.queue import MAX_ATTEMPTS, _retry_eligible
from services.voice_id import voice_id_service

ACTIVE_STATUSES = ("pending", "running")
TERMINAL_LLM_STATUSES = ("completed", "failed", "cancelled")

VALID_KINDS = (
    "correction", "summary", "rediarize", "voice_match",
    "format_markdown", "format_email", "format_coding_prompt", "classify_intent",
    "voice_note", "voice_dump", "tagging", "assistant", "classify_pipeline",
    "followup",
)
# Auto-retry (issue #14) is scoped to network-dependent kinds only —
# correction/summary/format_*/classify_intent call a provider API and can
# fail transiently. rediarize/voice_match are local CPU-bound compute
# (diarization clustering, voice-embedding extraction); a failure there is
# far more likely to be deterministic (bad audio, missing backend, no
# enrolled voices) than transient, so blindly retrying up to MAX_ATTEMPTS
# would just re-run expensive local inference against the same failure. See
# "Open Design Questions" in
# docs/superpowers/plans/2026-07-07-queue-audit-llmjob-auto-retry.md
# if reconsidering.
#
# `followup` (issue #253) is a third deliberate exclusion, and the only
# network-bound one. The sweep below filters on status and kind alone — it has
# no phase awareness, so it cannot retry a failed generate while leaving a
# failed apply alone. Resurrecting a failed apply is destructive: `apply_failed`
# is a draft-editable state whose draft is read from result_json["input"], and
# _retry_eligible flips the row back to pending ~10s later. The user edits for
# half a minute, their Apply 409s because the latest job is no longer
# draft-editable, and the resurrected job completes against the pre-edit input.
# A parse failure is deterministic besides. Both Retry paths still cover a
# transient generate failure. See docs/plans/14-followup-session.md.
AUTO_RETRY_KINDS = ("correction", "summary", "format_markdown", "format_email", "format_coding_prompt", "classify_intent", "voice_note", "voice_dump", "tagging", "assistant", "classify_pipeline")
# Two independent concurrency pools, capped separately (issue #14): I/O-bound
# kinds are provider API calls (bounded by provider rate limits, not local
# resources), CPU-bound kinds are local compute (diarization clustering /
# embedding extraction) and stay small so they don't fight each other for
# the same CPU. IO_KINDS/CPU_KINDS must partition VALID_KINDS exactly — see
# test_io_cpu_pools_partition_valid_kinds.
IO_KINDS = ("correction", "summary", "format_markdown", "format_email", "format_coding_prompt", "classify_intent", "voice_note", "voice_dump", "tagging", "assistant", "classify_pipeline", "followup")
CPU_KINDS = ("rediarize", "voice_match")
_MAX_CONCURRENT_IO_JOBS = 2
_MAX_CONCURRENT_CPU_JOBS = 1

# One threshold for both the identify_detailed call and the similarity summary
# reported back to the user — the reported min/mean/max are only interpretable
# against the cutoff they were selected by, so the two must never drift apart.
VOICE_MATCH_THRESHOLD = 0.65


def serialize_llm_job(job: LlmJob, include_result: bool = False) -> dict:
    data = {
        "id": job.id,
        "kind": job.kind,
        "transcript_id": job.transcript_id,
        "status": job.status,
        "progress": {"done": job.progress_done or 0, "total": job.progress_total or 0},
        "provider": job.provider,
        "model": job.model,
        "error": job.error,
        "will_retry": bool(
            job.status == "failed"
            and job.kind in AUTO_RETRY_KINDS
            # attempts increments at claim time, before the run — a job that
            # never ran (a precondition failure, e.g. "no API key saved") has
            # attempts=0 and the resurrection sweep's own query requires
            # attempts >= 1, so it's never retried despite this kind being
            # in AUTO_RETRY_KINDS. See _claim_llm_jobs' eligible_failed query.
            and 1 <= (job.attempts or 0) < MAX_ATTEMPTS
        ),
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "updated_at": job.updated_at.isoformat() if job.updated_at else None,
    }
    # Opt-in, not default: this serializer also backs /api/jobs and every
    # transcript row in the list payload, and result_json for correction /
    # summary / voice_dump carries whole documents. Only callers that need a
    # small, renderable result (voice_match's similarity summary) ask for it.
    # Key name matches the /runs/{kind} endpoint's own "result" field.
    if include_result:
        data["result"] = job.result_json
    return data


def get_active_job(db, transcript_id: int | None, kind: str,
                   user_id: int | None = None) -> LlmJob | None:
    q = db.query(LlmJob).filter(
        LlmJob.transcript_id == transcript_id,
        LlmJob.kind == kind,
        LlmJob.status.in_(ACTIVE_STATUSES),
    )
    # A transcript already belongs to one user. A job without one (assistant)
    # does not, so without this filter it would match every user's job (#477).
    if transcript_id is None and user_id is not None:
        q = q.filter(LlmJob.user_id == user_id)
    return q.first()


def latest_job(db, transcript_id: int | None, kind: str) -> LlmJob | None:
    return (
        db.query(LlmJob)
        .filter(LlmJob.transcript_id == transcript_id, LlmJob.kind == kind)
        .order_by(LlmJob.id.desc())
        .first()
    )


def enqueue_llm_job(db, user_id: int, transcript_id: int | None, kind: str,
                    provider: str, model: str, error: str | None = None,
                    result_json: dict | None = None) -> LlmJob:
    """One active job per transcript+kind — returns the existing one instead
    of stacking duplicates. `error` pre-fails the job (e.g. 'no key saved')
    so the skip is visible and rerunnable in the queue.

    `result_json` seeds the job's input in the *insert* commit. The assistant
    handoff's enqueue-then-write-result_json pattern has a real gap — a worker
    can claim the job between the two commits and see no input — and follow-up
    (issue #253) cannot tolerate it, because its phase, snapshot and seeds are
    the whole job. Passing it here closes the window.

    When `result_json` is supplied and an active job already exists, this
    raises instead of returning that job: silently dropping the payload is how
    a caller ends up with a job the dispatcher fails as "has no input".
    """
    if kind not in VALID_KINDS:
        raise ValueError(f"Unknown LLM job kind: {kind}")
    existing = get_active_job(db, transcript_id, kind, user_id=user_id)
    if existing:
        if result_json is not None:
            raise ValueError(f"active {kind} job already exists")
        return existing
    job = LlmJob(
        user_id=user_id, transcript_id=transcript_id, kind=kind,
        provider=provider, model=model,
        status="failed" if error else "pending", error=error,
        result_json=result_json,
    )
    db.add(job)
    db.commit()
    return job


def reset_stuck_llm_jobs(db) -> int:
    """Startup reconciliation: an LlmJob left 'running' means the process
    died mid-job. attempts was already incremented before the crashed
    await (see the claim loop in _claim_llm_jobs), so land it on 'failed'
    and let the normal sweep + _retry_eligible backoff resurrect it (for
    AUTO_RETRY_KINDS) — never straight back to 'pending'. Mirrors
    reset_stuck_transcription_jobs' identical reasoning for TranscriptionJob."""
    stuck = db.query(LlmJob).filter(LlmJob.status == "running").all()
    # The only status writer that does NOT need _transition's compare-and-set:
    # this runs inside lifespan startup (app.py, before llm_worker_loop is
    # spawned), so there is no worker, no cancel endpoint and no retry sweep to
    # race with — every "running" row it sees belongs to the process that died.
    # Exempt by lifecycle, not by luck; if it ever moves later in startup it
    # needs the same treatment as the others.
    for job in stuck:
        job.status = "failed"
        job.error = "Interrupted by server restart"
    db.commit()
    return len(stuck)


def dismiss_llm_job(db, user_id: int, job_id: int) -> LlmJob:
    """Hide a terminal job from the Queue screen. Non-destructive — the row
    (and any correction/summary text already merged into the transcript)
    is untouched, only `dismissed` flips."""
    job = db.query(LlmJob).filter(LlmJob.id == job_id, LlmJob.user_id == user_id).first()
    if not job:
        raise LookupError("Job not found")
    if job.status not in TERMINAL_LLM_STATUSES:
        raise ValueError(f"Cannot dismiss a job that is still {job.status}")
    job.dismissed = True
    db.commit()
    return job


def clear_finished_llm_jobs(db, user_id: int) -> int:
    jobs = (
        db.query(LlmJob)
        .filter(
            LlmJob.user_id == user_id,
            LlmJob.status.in_(TERMINAL_LLM_STATUSES),
            LlmJob.dismissed.is_(False),
        )
        .all()
    )
    for job in jobs:
        job.dismissed = True
    db.commit()
    return len(jobs)


def _enqueue_auto(
    db,
    transcript,
    user_settings: dict,
    *,
    kind: str,
    provider_setting: str,
    model_setting: str,
    default_provider: str = "groq",
    default_model: str = "llama-3.3-70b-versatile",
    skip_message: str,
) -> LlmJob:
    """Shared helper for the auto-enqueue wrappers — read settings,
    resolve key, guard on keyless providers, enqueue."""
    from services.settings import KEYLESS_PROVIDERS, resolve_provider_key

    provider = user_settings.get(provider_setting, default_provider)
    model = user_settings.get(model_setting, default_model)
    api_key, _ = resolve_provider_key(db, transcript.user_id, provider)
    error = None
    if provider not in KEYLESS_PROVIDERS and not api_key:
        error = f"{skip_message}: no {provider} API key saved (see service panel)"
    return enqueue_llm_job(db, transcript.user_id, transcript.id, kind, provider, model, error=error)


def enqueue_auto_correction(db, transcript, user_settings: dict) -> LlmJob:
    """Auto-correct entry point for the inline and chunked-finalize paths.
    Keyless providers fail the job immediately with the skip reason (also
    recorded on the transcript so the corrected tab explains itself)."""
    provider = user_settings.get("correction_provider", "groq")
    model = user_settings.get("correction_model", "llama-3.3-70b-versatile")
    from services.settings import KEYLESS_PROVIDERS, resolve_provider_key

    api_key, _ = resolve_provider_key(db, transcript.user_id, provider)
    error = None
    if provider not in KEYLESS_PROVIDERS and not api_key:
        error = f"auto-correct skipped: no {provider} API key saved (see service panel)"
        transcript.correction_error = error
        db.commit()
        return enqueue_llm_job(
            db, transcript.user_id, transcript.id, "correction", provider, model, error=error
        )
    return _enqueue_auto(
        db,
        transcript,
        user_settings,
        kind="correction",
        provider_setting="correction_provider",
        model_setting="correction_model",
        skip_message="auto-correct skipped",
    )


def enqueue_auto_classify(db, transcript, user_settings: dict) -> LlmJob | None:
    """Auto-classify entry point for the inline and chunked-finalize paths —
    dictation transcripts only. Guesses which reformat action (Markdown /
    email / coding prompt) best fits, surfaced as a UI hint; the underlying
    classify_intent() call never raises, so this never needs an error path
    of its own beyond the usual missing-API-key skip.

    Gated on effective_kind(), not raw transcript.kind (design decision 11)
    — naturally no-ops while a pipeline classification is pending/uncertain/
    failed, same as every other capability guard."""
    from services.classification import effective_kind

    if effective_kind(transcript) != "dictation":
        return None
    return _enqueue_auto(
        db,
        transcript,
        user_settings,
        kind="classify_intent",
        provider_setting="format_provider",
        model_setting="format_model",
        skip_message="auto-classify skipped",
    )


def enqueue_auto_voice_note(db, transcript, user_settings: dict) -> LlmJob | None:
    """Auto-voice-note entry point for the inline and chunked-finalize paths
    — voice_note transcripts only. Reuses the user's `format_provider` /
    `format_model` settings (the same LLM that powers the dictation
    reformat flow, since both are LLM-only text-in/text-out). The chain
    itself never raises (classify falls back to "general", structure
    falls back to a stub body), so the only error path is the missing
    API key skip — same shape as the other auto-enqueue helpers.

    Gated on effective_kind(), not raw transcript.kind (design decision 11)
    — this is also the retroactive-trigger call site, invoked once a
    pending transcript's classification resolves to voice_note (see
    run_llm_job's classify_pipeline branch)."""
    from services.classification import effective_kind

    if effective_kind(transcript) != "voice_note":
        return None
    return _enqueue_auto(
        db,
        transcript,
        user_settings,
        kind="voice_note",
        provider_setting="format_provider",
        model_setting="format_model",
        skip_message="voice-note chain skipped",
    )


def enqueue_auto_voice_dump(db, transcript, user_settings: dict) -> LlmJob | None:
    """Auto-voice-dump entry point for the inline and chunked-finalize paths
    — voice_dump transcripts only. Reuses the user's `format_provider` /
    `format_model` settings (the same LLM that powers the dictation
    reformat flow, since both are LLM-only text-in/text-out). The chain
    itself never raises (classify falls back to "general", structure
    falls back to a stub body), so the only error path is the missing
    API key skip — same shape as the other auto-enqueue helpers.

    Gated on effective_kind(), not raw transcript.kind (design decision 11)
    — this is also the retroactive-trigger call site, invoked once a
    pending transcript's classification resolves to voice_dump (see
    run_llm_job's classify_pipeline branch)."""
    from services.classification import effective_kind

    if effective_kind(transcript) != "voice_dump":
        return None
    return _enqueue_auto(
        db,
        transcript,
        user_settings,
        kind="voice_dump",
        provider_setting="format_provider",
        model_setting="format_model",
        skip_message="voice-dump chain skipped",
    )


def enqueue_auto_tagging(db, transcript, user_settings: dict) -> LlmJob:
    """Auto-tag entry point for the inline and chunked-finalize paths —
    fires for every transcript kind. The LLM step is provider-API bound
    and never raises (services/tagging.py returns [] on any error), so
    the only error path is the missing-API-key skip — same shape as the
    other auto-enqueue helpers. Uses `format_provider`/`format_model`
    since tagging is the same flavor of pure text-in/text-out LLM work
    as the dictation reformat and voice-note chains."""
    return _enqueue_auto(
        db,
        transcript,
        user_settings,
        kind="tagging",
        provider_setting="format_provider",
        model_setting="format_model",
        skip_message="auto-tag skipped",
    )


def enqueue_pipeline_classify(db, transcript, user_settings: dict) -> LlmJob | None:
    """Studio pipeline classification entry point (issue #267). No-ops unless
    the transcript is actually awaiting classification (`classification_status
    == "pending"`) — today nothing sets that state (kind is always chosen
    explicitly at upload), so this is inert until issue #268 introduces the
    'auto' kind sentinel. Callers trigger this once the correction pass has
    finished (design decision 2: classification runs against full corrected
    text), not at upload/finalize time — see run_llm_job's 'correction'
    branch, the single call site for both inline and chunked completion."""
    if transcript.classification_status != "pending":
        return None
    from services.settings import resolve_provider_key, KEYLESS_PROVIDERS

    provider = user_settings.get("classification_provider", "local_llm")
    model = user_settings.get("classification_model", "gpt-oss-20b-mxfp4-GGUF")
    api_key, _ = resolve_provider_key(db, transcript.user_id, provider)
    error = None
    if provider not in KEYLESS_PROVIDERS and not api_key:
        error = f"classification skipped: no {provider} API key saved (see service panel)"
    return enqueue_llm_job(db, transcript.user_id, transcript.id, "classify_pipeline", provider, model, error=error)


def enqueue_post_transcription_jobs(
    db, transcript, user_settings: dict, *, auto_correct_override: bool | None = None
) -> None:
    """One shared post-transcription enqueue sequence (issue #403).

    Replaces the duplicated ~9-line blocks in
    ``app.py:_run_transcription_pipeline`` and
    ``services/queue.py:_finalize_if_done``. ``auto_correct_override``
    mirrors the inline path's caller-supplied override (``None`` falls back
    to ``user_settings["auto_correct"]``); the chunked path passes no
    override and reads straight from settings. ``should_fire_side_effects``
    stays at the ``queue.py`` call site — it is specific to the chunked
    re-finalize guard (issue #328), not a concern of this function."""
    if auto_correct_override is None:
        auto_correct = user_settings.get("auto_correct", True)
    else:
        auto_correct = auto_correct_override
    if auto_correct:
        enqueue_auto_correction(db, transcript, user_settings)
    else:
        enqueue_pipeline_classify(db, transcript, user_settings)
    enqueue_auto_classify(db, transcript, user_settings)
    from services.classification import effective_kind

    if effective_kind(transcript) == "voice_note":
        enqueue_auto_voice_note(db, transcript, user_settings)
    if effective_kind(transcript) == "voice_dump":
        enqueue_auto_voice_dump(db, transcript, user_settings)
    enqueue_auto_tagging(db, transcript, user_settings)


def cancel_llm_job(db, user_id: int, job_id: int) -> LlmJob:
    job = db.query(LlmJob).filter(LlmJob.id == job_id, LlmJob.user_id == user_id).first()
    if not job:
        raise LookupError("Job not found")
    if job.status not in ACTIVE_STATUSES:
        raise ValueError(f"Cannot cancel a job with status '{job.status}'")
    # pending dies instantly; a running correction notices between batches.
    #
    # The check above is a courtesy, not the guard — it gives the common case a
    # clear message, but a job can finish between it and the write below. That
    # window used to let a stale cancel overwrite a job that had already
    # completed, which is worse than a failed cancel: the results stayed on
    # disk while the row claimed the user had called the run off. The
    # compare-and-set is the real guard, and losing it means the job genuinely
    # finished first, so report that rather than rewriting history.
    if not _transition(db, job.id, "cancelled", expect=ACTIVE_STATUSES,
                       progress_done=0, progress_total=0):
        db.rollback()
        db.refresh(job)
        raise ValueError(f"Cannot cancel a job with status '{job.status}'")
    db.commit()
    db.refresh(job)
    return job


def rerun_llm_job(db, user_id: int, job_id: int) -> LlmJob:
    job = db.query(LlmJob).filter(LlmJob.id == job_id, LlmJob.user_id == user_id).first()
    if not job:
        raise LookupError("Job not found")
    if job.status not in ("failed", "cancelled"):
        raise ValueError(f"Can only rerun failed or cancelled jobs (this one is '{job.status}')")
    if job.kind == "voice_dump" and job.transcript_id is not None:
        # The dedicated /voice-dump/rerun route guards against reviving a
        # voice-dump chain once it's finalized, but this generic path (the
        # Queue screen's retry button) can reach any failed/cancelled job by
        # id regardless of kind, so it needs the same check - and the same
        # lock, or an unlocked check here races a concurrent finalize the
        # exact same way finalize/save-draft did before they took the lock
        # first: this could see no finalized rows, finalize commits after,
        # and this still enqueues a fresh job that resurrects after finalization.
        from database import VoiceDumpItem
        from sqlalchemy import text
        from sqlalchemy.exc import OperationalError

        try:
            db.execute(text("BEGIN IMMEDIATE"))
        except OperationalError as e:
            if "is locked" in str(e.orig or e):
                raise ValueError("Voice dump already finalized — rerun not allowed")
            raise
        if db.query(VoiceDumpItem).filter(VoiceDumpItem.transcript_id == job.transcript_id).first() is not None:
            db.rollback()
            raise ValueError("Voice dump already finalized — rerun not allowed")
    if job.kind == "followup" and job.transcript_id is not None:
        # Same lock-first shape as voice_dump above, but the "already
        # finalized" predicate is the marker on the job's own result_json —
        # NOT "any FollowupItem row on this transcript". Repeated follow-ups
        # on one transcript are allowed by design, and an all-discarded
        # finalize writes zero rows yet still closes the card, so row
        # existence is wrong in both directions.
        from sqlalchemy import text
        from sqlalchemy.exc import OperationalError

        from services.followups import FOLLOWUP_INPUT_KEYS

        try:
            db.execute(text("BEGIN IMMEDIATE"))
        except OperationalError as e:
            if "is locked" in str(e.orig or e):
                raise ValueError("Follow-up already finalized — rerun not allowed")
            raise
        # The job was loaded before the lock; a finalize that committed in
        # between is still sitting in this session's identity map as the
        # pre-finalize row (and latest_job below returns that same object
        # without repopulating it). Re-read inside the lock or the marker
        # check silently passes on exactly the race the lock is here for.
        db.refresh(job)
        latest = latest_job(db, job.transcript_id, "followup")
        if latest is None or latest.id != job.id:
            db.rollback()
            raise ValueError("Only the most recent follow-up job can be rerun")
        old_result = job.result_json or {}
        if old_result.get("finalized_at"):
            db.rollback()
            raise ValueError("Follow-up already finalized — rerun not allowed")
        # Whitelist, so `draft` and `proposals` are dropped rather than carried.
        carry = {k: old_result[k] for k in FOLLOWUP_INPUT_KEYS if k in old_result}
        if old_result.get("phase") == "apply":
            # Promote a saved draft. This path is reachable from the Queue
            # screen's generic Retry, which — unlike the Summary tab's Apply —
            # posts no items, so without this the model would silently rewrite
            # the un-edited input the user had already corrected.
            promoted = old_result.get("draft") or old_result.get("input")
            if promoted is not None:
                carry["input"] = promoted
        try:
            return enqueue_llm_job(
                db, user_id, job.transcript_id, job.kind, job.provider, job.model,
                result_json=carry,
            )
        except ValueError:
            # enqueue refuses to drop a result_json payload onto an existing
            # active job. Every other refusal in this branch rolls back first;
            # without this the BEGIN IMMEDIATE write lock is held until the
            # session is torn down.
            db.rollback()
            raise
    return enqueue_llm_job(db, user_id, job.transcript_id, job.kind, job.provider, job.model)


def _transition(db, job_id: int, new_status: str, *, expect: tuple[str, ...], **fields) -> bool:
    """Compare-and-set on `LlmJob.status`. Thin wrapper over the shared primitive.

    Every status transition on an LlmJob is a race — see
    ``services.job_transitions.transition`` for the full rationale (PR #389).
    This wrapper exists so existing imports of ``_transition`` keep working
    and so the LlmJob call sites don't need to name their own model class
    on every call. New code should import from ``services.job_transitions``
    directly.

    Computes ``updated_at`` here so a patch on
    ``services.llm_jobs.utcnow_naive`` (used by the race tests) fires
    inside the intended window — the shared function would otherwise call
    ``services.job_transitions.utcnow_naive`` instead.
    """
    if "updated_at" not in fields:
        fields["updated_at"] = utcnow_naive()
    from services.job_transitions import transition as _shared_transition

    return _shared_transition(db, LlmJob, job_id, new_status, expect=expect, **fields)


def _finish(db, job: LlmJob, status: str, error: str | None = None) -> bool:
    """Claim a terminal state — unless a cancel raced in, which always wins.

    Returns True when this call is what set the terminal state, False when a
    cancel got there first. On False the session has been rolled back: whatever
    the caller left pending is gone and must not be committed.

    Callers must leave their dependent writes pending rather than committing
    them first, which is what makes the rollback meaningful: the writes and the
    transition then land or die together. A write some service already
    committed on its own (correction's `corrected_text`, inside
    correct_transcript) is durable before this runs and no transition here can
    take it back.
    """
    claimed = _transition(db, job.id, status, expect=ACTIVE_STATUSES, error=error)
    if not claimed:
        db.rollback()
        db.refresh(job)
        if job.status == "cancelled":
            job.progress_done = 0
            job.progress_total = 0
            db.commit()
        return False
    db.commit()
    # synchronize_session=False leaves the in-session object holding the old
    # status, and callers read job.status straight after this (the correction
    # branch gates its classification enqueue on it).
    db.refresh(job)
    return True


async def run_llm_job(SessionLocal, job_id: int, transcription_service, diarization_service=None) -> None:
    """Execute one claimed (already 'running') job in its own session."""
    import os

    from services.correction import correct_transcript
    from services.reformatting import (
        format_as_markdown, format_as_email, format_as_coding_prompt, classify_intent,
    )
    from services.voice_notes import run_voice_note_chain
    from services.settings import resolve_provider_key, KEYLESS_PROVIDERS

    db = SessionLocal()
    try:
        job = db.query(LlmJob).filter(LlmJob.id == job_id).first()
        if not job:
            return
        transcript = None
        if job.transcript_id is not None:
            transcript = db.query(Transcript).filter(Transcript.id == job.transcript_id).first()
            if not transcript:
                _finish(db, job, "failed", "Transcript no longer exists")
                return

        api_key, provider_config = None, None
        if job.kind not in CPU_KINDS:  # local compute — no LLM key involved
            api_key, provider_config = resolve_provider_key(db, job.user_id, job.provider)
            if job.provider not in KEYLESS_PROVIDERS and not api_key:
                _finish(db, job, "failed", f"no {job.provider} API key saved (see service panel)")
                return

        if job.kind == "correction":
            def progress(done, total):
                db.refresh(job)
                if job.status == "cancelled":
                    return
                job.progress_done = done
                job.progress_total = total
                db.commit()

            def cancelled():
                db.refresh(job)
                return job.status == "cancelled"

            result = await correct_transcript(
                db, transcript, api_key=api_key, provider_name=job.provider,
                model=job.model, provider_config=provider_config,
                progress_cb=progress, cancel_cb=cancelled,
            )
            if result == "ok":
                job.result_json = {"corrected_text": transcript.corrected_text}
                _finish(db, job, "completed")
                # A cancel can race in between correct_transcript() returning
                # and _finish() running — _finish() detects that and leaves
                # the job 'cancelled' instead of 'completed'. Only trigger
                # classification when correction actually completed; a
                # cancelled correction must not be treated as if it
                # succeeded.
                if job.status == "completed":
                    # Classification needs the corrected text (design
                    # decision 2) — trigger it here, the one place both
                    # inline and chunked completion paths funnel through, so
                    # there's no separate call site to keep in lockstep and
                    # no risk of a duplicate enqueue (enqueue_pipeline_classify
                    # no-ops unless the transcript is actually awaiting
                    # classification).
                    from services.settings import get_user_settings
                    enqueue_pipeline_classify(db, transcript, get_user_settings(db, job.user_id))
            elif result == "failed":
                _finish(db, job, "failed", transcript.correction_error)
                # Same cancel-race guard as the "ok" branch above: only
                # trigger classification if the failure actually stuck (not
                # superseded by a concurrent cancel). Correction failing
                # must not permanently strand classification — trigger it
                # against whatever text is available (see
                # services/classification.py's _text_for_classification
                # fallback) rather than waiting on a trigger that will
                # never come (issue #268 comment 2's gap).
                if job.status == "failed":
                    from services.settings import get_user_settings
                    enqueue_pipeline_classify(db, transcript, get_user_settings(db, job.user_id))
            # 'cancelled': status already set by cancel_llm_job — leave it.
        elif job.kind == "summary":
            job.progress_total = 1
            db.commit()
            try:
                summary = await transcription_service.summarize(
                    db, job.user_id, job.transcript_id, api_key=api_key,
                    provider_name=job.provider, provider_config=provider_config,
                    model=job.model,
                )
                job.result_json = {
                    "short_summary": summary.short_summary,
                    "key_points": summary.key_points or [],
                    "action_items": summary.action_items or [],
                    "decisions": summary.decisions or [],
                }
                job.progress_done = 1
                _finish(db, job, "completed")
            except Exception as e:
                _finish(db, job, "failed", str(e))
        elif job.kind in ("format_markdown", "format_email", "format_coding_prompt"):
            job.progress_total = 1
            db.commit()
            generate = {
                "format_markdown": format_as_markdown,
                "format_email": format_as_email,
                "format_coding_prompt": format_as_coding_prompt,
            }[job.kind]
            try:
                text = await generate(
                    transcript, api_key=api_key, provider_name=job.provider,
                    provider_config=provider_config, model=job.model,
                )
                job.result_json = {"text": text}
                job.progress_done = 1
                _finish(db, job, "completed")
            except Exception as e:
                _finish(db, job, "failed", str(e))
        elif job.kind == "classify_intent":
            job.progress_total = 1
            db.commit()
            label = await classify_intent(
                transcript, api_key=api_key, provider_name=job.provider,
                provider_config=provider_config, model=job.model,
            )
            job.result_json = {"format": label}
            job.progress_done = 1
            _finish(db, job, "completed")
        elif job.kind == "classify_pipeline":
            job.progress_total = 1
            if transcript.classification_status == "override":
                # Mode already picked by hand (#471): a retry, rerun or job
                # queued before the choice must not call the classifier.
                job.result_json = {"skipped": "mode set by hand"}
                job.progress_done = 1
                _finish(db, job, "completed")
                return
            db.commit()
            from services.classification import classify_pipeline_kind, SCHEMA_VERSION
            from services.settings import get_user_settings
            user_settings = get_user_settings(db, job.user_id)
            threshold = user_settings.get("classification_confidence_threshold", 0.75)
            try:
                result = await classify_pipeline_kind(
                    transcript, api_key=api_key, provider_name=job.provider,
                    provider_config=provider_config, model=job.model,
                )
            except Exception as e:
                db.refresh(job)
                db.refresh(transcript)
                # A mode the user picked by hand while this ran is final (#471).
                if job.status != "cancelled" and transcript.classification_status != "override":
                    # A distinct 'failed' state, not left at 'pending' —
                    # 'pending' would be indistinguishable from "never
                    # attempted", but the job-level retry (AUTO_RETRY_KINDS)
                    # will flip this forward again on a successful rerun.
                    transcript.classification_status = "failed"
                    transcript.updated_at = utcnow_naive()
                    db.commit()
                _finish(db, job, "failed", str(e))
                return
            db.refresh(job)
            if job.status == "cancelled":
                return
            accepted = result["confidence"] >= threshold
            db.refresh(transcript)
            if transcript.classification_status == "override":
                # The user picked the mode by hand while this ran (#471): keep
                # their choice, record what was detected, and start nothing.
                job.result_json = {"kind": result["kind"], "confidence": result["confidence"],
                                   "accepted": False, "superseded_by_override": True}
                job.progress_done = 1
                _finish(db, job, "completed")
                return
            transcript.classification_status = "success" if accepted else "uncertain"
            transcript.classification_confidence = result["confidence"]
            transcript.classification_provenance = {
                "provider": job.provider,
                "model": job.model,
                "schema_version": SCHEMA_VERSION,
                "classified_at": utcnow_naive().isoformat(),
            }
            if accepted:
                transcript.kind = result["kind"]
            transcript.updated_at = utcnow_naive()
            job.result_json = {"kind": result["kind"], "confidence": result["confidence"], "accepted": accepted}
            job.progress_done = 1
            db.commit()
            if not _finish(db, job, "completed"):
                return
            if accepted and result["kind"] == "dictation":
                from services.settings import get_user_settings
                enqueue_auto_classify(db, transcript, get_user_settings(db, job.user_id))
            if accepted and result["kind"] == "voice_note":
                from services.settings import get_user_settings
                enqueue_auto_voice_note(db, transcript, get_user_settings(db, job.user_id))
            if accepted and result["kind"] == "voice_dump":
                from services.settings import get_user_settings
                enqueue_auto_voice_dump(db, transcript, get_user_settings(db, job.user_id))
        elif job.kind == "tagging":
            # Mirrors classify_intent: single LLM call, progress_total=1,
            # never raises (empty list is a valid completed result).
            job.progress_total = 1
            db.commit()
            from database import TranscriptTag
            from services.tagging import generate_tags
            tags = await generate_tags(
                transcript, api_key=api_key, provider_name=job.provider,
                provider_config=provider_config, model=job.model,
            )
            # Cancel can land during the LLM call. Skip the write so a
            # rerun doesn't see a half-applied state — no old rows to
            # roll back since we haven't touched the table yet.
            db.refresh(job)
            if job.status == "cancelled":
                return
            # REPLACE not append: re-tagging means a fresh set, not
            # accumulation of stale tags from prior bad runs.
            db.query(TranscriptTag).filter(
                TranscriptTag.transcript_id == transcript.id
            ).delete(synchronize_session=False)
            for tag in tags:
                db.add(TranscriptTag(transcript_id=transcript.id, tag=tag))
            job.result_json = {"tags": tags}
            job.progress_done = 1
            _finish(db, job, "completed")
        elif job.kind == "voice_note":
            # Two-call chain (classify → structure) inside one job. The
            # progress contract: progress_total = 2; progress_done flips
            # 0 → 1 between the awaits so the Queue screen shows the
            # first call as in-flight, then 1 → 2 once the structure
            # call returns. On any raise from the chain, _finish routes
            # to failed with the message. Cancellation is checked
            # between the two awaits — a cancel that lands during the
            # first call's await won't be noticed until that call
            # returns, which is the same shape as the other multi-step
            # LLM jobs in this file (the existing trade-off vs adding
            # per-token cancellation).
            job.progress_total = 2
            db.commit()
            try:
                result = await run_voice_note_chain(
                    transcript, api_key=api_key, provider_name=job.provider,
                    provider_config=provider_config, model=job.model,
                )
                # Honor a cancel that raced the second call: if the job
                # was cancelled while we awaited, leave status as
                # 'cancelled' and don't write the artifact. The
                # transcript itself is unchanged — the user can re-run.
                db.refresh(job)
                if job.status == "cancelled":
                    return
                job.progress_done = 1
                db.commit()
                # Persist the structured payload to the durable
                # VoiceNote row (one per transcript, in-place update).
                # The job's result_json carries the same payload for
                # the run-history view, mirroring how summary does it.
                from database import VoiceNote
                existing = (
                    db.query(VoiceNote)
                    .filter(VoiceNote.transcript_id == transcript.id)
                    .first()
                )
                if existing:
                    existing.note_type = result.get("type", "general")
                    existing.title = (result.get("title") or "")[:255]
                    existing.body = result.get("body", "")
                    existing.structured = result.get("structured", {})
                    existing.model = job.model
                    existing.provider = job.provider
                    existing.created_at = utcnow_naive()
                else:
                    db.add(VoiceNote(
                        user_id=transcript.user_id,
                        transcript_id=transcript.id,
                        note_type=result.get("type", "general"),
                        title=(result.get("title") or "")[:255],
                        body=result.get("body", ""),
                        structured=result.get("structured", {}),
                        model=job.model,
                        provider=job.provider,
                    ))
                job.result_json = {
                    "type": result.get("type", "general"),
                    "title": result.get("title", ""),
                    "body": result.get("body", ""),
                    "structured": result.get("structured", {}),
                }
                job.progress_done = 2
                _finish(db, job, "completed")
            except Exception as e:
                _finish(db, job, "failed", str(e))
        elif job.kind == "voice_dump":
            # Segment → structure per span → assemble items array.
            # progress_total = N spans + 1; one tick per completed
            # structure call. VoiceDumpItem rows are NOT created here
            # (that is #285, called by the finalization endpoint).
            job.progress_total = 1
            db.commit()
            try:
                from services.voice_notes import segment_voice_dump, _structure_from_text
                segments = await segment_voice_dump(
                    transcript, api_key=api_key, provider_name=job.provider,
                    provider_config=provider_config, model=job.model,
                )
                job.progress_total = len(segments) + 1
                db.commit()
                items = []
                for i, seg in enumerate(segments):
                    db.refresh(job)
                    if job.status == "cancelled":
                        return
                    result = await _structure_from_text(
                        seg["span_text"], seg.get("tentative_type", "general"),
                        api_key=api_key, provider_name=job.provider,
                        provider_config=provider_config, model=job.model,
                        include_clarifying=True,
                    )
                    items.append({
                        "index": i,
                        "type": result.get("type", "general"),
                        "title": result.get("title", ""),
                        "body": result.get("body", ""),
                        "structured": result.get("structured", {}),
                        "clarifying_questions": result.get("clarifying_questions", []),
                    })
                    job.progress_done = i + 1
                    db.commit()
                db.refresh(job)
                if job.status == "cancelled":
                    return
                job.result_json = {"items": items}
                job.progress_done = len(segments) + 1
                _finish(db, job, "completed")
            except Exception as e:
                _finish(db, job, "failed", str(e))
        elif job.kind == "followup":
            # One kind, two phases (issue #253) — result_json["phase"] says
            # which, and enqueue_llm_job(result_json=...) put it there in the
            # insert commit. No FollowupItem rows are written here; the
            # finalize route creates them from the apply job's proposals.
            job.progress_total = 1
            # Not optional, and not cosmetic: every sibling branch commits
            # before its one await point (see services/queue.py's invariant).
            # Unflushed, the Queue screen shows 0/0 for the whole run.
            db.commit()
            payload = job.result_json or {}
            phase = payload.get("phase")
            if phase not in ("generate", "apply"):
                _finish(db, job, "failed",
                        "Follow-up job has no input; start it again from the Summary tab")
                return
            try:
                from services.followups import (
                    apply_followup_answers, generate_followup_items,
                )
                if phase == "generate":
                    result_key = "items"
                    result = await generate_followup_items(
                        transcript, payload.get("items") or [],
                        api_key=api_key, provider_name=job.provider,
                        provider_config=provider_config, model=job.model,
                    )
                else:
                    result_key = "proposals"
                    result = await apply_followup_answers(
                        transcript, payload.get("input") or [],
                        api_key=api_key, provider_name=job.provider,
                        provider_config=provider_config, model=job.model,
                    )
                # Two load-bearing invariants in the next four lines:
                #
                # 1. db.refresh(job) comes BEFORE the result_json merge, and
                #    _finish comes last. _finish delegates to a bulk
                #    .update(synchronize_session=False) whose autoflush pulls a
                #    pending result_json assignment into the same transaction;
                #    assigning before the post-await refresh loses it — the
                #    hazard voice_match documents further down this function.
                # 2. Rebind, never mutate in place. result_json is a plain
                #    Column(JSON) with no MutableDict, so
                #    job.result_json["items"] = ... would not flush. The spread
                #    is also what keeps `phase`, `summary_snapshot` and `input`
                #    alive: a plain assignment loses them and every later guard
                #    (rerun carry, draft-editable, finalize) reads None.
                db.refresh(job)
                if job.status == "cancelled":
                    return
                job.result_json = {**(job.result_json or {}), result_key: result}
                job.progress_done = 1
                _finish(db, job, "completed")
            except Exception as e:
                _finish(db, job, "failed", str(e))
        elif job.kind == "rediarize":
            job.progress_total = 1
            db.commit()
            if diarization_service is None:
                _finish(db, job, "failed", "Diarization service unavailable")
                return
            if not (transcript.audio_path and os.path.exists(transcript.audio_path)):
                _finish(db, job, "failed", "No stored audio for this transcript")
                return
            from services.settings import get_user_settings
            user_settings = get_user_settings(db, job.user_id)
            try:
                merged, speaker_count, diarization_method, diarization_warning = await diarization_service.diarize_and_merge(
                    transcript.audio_path,
                    num_speakers=transcript.num_speakers,
                    segments=transcript.segments or [],
                    hf_token=user_settings.get("hf_token"),
                    stereo_audio_path=transcript.stereo_audio_path,
                )
                db.refresh(job)
                if job.status == "cancelled":
                    return
                if diarization_warning:
                    # Rediarize is the one call site that must NOT accept the
                    # heuristic rescue (issue #121): this transcript already
                    # has labels, possibly hand-corrected, and continuing would
                    # clear the relabel history and overwrite them with pause-gap
                    # guesses under a "completed" badge. Fail instead, leaving
                    # segments and undo history untouched so Rerun can retry
                    # once the pyannote problem is fixed.
                    _finish(db, job, "failed", f"Re-diarize failed: {diarization_warning}")
                    return
                # Rediarize regenerates the segmentation wholesale, so every
                # stored inverse patch (index-based, recorded against the OLD
                # segments) is now meaningless — undo would stamp stale labels
                # onto unrelated lines. Invalidate in the same commit.
                from services.relabel import clear_relabel_history, count_distinct_speakers
                clear_relabel_history(db, transcript.id)
                transcript.segments = merged
                transcript.speaker_count = count_distinct_speakers(merged)
                transcript.diarization_method = diarization_method
                # This diarization succeeded, so a "Diarization degraded"
                # note left by an earlier degraded run describes a condition
                # that no longer holds — clear only that, never someone
                # else's failure text.
                if (transcript.error or "").startswith("Diarization degraded"):
                    transcript.error = None
                transcript.updated_at = utcnow_naive()
                job.progress_done = 1
                job.result_json = {"segments": merged}
                _finish(db, job, "completed")
            except Exception as e:
                _finish(db, job, "failed", str(e))
        elif job.kind == "voice_match":
            if voice_id_service._backend == "none":
                _finish(db, job, "failed", "No voice embedding backend available")
                return
            if not (transcript.audio_path and os.path.exists(transcript.audio_path)):
                _finish(db, job, "failed", "No stored audio for this transcript")
                return
            enrolled = (
                db.query(VoiceProfile)
                .filter(VoiceProfile.user_id == job.user_id, VoiceProfile.embedding.isnot(None))
                .all()
            )
            if not enrolled:
                _finish(db, job, "failed", "No enrolled voices with clips — add a clip to a roster profile first")
                return
            # Profiles existing isn't enough: identify() skips any profile whose
            # embedding_model differs from the probe's (services/voice_id.py),
            # so a roster built by a backend that's since been swapped out
            # matches nothing while still paying for one ffmpeg extraction per
            # segment. Mirror identify()'s condition here instead: any falsy
            # embedding_model is a pre-migration wildcard (matching identify()'s
            # own `if profile.embedding_model and ...` short-circuit), and
            # compatible_embedding_models() is a deliberate superset (the
            # backend can degrade to MFCC mid-run), so this only refuses rosters
            # that provably cannot match.
            compatible = voice_id_service.compatible_embedding_models()
            if not any(not p.embedding_model or p.embedding_model in compatible for p in enrolled):
                stale = ", ".join(sorted({p.embedding_model for p in enrolled if p.embedding_model}))
                _finish(db, job, "failed",
                        f"Enrolled voices were built with {stale}, which this server's voice "
                        f"backend ({voice_id_service.backend_name}) cannot match against. "
                        f"Re-add a clip to each roster profile to rebuild it with the current backend.")
                return
            from services.settings import get_user_settings
            user_settings = get_user_settings(db, job.user_id)
            segments = transcript.segments or []
            job.progress_total = len(segments)
            job.progress_done = 0
            db.commit()
            # progress_done commits inside the loop are UI-only (the Queue
            # polls progress); the transcript write is atomic at the end.
            # A crash mid-loop leaves segments unchanged and the job landed
            # on "failed" for a manual rerun — rerun is idempotent, it
            # rebuilds new_segments from transcript.segments (issue #107).
            # A segment whose probe embedding silently fell back to MFCC, and a
            # segment where every enrolled profile was skipped for using a
            # different embedding model, both produce zero matches without
            # raising. Counted separately so "completed, nothing changed" can
            # say which of the three it was (issue #109).
            degraded = 0
            unmatchable = 0
            changed = []
            # Per matched profile name -> every similarity that picked it, kept
            # so the job can report how confident each relabel was. Without it
            # an over-matching backend that collapses distinct speakers onto one
            # profile is indistinguishable from a good match (issue #311).
            match_sims: dict[str, list[float]] = {}
            new_segments = list(segments)
            VOICE_MATCH_BATCH = 20
            # Extracted one bounded batch at a time (not the whole transcript up
            # front) so a cancel is noticed between batches rather than after
            # every remaining segment has already paid for extraction.
            clip_paths: list[str | None] = [None] * len(segments)
            cancelled_during_extraction = False
            for chunk_start in range(0, len(segments), VOICE_MATCH_BATCH):
                db.refresh(job)
                if job.status == "cancelled":
                    cancelled_during_extraction = True
                    break
                chunk = segments[chunk_start: chunk_start + VOICE_MATCH_BATCH]
                try:
                    chunk_paths = await extract_segment_clips(
                        transcript.audio_path,
                        [{"start": seg.get("start", 0), "end": seg.get("end", 0)} for seg in chunk],
                        str(os.path.dirname(transcript.audio_path)),
                        batch_size=VOICE_MATCH_BATCH,
                    )
                except Exception:
                    chunk_paths = [None] * len(chunk)
                if len(chunk_paths) != len(chunk):
                    chunk_paths = (chunk_paths + [None] * len(chunk))[:len(chunk)]
                clip_paths[chunk_start: chunk_start + len(chunk)] = chunk_paths

            if cancelled_during_extraction:
                for p in clip_paths:
                    if p:
                        try:
                            os.remove(p)
                        except OSError:
                            pass
                return

            skipped = sum(1 for p in clip_paths if p is None)

            for i, seg in enumerate(segments):
                db.refresh(job)
                if job.status == "cancelled":
                    for p in clip_paths:
                        if p:
                            try:
                                os.remove(p)
                            except OSError:
                                pass
                    return
                clip_path = clip_paths[i]
                if clip_path is None:
                    job.progress_done = i + 1
                    db.commit()
                    continue
                outcome = None
                try:
                    loop = asyncio.get_event_loop()
                    _cp = clip_path
                    def _identify():
                        return voice_id_service.identify_detailed(
                            db, job.user_id, _cp,
                            threshold=VOICE_MATCH_THRESHOLD,
                            hf_token=user_settings.get("hf_token"),
                        )
                    outcome = await loop.run_in_executor(None, _identify)
                except Exception:
                    skipped += 1
                finally:
                    try:
                        os.remove(clip_path)
                    except OSError:
                        pass
                if outcome is not None:
                    matches = outcome["matches"]
                    if outcome["degraded"]:
                        degraded += 1
                    if outcome["skipped_model_mismatch"] and not outcome["compared"]:
                        unmatchable += 1
                    if matches:
                        changed.append((i, seg.get("speaker") or ""))
                        new_segments[i] = {**seg, "speaker": matches[0]["name"]}
                        match_sims.setdefault(matches[0]["name"], []).append(
                            float(matches[0]["similarity"])
                        )
                job.progress_done = i + 1
                db.commit()
            clip_paths = []
            # The loop guard can't catch a cancel that lands during the final
            # iteration, and these writes are the ones that actually matter:
            # without this check a cancelled job still stamps every matched
            # speaker onto the transcript and records an undo entry for it. Same
            # promise the voice_note branch states outright, a cancelled job
            # leaves the transcript unchanged and the user can re-run.
            db.refresh(job)
            if job.status == "cancelled":
                return
            # Voice-match rewrites corrected_text line prefixes alongside
            # segments so undo keeps the two views in sync (issue #106 fix #2:
            # same line-anchored contract as the speaker rename path). Must
            # snapshot the before-image before rewriting and stamp the
            # after-image onto the history entry, so undo's
            # corrected_text_after guard can reject stale snapshots.
            entry = None
            if changed:
                from services.relabel import record_relabel
                # speaker_after lets undo skip entries whose segment was reordered
                # or externally replaced since the job wrote them (issue #107).
                speaker_after_map = {idx: new_segments[idx].get("speaker") or "" for idx, _ in changed}
                entry = record_relabel(
                    db, transcript, "voice_match", changed,
                    corrected_text_before=transcript.corrected_text if transcript.corrected_text else None,
                    description=f"voice match relabeled {len(changed)} lines",
                    speaker_after=speaker_after_map,
                )
            from services.relabel import count_distinct_speakers
            transcript.segments = new_segments
            if transcript.corrected_text and changed:
                from collections import Counter
                orig_counts: Counter[str] = Counter(
                    (s.get("speaker") or "").strip() for s in segments
                )
                changed_by_old: dict[str, list[str]] = {}
                for c_idx, old_spk in changed:
                    new_spk = (new_segments[c_idx].get("speaker") or "").strip()
                    old_s = (old_spk or "").strip()
                    if old_s and new_spk and old_s != new_spk:
                        changed_by_old.setdefault(old_s, []).append(new_spk)
                replace_by_old: dict[str, str] = {}
                for old_s, new_list in changed_by_old.items():
                    if len(new_list) != orig_counts.get(old_s, 0):
                        continue
                    if len(set(new_list)) != 1:
                        continue
                    replace_by_old[old_s] = new_list[0]
                if replace_by_old:
                    lines = transcript.corrected_text.splitlines()
                    rewritten = []
                    for line in lines:
                        replaced = False
                        for old_s, new_s in replace_by_old.items():
                            prefix = f"{old_s}: "
                            if line.startswith(prefix):
                                rewritten.append(new_s + line[len(old_s):])
                                replaced = True
                                break
                        if not replaced:
                            rewritten.append(line)
                    transcript.corrected_text = "\n".join(rewritten)
            if entry is not None and entry.inverse.get("corrected_text") is not None:
                entry.inverse = {**entry.inverse, "corrected_text_after": transcript.corrected_text}
            # Matching is per segment, not per cluster, so it can merge several
            # SPEAKER_XX labels onto one enrolled name (count drops) or split
            # one cluster between a matched name and the unmatched original
            # (count rises). Recount, never decrement.
            transcript.speaker_count = count_distinct_speakers(new_segments)
            transcript.updated_at = utcnow_naive()
            # Persisted here rather than immediately before _finish: _finish
            # opens with db.refresh(job), which would reload the row and discard
            # an uncommitted result_json. The existing commit below covers it.
            # min matters more than mean for the failure this reports: one
            # profile matching many lines at barely-over-threshold is what an
            # over-matching backend looks like.
            job.result_json = {
                "threshold": VOICE_MATCH_THRESHOLD,
                "considered": len(segments),
                "matched": len(changed),
                "skipped": skipped,
                "degraded": degraded,
                "unmatchable": unmatchable,
                "speakers": [
                    {
                        "name": name,
                        "segments": len(sims),
                        "min_similarity": round(min(sims), 4),
                        "mean_similarity": round(sum(sims) / len(sims), 4),
                        "max_similarity": round(max(sims), 4),
                    }
                    # Most-matched first, name as tiebreak so the order is
                    # stable across runs rather than dict-insertion order.
                    for name, sims in sorted(match_sims.items(), key=lambda kv: (-len(kv[1]), kv[0]))
                ],
            }
            notes = []
            if skipped:
                notes.append(f"{skipped} segment(s) skipped (extraction/embedding failed)")
            if degraded:
                notes.append(
                    f"{degraded} segment(s) fell back to a lower-accuracy MFCC fingerprint "
                    f"instead of {voice_id_service.backend_name}"
                )
            if unmatchable:
                notes.append(
                    f"{unmatchable} segment(s) could not be compared: every enrolled profile "
                    f"uses a different embedding model"
                )
            error = "; ".join(notes) if notes else None
            _finish(db, job, "completed", error)
        elif job.kind == "assistant":
            await run_assistant_job(db, job, api_key, job.provider, job.model, provider_config)
        else:
            _finish(db, job, "failed", f"Unknown job kind '{job.kind}'")
    except Exception as e:
        try:
            job = db.query(LlmJob).filter(LlmJob.id == job_id).first()
            if job:
                _finish(db, job, "failed", str(e))
        except Exception:
            pass
        print(f"[llm-jobs] job {job_id} failed unexpectedly: {e}")
    finally:
        db.close()


async def run_assistant_job(db, job: LlmJob, api_key: str, provider_name: str, model: str, provider_config: dict | None = None) -> None:
    """Execute an assistant job: interpret the user's request into an action
    plan, then execute the plan (search, summarize, save). Called from
    run_llm_job's dispatch after the API key is already resolved."""
    import time

    from services.assistant import interpret_request, execute_plan
    from services.settings import get_user_settings

    job.progress_total = 3  # interpret, search/summarize/save steps
    db.commit()

    user_request = (job.result_json or {}).get("user_request", "")
    if not user_request:
        _finish(db, job, "failed", "No user request in job payload")
        return

    # Step 1: interpret
    job.progress_done = 0
    db.commit()
    try:
        plan = await interpret_request(
            user_request, api_key=api_key, provider_name=provider_name,
            model=model, provider_config=provider_config,
        )
    except Exception as e:
        _finish(db, job, "failed", f"Interpretation failed: {e}")
        return
    if "error" in plan:
        _finish(db, job, "failed", plan["error"])
        return
    if not plan.get("steps"):
        _finish(db, job, "failed", "LLM returned an empty action plan")
        return
    job.progress_done = 1
    db.commit()

    # Step 2: execute
    try:
        user_settings = get_user_settings(db, job.user_id)
        export_dir = user_settings.get("export_directory", "")
        result = await execute_plan(
            db, job.user_id, plan, api_key=api_key, provider_name=provider_name,
            model=model, provider_config=provider_config,
            export_directory=export_dir, job=job,
        )
    except Exception as e:
        _finish(db, job, "failed", str(e))
        return

    job.result_json = {"user_request": user_request, **result}
    job.progress_done = job.progress_total
    _finish(db, job, "completed" if result.get("ok") else "failed", result.get("error"))


def _claim_llm_jobs(SessionLocal) -> list:
    """Retry what is due, then claim pending jobs up to the free slots. Returns
    the ids now marked 'running'. The caps count 'running' rows, so jobs still
    going from an earlier pass keep their slots."""
    db = SessionLocal()
    try:
        eligible_failed = (
            db.query(LlmJob)
            .filter(
                LlmJob.status == "failed",
                LlmJob.dismissed.is_(False),
                LlmJob.attempts >= 1,
                LlmJob.kind.in_(AUTO_RETRY_KINDS),
            )
            .all()
        )
        for job in eligible_failed:
            if not _retry_eligible(job):
                continue
            if get_active_job(db, job.transcript_id, job.kind, user_id=job.user_id) is not None:
                # A manual rerun already created a fresh pending/running job
                # for this transcript+kind — resurrecting this stale failed
                # row too would dispatch two jobs writing the same
                # transcript concurrently. Leave it failed; it's still
                # manually rerunnable if the fresh sibling later fails too.
                continue
            # Same compare-and-set discipline as _finish and cancel_llm_job: a
            # cancel or a manual rerun landing between the query above and this
            # write would otherwise be overwritten, resurrecting a job the user
            # had just cancelled.
            _transition(db, job.id, "pending", expect=("failed",), error=None)
        db.commit()

        claimed = []
        for kinds, cap in ((IO_KINDS, _MAX_CONCURRENT_IO_JOBS), (CPU_KINDS, _MAX_CONCURRENT_CPU_JOBS)):
            running = db.query(LlmJob).filter(LlmJob.status == "running", LlmJob.kind.in_(kinds)).count()
            slots = max(0, cap - running)
            if slots == 0:
                continue
            claimed.extend(
                db.query(LlmJob)
                .filter(LlmJob.status == "pending", LlmJob.kind.in_(kinds))
                .order_by(LlmJob.id.asc())
                .limit(slots)
                .all()
            )
        if not claimed:
            return []
        # Compare-and-set per row, and only run what we actually claimed. A
        # cancel landing between the pending query above and this write used to
        # be overwritten, which ran a job the user had already cancelled — the
        # opposite of "pending dies instantly". A row we lose is simply dropped
        # from this tick.
        job_ids = [
            job.id for job in claimed
            if _transition(db, job.id, "running", expect=("pending",),
                           attempts=func.coalesce(LlmJob.attempts, 0) + 1)
        ]
        db.commit()  # claim lands before any await — same invariant as the chunk queue
        return job_ids
    finally:
        db.close()


async def llm_worker_tick(SessionLocal, transcription_service, diarization_service=None) -> None:
    """One pass that waits for the jobs it claimed. The worker loop does not
    wait (see llm_worker_loop); this form is for callers that need the pass
    finished when it returns."""
    job_ids = _claim_llm_jobs(SessionLocal)
    await asyncio.gather(*(run_llm_job(SessionLocal, jid, transcription_service, diarization_service) for jid in job_ids))


# Jobs started by the loop. asyncio keeps only a weak reference to a task, so
# without this set a running job could be garbage-collected mid-flight.
_job_tasks: set = set()


def _job_task_done(task) -> None:
    _job_tasks.discard(task)
    if not task.cancelled() and task.exception() is not None:
        print(f"[llm-jobs] job task failed: {task.exception()}")


async def llm_worker_loop(SessionLocal, transcription_service, diarization_service=None, interval_seconds: float = 3.0) -> None:
    """Runs forever (until cancelled) — started from app.py's lifespan.

    Each claimed job runs as its own task and the loop goes straight back to
    looking for work (issue #488). Waiting for the batch meant one long
    re-diarize or voice match held every new summary or correction until it
    ended, even with slots free."""
    try:
        while True:
            try:
                for jid in _claim_llm_jobs(SessionLocal):
                    task = asyncio.create_task(
                        run_llm_job(SessionLocal, jid, transcription_service, diarization_service))
                    _job_tasks.add(task)
                    task.add_done_callback(_job_task_done)
            except Exception as e:
                print(f"[llm-jobs] worker tick failed: {e}")
            await asyncio.sleep(interval_seconds)
    finally:
        # Shutdown: stop the jobs with the loop, as cancelling the old
        # gather did. Rows left 'running' are reset on the next start.
        for task in list(_job_tasks):
            task.cancel()
