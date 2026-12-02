"""GET /api/providers must not make a network call for the local server.

It runs on every Transcribe and Service panel load. Probing the local
transcription URL there cost about two seconds whenever nothing was
listening, and it probed the default URL instead of the saved one.
"""
from backends.local import LocalProvider


def _local(client):
    return next(p for p in client.get("/api/providers").json() if p["id"] == "local")


def test_local_is_ready_when_a_url_is_saved_and_is_never_probed(client, monkeypatch):
    probes = []

    async def probe(self):
        probes.append(self.api_url)
        return {"ok": False}

    monkeypatch.setattr(LocalProvider, "check_health", probe)

    assert _local(client)["configured"] is False

    client.put("/api/providers/local", json={"api_key": "", "api_url": "http://127.0.0.1:9/v1"})
    assert _local(client)["configured"] is True
    assert probes == []


def test_health_route_probes_the_saved_url_on_demand(client, monkeypatch):
    probes = []

    async def probe(self):
        probes.append(self.api_url)
        return {"ok": True}

    monkeypatch.setattr(LocalProvider, "check_health", probe)
    client.put("/api/providers/local", json={"api_key": "", "api_url": "http://127.0.0.1:9/v1"})

    assert client.get("/api/providers/local/health").json() == {"ok": True, "error": None}
    assert probes == ["http://127.0.0.1:9/v1"]
    assert client.get("/api/providers/nope/health").status_code == 404
