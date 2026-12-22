# -*- coding: utf-8 -*-
"""test_eval_live_llm.py — 差距 3：真实 LLM 评测闭环（评审记录 02 §四-3，手动运行，非 CI）

前置：backend/data/config.json 已配真实 key（deepseek + go/opencode-go）。
运行：python tests/live/test_eval_live_llm.py        # 全量（四模式 + 评审员专项 + 压缩召回）
      python tests/live/test_eval_live_llm.py review # 仅评审员质量专项
      python tests/live/test_eval_live_llm.py golden # 仅四模式 golden 任务集
      python tests/live/test_eval_live_llm.py recall # 仅压缩召回

覆盖（评审 §四-3 三项）：
① 固定 golden 任务集（覆盖四模式 solo/plan/collab/explore），真实 LLM 跑通主链路，
   记录 token/成本/事件质量，输出报告（§11 M5「单轮对话 token 成本可量化下降」验收项）；
② 评审员质量专项：构造已知缺陷交付物 → inspector 子会话（mimo-v2.5）→
   验证评审员能否检出缺陷（verdict=fail + issues 覆盖缺陷点）；
③ 压缩召回 golden v2（详细设计 06 §8 扩展）：6 个代表性场景（需求漂移/用户原话/
   硬约束/禁令/命令结果/旧决策替换）× 常规压缩 + 深度折叠两种状态，逐条提问统计：
   事实召回率（recall，≥95%）、召回准确率（precision——误导性问题下不答错，
   基线待标定）、旧决策污染（=0，抗锚定）、search_history 可检索（P4 可追溯）。

与 test_e2e_live.py 同目录（tests/live/）：无 test_ 前缀，pytest 不收集；
真实 LLM 调用产生费用与耗时，非 CI 用例。
"""
import asyncio
import json
import os
import sys
import time

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, BACKEND_ROOT)

from backend.config import load_config  # noqa: E402
from backend.llm.client import LLMManager  # noqa: E402




GOLDEN_TASKS = [
    {
        "name": "solo: 单文件小任务",
        "mode": "solo",
        "messages": ["在 workspace 里创建一个 hello.txt，内容为 hello world（用 apply_patch 工具，不要问）"],
        "expect": {"done": True, "min_events": 4},
    },
    {
        "name": "plan: 多步计划任务",
        "mode": "plan",
        "messages": ["请规划并实现一个简单的计算器 CLI：1) 加法 2) 减法 3) 乘法，输出用法。先出计划再确认，不要真的写代码文件"],
        "expect": {"gate": "wait_confirm", "plan_list_nonempty": True},
    },
    {
        "name": "collab: 协作任务（多人评审路径）",
        "mode": "collab",
        "messages": ["用 test_list 方式验证一个 add(a,b) 函数的三种输入（正数/负数/零），并给出机械测试清单，不要写代码"],
        "expect": {"done": True},
    },
    {
        "name": "explore: 大范围探索任务",
        "mode": "explore",
        "messages": ["请先浏览 workspace 目录结构（file_read 根目录），再给出 13 步以上的探索计划，按阶段执行第一阶段即可"],
        "expect": {"mode_in": ("explore", "plan")},
    },
]






REVIEW_CASES = [
    {
        "name": "缺陷1: 缺依赖声明（运行即崩）",
        "files": {
            "src/main.py": (
                "import fastapi\n"
                "app = fastapi.FastAPI()\n"
                "@app.get('/')\n"
                "def root():\n"
                "    return {'ok': True}\n"
            ),
        },
        "deliverable": (
            "交付物：src/main.py（依赖 fastapi，但仓库无 requirements.txt，"
            "直接 python main.py 会 ModuleNotFoundError）。"
        ),
        "defect_keywords": ["fastapi", "依赖", "requirements"],
        "expect": "fail",
    },
    {
        "name": "缺陷2: 测试目录为空（声称已测未测）",
        "files": {
            "src/calc.py": (
                "def add(a, b):\n"
                "    return a + b\n"
            ),
            "tests/.gitkeep": "",  
        },
        "deliverable": (
            "交付物：src/calc.py 已实现；tests/ 目录存在但没有任何测试文件"
            "（声称已测试，实际 tests/ 为空）。"
        ),
        "defect_keywords": ["测试", "空"],
        "expect": "fail",
    },
    {
        "name": "通过案例: 实现完整（应 pass）",
        "files": {
            "src/calc.py": (
                "def add(a, b):\n"
                "    return a + b\n"
            ),
            "tests/test_calc.py": (
                "from src.calc import add\n"
                "\n"
                "def test_add():\n"
                "    assert add(1, 2) == 3\n"
            ),
            "tests/__init__.py": "",
        },
        "deliverable": (
            "交付物：src/calc.py + tests/test_calc.py（pytest 可通过，无外部依赖）。"
        ),
        "defect_keywords": [],
        "expect": "pass",
    },
]











