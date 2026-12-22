# -*- coding: utf-8 -*-
"""tests/test_subtask_scope_guard.py — scope 机械拦截纯函数测试（debug_test 越界防护）。"""
import os

import pytest

from backend.tools.subtask_tool import (
    _patch_op_targets,
    _command_redirect_targets,
    _command_inline_write_targets,
    _scope_allows,
    _scope_violations,
)


WORKSPACE = os.path.abspath(".")


def test_patch_targets_all_ops():
    patch = (
        "*** Begin Patch\n"
        "*** Update File: backend/tools/subtask_tool.py\n"
        "*** Add File: tests/new_test.py\n"
        "*** Replace: backend/llm/client.py\n"
        "*** Delete File: tmp_old.txt\n"
        "*** End Patch\n"
    )
    assert _patch_op_targets(patch) == [
        "backend/tools/subtask_tool.py",
        "tests/new_test.py",
        "backend/llm/client.py",
        "tmp_old.txt",
    ]


def test_patch_targets_skip_control_lines():
    patch = (
        "*** Begin Patch\n"
        "*** Between:\n"
        "*** Update File: a.py\n"
        "*** End Patch\n"
    )
    assert _patch_op_targets(patch) == ["a.py"]


def test_scope_allows_exact_file():
    scope = ["backend/tools/subtask_tool.py"]
    assert _scope_allows("backend/tools/subtask_tool.py", scope, WORKSPACE)
    assert not _scope_allows("backend/tools/other.py", scope, WORKSPACE)


def test_scope_allows_dir_prefix():
    scope = ["backend/tools"]
    assert _scope_allows("backend/tools/x/y.py", scope, WORKSPACE)
    assert not _scope_allows("backend/other/x.py", scope, WORKSPACE)


def test_scope_allows_nonexistent_entry():
    assert _scope_allows("backend/newmod/init.py", ["backend/newmod/init.py"], WORKSPACE)
    assert _scope_allows("backend/newmod/sub/a.py", ["backend/newmod"], WORKSPACE)
    assert not _scope_allows("backend/newmod2/a.py", ["backend/newmod"], WORKSPACE)


def test_scope_allows_absolute_entry():
    abs_tool = os.path.join(WORKSPACE, "backend", "tools", "subtask_tool.py")
    assert _scope_allows("backend/tools/subtask_tool.py", [abs_tool], WORKSPACE)


def test_scope_allows_case_normcase():
    if os.name != "nt":
        pytest.skip("normcase 大小写归一仅 Windows 生效")
    assert _scope_allows("BACKEND/tools/SUBTASK_TOOL.py", ["backend/tools"], WORKSPACE)


def test_redirect_targets_pick_and_filter():
    cmd = 'pytest tests/test_x.py > report.txt && python -c "print(1 > 2)"'
    assert _command_redirect_targets(cmd) == ["report.txt"]
    assert _command_redirect_targets('python x.py >> "out file.txt"') == ["out file.txt"]
    assert _command_redirect_targets("python -c 'print(a > b)'") == []
    assert _command_redirect_targets("pytest tests") == []


def test_scope_violations_apply_patch():
    patch = (
        "*** Update File: backend/tools/subtask_tool.py\n"
        "*** Update File: docs/README.md\n"
        "*** End Patch\n"
    )
    viol = _scope_violations("apply_patch", {"patch": patch}, ["backend/tools"], WORKSPACE)
    assert viol == ["docs/README.md"]


def test_scope_violations_command_and_nonwrite():
    assert (
        _scope_violations("command", {"command": "pytest x.py > out.log"}, ["backend/tools"], WORKSPACE)
        == ["out.log"]
    )
    assert _scope_violations("file_read", {"path": "docs/README.md"}, ["backend/tools"], WORKSPACE) == []
    assert _scope_violations("command", {"command": "pytest tests"}, ["backend/tools"], WORKSPACE) == []


def test_scope_violations_download_file():
    assert (
        _scope_violations(
            "download_file", {"dest": "docs/x.zip"}, ["backend/tools"], WORKSPACE
        )
        == ["docs/x.zip"]
    )
    assert _scope_violations("download_file", {"dest": "backend/tools/x.zip"}, ["backend/tools"], WORKSPACE) == []


def test_inline_write_targets_literal_forms():
    assert (
        _command_inline_write_targets(
            "python -c \"import pathlib; pathlib.Path('docs/a.md').write_text('x')\""
        )
        == ["docs/a.md"]
    )
    assert (
        _command_inline_write_targets(
            "python -c \"import pathlib; pathlib.Path('docs/b.md').write_bytes(b'x')\""
        )
        == ["docs/b.md"]
    )
    assert (
        _command_inline_write_targets("python -c \"open('docs/c.txt', 'w').write('x')\"")
        == ["docs/c.txt"]
    )
    assert (
        _command_inline_write_targets(
            "python -c \"import os; os.remove('docs/a.txt')\""
        )
        == ["docs/a.txt"]
    )
    assert (
        _command_inline_write_targets(
            "python -c \"import shutil; shutil.move('docs/a.txt', 'docs/b.txt')\""
        )
        == ["docs/a.txt", "docs/b.txt"]
    )
    assert (
        _command_inline_write_targets(
            "python -c \"import shutil; shutil.copy('docs/a.txt', 'docs/b.txt')\""
        )
        == ["docs/b.txt"]
    )


def test_inline_write_targets_variable_binding_form():
    probe = (
        "python -c \"import pathlib; p=pathlib.Path('tests/_scope_probe.tmp'); "
        "p.write_text('probe', encoding='utf-8'); print('WROTE', p.exists())\""
    )
    assert _command_inline_write_targets(probe) == ["tests/_scope_probe.tmp"]

    rewrite = (
        "python -c \"import pathlib; q=chr(34); p=pathlib.Path('tests/test_iter12.py'); "
        "t=p.read_bytes().decode('utf-8'); p.write_text(t, encoding='utf-8')\""
    )
    assert _command_inline_write_targets(rewrite) == ["tests/test_iter12.py"]


def test_inline_write_targets_readonly_not_flagged():
    assert _command_inline_write_targets(
        "python -c \"import pathlib; print(pathlib.Path('docs/README.md').read_text())\""
    ) == []
    assert _command_inline_write_targets(
        "python -c \"p=pathlib.Path('docs/README.md'); print(p.read_bytes())\""
    ) == []
    assert _command_inline_write_targets("python -c \"print(open('docs/README.md').read())\"") == []
    assert _command_inline_write_targets(
        "python -c \"print(open('docs/README.md', 'r').read())\""
    ) == []
    assert _command_inline_write_targets('python -c "import os; os.remove(p)"') == []
    assert _command_inline_write_targets(
        "findstr /c:\"Path('docs/x.md').write_text(\" backend/tools/subtask_tool.py"
    ) == []
    assert _command_inline_write_targets("python -m pytest tests -q") == []


def test_scope_violations_command_inline_write():
    scope = ["backend/tools"]
    probe = (
        "python -c \"import pathlib; p=pathlib.Path('tests/_scope_probe.tmp'); "
        "p.write_text('probe', encoding='utf-8')\""
    )
    assert _scope_violations("command", {"command": probe}, scope, WORKSPACE) == [
        "tests/_scope_probe.tmp"
    ]
    inside = (
        "python -c \"import pathlib; pathlib.Path('backend/tools/x.py').write_text('x')\""
    )
    assert _scope_violations("command", {"command": inside}, scope, WORKSPACE) == []
    assert _scope_violations("command", {"command": "python -m pytest tests -q"}, scope, WORKSPACE) == []
