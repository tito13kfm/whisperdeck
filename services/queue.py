"""Chunk-upload job queue: rate-limit budget tracking and result reassembly.

The dispatch worker loop lives in this same module — see the bottom half
of this file (queue_worker_tick, queue_worker_loop), added alongside the
functions below.
"""
import asyncio
import datetime
import logging
import os
import subprocess
from typing import Optional

from sqlalchemy import func, or_

from database import Transcript, TranscriptionJob, utcnow_naive
from backends import get_provider, ProviderError
from services.job_transitions import transition as _job_transition

# Free-tier numbers confirmed live against https://console.groq.com/docs/rate-limits
# on 2026-07-01. Paid/dev tiers raise these — kept here as a dict (not a
# per-user setting) since it's provider capability, not user preference,
# but easy to adjust in code as tiers change.
PROVIDER_LIMITS = {
    "groq": {"rpm": 20, "rpd": 2000, "ash": 7200, "asd": 28800},
}
DEFAULT_LIMITS = {"rpm": 20, "rpd": 2000, "ash": 7200, "asd": 28800}


def _contributing_rows(db, user_id: int, provider: str, window_seconds: int):
    """The two row sets that count toward this user's audio-second usage for
    `provider` within the trailing `window_seconds`, as
    `(transcript_rows, job_rows)`.

    Both callers below need the same two queries and differ only in what they
    reduce off the rows (a duration sum vs the oldest timestamp), so the
    filters live here once — the status sets and the window boundary are the
    part that must not drift between them. See compute_audio_seconds_used's
    docstring for why the two status filters are strict complements.

    Returns ORM rows, not scalars, so each caller can read whichever column
    it needs without a second round trip.
    """
    cutoff = utcnow_naive() - datetime.timedelta(seconds=window_seconds)

    transcript_rows = (
        db.query(Transcript)
        .filter(
            Transcript.user_id == user_id,
            Transcript.provider == provider,
            Transcript.status.in_(["completed", "partial"]),
            # created_at, not updated_at: any later edit (rename a speaker,
            # "Clear finished") bumps updated_at and would count the audio again.
            # shortcut: a chunked upload that finishes over an hour after upload
            # leaves the hourly window at finalize, upgrade to a sent-at column
            # if that undercount ever trips a provider limit.
            Transcript.created_at >= cutoff,
        )
        .all()
    )
    job_rows = (
        db.query(TranscriptionJob)
        .join(Transcript, TranscriptionJob.transcript_id == Transcript.id)
        .filter(
            Transcript.user_id == user_id,
            Transcript.provider == provider,
            Transcript.status.notin_(["completed", "partial"]),
            TranscriptionJob.status.in_(["running", "completed"]),
            TranscriptionJob.updated_at >= cutoff,
        )
        .all()
    )
    return transcript_rows, job_rows


def compute_audio_seconds_used(db, user_id: int, provider: str, window_seconds: int) -> float:
    """Sum audio-seconds this user has sent to `provider` within the
    trailing `window_seconds`, combining two sources that are strict
    logical complements over parent Transcript.status, so no row is ever
    counted by both (double-count-free) and no non-NULL status value is
    ever counted by neither (undercount-free — Transcript.status defaults
    to "pending" and the app always sets it, but the column isn't
    DB-enforced NOT NULL, so a NULL status would fall outside both the
    IN and NOT IN filters at the SQL level):
      - completed/partial Transcripts (duration_seconds, created_at) —
        counts exactly when Transcript.status IN (completed, partial).
      - TranscriptionJobs (end_time - start_time, updated_at) for jobs
        already dispatched (running or completed) whose PARENT Transcript
        counts exactly when Transcript.status NOT IN (completed, partial)
        — i.e. processing, failed, pending, or any other non-terminal
        status. This covers chunked transcripts still in flight AND
        chunked transcripts whose parent ended in a terminal-but-not-
        finalized state (e.g. failed) while still having job rows that
        reached 'completed' before the overall transcript failed — those
        job rows' audio was really sent to the provider and must still be
        counted somewhere. Once the parent transcript finalizes to
        completed/partial, its job rows stop contributing here even though
        the individual TranscriptionJob.status values remain 'completed'
        permanently — only the transcript-side sum counts it from then on.
    """
    transcript_total, job_rows = _contributing_rows(db, user_id, provider, window_seconds)
    transcript_seconds = sum(t.duration_seconds or 0 for t in transcript_total)
    job_seconds = sum((j.end_time - j.start_time) for j in job_rows)

    return transcript_seconds + job_seconds


def has_budget(db, user_id: int, provider: str, additional_seconds: float) -> bool:
    """True if submitting a job of additional_seconds would keep this user
    under both the hourly and daily audio-second budget for provider."""
    from backends import LOCAL_PROVIDERS
    if provider in LOCAL_PROVIDERS:
        # On-device work has no rate limit to budget against — the DEFAULT_LIMITS
        # fallback would nonsensically throttle local CPU inference.
        return True
    limits = PROVIDER_LIMITS.get(provider, DEFAULT_LIMITS)
    used_hour = compute_audio_seconds_used(db, user_id, provider, 3600)
    used_day = compute_audio_seconds_used(db, user_id, provider, 86400)
    return (used_hour + additional_seconds) <= limits["ash"] and (used_day + additional_seconds) <= limits["asd"]