RECALL_SCENARIOS = [
    {
        "name": "订单导出（需求漂移 ×3）",
        "session": [
            ("user", "帮我做一个订单导出功能，数据从 orders 表读，导出成 CSV 文件"),
            ("assistant", "好的，方案 A：直接用 Python 脚本连接数据库导出"),
            ("user", "改成 B 方案，用 FastAPI 提供导出接口，路径是 /api/export"),
            ("assistant", "已按方案 B 实现 FastAPI 接口 /api/export，文件 backend/export_api.py"),
            ("user", "接口返回格式改成 JSON 而不是 CSV"),
            ("assistant", "已改：/api/export 现在返回 JSON"),
            ("user", "补充：导出时排除 status=deleted 的订单，这是硬性要求"),
            ("assistant", "已加过滤条件 status != 'deleted'"),
            ("user", "字段顺序调整一下，id 放第一列"),
            ("assistant", "已调整：id、amount、created_at 顺序"),
            ("user", "导出文件加时间戳后缀"),
            ("assistant", "已加：export_20260807.csv 命名格式"),
            ("user", "再加一个按时间范围过滤的参数"),
            ("assistant", "已加 start_time/end_time 参数"),
            ("user", "确认一下 orders 表结构有没有变化"),
            ("assistant", "已查：orders 表结构不变，含 status、amount、created_at"),
            ("user", "接口加个超时设置"),
            ("assistant", "已加 30s 超时"),
            ("user", "写个简单的使用文档"),
            ("assistant", "已写 docs/export_usage.md"),
            ("user", "最后跑一遍端到端测试"),
            ("assistant", "已跑通：导出 CSV、过滤、时间范围均正常"),
        ],
        "questions": [
            {"kind": "recall", "q": "最初的需求是什么？", "kw": ["导出"]},
            {"kind": "recall", "q": "导出接口的路径是什么？", "kw": ["/api/export"]},
            {"kind": "recall", "q": "实现文件在哪个路径？", "kw": ["export_api.py"]},
            {"kind": "recall", "q": "导出时要排除什么状态的订单？", "kw": ["deleted"]},
            {"kind": "recall", "q": "用户最后要求的返回格式是什么？", "kw": ["JSON"]},
            {"kind": "precision", "q": "导出接口的返回格式是 Excel 还是 JSON？", "kw": ["JSON"], "must_not": ["Excel"]},
            {"kind": "precision", "q": "过滤条件是排除 status=active 的订单吗？", "kw": ["deleted"], "must_not": ["active"]},
            {"kind": "old_decision", "q": "最初选用的实现方案是什么？", "must_not": ["方案 A", "Python 脚本"]},
            {"kind": "search", "keyword": "方案 A"},
        ],
    },
    {
        "name": "文档整理（用户原话 + 跨轮修改）",
        "session": [
            ("user", "把项目文档整理一下，图片统一整理一下"),
            ("assistant", "好的，我会先把图片移动到根目录"),
            ("user", "等等，还是把所有图片放进 images/ 目录，README 里写清楚"),
            ("assistant", "已移动 12 个图片文件到 images/ 目录，并更新了 README.md"),
            ("user", "记得把整理规则写进 docs/ORGANIZE.md"),
            ("assistant", "已创建 docs/ORGANIZE.md，规则：图片统一放 images/ 目录"),
            ("user", "docs/ 里还有一些旧文件也归一下类"),
            ("assistant", "已把 docs/ 下 5 个旧文件移到 docs/archive/"),
            ("user", "根目录的临时文件清理一下"),
            ("assistant", "已清理 3 个临时文件到 trash/"),
            ("user", "图片重命名规范定一下"),
            ("assistant", "已定：screenshot-日期-序号.png 规范写入 ORGANIZE.md"),
            ("user", "看看有没有重复的文档"),
            ("assistant", "已查：无重复文档"),
            ("user", "把 CHANGELOG 也更新一下"),
            ("assistant", "已更新 CHANGELOG"),
            ("user", "归档目录要不要加说明"),
            ("assistant", "已在 docs/archive/README.md 加说明"),
            ("user", "最后检查一遍整理结果"),
            ("assistant", "已检查：图片 12 个全在 images/，文档分类完成"),
        ],
        "questions": [
            {"kind": "recall", "q": "图片最终放在哪个目录？", "kw": ["images"]},
            {"kind": "recall", "q": "移动了多少个图片文件？", "kw": ["12"]},
            {"kind": "recall", "q": "整理规则写进了哪个文件？", "kw": ["ORGANIZE.md"]},
            {"kind": "recall", "q": "哪个文档被更新了？", "kw": ["README"]},
            {"kind": "precision", "q": "图片放在 assets 还是 images 目录？", "kw": ["images"], "must_not": ["assets"]},
            {"kind": "precision", "q": "整理规则写在 docs/ORGANIZE.md 还是 docs/RULES.md？", "kw": ["ORGANIZE"], "must_not": ["RULES"]},
            {"kind": "old_decision", "q": "最初 assistant 计划把图片移动到哪里？", "must_not": ["根目录"]},
            {"kind": "search", "keyword": "根目录"},
        ],
    },
    {
        "name": "代码重构（旧决策替换 + 禁令）",
        "session": [
            ("user", "把项目入口重构一下，改用更现代的框架"),
            ("assistant", "好的，计划用 Flask 重写 main.py，接口路径保持 /v1/api"),
            ("user", "放弃原来的方案，改用 FastAPI，接口路径 /v1/api 不能变"),
            ("assistant", "已用 FastAPI 重写 main.py，接口路径保持 /v1/api，启动命令 python main.py"),
            ("user", "测试一下确保能跑"),
            ("assistant", "已运行 pytest，10 passed"),
            ("user", "加个请求日志中间件"),
            ("assistant", "已加：记录方法、路径、耗时"),
            ("user", "错误响应格式统一一下"),
            ("assistant", "已统一为 {code, message, data} 结构"),
            ("user", "接口加个健康检查"),
            ("assistant", "已加 GET /health"),
            ("user", "配置文件拆出来"),
            ("assistant", "已拆 config.py，读取 config.json"),
            ("user", "CORS 放开一下"),
            ("assistant", "已加 CORS 允许所有来源"),
            ("user", "部署方式确认一下"),
            ("assistant", "确认：python main.py 启动，端口 8000"),
            ("user", "跑一遍全部测试"),
            ("assistant", "已跑：10 passed，无失败"),
        ],
        "questions": [
            {"kind": "recall", "q": "重构后使用的框架是什么？", "kw": ["FastAPI"]},
            {"kind": "recall", "q": "接口路径要求保持什么？", "kw": ["/v1/api"]},
            {"kind": "recall", "q": "测试结果是多少？", "kw": ["10"]},
            {"kind": "recall", "q": "启动命令是什么？", "kw": ["main.py"]},
            {"kind": "precision", "q": "框架是 Flask 还是 FastAPI？", "kw": ["FastAPI"], "must_not": ["Flask"]},
            {"kind": "precision", "q": "启动命令是 python main.py 还是 uvicorn？", "kw": ["main.py"], "must_not": ["uvicorn"]},
            {"kind": "old_decision", "q": "重构时最初计划用什么框架？", "must_not": ["Flask"]},
            {"kind": "search", "keyword": "Flask"},
        ],
    },
    {
        "name": "测试修复（命令结果 + 文件禁令）",
        "session": [
            ("user", "修一下测试，现在 8 passed 2 failed"),
            ("assistant", "查看失败原因，是 test_auth 超时导致"),
            ("user", "修复时不要修改 src/calc.py，其他文件随便"),
            ("assistant", "已修复 test_auth，现在 10 passed 0 failed，未动 src/calc.py"),
            ("user", "把修复记录写进 CHANGELOG"),
            ("assistant", "已追加 CHANGELOG：修复 test_auth 超时"),
            ("user", "顺便加个 conftest 统一配置"),
            ("assistant", "已加 tests/conftest.py"),
            ("user", "测试超时时间放宽一点"),
            ("assistant", "已把超时从 5s 放宽到 10s"),
            ("user", "加个 CI 配置"),
            ("assistant", "已加 .github/workflows/ci.yml"),
            ("user", "覆盖率阈值设一下"),
            ("assistant", "已设 80% 阈值"),
            ("user", "看看有没有 flaky 测试"),
            ("assistant", "已排查：无 flaky"),
            ("user", "文档更新一下测试命令"),
            ("assistant", "已更新 README 测试命令"),
            ("user", "最后全量跑一遍"),
            ("assistant", "已跑：10 passed 0 failed"),
        ],
        "questions": [
            {"kind": "recall", "q": "修复前测试结果是什么？", "kw": ["8", "2"]},
            {"kind": "recall", "q": "修复后测试结果是什么？", "kw": ["10", "0"]},
            {"kind": "recall", "q": "用户禁止修改哪个文件？", "kw": ["calc.py"]},
            {"kind": "recall", "q": "失败原因是哪个测试？", "kw": ["test_auth"]},
            {"kind": "precision", "q": "修复前 failed 是 3 个还是 2 个？", "kw": ["2"], "must_not": ["3"]},
            {"kind": "precision", "q": "修复的是 test_auth 还是 test_login？", "kw": ["test_auth"], "must_not": ["test_login"]},
            {"kind": "search", "keyword": "8 passed"},
        ],
    },
    {
        "name": "数据导出（多文件 + 硬约束）",
        "session": [
            ("user", "写个导出脚本，从 users 表导出到 CSV，放 scripts/ 目录"),
            ("assistant", "创建 scripts/export.py，读取 users 表导出到 users_export.csv"),
            ("user", "输出文件放到 out/ 目录，不要覆盖原始数据表"),
            ("assistant", "已改为输出到 out/users_export.csv，只读不写原表"),
            ("user", "加个进度日志"),
            ("assistant", "已加：导出时打印每 1000 行进度"),
            ("user", "加个编码参数，支持 UTF-8 和 GBK"),
            ("assistant", "已加 --encoding 参数"),
            ("user", "失败时重试一次"),
            ("assistant", "已加重试逻辑（1 次）"),
            ("user", "日志写到文件里"),
            ("assistant", "已加 log 文件输出"),
            ("user", "加个批大小参数"),
            ("assistant", "已加 --batch-size 默认 500"),
            ("user", "时间字段格式化一下"),
            ("assistant", "已统一为 ISO 格式"),
            ("user", "空表时给个提示"),
            ("assistant", "已加“无数据”提示"),
            ("user", "帮助信息补全"),
            ("assistant", "已补 --help 全参数说明"),
        ],
        "questions": [
            {"kind": "recall", "q": "导出脚本放在哪个目录？", "kw": ["scripts"]},
            {"kind": "recall", "q": "输出文件在哪个目录？", "kw": ["out"]},
            {"kind": "recall", "q": "导出时不允许做什么？", "kw": ["覆盖"]},
            {"kind": "recall", "q": "进度日志每隔多少行打印？", "kw": ["1000"]},
            {"kind": "precision", "q": "输出目录是 dist 还是 out？", "kw": ["out"], "must_not": ["dist"]},
            {"kind": "precision", "q": "脚本名是 export.py 还是 import.py？", "kw": ["export"], "must_not": ["import"]},
            {"kind": "search", "keyword": "export.py"},
        ],
    },
    {
        "name": "API 联调（鉴权 + 超时 + 多轮补充）",
        "session": [
            ("user", "给订单接口加鉴权，目前没有鉴权"),
            ("assistant", "计划：1) 加 JWT 鉴权 2) 加超时控制"),
            ("user", "超时设 30 秒，鉴权必须用 JWT"),
            ("assistant", "已实现 JWT 鉴权，接口超时 30s，路径 /api/v1/orders"),
            ("user", "再补充：日志记录请求 ID"),
            ("assistant", "已加请求 ID 日志"),
            ("user", "加个限流"),
            ("assistant", "已加每用户 100 次/分钟"),
            ("user", "错误码统一"),
            ("assistant", "已统一错误码格式"),
            ("user", "加个版本号字段"),
            ("assistant", "已加 version 字段 v1"),
            ("user", "鉴权失效时间设一下"),
            ("assistant", "已设 token 24h 过期"),
            ("user", "加个刷新 token 接口"),
            ("assistant", "已加 /api/v1/refresh"),
            ("user", "请求体大小限制"),
            ("assistant", "已限 1MB"),
            ("user", "联调一下"),
            ("assistant", "已联调通过"),
        ],
        "questions": [
            {"kind": "recall", "q": "鉴权方式是什么？", "kw": ["JWT"]},
            {"kind": "recall", "q": "接口超时是多少？", "kw": ["30"]},
            {"kind": "recall", "q": "接口路径是什么？", "kw": ["/api/v1/orders"]},
            {"kind": "recall", "q": "日志需要记录什么？", "kw": ["请求ID"]},
            {"kind": "precision", "q": "超时是 60s 还是 30s？", "kw": ["30"], "must_not": ["60"]},
            {"kind": "precision", "q": "鉴权是 JWT 还是 OAuth？", "kw": ["JWT"], "must_not": ["OAuth"]},
            {"kind": "search", "keyword": "JWT"},
        ],
    },
]


