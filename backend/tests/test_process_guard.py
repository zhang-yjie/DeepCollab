"""P-1 杀进程命令防护测试：分类器、宿主自保护、清单协议、三处接线。"""

import asyncio
import os

import pytest

from backend.orchestration.process_guard import (
    classify_kill_command,
    guard_kill_command,
    is_host_process,
    verify_kill_manifest,
)
from backend.orchestration.assertion import check_dangerous, run_assertion


class TestClassify:
    @pytest.mark.parametrize("cmd", [
        'taskkill /im python.exe /f',
        'taskkill /fi "imagename eq python.exe" /f',
        'taskkill /f',
        'pkill -f pytest',
        'killall python',
        'Stop-Process -Name python -Force',
        "wmic process where name='python.exe' delete",
        'pskill 123',
        'tskill python',
        'kill pytest',
        'kill',
    ])
    def test_by_name_hard_reject(self, cmd):
        kc = classify_kill_command(cmd)
        assert kc is not None and kc.kind == "by_name"

    @pytest.mark.parametrize("cmd,pids", [
        ("taskkill /pid 123 /f", [123]),
        ("taskkill /pid 1 /pid 2 /t", [1, 2]),
        ("kill -9 123", [123]),
        ("kill 123", [123]),
        ("Stop-Process -Id 456 -Force", [456]),
        ("tskill 789", [789]),
    ])
    def test_by_pid_needs_manifest(self, cmd, pids):
        kc = classify_kill_command(cmd)
        assert kc is not None and kc.kind == "by_pid"
        assert kc.pids == pids

    @pytest.mark.parametrize("cmd", [
        "pytest -q tests/",
        "echo hello",
        "tasklist /fo csv /nh",
        "git status",
        "",
    ])
    def test_non_kill_pass(self, cmd):
        assert classify_kill_command(cmd) is None


class TestHostProtection:
    def test_host_images(self):
        assert is_host_process(100, "python.exe", "")
        assert is_host_process(100, "PYTHON", "")
        assert is_host_process(100, "node.exe", "")
        assert is_host_process(100, "electron.exe", "")
        assert is_host_process(100, "uvicorn.exe", "")

    def test_host_cmdline(self):
        assert is_host_process(100, "foo.exe", "python -m uvicorn backend.main:app")
        assert is_host_process(100, "foo.exe", "electron main.cjs")

    def test_self_pid(self):
        assert is_host_process(os.getpid(), "foo.exe", "")

    def test_non_host(self):
        assert not is_host_process(100, "notepad.exe", "notepad readme.txt")


def _fake_query(mapping):
    async def _q(pids):
        return {p: mapping[p] for p in pids if p in mapping}
    return _q


class TestManifest:
    @pytest.mark.asyncio
    async def test_missing_manifest_rejected(self):
        kc = classify_kill_command("taskkill /pid 123 /f")
        ok, msg = await verify_kill_manifest(kc, None)
        assert not ok and "process_kill_manifest" in msg

    @pytest.mark.asyncio
    async def test_pid_mismatch_rejected(self):
        kc = classify_kill_command("taskkill /pid 123 /f")
        manifest = [{"pid": 456, "image_name": "foo.exe", "reason": "r"}]
        ok, msg = await verify_kill_manifest(kc, manifest)
        assert not ok and "不一致" in msg

    @pytest.mark.asyncio
    async def test_empty_reason_rejected(self, monkeypatch):
        monkeypatch.setattr(
            "backend.orchestration.process_guard.query_processes",
            _fake_query({123: {"name": "foo.exe", "cmdline": "", "parent": None}}))
        kc = classify_kill_command("taskkill /pid 123 /f")
        manifest = [{"pid": 123, "image_name": "foo.exe", "reason": ""}]
        ok, msg = await verify_kill_manifest(kc, manifest)
        assert not ok and "reason" in msg

    @pytest.mark.asyncio
    async def test_host_target_rejected_even_with_manifest(self, monkeypatch):
        monkeypatch.setattr(
            "backend.orchestration.process_guard.query_processes",
            _fake_query({123: {"name": "python.exe", "cmdline": "", "parent": None}}))
        kc = classify_kill_command("taskkill /pid 123 /f")
        manifest = [{"pid": 123, "image_name": "python.exe", "reason": "清理旧进程"}]
        ok, msg = await verify_kill_manifest(kc, manifest)
        assert not ok and "宿主" in msg

    @pytest.mark.asyncio
    async def test_image_mismatch_rejected(self, monkeypatch):
        monkeypatch.setattr(
            "backend.orchestration.process_guard.query_processes",
            _fake_query({123: {"name": "foo.exe", "cmdline": "", "parent": None}}))
        kc = classify_kill_command("taskkill /pid 123 /f")
        manifest = [{"pid": 123, "image_name": "bar.exe", "reason": "r"}]
        ok, msg = await verify_kill_manifest(kc, manifest)
        assert not ok and "不符" in msg

    @pytest.mark.asyncio
    async def test_valid_manifest_allowed(self, monkeypatch):
        monkeypatch.setattr(
            "backend.orchestration.process_guard.query_processes",
            _fake_query({123: {"name": "esbuild.exe", "cmdline": "esbuild --serve", "parent": None}}))
        kc = classify_kill_command("taskkill /pid 123 /f")
        manifest = [{"pid": 123, "image_name": "esbuild", "reason": "卡死的构建进程"}]
        ok, _ = await verify_kill_manifest(kc, manifest)
        assert ok

    @pytest.mark.asyncio
    async def test_pid_not_found_rejected(self, monkeypatch):
        monkeypatch.setattr(
            "backend.orchestration.process_guard.query_processes", _fake_query({}))
        kc = classify_kill_command("taskkill /pid 123 /f")
        manifest = [{"pid": 123, "image_name": "foo.exe", "reason": "r"}]
        ok, msg = await verify_kill_manifest(kc, manifest)
        assert not ok and "不存在" in msg