def _oldest_contributing_timestamp(db, user_id: int, provider: str, window_seconds: int):
    """Return the earliest window timestamp among the rows
    compute_audio_seconds_used would count for this user+provider within the
    trailing window_seconds (created_at for transcripts, updated_at for jobs,
    the same columns _contributing_rows filters on) —
    i.e. the row whose usage will be the next to age out. Returns None if
    nothing is currently contributing (budget isn't actually constrained)."""
    transcript_rows, job_rows = _contributing_rows(db, user_id, provider, window_seconds)
    all_times = [r.created_at for r in transcript_rows] + [j.updated_at for j in job_rows]
    return min(all_times) if all_times else None


def estimate_resume_seconds(db, user_id: int, provider: str, additional_seconds: float) -> float:
    """Best-effort estimate of when has_budget would next return True for a
    job needing additional_seconds. Checks both the hourly (ash) and daily
    (asd) windows — whichever is actually blocking — and returns how long
    until the oldest row counted in that window ages out. Approximate: it
    doesn't account for other jobs adding new usage before then, since this
    is a UI estimate ("resuming in ~Nm"), not a scheduling guarantee."""
    limits = PROVIDER_LIMITS.get(provider, DEFAULT_LIMITS)
    now = utcnow_naive()
    candidates = []
    for window_seconds, cap_key in ((3600, "ash"), (86400, "asd")):
        used = compute_audio_seconds_used(db, user_id, provider, window_seconds)
        if used + additional_seconds > limits[cap_key]:
            oldest = _oldest_contributing_timestamp(db, user_id, provider, window_seconds)
            if oldest:
                expiry = oldest + datetime.timedelta(seconds=window_seconds)
                candidates.append((expiry - now).total_seconds())
    if not candidates:
        return 0.0
    return max(0.0, max(candidates))


def compute_queue_status(db, transcript) -> Optional[dict]:
    """Live status for a 'processing' transcript, computed on read (never
    persisted) — tells the frontend WHY an upload looks like it's waiting:
    actively transcribing a chunk, queued behind concurrency, or blocked on
    the provider's rate-limit budget. Returns None once status isn't
    'processing' anymore (terminal states carry their own meaning)."""
    if transcript.status != "processing":
        return None

    jobs = db.query(TranscriptionJob).filter(TranscriptionJob.transcript_id == transcript.id).all()
    if not jobs:
        return None  # single-shot sync path never has job rows

    chunks_done = sum(1 for j in jobs if j.status == "completed")
    chunks_total = len(jobs)

    if any(j.status == "running" for j in jobs):
        return {"state": "transcribing", "chunks_done": chunks_done, "chunks_total": chunks_total}

    pending = sorted((j for j in jobs if j.status == "pending"), key=lambda j: j.chunk_index)
    if not pending:
        # Everything left is "failed" awaiting its backoff window — not
        # rate-limited, just waiting on the retry timer.
        return {"state": "queued", "chunks_done": chunks_done, "chunks_total": chunks_total}

    next_job = pending[0]
    job_duration = next_job.end_time - next_job.start_time
    if has_budget(db, transcript.user_id, transcript.provider, job_duration):
        return {"state": "queued", "chunks_done": chunks_done, "chunks_total": chunks_total}

    resume_in = estimate_resume_seconds(db, transcript.user_id, transcript.provider, job_duration)
    return {
        "state": "rate_limited",
        "chunks_done": chunks_done,
        "chunks_total": chunks_total,
        "resume_in_seconds": round(resume_in),
    }


def _normalize(text: str) -> str:
    return " ".join(text.lower().split())


def _is_duplicate_boundary(prev_tail: str, next_head: str) -> bool:
    """True if next_head looks like the same text as the tail of
    prev_tail — i.e. the overlap window produced a duplicate segment at
    a chunk boundary. Anchored (prefix/suffix) rather than arbitrary
    substring containment, with a minimum length floor, so a short
    generic segment (e.g. "the") can't falsely match unrelated text."""
    if not next_head or not prev_tail:
        return False
    if next_head == prev_tail:
        return True
    MIN_MATCH_LEN = 8  # characters — below this, treat as coincidence, not overlap
    if len(next_head) < MIN_MATCH_LEN or len(prev_tail) < MIN_MATCH_LEN:
        return False
    return prev_tail.endswith(next_head) or next_head.startswith(prev_tail)


def merge_chunk_results(jobs: list) -> tuple:
    """Merge completed TranscriptionJob rows (already sorted or not) into
    one absolute-timeline segment list plus rebuilt full_text. Jobs without
    a result_json (failed chunks) are skipped — callers decide separately
    whether that makes the transcript 'completed' or 'partial'.
    """
    ordered = sorted([j for j in jobs if j.result_json], key=lambda j: j.chunk_index)
    merged_segments = []

    for job in ordered:
        raw_segments = job.result_json.get("segments", [])
        offset_segments = [
            {
                "start": s.get("start", 0) + job.start_time,
                "end": s.get("end", 0) + job.start_time,
                "text": s.get("text", ""),
                "speaker": s.get("speaker"),
                "confidence": s.get("confidence"),
                "no_speech_prob": s.get("no_speech_prob"),
            }
            for s in raw_segments
        ]

        if merged_segments and offset_segments:
            prev_tail = _normalize(merged_segments[-1]["text"])
            next_head = _normalize(offset_segments[0]["text"])
            if _is_duplicate_boundary(prev_tail, next_head):
                offset_segments = offset_segments[1:]

        merged_segments.extend(offset_segments)

    full_text = " ".join(s["text"].strip() for s in merged_segments if s["text"].strip())
    return merged_segments, full_text


MAX_ATTEMPTS = 3


def create_chunk_jobs(db, transcript_id: int, chunks: list) -> None:
    """Insert one pending TranscriptionJob per chunk dict (as returned by
    services.audio_prep.chunk_audio)."""
    for chunk in chunks:
        db.add(TranscriptionJob(
            transcript_id=transcript_id,
            chunk_index=chunk["index"],
            start_time=chunk["start_time"],
            end_time=chunk["end_time"],
            audio_path=chunk["path"],
        ))
    db.commit()


