"""Server side of audit findings #482 (wrong language codes already saved
before the page was fixed) and #491 (bootstrap carries the saved setting the
deck toggle starts from)."""
import io
from unittest.mock import AsyncMock, patch

from database import Transcript, User

_PASSTHROUGH_TRANSCODE = AsyncMock(side_effect=lambda path, *a, **k: path)


async def _stub_transcribe(db, user_id, **kwargs):
    t = Transcript(user_id=user_id, title="t", filename="f.mp3", status="completed", full_text="hi")
    db.add(t)
    db.commit()
    return t


def test_legacy_language_code_is_mapped_on_upload(client):
    client.put("/api/providers/groq", json={"api_key": "fake-groq-key"})
    fake = AsyncMock(side_effect=_stub_transcribe)
    with patch("app.transcode_for_upload", _PASSTHROUGH_TRANSCODE), \
         patch("app.transcription_service.transcribe", fake):
        r = client.post(
            "/api/transcribe",
            files={"file": ("a.mp3", io.BytesIO(b"fake audio bytes"), "audio/mpeg")},
            data={"provider": "groq", "language": "sp"},
        )
    assert r.status_code == 200, r.text
    assert fake.await_args.kwargs["language"] == "es"


def test_legacy_language_code_is_mapped_on_retranscribe(client, db_session, tmp_path):
    audio = tmp_path / "old.mp3"
    audio.write_bytes(b"fake audio bytes")
    user = db_session.query(User).filter(User.username == "testuser").one()
    t = Transcript(user_id=user.id, title="old", filename="old.mp3", status="completed",
                   audio_path=str(audio), language="ge")
    db_session.add(t)
    db_session.commit()

    client.put("/api/providers/groq", json={"api_key": "fake-groq-key"})
    fake = AsyncMock(side_effect=_stub_transcribe)
    with patch("app.transcode_for_upload", _PASSTHROUGH_TRANSCODE), \
         patch("app.transcription_service.transcribe", fake):
        r = client.post(f"/api/transcripts/{t.id}/retranscribe", data={"provider": "groq"})
    assert r.status_code == 200, r.text
    assert fake.await_args.kwargs["language"] == "de"


def test_saved_bulk_default_with_legacy_code_reads_back_fixed(client):
    r = client.put("/api/settings", json={"bulk_defaults": {"provider": "groq", "language": "ch"}})
    assert r.status_code == 200, r.text
    assert client.get("/api/settings").json()["bulk_defaults"]["language"] == "zh"


def test_bootstrap_carries_the_saved_auto_correct(client):
    # The default is True, so a saved False proves the stored value is sent.
    assert client.put("/api/settings", json={"auto_correct": False}).status_code == 200
    assert client.get("/api/bootstrap").json()["settings"]["auto_correct"] is False


def test_settings_read_survives_a_non_string_bulk_language(client):
    # Stored JSON can hold any type; a list is unhashable and must not break
    # every settings read (bootstrap included).
    assert client.put("/api/settings", json={"bulk_defaults": {"language": ["ch"]}}).status_code == 200
    assert client.get("/api/bootstrap").status_code == 200


def test_chunk_worker_maps_a_legacy_code_on_an_old_row(db_session):
    """Retry and resume dispatch from the stored row, not from the request."""
    import asyncio

    from database import TranscriptionJob
    from services import queue

    user = User(username="legacy-lang", password_hash="x", password_salt="y")
    db_session.add(user)
    db_session.commit()
    t = Transcript(user_id=user.id, title="t", filename="t.mp3", provider="moonshine",
                   status="processing", language="sp")
    db_session.add(t)
    db_session.commit()
    job = TranscriptionJob(transcript_id=t.id, chunk_index=0, start_time=0.0, end_time=30.0,
                           audio_path="x", status="pending")
    db_session.add(job)
    db_session.commit()

    run = AsyncMock()
    with patch.object(queue, "_run_chunk_job", run), \
         patch.object(queue, "_finalize_if_done", AsyncMock()):
        asyncio.run(queue._process_transcript_jobs(db_session, t.id, [job], None, asyncio.Semaphore(1)))

    assert run.call_args.args[4] == "es"