class TestGuard:
    @pytest.mark.asyncio
    async def test_batch_rejected(self):
        verdict, msg = await guard_kill_command('taskkill /fi "imagename eq python.exe" /f')
        assert verdict == "reject" and "禁止" in msg

    @pytest.mark.asyncio
    async def test_pid_without_manifest_rejected(self):
        verdict, msg = await guard_kill_command("taskkill /pid 123 /f")
        assert verdict == "reject" and "manifest" in msg

    @pytest.mark.asyncio
    async def test_verified_kill(self, monkeypatch):
        monkeypatch.setattr(
            "backend.orchestration.process_guard.query_processes",
            _fake_query({123: {"name": "esbuild.exe", "cmdline": "", "parent": None}}))
        verdict, _ = await guard_kill_command(
            "taskkill /pid 123 /f",
            [{"pid": 123, "image_name": "esbuild.exe", "reason": "r"}])
        assert verdict == "verified_kill"

    @pytest.mark.asyncio
    async def test_non_kill_pass(self):
        verdict, _ = await guard_kill_command("pytest -q")
        assert verdict == "pass"


def _set_ctx(tmp_path):
    from backend.core import context as ctx
    ctx.workspace_var.set(str(tmp_path))
    ctx.config_var.set({})


class TestCommandToolWiring:
    @pytest.mark.asyncio
    async def test_batch_kill_rejected_without_user_prompt(self, monkeypatch, tmp_path):
        from backend.tools.command_tools import CommandTool
        from backend.core import context as ctx
        _set_ctx(tmp_path)
        calls = []

        async def _fake_access(*a, **k):
            calls.append(a)
            return False

        monkeypatch.setattr(ctx, "request_external_access", _fake_access)
        result = await CommandTool().execute(command='taskkill /im python.exe /f')
        assert not result.success
        assert "禁止" in result.message
        assert calls == []

    @pytest.mark.asyncio
    async def test_pid_kill_without_manifest_rejected(self, monkeypatch, tmp_path):
        from backend.tools.command_tools import CommandTool
        from backend.core import context as ctx
        _set_ctx(tmp_path)
        calls = []

        async def _fake_access(*a, **k):
            calls.append(a)
            return False

        monkeypatch.setattr(ctx, "request_external_access", _fake_access)
        result = await CommandTool().execute(command="taskkill /pid 999997 /f")
        assert not result.success
        assert "process_kill_manifest" in result.message
        assert calls == []

    @pytest.mark.asyncio
    async def test_verified_kill_skips_confirmation(self, monkeypatch, tmp_path):
        from backend.tools.command_tools import CommandTool
        from backend.core import context as ctx
        from backend.orchestration import process_guard
        _set_ctx(tmp_path)
        monkeypatch.setattr(
            process_guard, "query_processes",
            _fake_query({999997: {"name": "esbuild.exe", "cmdline": "", "parent": None}}))
        calls = []

        async def _fake_access(*a, **k):
            calls.append(a)
            return False

        monkeypatch.setattr(ctx, "request_external_access", _fake_access)
        result = await CommandTool().execute(
            command="taskkill /pid 999997 /f",
            process_kill_manifest=[{"pid": 999997, "image_name": "esbuild.exe", "reason": "r"}])
        assert calls == []
        assert "禁止" not in result.message and "manifest" not in result.message


class TestAssertionWiring:
    @pytest.mark.asyncio
    async def test_assertion_rejects_kill(self):
        ok, out = await run_assertion("taskkill /im python.exe /f")
        assert not ok and "REJECTED" in out

    @pytest.mark.asyncio
    async def test_assertion_rejects_kill_by_pid(self):
        ok, out = await run_assertion("kill -9 123")
        assert not ok and "REJECTED" in out

    def test_check_dangerous_unaffected(self):
        assert check_dangerous("pytest -q") is None
        assert check_dangerous("rm -rf /") is not None


class TestContextReorder:
    @pytest.mark.asyncio
    async def test_subtask_yolo_without_ws_allowed(self):
        from backend.core import context as ctx
        from backend.orchestration.delegate import subtask_role_var
        ctx.parent_conv_id_var.set("conv-test")
        ctx.config_var.set({"permission_mode": "yolo"})
        ctx.ws_var.set(None)
        token = subtask_role_var.set("worker")
        try:
            assert await ctx.request_external_access("file_read", "x") is True
        finally:
            subtask_role_var.reset(token)

    @pytest.mark.asyncio
    async def test_subtask_non_yolo_requests_authorization(self):
        from backend.core import context as ctx
        from backend.orchestration.delegate import subtask_role_var
        ctx.parent_conv_id_var.set("conv-test")
        ctx.config_var.set({"permission_mode": "ask"})
        ctx.ws_var.set(None)
        ctx.subtask_authorization_var.set(None)
        token = subtask_role_var.set("worker")
        try:
            assert await ctx.request_external_access("file_read", "y") is False
            auth = ctx.subtask_authorization_var.get()
            assert auth and auth["path"] == "y"
        finally:
            subtask_role_var.reset(token)