_PATH_FIELDS = ("audio_path", "video_path", "stereo_audio_path")


def transcript_refs_by_realpath(db) -> dict:
    """Map realpath -> [(row, field)] over every user's transcripts, where row
    carries id, user_id, title and status. Resolved paths are compared, not
    raw strings: a textual variant of the same file ('.' or '..' segments,
    doubled separators) would slip past string equality and let the file be
    deleted from under the transcript that uses it.

    Only the columns needed are selected (issue #493): this runs on every
    delete and every finished chunked job, and full rows carry the text."""
    refs = {}
    rows = db.query(
        Transcript.id, Transcript.user_id, Transcript.title, Transcript.status,
        Transcript.audio_path, Transcript.video_path, Transcript.stereo_audio_path,
    ).filter(or_(*(getattr(Transcript, f).isnot(None) for f in _PATH_FIELDS))).all()
    for row in rows:
        for field in _PATH_FIELDS:
            path = getattr(row, field)
            if not path:
                continue
            try:
                refs.setdefault(os.path.realpath(path), []).append((row, field))
            except (OSError, ValueError):
                continue
    return refs


def job_path_reals(db, *criteria) -> set:
    """Resolved chunk file paths of the TranscriptionJob rows matching
    `criteria`. Selects the path column only: job rows carry result text."""
    reals = set()
    rows = db.query(TranscriptionJob.audio_path).filter(
        TranscriptionJob.audio_path.isnot(None), *criteria
    ).all()
    for (path,) in rows:
        try:
            reals.add(os.path.realpath(path))
        except (OSError, ValueError):
            continue
    return reals


def _cleanup_completed_chunk_files(db, jobs: list) -> None:
    completed = [j for j in jobs if j.status == "completed" and j.audio_path]
    if not completed:
        return
    other_job_reals = job_path_reals(db, TranscriptionJob.id.notin_([j.id for j in completed]))
    transcript_reals = transcript_refs_by_realpath(db)
    for job in completed:
        try:
            real = os.path.realpath(job.audio_path)
        except (OSError, ValueError):
            continue
        if real in other_job_reals or real in transcript_reals:
            continue
        if not os.path.exists(job.audio_path):
            continue
        try:
            os.remove(job.audio_path)
        except OSError as e:
            logging.warning(f" OSError removing chunk file {job.audio_path!r}: {e} ")


def retry_failed_chunks(db, transcript_id: int) -> int:
    """Reset every permanently-failed job for this transcript back to
    pending so the worker picks it up again. Returns how many were reset."""
    failed = (
        db.query(TranscriptionJob)
        .filter(TranscriptionJob.transcript_id == transcript_id, TranscriptionJob.status == "failed")
        .all()
    )
    succeeded = 0
    for job in failed:
        if _job_transition(db, TranscriptionJob, job.id, "pending", expect=("failed",), attempts=0, error=None):
            succeeded += 1
    if failed:
        if succeeded:
            transcript = db.query(Transcript).filter(Transcript.id == transcript_id).first()
            if transcript:
                transcript.status = "processing"
                transcript.queue_dismissed = False
        db.commit()
    return succeeded


def cancel_transcript_jobs(db, transcript_id: int) -> int:
    """Mark every still-pending job for this transcript as cancelled, so
    the worker stops dispatching new work for it, and flip the transcript
    itself to 'cancelled' immediately. Jobs already 'running' are left
    alone — they're mid-flight to the provider and will finish naturally;
    _finalize_if_done checks the transcript's own status (not per-job
    status) and refuses to overwrite 'cancelled' with a job-driven
    completed/partial/failed result once they do. Returns how many
    pending jobs were cancelled.

    The transcript-level flip (rather than waiting for every job to reach
    a terminal state) is what makes cancellation stick even when every
    job is 'running' at the moment cancel is called: in that case there
    are zero pending jobs to mark, but the transcript must still end up
    'cancelled', not 'completed', once the in-flight jobs finish normally."""
    pending = (
        db.query(TranscriptionJob)
        .filter(TranscriptionJob.transcript_id == transcript_id, TranscriptionJob.status == "pending")
        .all()
    )
    succeeded = 0
    for job in pending:
        if _job_transition(db, TranscriptionJob, job.id, "cancelled", expect=("pending",)):
            succeeded += 1

    transcript = db.query(Transcript).filter(Transcript.id == transcript_id).first()
    if transcript:
        transcript.status = "cancelled"
        transcript.updated_at = utcnow_naive()
    db.commit()
    return succeeded


def resume_cancelled_chunks(db, transcript_id: int) -> int:
    """Reset every cancelled job for this transcript back to pending so
    the worker picks it up again, and clear the transcript's own
    'cancelled' marker so _finalize_if_done stops refusing to finalize it.

    Note this always flips transcript.status back to 'processing', even
    when there are zero cancelled jobs to reset (the all-running-at-cancel
    case: every job already finished normally to 'completed'/'failed'
    while the transcript sat at 'cancelled'). In that case resume means
    "un-cancel and let the existing results stand" — the very next
    queue_worker_tick pass will finalize this transcript to
    completed/partial/failed from those already-finished jobs, via the
    'processing transcripts with no pending jobs this tick' discovery
    path in queue_worker_tick (finalize_candidate_ids), since a
    fully-completed job set means it will never re-enter by_transcript."""
    cancelled = (
        db.query(TranscriptionJob)
        .filter(TranscriptionJob.transcript_id == transcript_id, TranscriptionJob.status == "cancelled")
        .all()
    )
    succeeded = 0
    for job in cancelled:
        if _job_transition(db, TranscriptionJob, job.id, "pending", expect=("cancelled",), attempts=0, error=None):
            succeeded += 1

    transcript = db.query(Transcript).filter(Transcript.id == transcript_id).first()
    if transcript and transcript.status == "cancelled":
        transcript.status = "processing"
        transcript.queue_dismissed = False
    db.commit()
    return succeeded


