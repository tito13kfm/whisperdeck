"""Audit finding #488, chunk worker: the loop must not wait for one
transcript's pass before it starts work on another."""
import asyncio
from contextlib import suppress
from types import SimpleNamespace
from unittest.mock import patch

from database import Transcript, TranscriptionJob, User
from services import queue
from services.queue import queue_worker_loop


class _NoCloseSession:
    def __init__(self, db):
        self._db = db

    def __getattr__(self, name):
        if name == "close":
            return lambda: None
        return getattr(self._db, name)


async def _until(condition, timeout=3.0):
    for _ in range(int(timeout / 0.01)):
        if condition():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("condition not reached in time")


async def _stop(loop_task):
    loop_task.cancel()
    with suppress(asyncio.CancelledError):
        await loop_task
    await asyncio.sleep(0.05)


def _transcript(db, username, provider, with_chunk=True):
    user = User(username=username, password_hash="x", password_salt="y")
    db.add(user)
    db.commit()
    t = Transcript(user_id=user.id, title="t", filename="f.wav", status="processing",
                   provider=provider, model="base")
    db.add(t)
    db.commit()
    if with_chunk:
        db.add(TranscriptionJob(transcript_id=t.id, chunk_index=0, start_time=0.0, end_time=10.0,
                                audio_path="missing.mp3", status="pending"))
        db.commit()
    return t.id


def _result(text=""):
    return SimpleNamespace(segments=[], full_text=text, language="en", model="m")


def _start_loop(db):
    return asyncio.create_task(queue_worker_loop(lambda: _NoCloseSession(db), None, interval_seconds=0.01))


def test_new_upload_starts_while_an_earlier_chunk_is_still_running(db_session):
    entered = []

    async def main():
        hold = asyncio.Event()  # never set: the first chunk stays in flight

        class _Provider:
            async def transcribe(self, path, **k):
                entered.append(path)
                if len(entered) == 1:
                    await hold.wait()
                return _result()

        with patch("services.queue.get_provider", return_value=_Provider()):
            _transcript(db_session, "slow", "groq")
            loop_task = _start_loop(db_session)
            await _until(lambda: len(entered) == 1)
            _transcript(db_session, "quick", "groq")
            await _until(lambda: len(entered) == 2)
            await _until(lambda: len(queue._transcript_tasks) == 1)  # quick one finished, slow one still going
            await _stop(loop_task)
            assert not queue._transcript_tasks  # shutdown stops the pass with the loop

    asyncio.run(main())


def test_no_second_finalize_while_one_is_still_running(db_session):
    calls = []

    async def main():
        hold = asyncio.Event()

        async def slow_finalize(db, transcript_id, diarization_service):
            calls.append(transcript_id)
            await hold.wait()  # a long diarization

        with patch("services.queue._finalize_if_done", slow_finalize):
            _transcript(db_session, "diarizing", "groq", with_chunk=False)
            loop_task = _start_loop(db_session)
            await _until(lambda: len(calls) == 1)
            await asyncio.sleep(0.2)  # many loop passes
            assert len(calls) == 1
            await _stop(loop_task)

    asyncio.run(main())


def test_local_transcribes_never_overlap_across_passes(db_session):
    in_flight = []
    peak = []

    async def main():
        release = asyncio.Event()

        class _Provider:
            async def transcribe(self, path, **k):
                in_flight.append(1)
                peak.append(len(in_flight))
                if len(peak) == 1:
                    await release.wait()
                in_flight.pop()
                return _result()

        with patch("services.queue.get_provider", return_value=_Provider()):
            _transcript(db_session, "local-a", "moonshine")
            loop_task = _start_loop(db_session)
            await _until(lambda: len(peak) == 1)
            _transcript(db_session, "local-b", "moonshine")
            await _until(lambda: len(queue._transcript_tasks) == 2)  # b's pass started
            await asyncio.sleep(0.1)
            assert len(peak) == 1  # b waits on the lock
            release.set()
            await _until(lambda: len(peak) == 2)
            assert max(peak) == 1
            await _stop(loop_task)

    asyncio.run(main())


def test_loop_runs_a_transcript_to_completed(db_session):
    """Only the provider is faked: the real pass claims the chunk, runs it and
    finalizes the transcript. The session must hold no open transaction (and
    so no pool connection) while the provider call is in flight."""
    open_tx = []

    class _Provider:
        async def transcribe(self, path, **k):
            open_tx.append(db_session.in_transaction())
            return SimpleNamespace(
                segments=[SimpleNamespace(start=0.0, end=1.0, text="hello", speaker=None,
                                          confidence=None, no_speech_prob=None)],
                full_text="hello", language="en", model="m")

    tid = _transcript(db_session, "whole", "groq")

    async def main():
        with patch("services.queue.get_provider", return_value=_Provider()):
            loop_task = _start_loop(db_session)

            def done():
                db_session.expire_all()
                return db_session.query(Transcript).filter(Transcript.id == tid).one().status == "completed"

            await _until(done)
            await _stop(loop_task)

    asyncio.run(main())
    t = db_session.query(Transcript).filter(Transcript.id == tid).one()
    assert t.full_text == "hello"
    job = db_session.query(TranscriptionJob).filter(TranscriptionJob.transcript_id == tid).one()
    assert (job.status, job.attempts) == ("completed", 1)
    assert open_tx == [False]