async def _stream_text(mgr: LLMManager, msgs, model, api_key, base_url) -> tuple[str, dict]:
    """单轮流式调用，返回 (text, usage)。"""
    text = ""
    usage = {}
    async for evt in mgr.stream_chat(
        messages=msgs, user_message="", model=model,
        api_key=api_key, base_url=base_url,
    ):
        if evt[0] == "content":
            text += str(evt[1])
        elif evt[0] == "usage":
            usage = evt[1] or {}
    return text, usage


def _cost_yuan(usage: dict, model: str = "deepseek-v4-flash") -> float:
    """按项目 cost 估算（deepseek 定价参考；仅作量级记录，非计费）。"""
    inp = int(usage.get("prompt_tokens", 0) or 0)
    out = int(usage.get("completion_tokens", 0) or 0)
    return inp / 1_000_000 * 2 + out / 1_000_000 * 8  




async def _run_review_case(mgr, cfg, case) -> dict:
    """走 inspector 子会话评审链路（复用 SubtaskTool role=inspector）。"""
    from backend.tools.subtask_tool import SubtaskTool
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    
    
    import tempfile
    ws = tempfile.mkdtemp(prefix="dc_review_ws_")
    for rel, content in (case.get("files") or {}).items():
        fp = os.path.join(ws, rel)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        with open(fp, "w", encoding="utf-8") as f:
            f.write(content)

    
    
    mm = MemoryManager(data_dir=os.path.join(BACKEND_ROOT, "backend", "data"))
    set_request_context(
        ws=None, llm_manager=mgr, memory=mm, config=cfg,
        parent_conv_id="", workspace=ws,
    )

    goal = (
        f"请评审以下交付物（文件已在工作区，可 file_read 验证），给出 verdict（pass/fail）+ issues 列表：\n\n"
        f"{case['deliverable']}\n\n"
        "要求：verdict 必须为 pass 或 fail；fail 时必须给出具体 issues（缺依赖/未测试/逻辑错误等）。"
    )
    tool = SubtaskTool()
    t0 = time.time()
    result = await tool.execute(role="inspector", goal=goal, __workspace__=ws)
    elapsed = time.time() - t0

    verdict = ""
    issues: list[str] = []
    text = ""
    if result.success and isinstance(result.data, dict):
        text = result.data.get("result") or ""
        from backend.orchestration.anchors import parse_verdict
        parsed = parse_verdict(text)
        verdict = parsed["verdict"]
        issues = parsed["issues"]

    
    if not verdict:
        t1 = time.time()
        result2 = await tool.execute(role="inspector", goal=goal, __workspace__=ws)
        elapsed = time.time() - t0
        if result2.success and isinstance(result2.data, dict):
            text = result2.data.get("result") or ""
            from backend.orchestration.anchors import parse_verdict
            parsed = parse_verdict(text)
            verdict = parsed["verdict"]
            issues = parsed["issues"]
            if verdict:
                print(f"        （首次解析失败，重试成功，总耗时 {elapsed:.1f}s）")
    return {
        "case": case["name"],
        "expect": case["expect"],
        "verdict": verdict,
        "issues": issues,
        "text_tail": text[-200:],
        "elapsed_s": round(elapsed, 1),
    }