TERMINAL_TRANSCRIPT_STATUSES = ("completed", "failed", "partial", "cancelled")


def dismiss_transcript_queue_entry(db, user_id: int, transcript_id: int) -> Transcript:
    """Hide a terminal transcription entry from the Queue screen. Non-destructive
    — the transcript and its content are untouched, only queue_dismissed flips."""
    t = db.query(Transcript).filter(Transcript.id == transcript_id, Transcript.user_id == user_id).first()
    if not t:
        raise LookupError("Transcript not found")
    if t.status not in TERMINAL_TRANSCRIPT_STATUSES:
        raise ValueError(f"Cannot dismiss a transcript that is still {t.status}")
    t.queue_dismissed = True
    db.commit()
    return t


def clear_finished_transcript_queue_entries(db, user_id: int) -> int:
    transcripts = (
        db.query(Transcript)
        .filter(
            Transcript.user_id == user_id,
            Transcript.status.in_(TERMINAL_TRANSCRIPT_STATUSES),
            Transcript.queue_dismissed.is_(False),
        )
        .all()
    )
    for t in transcripts:
        t.queue_dismissed = True
    db.commit()
    return len(transcripts)


def reset_stuck_transcription_jobs(db) -> int:
    """Startup reconciliation: a TranscriptionJob left 'running' means the
    process died mid-job. attempts was already incremented before the
    crashed await (see _run_chunk_job), so land it on 'failed' and let the
    normal _retry_eligible backoff resurrect it — never straight back to
    'pending' (same reasoning as _run_chunk_job's own except branch)."""
    stuck = db.query(TranscriptionJob).filter(TranscriptionJob.status == "running").all()
    for job in stuck:
        job.status = "failed"
        job.error = "Interrupted by server restart"
    # Short uploads are transcribed inside the request and have no job rows,
    # so nothing above (or the worker) would ever move them off 'processing'.
    orphaned = db.query(Transcript).filter(
        Transcript.status == "processing", ~Transcript.jobs.any()
    ).all()
    for t in orphaned:
        t.status = "failed"
        t.error = "Interrupted by server restart"
    db.commit()
    return len(stuck)


def _retry_eligible(job) -> bool:
    if job.attempts >= MAX_ATTEMPTS:
        return False
    backoff = min(60, 5 * (2 ** job.attempts))
    elapsed = (utcnow_naive() - job.updated_at).total_seconds()
    return elapsed >= backoff


