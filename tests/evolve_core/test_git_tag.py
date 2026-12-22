"""金标集 5/10：git tag 机制可用。

验证：git tag 打标 / 列出现有标签可执行——进化版本管理的基础设施。
"""
import pytest


@pytest.mark.evolve_core
def test_list_tags_runs():
    """list_good_tags() 可执行不抛异常。"""
    from backend.evolution.version_backup import list_good_tags

    tags = list_good_tags()
    assert isinstance(tags, list)


@pytest.mark.evolve_core
def test_validate_label():
    """极简摘要校验正确拒绝超长标签。"""
    from backend.evolution.version_backup import _validate_label

    
    _validate_label("修复超时预算泄漏")
    _validate_label("fix timeout")

    
    with pytest.raises(ValueError):
        _validate_label("")

    
    with pytest.raises(ValueError):
        _validate_label("a" * 50)


@pytest.mark.evolve_core
def test_get_version_index():
    """get_version_index() 返回合法结构。"""
    from backend.evolution.version_backup import get_version_index

    idx = get_version_index()
    assert isinstance(idx, dict)
    assert "versions" in idx
    assert isinstance(idx["versions"], list)
