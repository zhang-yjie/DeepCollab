# -*- coding: utf-8 -*-
"""test_e2e_live.py — 真实前后端联调测试用例（需要真实 API key + 网络）。

启动真实后端（uvicorn，端口默认 8700，可用 DEEPCOLLAB_BACKEND_PORT 覆盖）→ WebSocket 连接 /ws/chat → 发送真实消息
（走真实 LLM：deepseek）→ 收集事件流直到 done/error → 断言协议链路。

REST 冒烟：/api/conversations、/api/config（掩码）、/api/stats。

运行：python tests/test_e2e_live.py（前置：backend/data/config.json 已配真实 key）
注意：真实 LLM 调用产生费用与耗时（单轮 10-60s），非 CI 用例。
"""
import asyncio
import json
import os
import subprocess
import sys
import time
import urllib.request

PORT = int(os.environ.get("DEEPCOLLAB_BACKEND_PORT", "8700"))
WS_URL = f"ws://127.0.0.1:{PORT}/ws/chat"
BASE = f"http://127.0.0.1:{PORT}"

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


def _http_json(path: str, method: str = "GET", body: dict | None = None):
    req = urllib.request.Request(BASE + path, method=method)
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, data=data, timeout=10) as r:
        return json.loads(r.read().decode("utf-8"))


async def _run_case(msg: str, timeout_s: int = 180) -> dict:
    """连接 WS 发一条真实消息，收集事件直到 done/error，返回事件摘要。"""
    import websockets

    events: list[dict] = []
    async with websockets.connect(WS_URL, max_size=64 * 1024 * 1024) as ws:
        conv_id = f"e2e-{int(time.time() * 1000)}"
        await ws.send(json.dumps({"type": "chat", "content": msg, "conversation_id": conv_id}, ensure_ascii=False))
        deadline = time.time() + timeout_s
        while time.time() < deadline:
            raw = await asyncio.wait_for(ws.recv(), timeout=min(30, deadline - time.time()))
            ev = json.loads(raw)
            events.append(ev)
            if ev.get("type") in ("done", "error", "pipeline_abort"):
                break
    types = [e.get("type") for e in events]
    done = next((e for e in events if e.get("type") == "done"), None)
    err = next((e for e in events if e.get("type") == "error"), None)
    ab = next((e for e in events if e.get("type") == "pipeline_abort"), None)
    content_len = sum(len(e.get("delta") or "") for e in events if e.get("type") == "token")
    return {
        "conv_id": conv_id,
        "types": types,
        "done": done,
        "error": err,
        "abort": ab,
        "content_chars": content_len,
        "event_count": len(events),
    }


async def main():
    print("=== 真实前后端联调 ===")
    
    proc = None
    try:
        _http_json("/api/config")
        print(f"[0] 后端已在运行（{PORT}）")
    except Exception:
        print(f"[0] 启动后端 uvicorn:{PORT} ...")
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "backend.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
            cwd=BACKEND_ROOT,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        for _ in range(40):
            try:
                _http_json("/api/config")
                break
            except Exception:
                time.sleep(0.5)
        else:
            print("[0] 后端启动失败（40 次探测超时）")
            proc.terminate()
            return 1

    problems: list[str] = []
    try:
        
        cfg = _http_json("/api/config")
        keys = sorted(cfg.keys())
        print(f"[1] GET /api/config -> {len(keys)} 键；providers={[p.get('id') for p in cfg.get('providers', [])]}")
        masked = [str(p.get('api_key') or '') for p in cfg.get('providers', [])]
        assert all('****' in k or k == '' for k in masked), "api_key 应掩码下发"
        convs = _http_json("/api/conversations")
        print(f"[1] GET /api/conversations -> {len(convs.get('conversations', []))} 条")

        
        print("[2] 发送真实消息：你好，请用一句话自我介绍")
        r = await _run_case("你好，请用一句话自我介绍")
        types = r["types"]
        print(f"[2] 事件序列（{r['event_count']} 条）：{types[:20]}")
        if r["done"]:
            print(f"    done: cost_total={r['done'].get('cost_total')} tokens={r['done'].get('tokens_total')}")
            print(f"    回复字符数（流式累积）：{r['content_chars']}")
        elif r["abort"]:
            problems.append(f"WS 对话被中断: {r['abort'].get('abort_reason')}")
        elif r["error"]:
            problems.append(f"WS 对话报错: {r['error'].get('content')}")
        else:
            problems.append("WS 对话超时未收敛（无 done/error）")

        
        assert "start" in types, "应收到 start 事件"
        if "done" in types:
            assert "mode_decided" in types, "done 前应有 mode_decided"
        if "token" not in types and r["done"] is None:
            problems.append("无 token 流式事件（模型可能未流式返回）")

        
        conv_id = r["conv_id"]
        stats = _http_json(f"/api/stats?conv_id={conv_id}")
        print(f"[4] /api/stats: mode={stats.get('mode')} cost={stats.get('cost_total')}")

        
        convs2 = _http_json("/api/conversations")
        mine = [c for c in convs2.get("conversations", []) if c["id"] == conv_id]
        print(f"[5] 会话列表命中: {bool(mine)} title={mine[0].get('title') if mine else 'N/A'}")
        if mine and not mine[0].get("title"):
            problems.append("自动命名未生效（title 为空）")
    finally:
        if proc is not None:
            proc.terminate()

    print("\n=== 问题清单 ===")
    if problems:
        for i, p in enumerate(problems, 1):
            print(f"  P{i}: {p}")
        return 1
    print("  （无问题）")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
