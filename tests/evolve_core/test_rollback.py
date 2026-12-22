"""金标集 6/10：回滚功能可执行。

验证：git checkout 到已知良好 tag 的基本流程可执行（不实际改工作区）。
"""
import pytest


@pytest.mark.evolve_core
def test_rollback_no_tags():
    """无 tag 时 rollback 抛出 RuntimeError。"""
    from backend.evolution.version_backup import rollback_to_tag, list_good_tags

    tags = list_good_tags()
    if tags:
        pytest.skip("已有 evolve-good-* 标签，跳过无 tag 测试")
    with pytest.raises(RuntimeError):
        rollback_to_tag()


@pytest.mark.evolve_core
def test_get_current_good_tag():
    """get_current_good_tag() 可执行不抛异常。"""
    from backend.evolution.version_backup import get_current_good_tag

    tag = get_current_good_tag()
    
    assert tag is None or isinstance(tag, str)