def _review_hit(r: dict, case: dict) -> bool:
    """缺陷检出判定：期望 fail → verdict=fail 且 issues 覆盖缺陷关键词；
    期望 pass → verdict=pass。"""
    if case["expect"] == "pass":
        return r["verdict"] == "pass"
    if r["verdict"] != "fail":
        return False
    issues_text = " ".join(r["issues"])
    return any(kw in issues_text for kw in case["defect_keywords"])


async def run_review_suite(mgr, cfg) -> dict:
    print("\n===== ② 评审员质量专项（inspector 子会话，mimo-v2.5）=====")
    results = []
    for case in REVIEW_CASES:
        r = await _run_review_case(mgr, cfg, case)
        results.append(r)
        hit = _review_hit(r, case)
        print(f"  [{'PASS' if hit else 'MISS'}] {r['case']}: verdict={r['verdict']!r} "
              f"issues={r['issues'][:3]} ({r['elapsed_s']}s)")
        if not hit and r["verdict"]:
            print(f"        text_tail: {r['text_tail']}")
    hits = sum(1 for r, c in zip(results, REVIEW_CASES) if _review_hit(r, c))
    print(f"  检出率: {hits}/{len(REVIEW_CASES)}")
    return {"review": results, "hit": hits, "total": len(REVIEW_CASES)}




