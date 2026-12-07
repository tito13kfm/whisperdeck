"""Audit finding #487: slow work (model loads, whole-file audio scans, voice
enrollment and matching) must run in a worker thread, not on the event loop,
or every other request waits for it.

Each stub records whether it was called on the loop. asyncio.get_running_loop()
raises in a worker thread and returns on the loop thread.
"""
import asyncio
import io
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
import soundfile as sf

from backends.base import ProviderError
from database import Transcript, TranscriptionJob, User


def _on_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _recorder(seen, result=None, raises=None):
    def stub(*args, **kwargs):
        seen.append(_on_loop())
        if raises is not None:
            raise raises
        return result
    return stub


def test_builtin_model_load_runs_off_the_loop():
    from backends.builtin import BuiltinProvider
    seen = []
    provider = BuiltinProvider({})
    with patch.object(BuiltinProvider, "_get_model", _recorder(seen, raises=ProviderError("stop"))):
        with pytest.raises(ProviderError):
            asyncio.run(provider.transcribe("x.wav"))
    assert seen == [False]


def test_moonshine_model_load_and_decode_run_off_the_loop(tmp_path):
    from backends.moonshine import MoonshineProvider
    wav = tmp_path / "a.wav"
    sf.write(str(wav), np.zeros(1600, dtype=np.float32), 16000)
    seen = []
    transcriber = MagicMock()
    transcriber.transcribe_without_streaming.return_value = SimpleNamespace(lines=[])
    real_read = sf.read

    def fake_read(*a, **k):
        seen.append(_on_loop())
        return real_read(*a, **k)

    provider = MoonshineProvider({"default_model": "base"})
    with patch.object(MoonshineProvider, "_get_transcriber", _recorder(seen, result=transcriber)), \
         patch("soundfile.read", fake_read):
        result = asyncio.run(provider.transcribe(str(wav)))
    assert seen == [False, False]
    assert result.duration_seconds == pytest.approx(0.1)


def test_chunk_audio_scans_run_off_the_loop(tmp_path):
    from services import audio_prep
    seen = []
    with patch.object(audio_prep, "ffmpeg_available", return_value=True), \
         patch.object(audio_prep, "get_audio_duration", _recorder(seen, result=100.0)), \
         patch.object(audio_prep, "detect_silence_midpoints", _recorder(seen, result=[])), \
         patch.object(audio_prep, "is_silent_audio", _recorder(seen, result=False)), \
         patch("os.path.getsize", return_value=1000), \
         patch("subprocess.run", return_value=SimpleNamespace(returncode=0, stderr="")):
        chunks = asyncio.run(audio_prep.chunk_audio("a.mp3", str(tmp_path), target_chunk_bytes=500))
    assert len(chunks) == 2
    assert seen == [False] * 4  # duration, silence scan, one silence check per chunk


def test_chunk_job_silence_check_runs_off_the_loop(db_session, tmp_path):
    from services import queue
    audio = tmp_path / "c0.mp3"
    audio.write_bytes(b"x")
    user = User(username="offloop", password_hash="x", password_salt="y")
    db_session.add(user)
    db_session.commit()
    t = Transcript(user_id=user.id, title="t", filename="f.mp3", status="processing", provider="groq")
    db_session.add(t)
    db_session.commit()
    job = TranscriptionJob(transcript_id=t.id, chunk_index=0, start_time=0.0, end_time=30.0,
                           audio_path=str(audio), status="pending")
    db_session.add(job)
    db_session.commit()

    seen = []
    with patch("services.audio_prep.is_silent_audio", _recorder(seen, result=True)):
        asyncio.run(queue._run_chunk_job(db_session, job, {}, "groq", "en", asyncio.Semaphore(1)))
    assert seen == [False]
    assert job.status == "completed"  # a silent chunk still finishes without a provider call


def test_heuristic_silence_scan_runs_off_the_loop():
    from services.diarization import DiarizationService
    svc = DiarizationService()
    seen = []
    with patch.object(svc, "_pseudo_segments_from_silence", _recorder(seen, result=[])):
        result = asyncio.run(svc.diarize_heuristic("x.wav", segments=None))
    assert seen == [False]
    assert result.segments == []


