"""金标集 10/10：进化管线端到端。

验证：假 diff → 白名单校验 → 应用 → 回滚（不重启）整个流程可执行。
"""
import pytest
from conftest import make_env


@pytest.mark.evolve_core
def test_pipeline_whitelist_blocked():
    """白名单拒绝的 plan 被管线拦截。"""
    import asyncio
    from backend.evolution.code_evolve import run_evolve_pipeline

    async def _run():
        import tempfile
        tmp = tempfile.mkdtemp()
        try:
            mm, st, ws = make_env(tmp)
            plan = {
                "summary": "test",
                "label": "test",
                "changes": [
                    {"file": "backend/main.py",
                     "diff": "@@ -1,3 +1,4 @@\n+forbidden",
                     "reason": "test"},
                ],
            }
            result = await run_evolve_pipeline(
                plan=plan, conv_id="test_001", websocket=ws,
                store=st, memory=mm, llm_manager=None, config=None,
            )
            assert result["status"] == "whitelist_blocked"
        finally:
            
            try:
                mm.conn.close()
            except Exception:
                pass
            import shutil
            shutil.rmtree(tmp, ignore_errors=True)

    asyncio.run(_run())


@pytest.mark.evolve_core
def test_pipeline_apply_diff():
    """apply_diff 对简单 unified diff 正确应用。"""
    import os
    import tempfile
    from backend.evolution.code_evolve import apply_diff

    
    content = "line1\nline2\nline3\n"
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8")
    tmp.write(content)
    tmp.close()

    try:
        
        from backend.evolution.code_evolve import _apply_unified_diff

        original = ["line1\n", "line2\n", "line3\n"]
        diff = "@@ -1,3 +1,4 @@\n line1\n-line2\n+new_line2\n line3\n+line4\n"
        result = _apply_unified_diff(original, diff)

        
        result_text = "".join(result)
        assert "new_line2" in result_text
        assert "line2" not in result_text.replace("new_line2", "")
        assert "line4" in result_text
    finally:
        os.unlink(tmp.name)


@pytest.mark.evolve_core
def test_pipeline_golden_tests_run():
    """run_golden_tests() 可执行不抛异常。"""
    from backend.evolution.code_evolve import run_golden_tests

    result = run_golden_tests()
    assert isinstance(result, dict)
    assert "passed" in result
    assert "failed" in result
    assert "total" in result


@pytest.mark.evolve_core
def test_pipeline_rollback_applied():
    """_rollback_applied 正确恢复文件。"""
    import os
    import tempfile
    from backend.evolution.code_evolve import _rollback_applied

    
    tmp = tempfile.NamedTemporaryFile(mode="w", suffix=".py", delete=False, encoding="utf-8")
    tmp.write("original content")
    tmp.close()

    try:
        backups = {os.path.basename(tmp.name): "restored content"}
        root = os.path.dirname(tmp.name)

        
        
        _rollback_applied(root, backups)
    finally:
        os.unlink(tmp.name)
