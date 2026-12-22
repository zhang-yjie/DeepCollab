# -*- coding: utf-8 -*-
"""第二批测试计划 #15：token 速率突增检测（缺口 C7/P2，G3）。

覆盖：
1. 突增场景触发告警计数：窗口内 token 累计超阈值 → rate_spikes +1（触发即清窗口）
2. 不误报常态：低于阈值的小额调用不触发
3. 滑动窗口过期：旧样本离开窗口后不再计入（窗口内累计重置）
4. 与 /api/alerts 联动：告警计数进入告警通道（前端红点可消费）
5. 阈值配置化：configure_token_rate 生效；非法值忽略回退默认

单测纯机械（直接驱动 metrics），0 真实 API 调用。
"""

from conftest import api_headers
import os
import sys
import tempfile
import time

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

import backend.metrics as metrics  # noqa: E402


def _reset():
    metrics.reset_for_test()
    metrics.configure_token_rate(60.0, 100_000)


def test_rate_spike_triggered_once():
    """窗口内累计超阈值 → 告警 +1（触发即清窗口，防重复计数）。"""
    _reset()
    metrics.record_llm({"prompt_tokens": 60_000, "completion_tokens": 10_000})
    assert metrics.snapshot()["rate_spikes"] == 0, "未超阈值不告警"
    metrics.record_llm({"prompt_tokens": 40_000, "completion_tokens": 10_000})  
    assert metrics.snapshot()["rate_spikes"] == 1, "窗口内累计超阈值应告警 +1"
    
    metrics.record_llm({"prompt_tokens": 5_000, "completion_tokens": 5_000})
    assert metrics.snapshot()["rate_spikes"] == 1, "触发后常态调用不应重复告警"


def test_rate_normal_traffic_no_false_positive():
    """常态小额调用（长期低于阈值）→ 0 告警（不误报）。"""
    _reset()
    for _ in range(50):
        metrics.record_llm({"prompt_tokens": 1_000, "completion_tokens": 500})
    assert metrics.snapshot()["rate_spikes"] == 0, "常态调用不应误报"


def test_rate_window_expiry_resets():
    """窗口过期：旧样本离开窗口后累计归零，再次突增可再次告警。"""
    _reset()
    metrics.configure_token_rate(0.2, 100_000)  
    metrics.record_llm({"prompt_tokens": 120_000, "completion_tokens": 0})
    assert metrics.snapshot()["rate_spikes"] == 1

    time.sleep(0.3)  
    metrics.record_llm({"prompt_tokens": 120_000, "completion_tokens": 0})
    assert metrics.snapshot()["rate_spikes"] == 2, "窗口过期后再次突增应再次告警"


def test_rate_config_validation():
    """非法配置值忽略（不崩、回退默认）；合法值生效。"""
    _reset()
    metrics.configure_token_rate(-5, "abc")
    metrics.record_llm({"prompt_tokens": 150_000, "completion_tokens": 0})
    assert metrics.snapshot()["rate_spikes"] == 1, "非法配置应回退默认（150K>100K 仍触发）"


def test_rate_spike_in_alerts_endpoint(monkeypatch):
    """与 /api/alerts 联动：告警计数进入 counts.rate_spikes（前端红点可消费）。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_p0_rate_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None

    _reset()
    metrics.record_llm({"prompt_tokens": 250_000, "completion_tokens": 0})
    assert metrics.snapshot()["rate_spikes"] == 1

    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get("/api/alerts")
    assert r.status_code == 200
    data = r.json()
    assert data["counts"]["rate_spikes"] == 1, "/api/alerts 应暴露速率突增计数"
    assert data["total"] >= 1, "速率突增应计入告警总数（红点触发）"