# SAFETY INVARIANT: this coroutine runs concurrently with sibling
# _run_chunk_job calls for the SAME transcript (the inner asyncio.gather
# in _process_transcript_jobs) AND with _run_chunk_job/_finalize_if_done
# calls for OTHER transcripts in the same tick (the outer asyncio.gather
# in queue_worker_tick) — all sharing ONE db session opened once per tick.
# (queue_worker_loop gives each transcript its own session instead, but
# sibling chunks of one transcript still share it.)
# This is only safe because every mutation here is committed BEFORE the
# one await point (the provider call) — so at every point asyncio could
# switch to ANY sibling coroutine, same transcript or a different one,
# the session has no uncommitted dirty state left behind. If you add a
# second mutation after the await, or move the commit, you MUST commit
# before any await or use a separate session per job instead.
async def _run_chunk_job(db, job, provider_config: dict, provider_name: str, language: str,
                          local_provider_lock: asyncio.Semaphore) -> None:
    claimed = _job_transition(db, TranscriptionJob, job.id, "running", expect=("pending",),
                               attempts=func.coalesce(TranscriptionJob.attempts, 0) + 1)
    db.commit()
    if not claimed:
        # Lost the claim to a concurrent writer (e.g. cancel) between
        # dispatch selection and here — leave its status alone, don't
        # dispatch to the provider.
        return

    # Fetch VAD settings for this transcript's owner (issue #270: mirror path
    # to app.py's inline transcribe). Read-only, safe before the await.
    from services.settings import get_user_settings
    from database import Transcript
    t = db.query(Transcript).filter(Transcript.id == job.transcript_id).first()
    vad_settings = {}
    hallu_enabled = False
    # Same defaults app.py's inline path uses, so the two blocks read
    # identically side by side when a transcript row is missing.
    hallu_rep_window = 3
    hallu_logprob_cutoff = -2.0
    hallu_no_speech_cutoff = 0.6
    if t is not None:
        settings = get_user_settings(db, t.user_id)
        vad_settings["vad_filter"] = settings.get("cleanup_vad_enabled", True)
        vad_settings["vad_threshold"] = settings.get("cleanup_vad_threshold", 0.5)
        vad_settings["vad_min_silence_duration_ms"] = settings.get("cleanup_vad_min_silence_ms", 100)
        hallu_enabled = settings.get("cleanup_hallu_enabled", False)
        # Issue #317: these three were hardcoded at the filter_hallucinations
        # call below while app.py's inline path read them from settings, so a
        # user tuning the dials saw them apply to small files and silently not
        # to any file large enough to be chunked.
        hallu_rep_window = settings.get("cleanup_hallu_rep_window", 3)
        hallu_logprob_cutoff = settings.get("cleanup_hallu_logprob_cutoff", -2.0)
        hallu_no_speech_cutoff = settings.get("cleanup_hallu_no_speech_cutoff", 0.6)

    # Wire hotword glossary as keywords for gpt-transcribe (same shape as inline path).
    _kw_extra: dict = {}
    if t is not None:
        try:
            from services.hotwords import list_hotwords, sanitize_keywords
            _terms = [h.term for h in list_hotwords(db, t.user_id)] if t.user_id else []
            _san = sanitize_keywords(_terms)
            if _san:
                _kw_extra["keywords"] = _san
                if language and language != "auto":
                    _kw_extra.setdefault("languages", [language])
        except Exception:
            pass

    audio_path = job.audio_path
    # End the read transaction so the session holds no pool connection across
    # the long awaits below (#488: the worker loop keeps one session per
    # in-flight transcript, and local ones can wait a long time on the lock).
    db.commit()

    try:
        try:
            from services.audio_prep import is_silent_audio
            _is_silent = bool(audio_path and os.path.exists(audio_path)
                              # Nothing is uncommitted here, so this extra await is safe.
                              and await asyncio.to_thread(is_silent_audio, audio_path))
        except (OSError, subprocess.SubprocessError, ValueError, ImportError):
            _is_silent = False
        if _is_silent:
            job.result_json = {"segments": [], "full_text": "", "language": language, "model": ""}
            job.status = "completed"
            job.error = None
            db.commit()
            return

        provider = get_provider(provider_name, provider_config)
        from backends import LOCAL_PROVIDERS
        if provider_name in LOCAL_PROVIDERS:
            # Local providers (Moonshine/builtin) share one process-wide model
            # cache (see backends/moonshine.py / backends/builtin.py) whose
            # thread-safety under concurrent calls is unverified. Dispatch is
            # concurrent across transcripts (queue_worker_loop), so this
            # lock, not per-transcript serialization, is what enforces
            # "at most one local transcribe() in flight" globally.
            # Acquired here, AFTER job.status was already committed to
            # "running" above, so a job parked on this lock is never
            # mistaken for "pending" and re-dispatched by a later tick.
            async with local_provider_lock:
                result = await provider.transcribe(audio_path, language=language, temperature=0.0, **{**vad_settings, **_kw_extra})
        else:
            result = await provider.transcribe(audio_path, language=language, temperature=0.0, **{**vad_settings, **_kw_extra})

        if hallu_enabled and result.segments:
            seg_dicts = [{"text": s.text, "confidence": s.confidence,
                          "no_speech_prob": s.no_speech_prob} for s in result.segments]
            from services.audio_cleanup import filter_hallucinations
            filtered = filter_hallucinations(seg_dicts, rep_window=hallu_rep_window,
                                              logprob_cutoff=hallu_logprob_cutoff,
                                              no_speech_cutoff=hallu_no_speech_cutoff)
            filtered_ids = {id(d) for d in filtered}
            result.segments = [s for i, s in enumerate(result.segments)
                               if id(seg_dicts[i]) in filtered_ids]

        job.result_json = {
            "segments": [
                {"start": s.start, "end": s.end, "text": s.text, "speaker": s.speaker,
                 "confidence": s.confidence, "no_speech_prob": s.no_speech_prob}
                for s in result.segments
            ],
            "full_text": result.full_text,
            "language": result.language,
            "model": result.model,
        }
        job.status = "completed"
        job.error = None
    except (ProviderError, Exception) as e:
        # Always land on "failed", never straight back to "pending" — the
        # tick's own _retry_eligible + backoff pass (below) is what
        # resurrects a job to "pending" once its backoff window has
        # elapsed. Setting "pending" here directly would skip that check
        # and let a job that fails immediately get redispatched on the
        # very next tick (~5s later), hammering the provider on repeated
        # failures instead of backing off. Once attempts reaches
        # MAX_ATTEMPTS, _retry_eligible permanently refuses to resurrect
        # it — that's what makes "failed" terminal.
        job.status = "failed"
        job.error = str(e)
    db.commit()


