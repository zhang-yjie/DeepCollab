"""迭代 21（详细设计 16 §3.3）：后端源码进化——LLM 增量测试生成 + 有效性校验。

设计原则（§3.3）：
- AI 生成增量测试（用完即弃），不积累历史测试
- 有效性校验：对改动前代码跑必须有有效失败（AssertionError），对改动后代码必须全 PASS
- 纯新增代码特例：改动前 ImportError 可接受，但至少 2 个实质性 assert

函数签名：
- generate_tests(diff, function_source, callers, llm_manager, config) → str：调用 LLM 生成测试代码
- validate_tests(test_file, pre_diff_files) → dict：有效性校验
"""

import asyncio
import json
import logging
import os
import re
import subprocess
import tempfile
import time
from typing import Optional

logger = logging.getLogger(__name__)


_TEST_GEN_SYSTEM = (
    "你是测试生成器。为以下代码改动生成 pytest 测试用例。\n\n"
    "要求：\n"
    "1. 生成 5~15 个测试用例\n"
    "2. 覆盖以下维度：\n"
    "   - 正常路径：典型输入 → 预期输出\n"
    "   - 边界值：None / 空字符串 / 空列表 / 超限值\n"
    "   - 异常路径：预期抛出特定异常\n"
    "   - 调用方兼容性：调用方的典型使用场景不退化\n"
    "3. 每个测试函数用 @pytest.mark.evolve_generated 标记\n"
    "4. 只测本次改动引入的行为变化，不测已有行为\n"
    "5. 输出为可直接运行的 pytest 文件（只输出代码，不要任何其他文字）\n"
    "6. import 语句要完整，确保 pytest 能独立运行该文件"
)


def _project_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


async def generate_tests(
    diff: str,
    function_source: str,
    callers: str,
    llm_manager=None,
    config: dict | None = None,
    model: str = "",
) -> str:
    """调用 LLM 生成增量测试代码。

    Args:
        diff: unified diff 内容
        function_source: 被改动函数的完整源码
        callers: 调用方代码摘要
        llm_manager: LLMManager 实例
        config: 项目配置
        model: 模型名（默认从 config 取主模型）

    Returns:
        可直接运行的 pytest 测试代码
    """
    if llm_manager is None:
        raise ValueError("llm_manager 不能为空（需调用 LLM 生成测试）")

    user_prompt = (
        "【改动的函数源码】\n"
        f"{function_source}\n\n"
        "【diff 内容】\n"
        f"{diff}\n\n"
        "【调用方代码】\n"
        f"{callers}\n"
    )

    
    if not model and config:
        model = _get_main_model(config)

    if not model:
        model = "deepseek-v4-flash"

    try:
        from backend.llm.providers import resolve_provider_credentials

        providers = (config or {}).get("providers", [])
        creds = resolve_provider_credentials(providers, "deepseek", model)
        api_key = creds.get("api_key", "")
        base_url = creds.get("base_url", "https://api.deepseek.com/v1")

        resp = await llm_manager.chat_completion(
            messages=[
                {"role": "system", "content": _TEST_GEN_SYSTEM},
                {"role": "user", "content": user_prompt},
            ],
            model=model,
            api_key=api_key,
            base_url=base_url,
            api_format="chat_completions",
            temperature=0.2,
            max_tokens=4000,
        )

        content = resp.get("choices", [{}])[0].get("message", {}).get("content", "")
        if not content:
            raise RuntimeError("LLM 返回了空的测试代码")

        
        code = _extract_code(content)
        return code

    except Exception as e:
        logger.error("增量测试生成失败: %s", e)
        raise


def _extract_code(content: str) -> str:
    """从 LLM 输出中提取纯代码（去掉 ```python ... ``` 包裹）。"""
    m = re.search(r"```(?:python|py)?\s*\n(.*?)```", content, re.DOTALL)
    if m:
        return m.group(1).strip()
    
    return content.strip()


def _get_main_model(config: dict) -> str:
    """从配置中获取默认主模型。"""
    roles = config.get("roles", [])
    for role in roles:
        if isinstance(role, dict) and role.get("id") == "main":
            return role.get("model", "")
    
    providers = config.get("providers", [])
    for p in providers:
        if isinstance(p, dict):
            models = p.get("models", [])
            if models:
                return str(models[0])
    return ""


