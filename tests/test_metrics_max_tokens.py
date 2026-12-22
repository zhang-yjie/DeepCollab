import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conftest import api_headers
from fastapi.testclient import TestClient

import backend.main as main_mod


def _fresh():
    from backend.metrics import reset_for_test

    reset_for_test()


def test_max_tokens_track_and_rollback():
    _fresh()
    from backend.metrics import record_llm, rollback_llm_max, snapshot

    record_llm({"prompt_tokens": 100, "completion_tokens": 50})
    record_llm({"prompt_tokens": 300, "completion_tokens": 20})
    record_llm({"prompt_tokens": 200, "completion_tokens": 400})
    record_llm({"prompt_tokens": 150, "completion_tokens": 100})

    s = snapshot()
    assert s["max_prompt_tokens"] == 300
    assert s["max_completion_tokens"] == 400
    assert len(s["max_records"]) == 3

    r = rollback_llm_max()
    assert r["prompt_tokens"] == 300 and r["completion_tokens"] == 50
    s = snapshot()
    assert s["max_prompt_tokens"] == 300 and s["max_completion_tokens"] == 50
    assert s["max_rollbacks"] == 1

    r = rollback_llm_max()
    assert r["prompt_tokens"] == 100 and r["completion_tokens"] == 50

    r = rollback_llm_max()
    assert r["prompt_tokens"] == 0 and r["completion_tokens"] == 0
    assert r["records_left"] == 0


def test_max_tokens_no_new_record_when_lower():
    _fresh()
    from backend.metrics import record_llm, snapshot

    record_llm({"prompt_tokens": 500, "completion_tokens": 500})
    record_llm({"prompt_tokens": 100, "completion_tokens": 100})
    s = snapshot()
    assert len(s["max_records"]) == 1
    assert s["max_prompt_tokens"] == 500 and s["max_completion_tokens"] == 500
    assert s["prompt_tokens"] == 600 and s["completion_tokens"] == 600


def test_max_tokens_render_and_endpoint(monkeypatch):
    _fresh()
    from backend.metrics import record_llm, render_metrics

    record_llm({"prompt_tokens": 1000, "completion_tokens": 250})
    record_llm({"prompt_tokens": 3000, "completion_tokens": 90})
    text = render_metrics()
    assert "dc_llm_max_prompt_tokens 3000" in text
    assert "dc_llm_max_completion_tokens 250" in text
    assert "dc_llm_max_rollbacks_total 0" in text

    tmp = tempfile.mkdtemp(prefix="dc_maxtok_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None

    client = TestClient(main_mod.app, headers=api_headers())
    r = client.post("/api/metrics/max/rollback")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    assert body["prompt_tokens"] == 1000 and body["completion_tokens"] == 250
    assert body["records_left"] == 1

    rj = client.get("/api/metrics?format=json")
    data = rj.json()
    assert data["max_prompt_tokens"] == 1000 and data["max_completion_tokens"] == 250
    assert data["max_rollbacks"] == 1


def test_max_tokens_reset():
    _fresh()
    from backend.metrics import record_llm, reset_for_test, snapshot

    record_llm({"prompt_tokens": 42, "completion_tokens": 42})
    reset_for_test()
    s = snapshot()
    assert s["max_prompt_tokens"] == 0 and s["max_completion_tokens"] == 0
    assert s["max_records"] == [] and s["max_rollbacks"] == 0