def test_stereo_channel_scan_runs_off_the_loop(tmp_path):
    from services.diarization import DiarizationService
    wav = tmp_path / "stereo.wav"
    data = np.zeros((1600, 2), dtype=np.float32)
    data[:, 0] = 0.5  # channels differ, so the dual-mono guard passes
    sf.write(str(wav), data, 16000)
    svc = DiarizationService()
    seen = []
    with patch.object(svc, "_active_intervals", _recorder(seen, result=[])):
        result = asyncio.run(svc.diarize_live_stereo(str(wav)))
    assert seen == [False, False]  # mic channel, system channel
    assert result.method == "live_stereo"


def _wav_upload():
    return {"file": ("v.wav", io.BytesIO(b"fake"), "audio/wav")}


def test_voice_enroll_runs_off_the_loop(client):
    seen = []
    with patch("app.voice_id_service.enroll", _recorder(seen, raises=ValueError("stop"))):
        r = client.post("/api/voices/enroll", files=_wav_upload(), data={"name": "A"})
    assert r.status_code == 400, r.text
    assert seen == [False]


def test_voice_identify_runs_off_the_loop(client):
    seen = []
    with patch("app.voice_id_service.identify_detailed", _recorder(seen, raises=RuntimeError("stop"))):
        r = client.post("/api/voices/identify", files=_wav_upload())
    assert r.status_code == 500, r.text
    assert seen == [False]


def test_voice_add_clip_runs_off_the_loop(client):
    seen = []
    with patch("app.voice_id_service.add_clip", _recorder(seen, raises=ValueError("stop"))):
        r = client.post("/api/voices/1/clips", files=_wav_upload())
    assert r.status_code == 400, r.text
    assert seen == [False]


def test_enroll_from_transcript_runs_off_the_loop(client, db_session, tmp_path):
    from unittest.mock import AsyncMock
    audio = tmp_path / "t.mp3"
    audio.write_bytes(b"x")
    sample = tmp_path / "seed.wav"
    sample.write_bytes(b"wav")
    user = db_session.query(User).filter(User.username == "testuser").one()
    t = Transcript(user_id=user.id, title="t", filename="t.mp3", status="completed", audio_path=str(audio))
    db_session.add(t)
    db_session.commit()

    seen = []
    with patch("app.extract_clips_concat", AsyncMock(return_value=str(sample))), \
         patch("app.voice_id_service.add_clip", _recorder(seen, raises=ValueError("stop"))):
        r = client.post(f"/api/transcripts/{t.id}/enroll-speaker",
                        json={"name": "Alice", "clips": [{"start": 0.0, "end": 2.0}]})
    assert r.status_code == 400, r.text
    assert seen == [False]


def _load_from_two_threads(load):
    import threading
    threads = [threading.Thread(target=load) for _ in range(2)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()


def test_builtin_model_is_loaded_once_by_two_threads(tmp_path):
    """Loads now run in threads, so two cache misses can overlap."""
    import sys
    import time
    import types
    from backends import builtin
    loads = []

    def slow_model(*a, **k):
        loads.append(1)
        time.sleep(0.2)
        return object()

    fake = types.ModuleType("faster_whisper")
    fake.WhisperModel = slow_model
    builtin._MODEL_CACHE.clear()
    with patch.dict(sys.modules, {"faster_whisper": fake}), \
         patch.dict("os.environ", {"WHISPER_CACHE_DIR": str(tmp_path)}):
        _load_from_two_threads(lambda: builtin.BuiltinProvider({"device": "cpu"})._get_model())
    builtin._MODEL_CACHE.clear()
    assert len(loads) == 1


def test_moonshine_model_is_loaded_once_by_two_threads():
    import sys
    import time
    import types
    from backends import moonshine
    loads = []

    def slow_transcriber(*a, **k):
        loads.append(1)
        time.sleep(0.2)
        return object()

    fake = types.ModuleType("moonshine_voice")
    fake.string_to_model_arch = MagicMock(return_value="ARCH")
    fake.get_model_for_language = MagicMock(return_value=("/fake/path", "ARCH"))
    fake.model_arch_to_string = MagicMock(return_value="base")
    fake.Transcriber = slow_transcriber
    moonshine._TRANSCRIBER_CACHE.clear()
    with patch.dict(sys.modules, {"moonshine_voice": fake}):
        _load_from_two_threads(lambda: moonshine.MoonshineProvider({"default_model": "base"})._get_transcriber())
    moonshine._TRANSCRIBER_CACHE.clear()
    assert len(loads) == 1