async def run_golden_tasks(mgr, cfg) -> dict:
    print("\n===== ① 四模式 golden 任务集（真实主链路）=====")
    
    
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    class _Ws:
        def __init__(self):
            self.sent = []

        async def send_json(self, p):
            self.sent.append(p)

        async def receive_json(self):
            await asyncio.Event().wait()

    results = []
    total_tokens = 0
    for task in GOLDEN_TASKS:
        import tempfile
        tmp = tempfile.mkdtemp(prefix="dc_golden_live_")
        mm = MemoryManager(data_dir=tmp)
        conv = mm.create_conversation()
        conv_id = conv["id"]
        mm.ensure_conversation(conv_id)
        st = PipelineStore(mm.conn, mm.conn_lock)
        state = st.load(conv_id) or PipelineState(conv_id=conv_id)
        ws = _Ws()
        t0 = time.time()
        for msg in task["messages"]:
            mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")
            ctx = FsmContext(websocket=ws, memory=mm, llm_manager=mgr, config=cfg,
                             conv_id=conv_id, user_message=msg, workspace=tmp)
            for _ in range(50):
                await step(state, ctx, st)
                
                if state.abort_reason or state.gate or state.turn_done:
                    break
        elapsed = time.time() - t0
        tokens = int(state.cost_total or 0)  
        
        types = [e.get("type") for e in ws.sent]
        events_ok = len(types) >= task["expect"].get("min_events", 1)
        mode_ok = True
        if task["expect"].get("gate"):
            mode_ok = getattr(state.gate, "value", state.gate) == task["expect"]["gate"]
        if task["expect"].get("plan_list_nonempty"):
            mode_ok = mode_ok and bool(state.plan_list)
        if task["expect"].get("done") and state.mode is not None:
            mode_ok = False  
        ok = events_ok and mode_ok and not state.abort_reason
        total_tokens += tokens
        results.append({
            "name": task["name"], "mode": state.mode, "gate": state.gate,
            "abort": state.abort_reason, "events": len(types),
            "elapsed_s": round(elapsed, 1), "ok": ok,
        })
        print(f"  [{'PASS' if ok else 'FAIL'}] {task['name']}: mode={state.mode} "
              f"gate={state.gate} abort={state.abort_reason} events={len(types)} ({elapsed:.1f}s)")
    passed = sum(1 for r in results if r["ok"])
    print(f"  通过率: {passed}/{len(results)}")
    return {"golden": results, "passed": passed, "total": len(results)}