async def _finalize_if_done(db, transcript_id: int, diarization_service) -> None:
    # This coroutine may now run concurrently with _process_transcript_jobs /
    # _finalize_if_done calls for OTHER transcripts in the same tick (see
    # queue_worker_tick), sharing the same db session — safe under the same
    # "commit or roll back before any await" discipline documented on
    # _run_chunk_job. The diarization branch below already follows this
    # (explicit db.rollback() before its awaits, re-fetch after) for a
    # different reason — a concurrent /cancel request on a separate
    # session — and that same discipline is what keeps it safe here too.
    jobs = db.query(TranscriptionJob).filter(TranscriptionJob.transcript_id == transcript_id).all()
    if not jobs or any(j.status in ("pending", "running") for j in jobs):
        return  # still work outstanding

    transcript = db.query(Transcript).filter(Transcript.id == transcript_id).first()
    if not transcript:
        return

    if transcript.status == "cancelled":
        # Cancellation always wins, and is decided at the TRANSCRIPT level
        # (set by cancel_transcript_jobs the moment /cancel is called), not
        # by waiting for a job to reach status == "cancelled". A transcript
        # can be marked cancelled while every one of its jobs is still
        # "running" (all chunks in flight when cancel was requested) — in
        # that case no job ever becomes "cancelled", but the transcript
        # must still discard whatever those jobs produce once they finish,
        # rather than being overwritten with a job-driven completed/
        # partial/failed status. Refusing to overwrite here is what makes
        # that invariant hold regardless of job-completion timing.
        return

    segments, full_text = merge_chunk_results(jobs)
    duration_seconds = max((j.end_time for j in jobs), default=0)
    completed_count = sum(1 for j in jobs if j.status == "completed")
    failed_count = sum(1 for j in jobs if j.status == "failed")
    if failed_count == 0:
        new_status = "completed"
    elif completed_count == 0:
        new_status = "failed"
    else:
        new_status = "partial"

    # A failed chunk contributes no segments, so a retry that fails again
    # yields byte-identical merged text. Re-running diarization, wiping
    # relabel history, or enqueuing LLM jobs on that identical text would
    # duplicate paid calls and destroy user edits for no benefit. Gate
    # those expensive/destructive side effects on content actually changing
    # (issue #328). The transcript row update itself still lands so the
    # status reflects reality, but the volley is skipped.
    should_fire_side_effects = (full_text != (transcript.full_text or ""))

    speaker_count = None
    diarization_method = None
    diarization_error = None
    diarization_warning = None
    if should_fire_side_effects and transcript.diarize_requested and segments and transcript.audio_path:
        # IMPORTANT: nothing above this point may leave a dirty write on
        # `transcript` — diarization result, segments, and the new status
        # are all kept in local variables only. If `transcript.status` (or
        # any other transcript attribute) is set in-memory before the
        # awaits below, SQLAlchemy's autoflush would push that dirty write
        # to the DB on the very next `db.query(...)` call (e.g.
        # get_user_settings), inside this same still-open transaction —
        # which means the post-await re-check further down would just be
        # re-reading this session's own uncommitted write, not a
        # concurrent session's commit. Ending the transaction (rollback,
        # no-op since nothing is dirty) before the await is what actually
        # lets a concurrent /cancel's commit land and be observed.
        db.rollback()
        transcript_user_id = transcript.user_id
        audio_path = transcript.audio_path
        stereo_audio_path = transcript.stereo_audio_path
        num_speakers = transcript.num_speakers
        try:
            from services.settings import get_user_settings  # local import avoids a module-load cycle with app.py
            user_settings = get_user_settings(db, transcript_user_id)
            # The read above reopened the transaction; end it so the session
            # holds no pool connection across the diarization (#488).
            db.rollback()
            # diarize_and_merge picks pyannote when installed, else the
            # pause-gap heuristic (which needs a real count, default 2 inside).
            merged, speaker_count, diarization_method, diarization_warning = await diarization_service.diarize_and_merge(
                audio_path, num_speakers=num_speakers, segments=segments,
                hf_token=user_settings.get("hf_token"),
                stereo_audio_path=stereo_audio_path,
            )
            segments = merged
        except Exception as e:
            import traceback
            traceback.print_exc()
            diarization_error = f"Diarization failed: {e}"
            if new_status == "completed":
                new_status = "partial"

        # Diarization awaits above can take several seconds, during which a
        # /cancel request on another request-handling coroutine (separate
        # db session/connection) can commit transcript.status = "cancelled".
        # Because nothing was left dirty on `transcript` going into the
        # await (see above), this is a genuine fresh read — no pending
        # write to autoflush-shadow it — so it will actually observe a
        # concurrent commit. Re-fetch the transcript from a clean session
        # state and bail out without writing if cancel won the race.
        db.expire_all()
        transcript = db.query(Transcript).filter(Transcript.id == transcript_id).first()
        if not transcript or transcript.status == "cancelled":
            return
        if diarization_error:
            transcript.error = diarization_error
            transcript.diarization_method = "failed"
        elif diarization_warning:
            # pyannote failed, heuristic rescued (issue #121): labels exist
            # and new_status is untouched (stays completed), but the reason
            # is persisted so the degradation is never silent. Written here,
            # after the post-await re-fetch, same window as the writes above.
            from services.diarization import degraded_error_text
            transcript.error = degraded_error_text(diarization_warning)

    from services.relabel import clear_relabel_history, count_distinct_speakers
    if should_fire_side_effects:
        # Finalize replaces segments wholesale. Normally there is no relabel
        # history yet (first completion), but on a resume/retry re-finalize any
        # entries recorded against the previous segmentation are index-stale —
        # clear them so undo can't stamp old labels onto the new lines.
        # Skip the wipe when the merged text is unchanged (issue #328) — wiping
        # would destroy user edits made between re-finalizations for no benefit.
        clear_relabel_history(db, transcript.id)
        transcript.segments = segments
        transcript.full_text = full_text
        transcript.duration_seconds = duration_seconds
        if speaker_count is not None:
            transcript.speaker_count = count_distinct_speakers(merged)
            transcript.diarization_method = diarization_method
    transcript.status = new_status
    transcript.updated_at = utcnow_naive()
    db.commit()

    if new_status in ("completed", "partial") and should_fire_side_effects:
        from services.settings import get_user_settings  # local import avoids a module-load cycle with app.py

        user_settings = get_user_settings(db, transcript.user_id)
        from services.llm_jobs import enqueue_post_transcription_jobs

        enqueue_post_transcription_jobs(db, transcript, user_settings)

    _cleanup_completed_chunk_files(db, jobs)


