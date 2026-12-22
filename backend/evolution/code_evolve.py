"""迭代 21（详细设计 16 §2+§6.1）：后端源码进化——核心管线。

总体数据流（§2）：
① git diff 预校验（白名单 + 路径存在性 + diff 格式）
② git stash 当前工作区
③ 逐文件应用 diff
④ 跑核心金标集（tests/evolve_core/）
⑤ AI 生成增量测试 + 有效性校验
⑥ WebSocket 通知前端 evolve_ready_restart
⑦ 健康检查（由 Electron/前端执行，不在本模块）
⑧ 打 known-good tag（重启成功后由 API 层调用）

函数签名：
- run_evolve_pipeline(plan, conv_id, websocket, store, memory, llm_manager, config) → dict
- apply_diff(file_path, diff_text) → bool
- run_golden_tests() → dict
"""

import asyncio
import logging
import os
import re
import subprocess
import tempfile
import time
import traceback
from typing import Optional

from backend.evolution.code_whitelist import validate_plan as _validate_whitelist
from backend.evolution.version_backup import stash_push, stash_pop, stash_drop
from backend.orchestration.emit import emit

logger = logging.getLogger(__name__)


GOLDEN_TEST_DIR = "tests/evolve_core"


GOLDEN_TEST_TIMEOUT = 120


_GOLDEN_INNER_ENV = "SUPERGUY_GOLDEN_TEST_INNER"


def _skip_nested() -> dict | None:
    """金标集子进程内再调用验证执行器时直接跳过（防自引用嵌套重跑）。"""
    if os.environ.get(_GOLDEN_INNER_ENV):
        return {
            "passed": 0, "failed": 0, "total": 0,
            "errors": ["嵌套调用已跳过（金标集内自引用保护）"], "output": "", "returncode": 0,
        }
    return None


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def apply_diff(file_path: str, diff_text: str) -> bool:
    """应用单个 unified diff 到目标文件。

    使用 Python 内置 difflib 而非系统 patch 命令（跨平台兼容）。
    支持简单的 unified diff 格式：@@ -a,b +c,d @@ 头部 + 行级修改。

    Returns:
        True 表示应用成功
    """
    root = _project_root()
    abs_path = os.path.join(root, file_path)

    
    if not os.path.exists(abs_path):
        logger.error("apply_diff: 文件不存在 %s", file_path)
        return False

    with open(abs_path, encoding="utf-8") as f:
        original_lines = f.readlines()

    
    try:
        patched_lines = _apply_unified_diff(original_lines, diff_text)
    except Exception as e:
        logger.error("apply_diff: diff 解析失败 %s: %s", file_path, e)
        return False

    
    try:
        with open(abs_path, "w", encoding="utf-8") as f:
            f.writelines(patched_lines)
        logger.info("apply_diff: 已应用 diff 到 %s", file_path)
        return True
    except Exception as e:
        logger.error("apply_diff: 写入失败 %s: %s", file_path, e)
        return False


def _apply_unified_diff(original: list[str], diff_text: str) -> list[str]:
    """用 difflib 风格的简单 unified diff 解析器应用 diff。

    仅支持标准 unified diff 格式：
    @@ -start,count +start,count @@
      context line
    - removed line
    + added line
    """
    import difflib

    
    
    lines = diff_text.split("\n")

    result: list[str] = []
    i = 0
    orig_idx = 0  

    while i < len(lines):
        line = lines[i]

        
        m = re.match(r'^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s*@@', line)
        if m:
            old_start = int(m.group(1)) - 1  
            old_count = int(m.group(2)) if m.group(2) else 1

            
            while orig_idx < old_start:
                if orig_idx < len(original):
                    result.append(original[orig_idx])
                orig_idx += 1

            i += 1
            
            while i < len(lines) and not lines[i].startswith("@@") and not lines[i].startswith("diff ") and not lines[i].startswith("--- ") and not lines[i].startswith("+++ "):
                hunk_line = lines[i]
                if hunk_line.startswith(" "):
                    
                    if orig_idx < len(original):
                        result.append(original[orig_idx])
                    orig_idx += 1
                elif hunk_line.startswith("-"):
                    
                    orig_idx += 1
                elif hunk_line.startswith("+"):
                    
                    result.append(hunk_line[1:] + "\n")
                elif hunk_line == "" or hunk_line == "\\ No newline at end of file":
                    pass
                else:
                    
                    pass
                i += 1

            
            

        elif line.startswith("--- ") or line.startswith("+++ ") or line.startswith("diff ") or line.startswith("index "):
            i += 1
            continue
        else:
            i += 1

    
    while orig_idx < len(original):
        result.append(original[orig_idx])
        orig_idx += 1

    return result


