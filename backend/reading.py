"""backend/reading.py — 大文档阅读管线（迭代 10 v3.15，详细设计 05 §3）。

触发：模型在工具循环中命中大文件（read_document 工具；file_read 对 M/L 档
full=true 降级为结构摘要并提示走本管线）或用户显式要求读大文档。

分级（纯机械 0 LLM，系统权威，与模型声明无关）：
  S 档 ≤ direct_chars(20K)     → 不干预（file_read 全文，现状回归不变）
  M 档 ≤ strategy_chars(200K)  → 单轮管线：委派子会话按策略消化 → 产物回填 → 注入
  L 档 ≤ max_strategy_chars    → 分批评读：每批 token 预算 batch_tokens（_estimate_tokens
                                  估算，× safety 0.8）→ 逐批委派子会话消化 → 产物追加
                                  reading_notes → reading_progress(i/n) 事件
  XL 档 > max_strategy_chars   → 拒绝 + 提示（超大文件建议手动分段 / 知识库索引 §5.5）

执行者 = 委派子会话（复用 SubtaskTool + file_tools 行区间能力，§6.1 规则①现状机制）；
原文不注入主模型上下文——产物（摘要/要点/卡片）精简回填（≤ fallback_summary_chars），
并持久化到 conversations.reading_notes 工作记忆（详细设计 05 §3.5 压缩协同）。

护栏：批数 ≤ max_batches；全部受单次输入熔断 llm.max_input_tokens（v3.70 起，见
role_runner _stream_once）+ _truncate_tool_result 20K 截断 + 委派深度（子会话终端，
不再委派）约束。
"""

import logging

from backend.memory.store import _estimate_tokens

logger = logging.getLogger(__name__)



STRATEGY_PROMPTS: dict[str, str] = {
    "fallback": (
        "## 阅读策略：fallback（通用兜底）\n"
        "对给定内容做全局消化，产出：\n"
        "1. 总摘要：核心主题 + 关键结论（≤20000 字符）；\n"
        "2. 章节结构：按原文层级列出章节标题与一句话内容概览；\n"
        "3. 关键概念清单：概念名 + 一句话解释。"
    ),
    "progressive": (
        "## 阅读策略：progressive（渐进式精读）\n"
        "按章节顺序逐段消化，产出：\n"
        "1. 章节要点序列：每章 2-5 条要点（结论 + 依据 + 例子）；\n"
        "2. 概念分层：定义/机制 → 动机 → 用法/边界；\n"
        "3. 疑问清单：原文未讲清或需要进一步确认的点。"
    ),
    "code_map": (
        "## 阅读策略：code_map（代码库结构地图）\n"
        "对代码内容产出结构地图：\n"
        "1. 模块图：模块/文件 → 职责 + 关键依赖关系；\n"
        "2. 关键符号表：类/函数/常量（名称 + 行号 + 一句话职责）；\n"
        "3. 构建/运行入口：main 入口、启动命令、配置要点。"
    ),
    "notes_cards": (
        "## 阅读策略：notes_cards（知识卡片）\n"
        "把内容提炼为知识卡片组，每张卡片：\n"
        "1. 概念名 + 一句话定义；\n"
        "2. 要点/机制（2-5 条）；\n"
        "3. 与其他卡片的关系（引用/对比/依赖）；\n"
        "卡片按主题分组，最后给出整体关系总览。"
    ),
    "story_bible": (
        "## 阅读策略：story_bible（设定集/世界观圣经）\n"
        "对叙事/设定内容产出：\n"
        "1. 人物卡：角色 + 身份 + 动机 + 关键关系；\n"
        "2. 设定卡：世界观/规则/地点/物品；\n"
        "3. 伏笔与时间线索引：事件 → 时间点 + 前后伏笔关联。"
    ),
    "rolling_memo": (
        "## 阅读策略：rolling_memo（滚动纪要）\n"
        "随读随记、渐进累积：\n"
        "1. 按阅读顺序记录增量纪要（要点 + 自己的思考/联想）；\n"
        "2. 保留讨论脉络：前后内容的承接与转折；\n"
        "3. 末尾列出当前未决问题清单（下次续读可继续）。"
    ),
}