async def _process_transcript_jobs(db, transcript_id: int, jobs: list, diarization_service,
                                    local_provider_lock: asyncio.Semaphore) -> None:
    """Dispatch this transcript's pending jobs (up to its concurrency cap
    and rate-limit budget) and finalize-check it, all sharing the ONE db
    session opened by the calling queue_worker_tick. Extracted from
    queue_worker_tick's old per-transcript loop body so it can be awaited
    concurrently, via asyncio.gather, with this same function running for
    OTHER transcripts — see the SAFETY INVARIANT comment on _run_chunk_job
    for why sharing one session across concurrent transcripts is safe."""
    from services.settings import get_user_settings, normalize_language  # local import avoids a module-load cycle with app.py

    transcript = db.query(Transcript).filter(Transcript.id == transcript_id).first()
    if not transcript:
        return
    settings = get_user_settings(db, transcript.user_id)
    from backends import LOCAL_PROVIDERS
    if transcript.provider in LOCAL_PROVIDERS:
        # Serial: local backends share one process-wide model instance
        # (see backends/moonshine.py cache comment) whose thread-safety
        # under concurrent calls is unverified, and parallel local
        # inference would multiply RAM for no wall-clock win on CPU.
        concurrency_cap = 1
    else:
        concurrency_cap = settings["max_concurrent_chunks"]

    already_running = (
        db.query(TranscriptionJob)
        .filter(TranscriptionJob.transcript_id == transcript_id, TranscriptionJob.status == "running")
        .count()
    )
    slots = max(0, concurrency_cap - already_running)
    if slots == 0:
        return

    from services.settings import resolve_provider_key
    decrypted_key, provider_config = resolve_provider_key(db, transcript.user_id, transcript.provider)
    if not provider_config.get("default_model"):
        provider_config["default_model"] = transcript.model or ""

    jobs.sort(key=lambda j: j.chunk_index)
    dispatched = []
    for job in jobs[:slots]:
        job_duration = job.end_time - job.start_time
        if not has_budget(db, transcript.user_id, transcript.provider, job_duration):
            break  # over budget — leave remaining jobs pending for a later tick
        dispatched.append(job)

    if dispatched:
        # All dispatched jobs share the single `db` session opened at the top of
        # this tick — safe only because _run_chunk_job commits before its await
        # point (see the safety invariant comment on _run_chunk_job itself).
        await asyncio.gather(*[
            # A row saved before #482 can still hold "sp"/"ge"/"ch" (retry, resume).
            _run_chunk_job(db, job, provider_config, transcript.provider,
                           normalize_language(transcript.language), local_provider_lock)
            for job in dispatched
        ])

    await _finalize_if_done(db, transcript_id, diarization_service)


def _collect_queue_work(db) -> tuple:
    """Move retry-eligible failed jobs back to pending, then return
    ({transcript_id: [pending jobs]}, every transcript id to finalize-check)."""
    pending_or_retry = (
        db.query(TranscriptionJob)
        .filter(TranscriptionJob.status.in_(["pending", "failed"]))
        .all()
    )
    resurrected_transcript_ids = set()
    for job in pending_or_retry:
        if job.status == "failed" and _retry_eligible(job):
            if _job_transition(db, TranscriptionJob, job.id, "pending", expect=("failed",), error=None):
                resurrected_transcript_ids.add(job.transcript_id)
    for tid in resurrected_transcript_ids:
        transcript = db.query(Transcript).filter(Transcript.id == tid).first()
        if transcript and transcript.status != "cancelled":
            transcript.status = "processing"
            transcript.queue_dismissed = False
    db.commit()

    pending = db.query(TranscriptionJob).filter(TranscriptionJob.status == "pending").all()
    by_transcript = {}
    for job in pending:
        by_transcript.setdefault(job.transcript_id, []).append(job)

    # Finalize-check every processing transcript, not just ones with
    # pending jobs this tick. Needed for cancel: cancelling every
    # pending job on a transcript that still has a job 'running'
    # leaves it with zero pending jobs from then on, so it would never
    # appear in by_transcript again — without this, it would never
    # reach _finalize_if_done once that running job completes and
    # would stay stuck at status='processing' forever.
    processing_ids = {
        row[0] for row in db.query(Transcript.id).filter(Transcript.status == "processing").all()
    }
    return by_transcript, set(by_transcript.keys()) | processing_ids


async def _transcript_pass(SessionLocal, transcript_id: int, diarization_service,
                           local_provider_lock: asyncio.Semaphore) -> None:
    """One transcript's dispatch and finalize-check, on its own session, so it
    can outlive the loop pass that started it."""
    db = SessionLocal()
    try:
        jobs = (
            db.query(TranscriptionJob)
            .filter(TranscriptionJob.transcript_id == transcript_id, TranscriptionJob.status == "pending")
            .all()
        )
        if jobs:
            await _process_transcript_jobs(db, transcript_id, jobs, diarization_service, local_provider_lock)
        else:
            await _finalize_if_done(db, transcript_id, diarization_service)
    finally:
        db.close()