def _run_pytest(paths: list[str], timeout: int = GOLDEN_TEST_TIMEOUT) -> dict:
    """执行一次 pytest（指定路径集合），解析通过/失败/错误。

    Returns:
        {"passed": N, "failed": N, "total": N, "errors": [...], "output": "...", "returncode": N}
    """
    root = _project_root()
    missing = [p for p in paths if not os.path.exists(p)]
    if missing:
        return {
            "passed": 0, "failed": 0, "total": 0,
            "errors": [f"测试路径不存在: {', '.join(missing)}"], "output": "", "returncode": -1,
        }
    try:
        env = dict(os.environ)
        env[_GOLDEN_INNER_ENV] = "1"  
        result = subprocess.run(
            ["python", "-m", "pytest", *paths, "-v", "--tb=short", "--no-header", "-q"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=env,
        )
        combined = (result.stdout or "") + "\n" + (result.stderr or "")

        
        passed = len(re.findall(r'\b(PASSED)\b', combined))
        failed = len(re.findall(r'\b(FAILED)\b', combined))
        if passed == 0 and failed == 0:
            m = re.search(r'(\d+)\s+passed', combined)
            if m:
                passed = int(m.group(1))
            m = re.search(r'(\d+)\s+failed', combined)
            if m:
                failed = int(m.group(1))
        errors = []
        for line in combined.split("\n"):
            if "ERROR" in line or "FAILED" in line:
                errors.append(line.strip()[:200])

        total = passed + failed
        return {
            "passed": passed,
            "failed": failed,
            "total": total,
            "errors": errors[:20],
            "output": combined[:4000],
            "returncode": result.returncode,
        }
    except subprocess.TimeoutExpired:
        return {"passed": 0, "failed": 0, "total": 0, "errors": [f"测试超时 ({timeout}s)"], "output": "", "returncode": -1}
    except Exception as e:
        return {"passed": 0, "failed": 0, "total": 0, "errors": [str(e)[:200]], "output": "", "returncode": -1}


def run_golden_tests() -> dict:
    """运行核心金标集测试（tests/evolve_core/）。兼容旧签名。

    Returns:
        {"passed": N, "failed": N, "total": N, "errors": [...], "output": "..."}
    """
    root = _project_root()
    golden_dir = os.path.join(root, GOLDEN_TEST_DIR)

    skip = _skip_nested()
    if skip is not None:
        return skip
    if not os.path.isdir(golden_dir):
        return {"passed": 0, "failed": 0, "total": 0, "errors": ["金标集目录不存在"], "output": ""}
    return _run_pytest([golden_dir])


def run_verification(extra_tests: list[str] | None = None) -> dict:
    """统一验证执行器（开发/生产共用）：核心金标集 + 本次新增用例，不跑全量。

    - 开发环境（scripts/run_golden_cycle.py 入口）：extra_tests = 新增用例文件
      （相对项目根或绝对路径），验证通过后由入口脚本删除（测完即弃）；
    - 生产环境（run_evolve_pipeline）：extra_tests 缺省 → 仅金标集。

    Returns:
        {"passed": N, "failed": N, "total": N, "errors": [...], "output": "...", "returncode": N}
    """
    root = _project_root()
    skip = _skip_nested()
    if skip is not None:
        return skip
    paths = [os.path.join(root, GOLDEN_TEST_DIR)]
    for t in extra_tests or []:
        t = str(t).strip()
        if not t:
            continue
        paths.append(t if os.path.isabs(t) else os.path.join(root, t))
    return _run_pytest(paths)


async def run_evolve_pipeline(
    plan: dict,
    conv_id: str,
    websocket=None,
    store=None,
    memory=None,
    llm_manager=None,
    config: dict | None = None,
) -> dict:
    """核心进化管线：校验 → 备份 → 应用 diff → 金标集测试 → 增量测试生成 → 验证。

    Args:
        plan: 代码修改计划 {"summary", "label", "changes": [{"file", "diff", "reason"}]}
        conv_id: 所属优化会话 ID
        websocket: WebSocket 连接（用于推送进度事件）
        store: PipelineStore（用于状态查询）
        memory: MemoryManager
        llm_manager: LLMManager（用于生成增量测试）
        config: 项目配置

    Returns:
        {
            "status": "ready" | "whitelist_blocked" | "test_failed" | "error",
            "backup_version": N or None,
            "golden_tests": {"passed", "failed", "total"},
            "generated_tests": {"passed", "failed", "total", "validation": "valid"/"invalid"},
            "message": "..."
        }
    """
    root = _project_root()
    tmp_test_dir = None  
    applied_files = []  

    async def _push_progress(stage: str, message: str = "", detail: dict | None = None):
        """推送进度事件到前端。"""
        if websocket:
            try:
                await emit(websocket, {
                    "type": "evolve_apply_progress",
                    "conversation_id": conv_id,
                    "stage": stage,
                    "message": message,
                    "detail": detail or {},
                })
            except Exception as e:
                logger.warning("推送 evolve_apply_progress 失败: %s", e)

    try:
        
        await _push_progress("validating", "校验代码修改计划...")
        ok, reason = _validate_whitelist(plan)
        if not ok:
            await _push_progress("error", reason)
            return {
                "status": "whitelist_blocked",
                "backup_version": None,
                "golden_tests": None,
                "generated_tests": None,
                "message": reason,
            }

        changes = plan.get("changes", [])

        
        await _push_progress("backing_up", "暂存未提交改动...")
        stash_ref = stash_push(str(plan.get("label", "") or conv_id[:12]))

        try:
            
            await _push_progress("generating_tests", "AI 正在生成增量测试...")
            test_code = ""
            generated_tests_result = None

            if llm_manager and config:
                try:
                    
                    ctx = _gather_function_context(changes)
                    test_code = await _generate_incremental_tests(
                        plan, ctx, llm_manager, config
                    )
                    tmp_test_dir = tempfile.mkdtemp(prefix="evolve_test_")
                    test_file = os.path.join(tmp_test_dir, "test_evolve_temp.py")
                    with open(test_file, "w", encoding="utf-8") as f:
                        f.write(test_code)
                    logger.info("增量测试代码已生成: %d 字符 → %s", len(test_code), test_file)
                except Exception as e:
                    logger.warning("增量测试生成失败（继续执行，仅依靠金标集）: %s", e)
                    test_code = ""

            
            await _push_progress("applying", f"应用 {len(changes)} 个文件的改动...")

            
            pre_diff_backups = {}
            for ch in changes:
                f = ch["file"]
                abs_path = os.path.join(root, f)
                if os.path.exists(abs_path):
                    with open(abs_path, encoding="utf-8") as bf:
                        pre_diff_backups[f] = bf.read()

            for i, ch in enumerate(changes):
                f = ch["file"]
                diff_text = ch["diff"]
                success = apply_diff(f, diff_text)
                if not success:
                    
                    _rollback_applied(root, pre_diff_backups)
                    if stash_ref:
                        stash_pop()
                    await _push_progress("error", f"应用 diff 失败: {f}")
                    return {
                        "status": "error",
                        "backup_version": None,
                        "golden_tests": None,
                        "generated_tests": None,
                        "message": f"应用 diff 失败: {f}",
                    }
                applied_files.append(f)
                await _push_progress("applying", f"已应用 {i + 1}/{len(changes)}: {f}")

            
            await _push_progress("testing_golden", "运行核心金标集...")
            golden = run_golden_tests()
            await _push_progress("testing_golden", f"金标集: {golden['passed']}/{golden['total']} passed",
                                 {"golden": golden})

            if golden["failed"] > 0:
                
                _rollback_applied(root, pre_diff_backups)
                if stash_ref:
                    stash_pop()
                await _push_progress("error", "金标集测试失败，已自动回滚")
                return {
                    "status": "test_failed",
                    "backup_version": None,
                    "golden_tests": golden,
                    "generated_tests": None,
                    "message": f"金标集测试失败: {golden['failed']}/{golden['total']} failed",
                }

            
            if test_code and tmp_test_dir:
                await _push_progress("testing_generated", "验证增量测试...")
                from backend.evolution.test_generator import validate_tests

                test_file = os.path.join(tmp_test_dir, "test_evolve_temp.py")
                
                validation = validate_tests(test_code, pre_diff_files=pre_diff_backups)

                if not validation.get("valid"):
                    
                    _rollback_applied(root, pre_diff_backups)
                    if stash_ref:
                        stash_pop()
                    await _push_progress("error", f"增量测试无效: {validation.get('reason')}")
                    return {
                        "status": "test_failed",
                        "backup_version": None,
                        "golden_tests": golden,
                        "generated_tests": {
                            "passed": validation.get("pre_diff_result", {}).get("passed", 0),
                            "failed": validation.get("pre_diff_result", {}).get("failed", 0),
                            "total": 0,
                            "validation": "invalid",
                        },
                        "message": f"增量测试无效: {validation.get('reason')}",
                    }

                generated_tests_result = {
                    "passed": validation.get("post_diff_result", {}).get("passed", 0),
                    "failed": validation.get("post_diff_result", {}).get("failed", 0),
                    "total": validation.get("post_diff_result", {}).get("passed", 0) + validation.get("post_diff_result", {}).get("failed", 0),
                    "validation": "valid",
                }
            else:
                
                generated_tests_result = {
                    "passed": 0, "failed": 0, "total": 0,
                    "validation": "skipped",
                }

            
            await _push_progress("ready_restart", "全部测试通过，等待重启确认", {
                "golden": golden,
                "generated": generated_tests_result,
            })

            if websocket:
                try:
                    await emit(websocket, {
                        "type": "evolve_ready_restart",
                        "conversation_id": conv_id,
                        "golden_tests": golden,
                        "generated_tests": generated_tests_result,
                        "backup_version": pre_diff_backups,  
                    })
                except Exception as e:
                    logger.warning("推送 evolve_ready_restart 失败: %s", e)

            return {
                "status": "ready",
                "backup_version": None,  
                "golden_tests": golden,
                "generated_tests": generated_tests_result,
                "message": "全部测试通过，等待重启确认",
                "_pre_diff_backups": pre_diff_backups,  
                "_stash_ref": stash_ref,
                "_tmp_test_dir": tmp_test_dir,
            }

        except Exception as inner_e:
            
            logger.error("进化管线异常: %s\n%s", inner_e, traceback.format_exc())
            _rollback_applied(root, pre_diff_backups)
            if stash_ref:
                try:
                    stash_pop()
                except Exception:
                    pass
            raise

    except Exception as e:
        logger.error("进化管线失败: %s\n%s", e, traceback.format_exc())
        if websocket:
            try:
                await emit(websocket, {
                    "type": "evolve_error",
                    "conversation_id": conv_id,
                    "error": str(e)[:500],
                })
            except Exception:
                pass
        return {
            "status": "error",
            "backup_version": None,
            "golden_tests": None,
            "generated_tests": None,
            "message": f"进化管线异常: {str(e)[:200]}",
        }


def _rollback_applied(root: str, backups: dict[str, str]) -> None:
    """回滚已应用 diff 的文件到备份版本。"""
    for fpath, content in backups.items():
        abs_path = os.path.join(root, fpath)
        try:
            with open(abs_path, "w", encoding="utf-8") as wf:
                wf.write(content)
            logger.info("回滚: %s 已恢复", fpath)
        except Exception as e:
            logger.error("回滚失败 %s: %s", fpath, e)


def _gather_function_context(changes: list[dict]) -> dict:
    """收集被改动函数的源码和调用方信息（供增量测试生成使用）。"""
    root = _project_root()
    ctx = {"functions": {}, "callers": {}}

    for ch in changes:
        f = ch.get("file", "")
        abs_path = os.path.join(root, f)
        if not os.path.exists(abs_path):
            continue

        with open(abs_path, encoding="utf-8") as bf:
            content = bf.read()

        
        funcs = re.findall(r'^(?:async\s+)?def\s+(\w+)', content, re.MULTILINE)
        ctx["functions"][f] = {
            "source": content[:8000],  
            "functions": funcs,
        }

    return ctx


async def _generate_incremental_tests(
    plan: dict,
    context: dict,
    llm_manager,
    config: dict,
) -> str:
    """调用 LLM 生成增量测试代码。"""
    from backend.evolution.test_generator import generate_tests

    
    changes = plan.get("changes", [])
    diff_text = ""
    function_source = ""
    callers_text = ""

    for ch in changes:
        diff_text += f"\n--- {ch['file']}\n{ch.get('diff', '')}\n"
        if ch["file"] in context.get("functions", {}):
            function_source += f"\n--- {ch['file']}\n{context['functions'][ch['file']].get('source', '')[:3000]}\n"

    if not function_source:
        function_source = diff_text  
    if not callers_text:
        callers_text = "（未找到调用方信息）"

    return await generate_tests(
        diff=diff_text[:6000],
        function_source=function_source[:6000],
        callers=callers_text[:2000],
        llm_manager=llm_manager,
        config=config,
    )


async def finalize_evolution(
    summary: str,
    label: str,
    files: list[str],
    stash_ref: str | None = None,
    tmp_test_dir: str | None = None,
) -> str:
    """进化成功后：打 known-good tag + 清理。

    Returns:
        新打的 tag 名
    """
    from backend.evolution.version_backup import mark_good_tag, stash_drop
    from backend.evolution.test_generator import cleanup_temp_tests

    tag = mark_good_tag(summary, label, files)

    if stash_ref:
        try:
            stash_drop()
        except Exception as e:
            logger.warning("stash drop 失败: %s", e)

    cleanup_temp_tests(tmp_test_dir)

    return tag
