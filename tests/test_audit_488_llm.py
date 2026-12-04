"""Audit finding #488, LLM worker: the loop must not wait for the jobs it
started before it looks for new work."""
import asyncio
from contextlib import suppress
from unittest.mock import patch

from database import User
from services import llm_jobs
from services.llm_jobs import enqueue_llm_job, llm_worker_loop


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


def _assistant_job(db, username):
    user = User(username=username, password_hash="x", password_salt="y")
    db.add(user)
    db.commit()
    job = enqueue_llm_job(db, user.id, None, "assistant", "groq", "m", result_json={"user_request": username})
    db.commit()
    return job.id


def test_loop_starts_new_work_while_an_earlier_job_is_still_running(db_session):
    started = []

    async def main():
        release = asyncio.Event()

        async def fake_run(session_factory, job_id, *a, **k):
            started.append(job_id)
            if len(started) == 1:
                await release.wait()  # the long job: never released in this test

        with patch("services.llm_jobs.run_llm_job", fake_run):
            first = _assistant_job(db_session, "slow-one")
            loop_task = asyncio.create_task(
                llm_worker_loop(lambda: _NoCloseSession(db_session), None, interval_seconds=0.01))
            await _until(lambda: started == [first])
            second = _assistant_job(db_session, "quick-one")
            await _until(lambda: second in started)
            assert len(llm_jobs._job_tasks) == 1  # the long job is still going

            loop_task.cancel()
            with suppress(asyncio.CancelledError):
                await loop_task
            await asyncio.sleep(0.05)
            assert not llm_jobs._job_tasks  # shutdown stops the job with the loop

    asyncio.run(main())


def test_loop_runs_a_real_job_to_its_end(db_session):
    """No fake here: the real run_llm_job, started by the loop. With no API
    key saved the job ends quickly as failed, which is enough to show the
    loop's task ran it to a finish."""
    from database import LlmJob
    job_id = _assistant_job(db_session, "keyless")

    async def main():
        loop_task = asyncio.create_task(
            llm_worker_loop(lambda: _NoCloseSession(db_session), None, interval_seconds=0.01))

        def finished():
            db_session.expire_all()
            return db_session.query(LlmJob).filter(LlmJob.id == job_id).one().status == "failed"

        await _until(finished)
        loop_task.cancel()
        with suppress(asyncio.CancelledError):
            await loop_task

    asyncio.run(main())
    job = db_session.query(LlmJob).filter(LlmJob.id == job_id).one()
    assert "API key" in (job.error or "")
    assert job.attempts == 1