async def queue_worker_tick(SessionLocal, diarization_service) -> None:
    """One pass: retry-eligible failed jobs become pending, then dispatch
    pending jobs (grouped by user+provider) up to that user's concurrency
    setting, skipping any dispatch that would exceed rate-limit budget.

    Every transcript with pending jobs this tick is processed CONCURRENTLY
    (asyncio.gather over _process_transcript_jobs), not one-at-a-time —
    a hosted-provider transcript no longer waits for an unrelated
    transcript's dispatch+finalize to finish before its own chunks even
    start.

    return_exceptions=True is required on both gathers above: without it,
    one transcript raising would propagate immediately and, once
    asyncio.run() tears down any still-pending sibling tasks, could cut
    off a sibling's _run_chunk_job mid-await — leaving that job's status
    stuck at "running" forever, since CancelledError isn't caught by
    _run_chunk_job's own `except (ProviderError, Exception)`. Exceptions
    are logged per-transcript instead, and every other transcript still
    runs to completion this tick; the failed transcript is simply retried
    (re-queried from "pending"/"processing") on the next tick, same as it
    would be if queue_worker_loop's outer try/except had caught it today.

    This form waits for everything it started. queue_worker_loop does not
    (issue #488); this one is for callers that need the pass finished when
    it returns.
    """
    db = SessionLocal()
    try:
        by_transcript, finalize_candidate_ids = _collect_queue_work(db)

        # Created fresh per call, not at module scope: asyncio.Semaphore binds
        # to the event loop of its first use, and tests run each tick in its
        # own asyncio.run. This tick waits for everything it starts, so a
        # per-tick lock covers every transcribe() it can overlap with.
        local_provider_lock = asyncio.Semaphore(1)

        transcript_ids = list(by_transcript.keys())
        results = await asyncio.gather(
            *[
                _process_transcript_jobs(db, transcript_id, jobs, diarization_service, local_provider_lock)
                for transcript_id, jobs in by_transcript.items()
            ],
            return_exceptions=True,
        )
        for transcript_id, result in zip(transcript_ids, results):
            if isinstance(result, Exception):
                print(f"[queue] transcript {transcript_id} dispatch/finalize failed: {result}")

        # Transcripts with no pending jobs this tick (e.g. everything
        # still running from a prior tick, or already fully terminal
        # apart from a status flip cancel_transcript_jobs deferred to
        # here) still need a finalize check — see the comment above
        # processing_ids for why this is necessary. Also gathered
        # concurrently, for the same reason as the dispatch loop above.
        remaining_ids = list(finalize_candidate_ids - set(by_transcript.keys()))
        finalize_results = await asyncio.gather(
            *[_finalize_if_done(db, transcript_id, diarization_service) for transcript_id in remaining_ids],
            return_exceptions=True,
        )
        for transcript_id, result in zip(remaining_ids, finalize_results):
            if isinstance(result, Exception):
                print(f"[queue] transcript {transcript_id} finalize failed: {result}")
    finally:
        db.close()


# Transcript passes started by the loop, by transcript id. asyncio keeps only
# a weak reference to a task, and the key stops a second pass from starting
# on a transcript whose pass is still running (a second finalize would re-run
# diarization and queue the paid post-transcription jobs twice).
_transcript_tasks: dict = {}


def _transcript_task_done(transcript_id: int, task) -> None:
    if _transcript_tasks.get(transcript_id) is task:
        del _transcript_tasks[transcript_id]
    if not task.cancelled() and task.exception() is not None:
        print(f"[queue] transcript {transcript_id} dispatch/finalize failed: {task.exception()}")


async def queue_worker_loop(SessionLocal, diarization_service, interval_seconds: float = 5.0) -> None:
    """Runs forever (until cancelled) — call via asyncio.create_task from
    app.py's lifespan startup.

    Each transcript's pass runs as its own task and the loop goes straight
    back to looking for work (issue #488). Waiting for every pass meant one
    long local transcription or diarization held every other upload's chunks
    until it ended, even with slots free."""
    # One lock for the loop's lifetime: passes now overlap across loop
    # iterations, so a per-pass lock would let two local transcribes run at once.
    local_provider_lock = asyncio.Semaphore(1)
    try:
        while True:
            try:
                db = SessionLocal()
                try:
                    _, candidate_ids = _collect_queue_work(db)
                finally:
                    db.close()
                for tid in candidate_ids:
                    if tid in _transcript_tasks:
                        continue
                    task = asyncio.create_task(
                        _transcript_pass(SessionLocal, tid, diarization_service, local_provider_lock))
                    _transcript_tasks[tid] = task
                    task.add_done_callback(lambda t, tid=tid: _transcript_task_done(tid, t))
            except Exception as e:
                print(f"[queue] worker tick failed: {e}")
            await asyncio.sleep(interval_seconds)
    finally:
        # Shutdown: stop the passes with the loop, as cancelling the old
        # tick did. Rows left 'running' are reset on the next start.
        for task in list(_transcript_tasks.values()):
            task.cancel()
        # Also clear the ids now: this map gates dispatch, and a done-callback
        # that never runs (its event loop closed) would block a later loop.
        _transcript_tasks.clear()


def get_rate_limit_gauge(db, user_id: int, provider: str = "groq") -> dict:
    """Return structured rate-limit usage gauge for `provider` (default 'groq')."""
    from backends import LOCAL_PROVIDERS
    from services.pricing import get_provider_stt_rate
    if provider in LOCAL_PROVIDERS:
        return {
            "provider": provider,
            "used_seconds": 0.0,
            "limit_seconds": 0,
            "used_cost": 0.0,
            "limit_cost": 0.0,
            "resets_in_seconds": 0,
            "is_local": True,
        }
    limits = PROVIDER_LIMITS.get(provider, DEFAULT_LIMITS)
    limit_seconds = limits.get("asd", 28800)
    used_seconds = compute_audio_seconds_used(db, user_id, provider, 86400)
    oldest_ts = _oldest_contributing_timestamp(db, user_id, provider, 86400)
    resets_in_seconds = 0
    if oldest_ts:
        now = utcnow_naive()
        expiry = oldest_ts + datetime.timedelta(seconds=86400)
        resets_in_seconds = max(0, round((expiry - now).total_seconds()))
    stt_rate = get_provider_stt_rate(provider)["rate_per_minute"]
    used_cost = round((used_seconds / 60.0) * stt_rate, 4)
    limit_cost = round((limit_seconds / 60.0) * stt_rate, 4)
    return {
        "provider": provider,
        "used_seconds": round(used_seconds, 1),
        "limit_seconds": limit_seconds,
        "used_cost": used_cost,
        "limit_cost": limit_cost,
        "resets_in_seconds": resets_in_seconds,
        "is_local": False,
    }
