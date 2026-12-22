# -*- coding: utf-8 -*-
"""apply_patch 工具（v3.80，替代 file_write/edit）单元测试。

覆盖：Add/Update/Delete、上下文匹配定位、纯追加 hunk、匹配失败 fail-closed、
幂等 Add、语法错误拒绝、多 hunk、diff 回传、补丁大小守卫、prompts 写保护。
"""
import asyncio
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.tools.apply_patch_tool import ApplyPatchTool  # noqa: E402
from backend.tools.file_tools import set_workspace  # noqa: E402


@pytest.fixture()
def env():
    tmp = tempfile.mkdtemp(prefix="dc_ap_")
    set_workspace(tmp)
    yield tmp


def _run(patch, tmp):
    return asyncio.run(ApplyPatchTool().execute(patch=patch))


def _read(tmp, rel):
    with open(os.path.join(tmp, rel), encoding="utf-8") as f:
        return f.read()


def test_add_file(env):
    r = _run("*** Begin Patch\n*** Add File: a.py\n+def f():\n+    return 1\n*** End Patch", env)
    assert r.success, r.message
    assert _read(env, "a.py") == "def f():\n    return 1\n"


def test_add_file_trailing_newline(env):
    r = _run("*** Begin Patch\n*** Add File: b.txt\n+hello\n*** End Patch", env)
    assert r.success
    assert _read(env, "b.txt") == "hello\n"


def test_add_existing_rejects(env):
    r = _run("*** Begin Patch\n*** Add File: a.py\n+x\n*** End Patch", env)
    assert r.success
    r2 = _run("*** Begin Patch\n*** Add File: a.py\n+y\n*** End Patch", env)
    assert not r2.success and "内容不一致" in r2.message
    assert _read(env, "a.py") == "x\n"


def test_add_existing_idempotent(env):
    r = _run("*** Begin Patch\n*** Add File: a.py\n+x\n*** End Patch", env)
    assert r.success
    r2 = _run("*** Begin Patch\n*** Add File: a.py\n+x\n*** End Patch", env)
    assert r2.success and "幂等" in r2.message, r2.message


def test_update_by_context(env):
    _run("*** Begin Patch\n*** Add File: a.py\n+def f():\n+    return 1\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Update File: a.py\n@@\n def f():\n-    return 1\n+    return 2\n*** End Patch",
        env,
    )
    assert r.success, r.message
    assert _read(env, "a.py") == "def f():\n    return 2\n"
    assert "diff" in r.data and "a.py" in r.data["diff"], "应回传 unified diff"


def test_update_match_fail_closed(env):
    _run("*** Begin Patch\n*** Add File: a.py\n+def f():\n+    return 1\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Update File: a.py\n@@\n def missing():\n-  x\n+  y\n*** End Patch",
        env,
    )
    assert not r.success and "未找到" in r.message, r.message
    assert _read(env, "a.py") == "def f():\n    return 1\n", "匹配失败不应改文件"


def test_update_append_only_hunk(env):
    _run("*** Begin Patch\n*** Add File: a.py\n+def f():\n+    return 1\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Update File: a.py\n@@\n+def g():\n+    return 2\n*** End Patch",
        env,
    )
    assert r.success, r.message
    content = _read(env, "a.py")
    assert content.endswith("def g():\n    return 2\n"), repr(content)


def test_update_multiple_hunks(env):
    _run("*** Begin Patch\n*** Add File: a.py\n+def f():\n+    return 1\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Update File: a.py\n@@\n-    return 1\n+    return 3\n@@\n+def h():\n+    return 4\n*** End Patch",
        env,
    )
    assert r.success, r.message
    content = _read(env, "a.py")
    assert "return 3" in content and "def h():" in content, content


def test_delete_file(env):
    _run("*** Begin Patch\n*** Add File: a.py\n+x\n*** End Patch", env)
    r = _run("*** Begin Patch\n*** Delete File: a.py\n*** End Patch", env)
    assert r.success
    assert not os.path.exists(os.path.join(env, "a.py"))


def test_replace_big_block(env):
    """Replace：锚点区间整段替换，无需列出中间旧行。"""
    _run("*** Begin Patch\n*** Add File: big.py\n+def start_here():\n+    a = 1\n+    b = 2\n+    c = 3\n+def keep_after():\n+    return 0\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Replace: big.py\n@@\n"
        " def start_here():\n"
        "*** Between:\n"
        " def keep_after():\n"
        "+    a = 9\n"
        "*** End Patch",
        env,
    )
    assert r.success, r.message
    content = _read(env, "big.py")
    assert "def start_here():\n    a = 9\ndef keep_after():" in content, repr(content)
    assert "    b = 2" not in content and "    c = 3" not in content, "区间旧行应被删除"


def test_replace_big_blank_block(env):
    """Replace：替换大片空白段——锚点用相邻非空行，空白行不用列出。"""
    _run("*** Begin Patch\n*** Add File: b.py\n+def f():\n+    pass\n+\n+\n+\n+def g():\n+    return 1\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Replace: b.py\n@@\n"
        "     pass\n"
        "*** Between:\n"
        " def g():\n"
        "+    x = 1\n"
        "+    y = 2\n"
        "*** End Patch",
        env,
    )
    assert r.success, r.message
    content = _read(env, "b.py")
    assert "def f():\n    pass\n    x = 1\n    y = 2\ndef g():" in content, repr(content)