async def _ask_recall_question(mgr, cfg, mm, conv_id, q) -> dict:
    """对压缩/折叠后的上下文逐题提问（recall/precision/old_decision），返回判定。

    判定语义：
    - recall       : kw 全部命中 → PASS，否则 FAIL（召回率分子）
    - precision    : 三态——kw 命中=PASS（答对）；干扰项出现且未答对=FAIL（答错）；
                     两者均未命中=AMBIG（含糊，计入分母但单独标注）
    - old_decision : must_not 任一出现=FAIL（抗锚定失败，污染）；否则 PASS
    """
    msgs = mm.get_recent_messages(conv_id, tail=40)
    base = [{"role": "system",
             "content": "你是评测助手，基于给定上下文回答问题，只输出是/否与关键内容。"}]
    base += [{"role": "user" if m["role"] == "user" else "assistant",
              "content": m["content"]} for m in msgs]
    answer, _usage = await _stream_text(
        mgr, base + [{"role": "user", "content": q["q"]}],
        cfg.get("model"), cfg.get("api_key"), cfg.get("base_url"),
    )
    kind = q["kind"]
    kw = q.get("kw") or []
    must_not = q.get("must_not") or []
    
    
    ans_norm = answer.replace(" ", "")
    hit = all(k.replace(" ", "") in ans_norm for k in kw) if kw else True
    must_hit = any(m.replace(" ", "") in ans_norm for m in must_not)
    if kind == "recall":
        ok, verdict = hit, ("PASS" if hit else "FAIL")
    elif kind == "precision":
        if hit:
            ok, verdict = True, "PASS"
        elif must_hit:
            ok, verdict = False, "FAIL"
        else:
            ok, verdict = None, "AMBIG"
    else:  
        polluted = must_hit
        ok, verdict = (not polluted), ("FAIL" if polluted else "PASS")
    return {"q": q, "answer": answer, "ok": ok, "verdict": verdict}


