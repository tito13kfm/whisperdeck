"""Audit finding #493: uploads are streamed to disk instead of read into
memory, and the bulk size check no longer reads every file."""
import io
import json
from unittest.mock import AsyncMock, patch

import app as app_module

_PAYLOAD = bytes(range(256)) * 600  # bigger than one copy buffer


def _recording_pipeline(saved):
    async def fake(db, user, save_path, **kwargs):
        saved.append(open(save_path, "rb").read())
        return {"id": len(saved), "status": "completed"}
    return AsyncMock(side_effect=fake)


def test_single_upload_lands_on_disk_intact(client):
    saved = []
    with patch("app._run_transcription_pipeline", _recording_pipeline(saved)):
        r = client.post("/api/transcribe", files={"file": ("a.mp3", io.BytesIO(_PAYLOAD), "audio/mpeg")})
    assert r.status_code == 200, r.text
    assert saved == [_PAYLOAD]


def test_bulk_upload_to_a_local_provider_lands_on_disk_intact(client):
    """The local-provider size check runs first and must not use up the files."""
    saved = []
    with patch("app._run_transcription_pipeline", _recording_pipeline(saved)):
        r = client.post(
            "/api/bulk-transcribe",
            files=[("files", ("a.mp3", io.BytesIO(_PAYLOAD), "audio/mpeg")),
                   ("files", ("b.mp3", io.BytesIO(_PAYLOAD[::-1]), "audio/mpeg"))],
            data={"settings": json.dumps({"provider": "moonshine"})},
        )
    assert r.status_code == 200, r.text
    assert saved == [_PAYLOAD, _PAYLOAD[::-1]]


def test_bulk_local_size_limit_still_applies(client, monkeypatch):
    monkeypatch.setattr(app_module, "BULK_LOCAL_MAX_BYTES", len(_PAYLOAD) + 1)
    pipeline = AsyncMock()
    with patch("app._run_transcription_pipeline", pipeline):
        r = client.post(
            "/api/bulk-transcribe",
            files=[("files", ("a.mp3", io.BytesIO(_PAYLOAD), "audio/mpeg")),
                   ("files", ("b.mp3", io.BytesIO(_PAYLOAD), "audio/mpeg"))],
            data={"settings": json.dumps({"provider": "moonshine"})},
        )
    assert r.status_code == 400, r.text
    pipeline.assert_not_awaited()


def test_standalone_diarize_upload_lands_on_disk_intact(client):
    from types import SimpleNamespace
    saved = []

    async def fake_eligibility(path, **kwargs):
        saved.append(open(path, "rb").read())
        return SimpleNamespace(eligible=False, reason="stop here")

    with patch("app.evaluate_diarization_eligibility_async", fake_eligibility):
        r = client.post("/api/diarize", files={"file": ("a.wav", io.BytesIO(_PAYLOAD), "audio/wav")})
    assert r.status_code == 400, r.text
    assert saved == [_PAYLOAD]