SCENE_DEFAULT_STRATEGY = {
    "软件开发": "code_map",
    "文学创作": "story_bible",
    "文档整理": "notes_cards",
    "头脑风暴": "rolling_memo",
    "知识充电": "progressive",
    "知识问答": "fallback",
}


def _reading_cfg(config: dict) -> dict:
    cfg = (config or {}).get("reading") or {}
    defaults = {
        "direct_chars": 20000,
        "strategy_chars": 200000,
        "batch_tokens": 120000,
        "max_strategy_chars": 5000000,
        "default_strategy": "fallback",
        "fallback_summary_chars": 20000,
        "max_batches": 50,
    }
    out = dict(defaults)
    out.update({k: v for k, v in cfg.items() if k in defaults})
    return out


def classify_size(chars: int, config: dict) -> str:
    """四档机械分级（0 LLM，系统权威，详细设计 05 §3.3.1）。"""
    rc = _reading_cfg(config)
    if chars <= rc["direct_chars"]:
        return "S"
    if chars <= rc["strategy_chars"]:
        return "M"
    if chars <= rc["max_strategy_chars"]:
        return "L"
    return "XL"


def _split_batches(lines: list[str], batch_tokens: int, safety: float = 0.8) -> list[tuple[int, int, int]]:
    """按 _estimate_tokens 逐行累计切批（1-based 行号），返回 [(start, end, est_tokens)]。

    与 §5.4③「内部 token 判断」同款口径（中文 1.0×1.8 系数，宁高勿低）。
    """
    budget = max(1, int(batch_tokens * safety))
    batches: list[tuple[int, int, int]] = []
    start = 1
    acc = 0
    total = len(lines)
    for i, line in enumerate(lines, 1):
        acc += max(1, _estimate_tokens(line))
        if acc >= budget:
            batches.append((start, i, acc))
            start = i + 1
            acc = 0
    if start <= total:
        batches.append((start, total, acc))
    return batches


def _truncate(text: str, limit: int) -> str:
    """按字符数截断（保留首尾，中间省略号）。"""
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    head = limit * 3 // 4
    tail = limit - head - 1
    return text[:head] + "…" + text[-tail:]


def _build_batch_goal(file: str, start: int, end: int, total: int, strategy: str,
                      product_limit: int, config: dict) -> str:
    """构造单批子会话委派 goal：策略提示词 + 行区间 + 产物格式要求。

    v3.63：策略提示词统一取 STRATEGY_PROMPTS 硬编码（reading-*.md skill 资产已
    随 skill 机制退役删除，不再经 registry 读取）。
    """
    prompt = STRATEGY_PROMPTS.get(strategy) or STRATEGY_PROMPTS["fallback"]
    return (
        f"读取文件 {file} 第 {start}-{end} 行（该文件共 {total} 行），按以下策略消化并产出阅读产物。\n\n"
        f"{prompt}\n\n"
        f"## 执行要求\n"
        f"- 用 file_read(path, start_line=..., end_line=...) 按行区间分段读取本批内容"
        f"（每段不超过 500 行，全部读完再产出）；\n"
        f"- 不要用 full=true 读全文（大文件会被系统降级为结构摘要）；\n"
        f"- 产物为纯文本（Markdown），总长度 ≤{product_limit} 字符；\n"
        f"- 只输出产物本身，不要输出读取过程。"
    )


async def _run_reading_batch(goal: str, workspace: str) -> tuple[bool, str]:
    """委派一个临时工子会话执行单批阅读。返回 (success, result_text)。"""
    
    from backend.tools.delegation import delegation_service

    tool = delegation_service.subtask_tool()
    result = await tool.execute(role="subtask", goal=goal, __workspace__=workspace)
    if not result.success:
        return False, result.message or "子会话执行失败"
    output = ""
    if isinstance(result.data, dict):
        output = result.data.get("result") or ""
    if not output and result.data and not isinstance(result.data, dict):
        output = str(result.data)
    return True, output


def _note_text_from_batches(batches_notes: list[str]) -> str:
    """多批产物合并为一条笔记文本（批次间空行分隔）。"""
    return "\n\n".join(n.strip() for n in batches_notes if n and n.strip())


