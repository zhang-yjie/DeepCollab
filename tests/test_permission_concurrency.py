# -*- coding: utf-8 -*-
"""v3.72：并发外部访问权限请求（多 pending 并行）——多 pending 互不挤占。

背景（事故复现）：role_runner 并行执行只读工具，同一轮多个工具同时访问工作区外
路径 → 旧实现单 pending 挤占（context.py 新请求强制旧请求为拒绝 + record_denied_dir），
用户批准的是最后一个弹窗，被挤占工具却收到"用户拒绝"→ LLM 回复"没有权限"。
v3.72 改为 per-conv 多 pending 并发（每请求独立 request_id），互不干扰。
权限档位收敛为 plan/yolo 后，唯一仍走弹窗的路径是 yolo 档下丢弃工作区改动类命令，
本用例据此构造并发弹窗（此前用只读工具访问工作区外路径触发弹窗）。
"""
import asyncio
import os
import sys

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


def _setup_ctx(tmp):
    from backend.core import context
    ws = FakeWs()
    context.set_request_context(
        ws=ws,
        memory=None,
        config={"permission_mode": "yolo"},
        parent_conv_id="conv-test-1",
        workspace=tmp,
    )
    context.reset_turn_state()
    return context, ws


def test_concurrent_permissions_do_not_steal():
    """两个并发 request_external_access 各自独立 request_id：批准/拒绝互不影响。"""
    import tempfile

    from backend.core import context

    tmp = tempfile.mkdtemp(prefix="dc_perm_conc_")
    ctx_mod, ws = _setup_ctx(tmp)
    path_a = "git checkout -- dirA/file.txt"
    path_b = "git restore dirB/file.txt"

    async def run():
        t_a = asyncio.create_task(ctx_mod.request_external_access("command", path_a))
        t_b = asyncio.create_task(ctx_mod.request_external_access("command", path_b))
        await asyncio.sleep(0.05)  # 让两个任务都到达 emit（发出弹窗）
        prompts = [e for e in ws.sent if e.get("type") == "permission_prompt"]
        assert len(prompts) == 2, f"两个并发请求应各自弹窗，实际 {len(prompts)}"
        ids = {p["request_id"] for p in prompts}
        assert len(ids) == 2, "两个 pending 应持有不同 request_id"
        
        rid_a = next(p["request_id"] for p in prompts if p.get("path") == path_a)
        rid_b = next(p["request_id"] for p in prompts if p.get("path") == path_b)
        # 用户批准 A、拒绝 B
        ctx_mod.resolve_permission(True, "conv-test-1", rid_a)
        allowed_a = await asyncio.wait_for(t_a, timeout=1)
        assert allowed_a is True, "被批准的请求应返回 True"
        # B 仍在等待（未被 A 的响应顶掉）
        assert not t_b.done(), "B 不应因 A 的响应提前结束"
        ctx_mod.resolve_permission(False, "conv-test-1", rid_b)
        allowed_b = await asyncio.wait_for(t_b, timeout=1)
        assert allowed_b is False, "被拒绝的请求应返回 False"
        return rid_a, rid_b, prompts

    rid_a, rid_b, prompts = asyncio.run(run())

    # 被拒绝的 B 目录进入拒绝清单；被批准的 A 目录不进入
    assert ctx_mod.is_path_denied(path_b), "被拒绝的请求应记入拒绝清单"
    assert not ctx_mod.is_path_denied(path_a), "被批准的请求不应记入拒绝清单"


def test_granted_dir_visible_across_tasks():
    """granted/denied 目录跨任务可见（v3.72：模块级 per-conv 存储，非 ContextVar 快照）。"""
    import tempfile

    from backend.core import context

    tmp = tempfile.mkdtemp(prefix="dc_perm_grant_")
    ctx_mod, ws = _setup_ctx(tmp)
    d = os.path.join(tmp, "granted")
    os.makedirs(d, exist_ok=True)
    ctx_mod.record_granted_dir(os.path.join(d, "x.txt"))
    assert ctx_mod.is_path_granted(os.path.join(d, "y.txt")), "已授权目录的子路径应放行"
    # 新 turn 重置后清空
    ctx_mod.reset_turn_state()
    assert not ctx_mod.is_path_granted(os.path.join(d, "y.txt")), "turn 结束授权应清空"