def validate_tests(test_code: str, pre_diff_files: dict[str, str] | None = None) -> dict:
    """有效性校验：对改动前代码跑 → 必须有有效失败；对改动后代码跑 → 必须全 PASS。

    Args:
        test_code: 生成的 pytest 测试代码
        pre_diff_files: {file_path: original_content} 改动前的文件内容（用于校验改动前必失败）

    Returns:
        {
            "valid": True/False,
            "pre_diff_result": {"passed": N, "failed": N, "errors": [...]},
            "post_diff_result": {"passed": N, "failed": N, "errors": [...]},
            "reason": "说明"
        }
    """
    
    tmp_dir = tempfile.mkdtemp(prefix="evolve_test_")
    test_file = os.path.join(tmp_dir, "test_evolve_temp.py")

    try:
        with open(test_file, "w", encoding="utf-8") as f:
            f.write(test_code)

        
        pre_diff = {"passed": 0, "failed": 0, "errors": []}
        if pre_diff_files:
            
            backups = {}
            try:
                root = _project_root()
                for fpath, content in pre_diff_files.items():
                    abs_path = os.path.join(root, fpath)
                    if os.path.exists(abs_path):
                        with open(abs_path, encoding="utf-8") as bf:
                            backups[fpath] = bf.read()
                    os.makedirs(os.path.dirname(abs_path), exist_ok=True)
                    with open(abs_path, "w", encoding="utf-8") as wf:
                        wf.write(content)

                
                pre_diff = _run_pytest(test_file)

                
                if pre_diff["failed"] == 0 and pre_diff["errors"] == 0:
                    
                    return {
                        "valid": False,
                        "pre_diff_result": pre_diff,
                        "post_diff_result": None,
                        "reason": "增量测试在改动前代码上全部通过——测试没测到改动点，需要重新生成",
                    }

                
                real_failures = [
                    e for e in pre_diff.get("errors", [])
                    if "ImportError" not in e and "ModuleNotFoundError" not in e
                ]
                actual_fails = pre_diff.get("failed", 0)
                if real_failures == 0 and actual_fails == 0:
                    
                    
                    assert_count = len(re.findall(r'\bassert\s+', test_code))
                    if assert_count < 2:
                        return {
                            "valid": False,
                            "pre_diff_result": pre_diff,
                            "post_diff_result": None,
                            "reason": "增量测试仅有 ImportError 且 assert < 2——可能为纯新增代码但测试不够充分",
                        }
                    
                    logger.info("增量测试：纯新增代码特例（仅 ImportError，但有 %d 个 assert）", assert_count)

            finally:
                
                for fpath, content in backups.items():
                    abs_path = os.path.join(root, fpath)
                    with open(abs_path, "w", encoding="utf-8") as wf:
                        wf.write(content)

        
        post_diff = _run_pytest(test_file)

        if post_diff["failed"] > 0 or post_diff["errors"]:
            return {
                "valid": False,
                "pre_diff_result": pre_diff,
                "post_diff_result": post_diff,
                "reason": f"增量测试在改动后代码上失败：{post_diff['failed']} failed, {len(post_diff.get('errors', []))} errors",
            }

        
        if post_diff["passed"] == 0:
            return {
                "valid": False,
                "pre_diff_result": pre_diff,
                "post_diff_result": post_diff,
                "reason": "增量测试全部「通过」但没有收集到任何测试——可能测试函数定义有问题",
            }

        return {
            "valid": True,
            "pre_diff_result": pre_diff,
            "post_diff_result": post_diff,
            "reason": "ok",
        }

    finally:
        
        try:
            import shutil
            shutil.rmtree(tmp_dir, ignore_errors=True)
        except Exception:
            pass


def _run_pytest(test_file: str) -> dict:
    """运行单个 pytest 文件，返回结果摘要。"""
    try:
        result = subprocess.run(
            ["python", "-m", "pytest", test_file, "-v", "--tb=short", "-x", "--no-header"],
            cwd=_project_root(),
            capture_output=True,
            text=True,
            timeout=60,
        )
        stdout = result.stdout or ""
        stderr = result.stderr or ""
        combined = stdout + stderr

        
        passed = len(re.findall(r'\b(PASSED)\b', combined))
        failed = len(re.findall(r'\b(FAILED)\b', combined))

        errors = []
        for line in combined.split("\n"):
            if "ERROR" in line or "Error" in line or "error" in line:
                errors.append(line.strip()[:200])

        return {"passed": passed, "failed": failed, "errors": errors[:10]}

    except subprocess.TimeoutExpired:
        return {"passed": 0, "failed": 0, "errors": ["pytest 执行超时 (60s)"]}
    except FileNotFoundError:
        return {"passed": 0, "failed": 0, "errors": ["pytest 未安装或不在 PATH 中"]}
    except Exception as e:
        return {"passed": 0, "failed": 0, "errors": [str(e)[:200]]}


def cleanup_temp_tests(tmp_dir: str | None = None) -> None:
    """清理临时增量测试文件（部署成功后调用）。"""
    if tmp_dir and os.path.exists(tmp_dir):
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)