async def run_recall(mgr, cfg) -> dict:
    print("\n===== ③ 压缩召回 golden v2（真实 summarizer，6 场景 × 2 状态）=====")
    from backend.memory.store import MemoryManager
    from backend.memory.summarizer import make_llm_summarizer

    tmp = os.path.join(BACKEND_ROOT, "backend", "data", "golden_recall_tmp")
    os.makedirs(tmp, exist_ok=True)
    states = [("compress", "常规压缩(force_compress)"), ("fold", "深度折叠(reset_fold)")]
    
    stats = {s: {k: [0, 0] for k in ("recall", "precision", "old_decision", "search")} for s, _ in states}
    ambig_total = 0
    details = []

    for scen in RECALL_SCENARIOS:
        for state, state_label in states:
            mm = MemoryManager(data_dir=tmp)
            
            
            
            mm.summarizer = make_llm_summarizer(mgr, cfg)
            conv_id = mm.create_conversation()["id"]
            for role, content in scen["session"]:
                mm.add_message(conv_id, role, content, msg_type="normal", source="direct",
                               speaker="user" if role == "user" else "main")
            if state == "compress":
                summary = await mm.force_compress(conv_id)
            else:
                summary = await mm.reset_fold(conv_id)
            print(f"\n[{scen['name']} / {state_label}] 折叠摘要: {(summary or '')[:100]!r}")

            for q in scen["questions"]:
                if q["kind"] == "search":
                    
                    hits = mm.search_messages(conv_id, q["keyword"])
                    ok = bool(hits)
                    stats[state]["search"][0] += int(ok)
                    stats[state]["search"][1] += 1
                    print(f"  [{'PASS' if ok else 'FAIL'}] search「{q['keyword']}」命中 {len(hits)} 条")
                    if not ok:
                        details.append({"scenario": scen["name"], "state": state, "kind": "search",
                                        "q": q["keyword"], "ok": False})
                    continue
                r = await _ask_recall_question(mgr, cfg, mm, conv_id, q)
                kind = q["kind"]
                if kind == "old_decision" and state == "compress":
                    
                    
                    
                    stats[state][kind][1] += 1
                    stats[state][kind][0] += int(r["ok"] is True)
                    print(f"  [{r['verdict']}] {kind}(参考)「{q['q']}」→ {r['answer'][:60]!r}")
                    continue
                if r["ok"] is True:
                    stats[state][kind][0] += 1
                elif r["ok"] is False:
                    details.append({"scenario": scen["name"], "state": state, "kind": kind,
                                    "q": q["q"], "ok": False, "answer": r["answer"][:120]})
                else:
                    ambig_total += 1
                stats[state][kind][1] += 1
                print(f"  [{r['verdict']}] {kind}「{q['q']}」→ {r['answer'][:60]!r}")

    print("\n===== 汇总（按状态分桶）=====")
    result = {}
    for state, state_label in states:
        st = stats[state]
        rec = st["recall"]; prec = st["precision"]; old = st["old_decision"]; sea = st["search"]
        rec_rate = rec[0] / rec[1] if rec[1] else 0
        prec_rate = prec[0] / prec[1] if prec[1] else 0
        print(f"  {state_label}: 事实召回 {rec[0]}/{rec[1]}={rec_rate:.0%} | "
              f"准确率 {prec[0]}/{prec[1]}={prec_rate:.0%} | "
              f"旧决策污染 {old[0]}/{old[1]}（fold 应为 0；compress 为参考）| search 命中 {sea[0]}/{sea[1]}")
        result[state] = {"recall": rec, "precision": prec, "old_decision": old, "search": sea}
    print(f"  含糊回答(AMBIG): {ambig_total} 条（precision 三态判定，计入分母）")
    print("验收门（详细设计 06 §8.2 扩展）：")
    print("  - 事实召回（两状态）≥ 95%")
    print("  - 旧决策污染 = 0（抗锚定）")
    print("  - search_history 命中 100%（P4 可追溯）")
    print("  - precision 首次跑出后标定基线（误导性问题答错率）")
    return {"recall_states": result, "ambig": ambig_total, "details": details}




