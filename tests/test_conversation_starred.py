import tempfile


def _make_mm():
    from backend.memory.store import MemoryManager

    return MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_convstar_"))


def test_set_conversation_starred_persists():
    mm = _make_mm()
    cid = mm.create_conversation()["id"]
    assert mm.list_conversations_with_stats()[0]["starred"] is False
    assert mm.set_conversation_starred(cid, True) is True
    assert mm.list_conversations_with_stats()[0]["starred"] is True
    assert mm.list_conversations()[0]["starred"] is True
    assert mm.set_conversation_starred(cid, False) is True
    assert mm.list_conversations_with_stats()[0]["starred"] is False
    assert mm.set_conversation_starred("missing", True) is False


def test_starred_api_toggle_and_list(monkeypatch):
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    from conftest import api_headers

    mm = _make_mm()
    cid = mm.create_conversation()["id"]
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "load_config", lambda: {})
    client = TestClient(main_mod.app, headers=api_headers())

    data = client.put(f"/api/conversations/{cid}/starred", json={"starred": True}).json()
    assert data["ok"] is True
    assert data["starred"] is True
    convs = client.get("/api/conversations").json()["conversations"]
    assert convs[0]["starred"] is True

    data2 = client.put(f"/api/conversations/{cid}/starred", json={"starred": False}).json()
    assert data2["ok"] is True
    assert data2["starred"] is False
    convs2 = client.get("/api/conversations").json()["conversations"]
    assert convs2[0]["starred"] is False

    assert client.put("/api/conversations/missing/starred", json={"starred": True}).json()["ok"] is False


def test_optimize_reports_include_starred(monkeypatch):
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    from conftest import api_headers

    mm = _make_mm()
    cid = mm.create_conversation()["id"]
    mm.set_skill(cid, "optimization")
    mm.set_conversation_starred(cid, True)
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "load_config", lambda: {})
    client = TestClient(main_mod.app, headers=api_headers())
    reports = client.get("/api/optimize/reports").json()["reports"]
    assert reports[0]["id"] == cid
    assert reports[0]["starred"] is True


def test_starred_endpoint_requires_local_token():
    from fastapi.testclient import TestClient

    from backend.main import app

    client = TestClient(app)
    assert client.put("/api/conversations/c1/starred", json={"starred": True}).status_code == 403
