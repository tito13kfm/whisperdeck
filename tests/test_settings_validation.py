"""Issue #476: settings values are checked against the type of their default."""
import asyncio
from unittest.mock import patch

import pytest

from database import User
from services.settings import DEFAULT_SETTINGS, _valid_setting, get_user_settings


@pytest.mark.parametrize("body", [
    {"cleanup_loudnorm_target": "-23:x=1"},
    {"cleanup_loudnorm_target": True},
    {"max_concurrent_chunks": -1},
    {"max_concurrent_chunks": 0},
    {"chunk_threshold_mb": "20"},
    {"bitrate_kbps": 128.5},
    {"auto_correct": 1},
    {"hf_token": 5},
    {"bulk_defaults": "x"},
    {"export_directory": None},
])
def test_put_settings_rejects_wrong_type_or_range(client, body):
    r = client.put("/api/settings", json=body)
    assert r.status_code == 400
    key = next(iter(body))
    assert key in r.json()["detail"]
    assert client.get("/api/settings").json()[key] == DEFAULT_SETTINGS[key]


def test_put_settings_accepts_what_the_page_sends(client):
    body = {
        "bitrate_kbps": 64, "chunk_threshold_mb": 10, "max_concurrent_chunks": 1,
        "auto_correct": False,
        "cleanup_loudnorm_target": -16,       # an int for a float setting
        "cleanup_vad_threshold": 0,
        "cleanup_hallu_logprob_cutoff": -1.5,
        "export_directory": "",
        "bulk_defaults": {"provider": "openai", "num_speakers": None},
    }
    r = client.put("/api/settings", json=body)
    assert r.status_code == 200
    for key, value in body.items():
        if key != "bulk_defaults":
            assert r.json()[key] == value


def test_huge_integer_is_stored_not_a_server_error(client):
    r = client.put("/api/settings", json={"cleanup_vad_min_silence_ms": 10 ** 400})
    assert r.status_code == 200
    assert not _valid_setting("cleanup_vad_threshold", float("nan"))


def test_bad_value_already_stored_falls_back_to_the_default(client, db_session):
    user = db_session.query(User).filter(User.username == "testuser").first()
    user.settings = {"max_concurrent_chunks": -1, "cleanup_loudnorm_target": "-23:x=1", "bitrate_kbps": 64}
    db_session.commit()
    settings = get_user_settings(db_session, user.id)
    assert settings["max_concurrent_chunks"] == 4
    assert settings["cleanup_loudnorm_target"] == -23.0
    assert settings["bitrate_kbps"] == 64


def test_cleanup_never_puts_text_into_the_ffmpeg_filter(tmp_path):
    from services.audio_cleanup import cleanup_audio

    settings = {"cleanup_loudnorm_enabled": True, "cleanup_loudnorm_target": "-23:x=1,extra"}
    with patch("services.audio_cleanup._ffmpeg_available", return_value=True), \
         patch("services.audio_cleanup._ffmpeg_bin", return_value="ffmpeg"), \
         patch("subprocess.run") as mock_run, \
         patch("os.path.isfile", return_value=True):
        mock_run.return_value.returncode = 0
        asyncio.run(cleanup_audio("/tmp/recording.m4a", str(tmp_path), settings))
    cmd = mock_run.call_args[0][0]
    assert "loudnorm=I=-23.0:TP=-1.5:LRA=11:linear=true" in cmd
    assert not any("extra" in str(part) for part in cmd)
