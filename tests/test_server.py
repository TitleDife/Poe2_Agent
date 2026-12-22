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
        self.layout = None
        self.assets = None

    def tree_layout(self):
        self.calls.append(("tree_layout",))
        return self.layout

    def tree_eval(self, node_id):
        self.calls.append(("tree_eval", node_id))
        return {"node_id": node_id, "status": "add"}

    def tree_assets_dir(self):
        return self.assets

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


# -- passive tree ---------------------------------------------------------

def test_tree_layout_503_until_ready_then_gzipped(svc):
    with local_client(svc) as client:
        assert client.get("/api/tree/layout").status_code == 503
        svc.layout = {"version": "1_0", "nodes": [{"id": i, "name": "ทดสอบ"} for i in range(2000)]}
        res = client.get("/api/tree/layout")
        again = client.get("/api/tree/layout")
    assert res.status_code == 200
    assert res.headers["content-encoding"] == "gzip"
    assert res.headers["content-type"].startswith("application/json")
    assert int(res.headers["content-length"]) < len(res.content) / 5
    assert res.json() == svc.layout == again.json()


def test_tree_layout_plain_without_gzip(svc):
    svc.layout = {"version": "1_0", "nodes": []}
    with local_client(svc) as client:
        res = client.get("/api/tree/layout", headers={"accept-encoding": "identity"})
    assert res.status_code == 200 and "content-encoding" not in res.headers
    assert res.json() == svc.layout


def test_tree_eval_post(svc):
    with local_client(svc) as client:
        ok = client.post("/api/tree/eval", json={"node_id": 42})
        bad = client.post("/api/tree/eval", json={"node_id": "x"})
    assert ok.json() == {"node_id": 42, "status": "add"}
    assert bad.status_code == 422
    assert ("tree_eval", 42) in svc.calls


@pytest.fixture
def assets(svc, tmp_path):
    folder = tmp_path / "data" / "tree-assets-0.27.0"
    (folder / "sub").mkdir(parents=True)
    (folder / "manifest.json").write_text('{"sprites": {}, "images": {}}', encoding="utf-8")
    (folder / "skills-0.png").write_bytes(b"\x89PNG fake")
    (folder / "sub" / "x.png").write_bytes(b"\x89PNG sub")
    (tmp_path / "data" / "secret.txt").write_text("secret", encoding="utf-8")
    (tmp_path / "data" / "tree-assets-0.27.0-other").mkdir()
    (tmp_path / "data" / "tree-assets-0.27.0-other" / "y.png").write_bytes(b"other")
    return folder


def test_tree_assets_served(svc, assets):
    with local_client(svc) as client:
        assert client.get("/tree-assets/manifest.json").status_code == 404  # not ready
        svc.assets = assets
        manifest = client.get("/tree-assets/manifest.json")
        png = client.get("/tree-assets/skills-0.png")
        sub = client.get("/tree-assets/sub/x.png")
        missing = client.get("/tree-assets/nope.png")
        folder = client.get("/tree-assets/sub")
    assert manifest.status_code == 200 and manifest.json() == {"sprites": {}, "images": {}}
    assert png.status_code == 200 and png.content == b"\x89PNG fake"
    assert png.headers["content-type"] == "image/png"
    assert "max-age=" in png.headers["cache-control"]
    assert "no-cache" in manifest.headers["cache-control"]
    assert sub.status_code == 200
    assert missing.status_code == 404 and folder.status_code == 404


@pytest.mark.parametrize("path", [
    "../secret.txt", "%2e%2e/secret.txt", "%2E%2E%2Fsecret.txt", "sub/../../secret.txt",
    "..%5csecret.txt", "..\\secret.txt", "../tree-assets-0.27.0-other/y.png",
])
def test_tree_assets_traversal_is_404(svc, assets, path):
    svc.assets = assets
    with local_client(svc) as client:
        res = client.get("/tree-assets/" + path)
    assert res.status_code == 404
    assert b"secret" not in res.content and b"other" not in res.content


def test_tree_assets_absolute_paths_are_404(svc, assets, tmp_path):
    svc.assets = assets
    secret = (tmp_path / "data" / "secret.txt").resolve()
    with local_client(svc) as client:
        for path in (secret.as_posix(), "/" + secret.as_posix(), str(secret)):
            res = client.get("/tree-assets/" + path)
            assert res.status_code == 404, path
    # whatever the client normalises, the resolver itself refuses to leave the folder
    for raw in ("../secret.txt", "..\\secret.txt", secret.as_posix(), str(secret), "",
                "sub/../../secret.txt"):
        assert server.asset_file(assets, raw) is None, raw
    assert server.asset_file(assets, "sub/x.png") == (assets / "sub" / "x.png").resolve()


def test_tree_layout_engine_failure_is_500(svc):
    svc.layout = {"error": "โหลดต้นไม้ไม่สำเร็จ"}
    with local_client(svc) as client:
        res = client.get("/api/tree/layout")
    assert res.status_code == 500
    assert res.json() == {"error": "โหลดต้นไม้ไม่สำเร็จ"}


# -- tree tab (static checks) ----------------------------------------------

def test_dashboard_has_tree_tab(svc):
    with local_client(svc) as client:
        page = client.get("/").text
        tree_js = client.get("/static/tree.js")
        app_js = client.get("/static/app.js").text
    assert "หน้าหลัก" in page and "ต้นไม้" in page
    assert 'data-tab="main"' in page and 'data-tab="tree"' in page
    for slot in ("tree-canvas", "tree-panel", "tree-recenter", "tree-show-paths"):
        assert f'id="{slot}"' in page
    assert "<canvas" in page
    assert "กลับไปตำแหน่งตัวละคร" in page
    assert "/static/tree.js" in page
    assert tree_js.status_code == 200
    js = tree_js.text
    for text in ("เดินไปไม่ถึงจากต้นไม้ตอนนี้", "กำลังคำนวณ…",
                 "แปลงรูปต้นไม้ไม่สำเร็จ — แสดงแบบเรียบ", "/api/tree/layout", "/api/tree/eval",
                 "/tree-assets/"):
        assert text in js, text
    assert "ดูบนต้นไม้" in app_js and "showTreePath" in app_js


def test_web_code_never_uses_inner_html():
    for name in ("tree.js", "app.js", "index.html"):
        text = (server.WEB_DIR / name).read_text(encoding="utf-8")
        assert "innerHTML" not in text and "outerHTML" not in text, name
        assert "insertAdjacentHTML" not in text and "document.write" not in text, name


def test_static_files_are_revalidated(svc):
    # Without a Cache-Control the browser may keep an old app.js/tree.js after an update.
    with local_client(svc) as client:
        for path in ("/static/app.js", "/static/tree.js", "/static/style.css"):
            res = client.get(path)
            assert res.status_code == 200
            assert res.headers["cache-control"] == "no-cache", path
            assert "etag" in res.headers
            again = client.get(path, headers={"if-none-match": res.headers["etag"]})
            assert again.status_code == 304
            assert again.headers["cache-control"] == "no-cache", path
        assert "no-store" in client.get("/").headers["cache-control"]
