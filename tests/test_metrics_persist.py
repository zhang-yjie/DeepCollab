"""单次峰值持久化（停靠期意见：重启后「单次输入/输出峰值」不重新计）。

覆盖：
- 未启用不碰盘（既有单测零影响）；
- record_llm 破纪录 / rollback 后落盘 metrics_state.json（原子写）；
- enable_metrics_persistence 启动恢复（含损坏文件容错）；
- reset_for_test 回到不碰盘状态；
- TestClient startup 挂载 + 真实跨进程「重启」恢复（subprocess）。
"""

import json
import os
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from conftest import api_headers


def _tmp_dir() -> str:
    return tempfile.mkdtemp(prefix="dc_metrics_persist_")


def _fresh(tmp: str, monkeypatch) -> None:
    from backend.metrics import reset_for_test

    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    reset_for_test()


def _state_file(tmp: str) -> str:
    return os.path.join(tmp, "metrics_state.json")


def test_no_persistence_by_default(monkeypatch):
    """默认不启用：record_llm 破纪录也不写盘（既有单测/运行行为不变）。"""
    _fresh(_tmp_dir(), monkeypatch)
    from backend.metrics import record_llm, snapshot

    record_llm({"prompt_tokens": 12345, "completion_tokens": 678})
    s = snapshot()
    assert s["max_prompt_tokens"] == 12345
    assert not os.path.exists(_state_file(os.environ["SUPERGUY_DATA_DIR"]))


def test_record_breaks_record_persists(monkeypatch):
    tmp = _tmp_dir()
    _fresh(tmp, monkeypatch)
    from backend.metrics import enable_metrics_persistence, record_llm, snapshot

    assert enable_metrics_persistence() is False  # 首次运行无盘上状态
    record_llm({"prompt_tokens": 100, "completion_tokens": 50})
    record_llm({"prompt_tokens": 3000, "completion_tokens": 90})

    with open(_state_file(tmp), "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["max_prompt_tokens"] == 3000
    assert data["max_completion_tokens"] == 90
    assert data["max_rollbacks"] == 0
    assert len(data["max_records"]) == 2

    # 更低不破纪录：不重写盘（内容保持）
    before = os.path.getmtime(_state_file(tmp))
    record_llm({"prompt_tokens": 1, "completion_tokens": 1})
    assert os.path.getmtime(_state_file(tmp)) == before
    assert snapshot()["max_prompt_tokens"] == 3000


def test_restore_from_state_file(monkeypatch):
    tmp = _tmp_dir()
    _fresh(tmp, monkeypatch)
    from backend.metrics import enable_metrics_persistence, snapshot

    with open(_state_file(tmp), "w", encoding="utf-8") as f:
        json.dump({
            "max_prompt_tokens": 5555,
            "max_completion_tokens": 666,
            "max_rollbacks": 3,
            "max_records": [
                {"ts": 100.0, "prompt_tokens": 5555, "completion_tokens": 666},
                {"ts": 200.0, "prompt_tokens": 4000, "completion_tokens": 500},
            ],
        }, f)

    assert enable_metrics_persistence() is True
    s = snapshot()
    assert s["max_prompt_tokens"] == 5555
    assert s["max_completion_tokens"] == 666
    assert s["max_rollbacks"] == 3
    assert len(s["max_records"]) == 2


def test_rollback_persists(monkeypatch):
    tmp = _tmp_dir()
    _fresh(tmp, monkeypatch)
    from backend.metrics import enable_metrics_persistence, record_llm, rollback_llm_max

    enable_metrics_persistence()
    record_llm({"prompt_tokens": 1000, "completion_tokens": 250})
    record_llm({"prompt_tokens": 3000, "completion_tokens": 90})

    r = rollback_llm_max()
    assert r["prompt_tokens"] == 1000 and r["completion_tokens"] == 250

    with open(_state_file(tmp), "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["max_prompt_tokens"] == 1000
    assert data["max_completion_tokens"] == 250
    assert data["max_rollbacks"] == 1
    assert len(data["max_records"]) == 1


def test_corrupt_state_file_degrades_to_zero(monkeypatch):
    tmp = _tmp_dir()
    _fresh(tmp, monkeypatch)
    from backend.metrics import enable_metrics_persistence, snapshot

    with open(_state_file(tmp), "w", encoding="utf-8") as f:
        f.write("{not valid json!!")

    assert enable_metrics_persistence() is False  # 损坏 → 按零起点，不崩溃
    s = snapshot()
    assert s["max_prompt_tokens"] == 0 and s["max_completion_tokens"] == 0


def test_reset_for_test_disables_persistence(monkeypatch):
    tmp = _tmp_dir()
    _fresh(tmp, monkeypatch)
    from backend.metrics import (
        enable_metrics_persistence,
        record_llm,
        reset_for_test,
    )

    enable_metrics_persistence()
    record_llm({"prompt_tokens": 500, "completion_tokens": 500})
    assert os.path.exists(_state_file(tmp))
    with open(_state_file(tmp), "r", encoding="utf-8") as f:
        saved = json.load(f)

    reset_for_test()
    record_llm({"prompt_tokens": 9999, "completion_tokens": 9999})  # 不应再写盘
    with open(_state_file(tmp), "r", encoding="utf-8") as f:
        assert json.load(f) == saved


def test_startup_enables_and_rollback_endpoint_persists(monkeypatch):
    """TestClient 触发 startup → 持久化启用；rollback 端点后盘上同步。"""
    tmp = _tmp_dir()
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.metrics import record_llm, reset_for_test

    reset_for_test()
    record_llm({"prompt_tokens": 1000, "completion_tokens": 250})
    record_llm({"prompt_tokens": 3000, "completion_tokens": 90})

    import backend.main as main_mod
    from backend.memory.store import MemoryManager

    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None

    from fastapi.testclient import TestClient

    # with 语句确保 lifespan startup 触发（真实 uvicorn 运行即走该钩子）
    with TestClient(main_mod.app, headers=api_headers()) as client:
        r = client.post("/api/metrics/max/rollback")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is True

    with open(_state_file(tmp), "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["max_prompt_tokens"] == 1000
    assert data["max_completion_tokens"] == 250
    assert data["max_rollbacks"] == 1


def test_restart_in_new_process_restores_state(monkeypatch):
    """真实「重启」：子进程冷启动后 enable 恢复盘上峰值（用户报障场景）。"""
    tmp = _tmp_dir()
    _fresh(tmp, monkeypatch)
    from backend.metrics import enable_metrics_persistence, record_llm

    enable_metrics_persistence()
    record_llm({"prompt_tokens": 100, "completion_tokens": 50})
    record_llm({"prompt_tokens": 3000, "completion_tokens": 400})

    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    code = (
        "import sys; sys.path.insert(0, r'{root}');"
        "from backend.metrics import enable_metrics_persistence, snapshot;"
        "ok = enable_metrics_persistence(); s = snapshot();"
        "print('RESULT', ok, s['max_prompt_tokens'], s['max_completion_tokens'],"
        " s['max_rollbacks'], len(s['max_records']))"
    ).format(root=repo_root)
    env = dict(os.environ)
    env["SUPERGUY_DATA_DIR"] = tmp
    out = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True, text=True, env=env, timeout=120, cwd=repo_root,
    )
    assert out.returncode == 0, out.stderr
    parts = [p for p in out.stdout.split() if p != "RESULT"]
    assert parts[:5] == ["True", "3000", "400", "0", "2"], out.stdout
