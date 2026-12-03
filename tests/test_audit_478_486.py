"""Regression tests for the 2026-12-03 audit findings #478, #479, #481,
#485 and #486 (#480 lives in test_queue_contributing_rows.py)."""
import asyncio
import datetime
import io
import os
from unittest.mock import AsyncMock, patch

from backends.assemblyai import AssemblyAIProvider
from backends.base import TranscriptionResult
from database import Transcript, User

_PASSTHROUGH_TRANSCODE = AsyncMock(side_effect=lambda path, *a, **k: path)


def _test_user(db_session):
    return db_session.query(User).filter(User.username == "testuser").one()


# ── #478: a locked audio file must not turn delete into a 500 ──────────────

def test_delete_transcript_survives_locked_audio_file(client, db_session, tmp_path):
    audio = tmp_path / "locked.mp3"
    audio.write_bytes(b"x")
    t = Transcript(user_id=_test_user(db_session).id, title="t", filename="t.mp3",
                   status="completed", audio_path=str(audio))
    db_session.add(t)
    db_session.commit()
    tid = t.id

    with patch("app.os.remove", side_effect=OSError("file in use")):
        response = client.delete(f"/api/transcripts/{tid}")

    assert response.status_code == 200
    assert db_session.query(Transcript).filter(Transcript.id == tid).first() is None


# ── #479: same file name in the same second must not share a path ──────────

def test_same_name_uploads_in_one_second_get_distinct_paths(client):
    saved = []

    async def _capture(db, user, save_path, **kwargs):
        saved.append(str(save_path))
        return {}

    frozen = datetime.datetime(2026, 12, 3, 12, 0, 0)
    with patch("app.utcnow_naive", return_value=frozen), \
         patch("app._run_transcription_pipeline", AsyncMock(side_effect=_capture)):
        for _ in range(2):
            r = client.post(
                "/api/transcribe",
                files={"file": ("live_capture_1200.webm", io.BytesIO(b"a"), "audio/webm")},
                data={"provider": "groq"},
            )
            assert r.status_code == 200
        r = client.post(
            "/api/bulk-transcribe",
            files=[("files", ("live_capture_1200.webm", io.BytesIO(b"a"), "audio/webm")),
                   ("files", ("live_capture_1200.webm", io.BytesIO(b"b"), "audio/webm"))],
            data={"settings": '{"provider": "groq"}'},
        )
        assert r.status_code == 200

    assert len(saved) == 4
    assert len(set(saved)) == 4


def test_identify_sample_is_deleted_after_use(client):
    seen = {}

    def _identify(db, user_id, path, **kwargs):
        seen["path"] = path
        seen["existed"] = os.path.exists(path)
        return {"matches": [], "probe_model": None, "degraded": False,
                "skipped_model_mismatch": 0, "warning": None}

    with patch("app.voice_id_service.identify_detailed", side_effect=_identify), \
         patch("app.voice_id_service.list_profiles", return_value=[]):
        r = client.post("/api/voices/identify",
                        files={"file": ("probe.wav", io.BytesIO(b"x"), "audio/wav")})

    assert r.status_code == 200
    assert seen["existed"] is True
    assert not os.path.exists(seen["path"])


# ── #481: the short (in-request) path keeps the name and the diarize flag ──

def test_short_upload_stores_original_filename_and_diarize_flag(client, db_session):
    provider_kwargs = {}

    class _FakeProvider:
        async def transcribe(self, audio_path, **kwargs):
            provider_kwargs.update(kwargs)
            # No segments, so the route skips real diarization.
            return TranscriptionResult(full_text="hello", duration_seconds=1.0)

    client.put("/api/providers/groq", json={"api_key": "fake-groq-key"})
    with patch("app.transcode_for_upload", _PASSTHROUGH_TRANSCODE), \
         patch("services.transcription.get_provider", return_value=_FakeProvider()):
        r = client.post(
            "/api/transcribe",
            files={"file": ("standup.mp3", io.BytesIO(b"fake audio bytes"), "audio/mpeg")},
            data={"provider": "groq", "diarize": "true"},
        )

    assert r.status_code == 200, r.text
    t = db_session.query(Transcript).filter(Transcript.id == r.json()["id"]).one()
    assert t.filename == "standup.mp3"
    assert t.diarize_requested is True
    # Row-only fields must not leak into the provider call.
    assert "filename" not in provider_kwargs
    assert "diarize_requested" not in provider_kwargs


def test_retranscribe_keeps_speakers_for_rows_saved_before_the_flag(client, db_session, tmp_path):
    audio = tmp_path / "old.mp3"
    audio.write_bytes(b"x")
    t = Transcript(user_id=_test_user(db_session).id, title="old", filename="old.mp3",
                   status="completed", audio_path=str(audio),
                   diarize_requested=False, diarization_method="pyannote")
    db_session.add(t)
    db_session.commit()

    pipeline = AsyncMock(return_value={})
    with patch("app._run_transcription_pipeline", pipeline):
        r = client.post(f"/api/transcripts/{t.id}/retranscribe", data={"provider": "groq"})

    assert r.status_code == 200
    assert pipeline.await_args.kwargs["diarize"] is True


# ── #485: AssemblyAI units and the null `utterances` field ─────────────────

def _assemblyai_result(payload):
    provider = AssemblyAIProvider({"api_key": "k"})
    with patch.object(provider, "_upload_file", AsyncMock(return_value="u")), \
         patch.object(provider, "_submit_transcript", AsyncMock(return_value="id")), \
         patch.object(provider, "_poll_transcript", AsyncMock(return_value=payload)):
        return asyncio.run(provider.transcribe("x.mp3"))


def test_assemblyai_utterance_times_are_converted_to_seconds():
    result = _assemblyai_result({
        "text": "hi there", "audio_duration": 30,
        "utterances": [{"start": 1500, "end": 26560, "text": "hi there", "speaker": "A"}],
    })
    assert [(s.start, s.end) for s in result.segments] == [(1.5, 26.56)]
    assert result.duration_seconds == 30


def test_assemblyai_null_utterances_keeps_the_text():
    result = _assemblyai_result({"text": "hi there", "audio_duration": 30, "utterances": None})
    assert result.full_text == "hi there"
    assert [(s.start, s.end, s.text) for s in result.segments] == [(0, 30, "hi there")]


# ── #486: stored keys are encrypted, callers need the decrypted value ──────

def test_local_llm_key_is_decrypted_for_hint_and_model_list(client):
    client.put("/api/providers/local_llm",
               json={"api_key": "sk-local-secret-9876", "api_url": "http://127.0.0.1:9/v1"})

    assert client.get("/api/providers/local_llm").json()["api_key"] == "••••9876"

    fake_models = AsyncMock(return_value=[])
    with patch("app.get_correction_models", fake_models):
        assert client.get("/api/correction-models/local_llm").status_code == 200
    assert fake_models.await_args.args == ("local_llm", "http://127.0.0.1:9/v1", "sk-local-secret-9876")