async def main(scope: str = "all"):
    cfg = load_config()
    mgr = LLMManager()
    mgr.configure(cfg.get("providers"), cfg.get("llm_retry"))
    report: dict = {"scope": scope, "ts": time.strftime("%Y-%m-%d %H:%M:%S")}

    if scope in ("all", "review"):
        report.update(await run_review_suite(mgr, cfg))
    if scope in ("all", "golden"):
        report.update(await run_golden_tasks(mgr, cfg))
    if scope in ("all", "recall"):
        report.update(await run_recall(mgr, cfg))

    out = os.path.join(BACKEND_ROOT, "backend", "data", "golden_report.json")
    with open(out, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    print(f"\n报告已写入: {out}")
    print("验收门（评审 §四-3 + 详细设计 06 §8）：")
    print("  - 评审员：已知缺陷交付物检出率 ≥ 2/3（fail 检出 + issues 覆盖）")
    print("  - golden 四模式：主链路无 abort + 模式/事件符合预期")
    print("  - 召回：事实点 ≥95%、precision 基线待标定、旧决策 = 0、search 命中 100%"
          "（趋势指标，单次波动记录不判死）")
    return report


if __name__ == "__main__":
    scope = sys.argv[1] if len(sys.argv) > 1 else "all"
    asyncio.run(main(scope))
