import threading

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from poe2_advisor import __main__ as launcher
from poe2_advisor import server
from poe2_advisor.config import AppConfig


def _state(status="ready", **extra):
    state = {"status": status, "warnings": [], "source": "character", "updated_at": "t",
             "preset": "boss", "character": None, "main_skill": None, "skills": [],
             "stats": None, "supports": [], "pairings": [], "passives": [],
             "best": {"supports": None, "pairings": None, "passives": None},
             "explanation": {"status": "pending", "sections": {}, "message": None}}
    state.update(extra)
    return state


class FakeService:
    def __init__(self, config=None):
        self.config = config or AppConfig()
        self.publish = lambda s: None
        self.calls = []
        self._state = _state()

    def start(self):
        self.calls.append(("start",))

    def stop(self):
        self.calls.append(("stop",))

    def state(self):
        return dict(self._state)

    def set_main_skill(self, index):
        self.calls.append(("set_main_skill", index))

    def set_preset(self, name):
        if name not in ("boss", "mapping"):
            raise ValueError(name)
        self.calls.append(("set_preset", name))

    def select_source(self, kind, path):
        self.calls.append(("select_source", kind, path))


def local_client(svc, host="127.0.0.1"):
    return TestClient(server.create_app(svc), base_url=f"http://{host}:{svc.config.port}")


@pytest.fixture
def svc(tmp_path):
    return FakeService(AppConfig(data_dir=tmp_path / "data", pob_builds=tmp_path / "builds"))


def test_state_endpoint(svc):
    svc._state = _state("analyzing", main_skill=2)
    with local_client(svc) as client:
        res = client.get("/api/state")
    assert res.status_code == 200
    assert res.json()["status"] == "analyzing"
    assert res.json()["main_skill"] == 2


def test_lifespan_starts_and_stops_service(svc):
    with local_client(svc):
        assert svc.calls == [("start",)]
    assert svc.calls == [("start",), ("stop",)]


def test_dashboard_served(svc):
    with local_client(svc) as client:
        page = client.get("/")
        js = client.get("/static/app.js")
    assert page.status_code == 200
    assert "<html" in page.text and "app.js" in page.text
    assert js.status_code == 200
    assert "ตัวเลขใช้เทียบ ไม่ใช่ค่าจริง 100%" in page.text + js.text


def test_dashboard_has_stat_and_warning_slots(svc):
    with local_client(svc) as client:
        page = client.get("/").text
    for slot in ("main-skill-label", "stat-dps", "stat-ehp", "stat-life", "stat-es",
                 "stat-evasion", "pob-warnings"):
        assert f'id="{slot}"' in page


def test_foreign_host_is_rejected(svc):
    with local_client(svc, host="localhost") as client:
        assert client.get("/api/state").status_code == 200
    with TestClient(server.create_app(svc), base_url="http://evil.example:8765") as client:
        assert client.get("/api/state").status_code == 403
        assert client.get("/").status_code == 403
    with local_client(svc) as client:
        assert client.get("/", headers={"host": "127.0.0.1:9999"}).status_code == 403


def test_ws_rejects_foreign_origin(svc):
    port = svc.config.port
    with local_client(svc) as client:
        with client.websocket_connect(f"ws://127.0.0.1:{svc.config.port}/ws", headers={"origin": f"http://localhost:{port}"}) as ws:
            assert ws.receive_json()["status"] == "ready"
        with client.websocket_connect(f"ws://127.0.0.1:{svc.config.port}/ws") as ws:  # no Origin (non-browser client)
            assert ws.receive_json()["status"] == "ready"
        for origin in ("http://evil.example", f"http://127.0.0.1:{port + 1}"):
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect(f"ws://127.0.0.1:{svc.config.port}/ws", headers={"origin": origin}) as ws:
                    ws.receive_json()


def test_ws_pushes_on_publish(svc):
    with local_client(svc) as client:
        with client.websocket_connect(f"ws://127.0.0.1:{svc.config.port}/ws") as ws:
            assert ws.receive_json()["status"] == "ready"  # current state on connect
            # publish comes from a service thread while its lock is held
            t = threading.Thread(target=svc.publish, args=(_state("analyzing", main_skill=3),))
            t.start()
            t.join(timeout=2)
            assert not t.is_alive()
            pushed = ws.receive_json()
    assert pushed["status"] == "analyzing" and pushed["main_skill"] == 3


def test_publish_without_loop_does_not_raise(svc):
    server.create_app(svc)  # not started: no event loop attached yet
    svc.publish(_state("loading"))


def test_server_binds_localhost_only(monkeypatch, tmp_path):
    assert server.HOST == "127.0.0.1"
    seen = {}

    def fake_run(app, host, port, **kw):
        seen.update(host=host, port=port)

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("POE2_ADVISOR_NO_BROWSER", "1")
    monkeypatch.setattr(launcher.uvicorn, "run", fake_run)
    monkeypatch.setattr(launcher, "AnalysisService", lambda *a, **kw: FakeService())
    launcher.main([])
    assert seen == {"host": "127.0.0.1", "port": AppConfig().port}


def test_main_skill_post_calls_service(svc):
    with local_client(svc) as client:
        res = client.post("/api/main-skill", json={"index": 3})
        bad = client.post("/api/main-skill", json={"index": "x"})
    assert res.status_code == 200
    assert bad.status_code == 422
    assert ("set_main_skill", 3) in svc.calls


def test_preset_post(svc):
    with local_client(svc) as client:
        ok = client.post("/api/preset", json={"preset": "mapping"})
        bad = client.post("/api/preset", json={"preset": "nope"})
    assert ok.status_code == 200 and bad.status_code == 400
    assert ("set_preset", "mapping") in svc.calls


def test_builds_and_source(svc, tmp_path):
    builds = tmp_path / "builds"
    builds.mkdir()
    (builds / "b.xml").write_text("<x/>")
    (builds / "a.xml").write_text("<x/>")
    (builds / "notes.txt").write_text("")
    with local_client(svc) as client:
        listed = client.get("/api/builds").json()
        ok = client.post("/api/source", json={"kind": "build", "path": "a.xml"})
        escape = client.post("/api/source", json={"kind": "build", "path": "../a.xml"})
        missing = client.post("/api/source", json={"kind": "build", "path": "zzz.xml"})
        char = client.post("/api/source", json={"kind": "character"})
    assert listed == {"builds": ["a.xml", "b.xml"]}
    assert ok.status_code == 200 and char.status_code == 200
    assert escape.status_code == 400 and missing.status_code == 400
    assert ("select_source", "build", builds / "a.xml") in svc.calls
    assert ("select_source", "character", None) in svc.calls


def test_builds_without_folder(svc):
    with local_client(svc) as client:
        assert client.get("/api/builds").json() == {"builds": []}