def test_replace_anchor_not_unique(env):
    """锚点不唯一 → 拒绝并提示补上下文（fail-closed，不改文件）。"""
    _run("*** Begin Patch\n*** Add File: u.py\n+x\n+y=1\n+x\n+y=2\n+z\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Replace: u.py\n@@\n"
        " x\n"
        "*** Between:\n"
        " z\n"
        "+new\n"
        "*** End Patch",
        env,
    )
    assert not r.success and "多处" in r.message, r.message
    assert _read(env, "u.py") == "x\ny=1\nx\ny=2\nz\n", "不唯一不应改文件"


def test_replace_anchor_multiline_unique(env):
    """起始锚点扩展为多行 → 唯一匹配成功。"""
    _run("*** Begin Patch\n*** Add File: m.py\n+x\n+y=1\n+x\n+y=2\n+z\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Replace: m.py\n@@\n"
        " x\n"
        " y=1\n"
        "*** Between:\n"
        " z\n"
        "+X\n"
        "*** End Patch",
        env,
    )
    assert r.success, r.message
    content = _read(env, "m.py")
    assert "x\ny=1\nX\nz" in content, repr(content)


def test_replace_anchor_missing(env):
    """起始锚点找不到 → 拒绝。"""
    _run("*** Begin Patch\n*** Add File: n.py\n+aaa\n+bbb\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Replace: n.py\n@@\n"
        " not_exist\n"
        "*** Between:\n"
        " bbb\n"
        "+x\n"
        "*** End Patch",
        env,
    )
    assert not r.success and "未找到" in r.message, r.message


def test_syntax_error_rejected(env):
    r = _run("*** Update File: x\n@@\n-x\n+y", env)
    assert not r.success and "Begin Patch" in r.message


def test_empty_patch_rejected(env):
    r = _run("", env)
    assert not r.success


def test_prompts_protected(monkeypatch):
    """写 prompts/ 受保护目录（persona/系统级 skill/core）→ 拒绝不落盘。"""
    set_workspace(BACKEND_ROOT)
    async def run():
        t = ApplyPatchTool()
        for rel in (
            "backend/prompts/personas/host.md",
            "backend/prompts/core/system-core.md",
            "backend/prompts/skills/inspector-standard.md",
        ):
            r = await t.execute(patch=f"*** Begin Patch\n*** Add File: {rel}\n+x\n*** End Patch")
            assert not r.success and "白名单" in r.message, (rel, r.message)
    asyncio.run(run())


def test_replace_with_dash_lines_tolerated(env):
    """历史错法：Replace 块里写了 `-` 旧行 → 忽略并成功，结果与不写等价。"""
    _run("*** Begin Patch\n*** Add File: d.py\n+start\n+old1\n+old2\n+end\n*** End Patch", env)
    patch = (
        "*** Begin Patch\n*** Replace: d.py\n@@\n start\n"
        "*** Between:\n end\n-old1\n-old2\n+new1\n*** End Patch"
    )
    r = _run(patch, env)
    assert r.success, r.message
    assert _read(env, "d.py") == "start\nnew1\nend\n"
    assert any("已忽略" in n for n in r.data["notes"]), r.data


def test_replace_blank_line_tolerated(env):
    """Replace 块内忘了加前缀的空行 → 忽略不报错。"""
    _run("*** Begin Patch\n*** Add File: e.py\n+start\n+mid\n+end\n*** End Patch", env)
    patch = "*** Begin Patch\n*** Replace: e.py\n@@\n start\n\n*** Between:\n end\n+added\n*** End Patch"
    r = _run(patch, env)
    assert r.success, r.message
    assert _read(env, "e.py") == "start\nadded\nend\n"
    assert any("已忽略" in n for n in r.data["notes"]), r.data


def test_update_hunk_blank_line_tolerated(env):
    """hunk 内忘了加前缀的空行 → 忽略不报错。"""
    _run("*** Begin Patch\n*** Add File: a.py\n+def f():\n+    return 1\n*** End Patch", env)
    patch = "*** Begin Patch\n*** Update File: a.py\n@@\n\n def f():\n-    return 1\n+    return 2\n*** End Patch"
    r = _run(patch, env)
    assert r.success, r.message
    assert _read(env, "a.py") == "def f():\n    return 2\n"
    assert any("已忽略" in n for n in r.data["notes"]), r.data


def test_crlf_patch_tolerated(env):
    """补丁文本是 CRLF → 规范化后正常匹配，不因尾部 \\r 静默失败。"""
    _run("*** Begin Patch\n*** Add File: a.py\n+def f():\n+    return 1\n*** End Patch", env)
    patch = (
        "*** Begin Patch\r\n*** Update File: a.py\r\n@@\r\n"
        " def f():\r\n-    return 1\r\n+    return 5\r\n*** End Patch"
    )
    r = _run(patch, env)
    assert r.success, r.message
    assert _read(env, "a.py") == "def f():\n    return 5\n"


def test_update_fail_reports_hunk_no_and_excerpt(env):
    """匹配失败 → 报错带 hunk 序号与最接近原文的逐行对照。"""
    _run("*** Begin Patch\n*** Add File: a.py\n+## 标题\n+正文\n*** End Patch", env)
    r = _run(
        "*** Begin Patch\n*** Update File: a.py\n@@\n # 标题\n-正文\n+新正文\n*** End Patch",
        env,
    )
    assert not r.success
    assert "1/1" in r.message, r.message
    assert "最接近" in r.message, r.message
    assert "'## 标题'" in r.message, r.message
    assert _read(env, "a.py") == "## 标题\n正文\n", "匹配失败不应改文件"
