"""LLM 摘要生成器（自动压缩链路 §5.4 v3.13，评审记录 02 任务 1 接入）。

MemoryManager.summarizer 由本模块注入：三个压缩函数（compress_after_turn /
force_compress / compress_if_needed）优先调用 LLM 生成摘要，异常/未注入时
回退启发式 `_build_summary`（store.py 内建）。

摘要指令对齐 `prompts/skills/summarization.md` 五维压缩口径：
需求背景 / 核心诉求与硬事实 / 实施计划与交付物 / 命令与结果 / 注意事项。
原则：标识符/路径/命令/数字原样保留、绝不虚构、500 词内。

v3.19（迭代 11，详细设计 06 §3）：新增 reset 风格摘要（`style="reset"`）——
需求变更深度重置折叠与常规压缩共用，按「需求演变史 / 当前状态事实 / 硬约束 /
待办 / 已归档说明」分桶，**无旧决策理由桶**（抗锚定核心，P3：旧方案决策理由
不进摘要，显式标注"旧方案基于旧需求，请重新评估"）。
"""

_PROMPT = """你是一个对话摘要器。把给定的对话消息压缩成单条结构化摘要，严格沿以下维度输出（无内容的维度省略标题）：

## Requirement Background
原始问题、场景、涉及的关键系统/文件。

## Core Demands
用户真正想要什么；**硬事实原样保留**（名称、路径、ID、版本、token、偏好、明确禁令）；决策与理由（避免重复争论）。**被用户否决/已变更的方案必须显式标注（已否决/已改为 X），不得作为当前方案。**

## Implementation Plan
已做/进行中的步骤；已完成工作（路径、关键代码位置）；当前阶段。

## Files Changed
本次修改/新建/删除的文件路径清单（每行一个，路径原样保留；无文件改动则省略本段）。

## Commands and Results
执行过的命令与结果：什么通过/失败、关键错误文本。

## Test Results
测试/验证结果：运行过的测试与结论（通过/失败、关键失败文本、断言数/覆盖率结论；未运行测试则省略本段）。

## Notes
特殊偏好、风险、已解决的问题（避免重复踩坑）、未决问题、下一步具体动作。

原则：
- 保留关键信息，丢弃寒暄；优先决策/结论/待办
- **只从 user 消息与 assistant 正文（content）中提取事实与结论；模型思考
  （reasoning/思维链）不在输入中且不保留，绝不从推理过程编造事实**；工具调用
  与工具结果仅作背景占位，不展开执行细节
- **标识符/路径/命令/数字必须原样保留，不得改写**
- **绝不虚构内容**；不确定处留空
- 500 词以内

## Fold Index
（紧跟摘要正文之后输出，JSON 格式，不要 Markdown 代码块标记。仅导航用途，禁止写入旧方案决策理由/执行细节。）
{"tags": ["<5~10 个检索标签：主题词/实体词/路径/命令特征词>"], "sections": [{"id": 1, "title": "<分区主题≤30字>", "hint": "<一句话说明≤60字，决策理由禁写，可空>", "keywords": ["<3~5 个该分区检索词>"]}]}
（sections 按折叠区的主题块划分，每个分区覆盖 3~8 轮；无可压缩内容时不输出本段。）"""

from backend.memory.llm_call import stream_text_with_role_fallback

_RESET_PROMPT = """你是一个对话摘要器，正在为一次「需求变更后的上下文重置」生成摘要。把给定的对话消息压缩成单条结构化摘要，严格沿以下维度输出（无内容的维度省略标题）：

## 需求演变史
用户原始需求 → 各次修改意见（按时间序摘录/引用**用户原话**，标出需求发生了哪些变化）。
**本桶只写用户说过的话与需求变更点；严禁写入 assistant/agent 的旧方案、旧实现、旧执行细节**
（如"方案 A""用 XX 框架实现""计划做什么"等），此类内容一律省略——历史执行细节已归档，
需要时由 search_history 检索，不得进摘要。

## 当前状态事实
客观可验证的事实，**原样逐字保留**：文件/目录路径、代码结构、修改过的文件、命令结果、测试结果、已产出物位置。

## 硬约束
用户明确禁令/偏好/数字/ID/路径（原样，不得改写）。

## 待办与下一步
基于【当前最新需求】的下一步动作（不是旧方案的延续）。

## 已归档说明
（固定一行）更早的执行细节已归档。

原则（抗锚定，不可违背）：
- **旧方案/旧实现/旧执行细节一律不写**——"为什么当初选 A""当初用了什么方案/框架/计划"这类内容必须省略（含需求演变史桶），只允许写用户原话与需求变更
- 旧方案基于旧需求，请标注"旧方案基于旧需求，请重新评估"，不得作为当前结论
- **只从 user 消息与 assistant 正文（content）提取；模型思考（reasoning）不在
  输入中且不可检索，不得作为事实来源**；工具调用与工具结果仅作背景占位
- **标识符/路径/命令/数字必须原样保留，不得改写**
- **绝不虚构内容**；不确定处留空
- 500 词以内

## Fold Index
（紧跟摘要正文之后输出，JSON 格式，不要 Markdown 代码块标记。仅导航用途，禁止写入旧方案决策理由/执行细节。）
{"tags": ["<5~10 个检索标签：主题词/实体词/路径/命令特征词>"], "sections": [{"id": 1, "title": "<分区主题≤30字，只写主题词不写方案>", "hint": "", "keywords": ["<3~5 个该分区检索词>"]}]}
（reset 风格约束：hint 必须为空字符串——深度重置折叠的旧执行细节连导航说明都不渲染；sections 按主题块划分，每分区覆盖 3~8 轮；无可压缩内容时不输出本段。）"""






_BLOCK_PROMPT = """你是一个对话摘要器。把给定的一段对话批次（通常覆盖 6 轮）压缩成一段块摘要，只描述「用户想要什么」与「大模型做了什么」：

- 用户：概括用户在本批次中提出的诉求、意图、约束与偏好（用户原话要点）。
- 大模型：概括大模型给出的结论/动作/交付结果。**不要**复述工具调用过程与子任务执行细节——工具结果仅以占位符呈现，无需展开。
- 关键事实（文件名/路径/数值/命令/ID/测试结果）可自然提及，但不要逐条堆砌；概念保留、专名精选。
- 被用户否决/已变更的方案必须显式标注（已否决/已改为 X），不得作为当前方案。
- **v3.73 关键线索硬保留：讨论中确定/采纳的方案要点、决策、约定、用户明确要求的事项，
  必须完整保留在摘要正文中（宁可省略过程细节与寒暄，不可丢失结论细节）**——摘要
  是后续轮次回忆旧讨论的唯一窗口，正文归档后方案细节只可能来自这里。

原则：
- 绝不虚构内容；不确定处留空
- 只从 user 消息与 assistant 正文（content）提取；模型思考（reasoning）不在
  输入中，不得作为事实来源
- 标识符/路径/命令/数字必须原样保留，不得改写
- 300 字以内，不输出任何标题与 Markdown 结构，直接输出摘要正文"""



_MERGE_PROMPT = """你是一个摘要合并器。把下面若干段历史摘要合并为一段更上层的摘要（覆盖更大的时间范围）：

- 合并后仍覆盖所有关键信息：用户诉求演变、重大结论、硬约束、修改过的文件、测试结果、未决事项。
- 有损压缩：细节只保留最重要的，专名/路径/数值只保留最关键者。
- 被否决/已变更的方案保留否决标注，不得作为当前结论。

原则：
- 绝不虚构内容；不确定处留空
- 只从既有摘要正文提取；推理过程不作为事实来源
- 标识符/路径/命令/数字必须原样保留，不得改写
- 500 字以内，不输出任何标题与 Markdown 结构，直接输出摘要正文"""


def make_llm_summarizer(llm_manager, config: dict | None = None, style: str = "normal"):
    """构造异步摘要回调 `async (msgs: list[dict]) -> str`。

    凭证跟随牛马（worker）：每次调用时经 resolve_role_credentials_live 解析
    （config_var 最新配置热生效 > 会话级 worker 覆盖 > 全局 roles.worker >
    回退 roles.main > 顶层特设配置最高优先）。
    调用失败（异常或 stream_error 事件）自动回退临时工（subtask）凭证重试一次
    （llm_call.stream_text_with_role_fallback）；仍失败异常上抛，由压缩函数
    回退启发式摘要。

    style="normal"：常规五维摘要（_PROMPT，v3.13 口径，保持现状）；
    style="reset"：抗锚定 reset 风格（_RESET_PROMPT，v3.19 需求演变史分桶，
    无旧决策理由桶——深度重置折叠与常规压缩共用）。
    """
    default_prompt = _RESET_PROMPT if style == "reset" else _PROMPT
    _style_prompts = {"block": _BLOCK_PROMPT, "merge": _MERGE_PROMPT}

    def _resolve_credentials(role: str = "worker") -> tuple[str, str, str, str, str, int]:
        """调用时解析压缩凭证（跟随指定角色当前配置）：config_var 优先于构造快照，
        会话级 role_overrides 覆盖优先于全局 roles.<role>（覆盖 provider/model 后重解析
        凭据，与 subtask_tool._resolve_role_credentials 同语义）。"""
        from backend.core.context import resolve_role_credentials_live

        cfg, model, api_key, base_url, api_format, provider_id = resolve_role_credentials_live(config, role)
        try:
            max_tokens = int((cfg.get("llm") or {}).get("max_tokens", 2048))
        except (TypeError, ValueError):
            max_tokens = 2048
        return model, api_key, base_url, api_format, provider_id, max_tokens

    async def summarize(msgs: list[dict], style: str | None = None) -> str:
        """生成摘要。style 参数可在调用时覆盖构造时的默认（reset_fold 调用
        `summarizer(msgs, style="reset")` 动态切换抗锚定指令，P3 生效）。
        层级摘要（v1.0 定稿）：style="block" 用块摘要 prompt（§3.3 语义），
        style="merge" 用上层合并 prompt（金字塔 N 合 1）。"""
        if style in _style_prompts:
            prompt = _style_prompts[style]
        else:
            prompt = _RESET_PROMPT if style == "reset" else default_prompt
        parts = []
        for m in msgs or []:
            role = m.get("role", "")
            content = (m.get("content") or "").strip()
            if not content:
                continue
            parts.append(f"【{role}】\n{content}")
        if not parts:
            return "（无可压缩内容）"
        user_content = "\n\n".join(parts)
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": user_content},
        ]
        primary = _resolve_credentials("worker")
        fb_model, fb_key, fb_url, fb_fmt, fb_pid, _ = _resolve_credentials("subtask")
        text = await stream_text_with_role_fallback(
            llm_manager, messages, primary[5], primary[:5],
            (fb_model, fb_key, fb_url, fb_fmt, fb_pid),
        )
        return text.strip() or "（摘要生成失败）"

    return summarize











VETO_MARKERS = ("否决", "已改为", "已改成", "已改", "作废", "放弃", "推翻",
                "不再采用", "已替换", "换成", "废弃", "已变更", "已更换",
                "重新评估", "不得作为当前结论", "基于旧需求", "旧方案")



_NEG_MARKERS = ("而非", "不是", "不用", "不要", "不再", "别", "勿", "绝非", "并非")

_VETO_WINDOW = 40  
_NEG_LOOKBACK = 12  


def scan_summary_pollution(summary: str, vetoed_terms: list[str]) -> list[str]:
    """扫描摘要文本中「被否决方案」的污染出现（无否决标注即告警）。

    Args:
        summary: 摘要文本（常规压缩/深度折叠的 summary 行内容）
        vetoed_terms: 被否决的方案词表（如 ["方案 A", "Python 脚本方案"]）

    Returns:
        命中（污染）词列表；空列表 = 干净。命中表示摘要将旧方案当作当前方案
        呈现且未标注否决——会污染后续「提问框架选择」的回答。
        豁免：① 命中词邻近有否决标注词（已否决/已改为 X/旧方案…）；
        ② 命中词前为否定语境（而非/不是…）——合规引用，不告警。
    """
    if not summary or not vetoed_terms:
        return []
    hits = []
    for term in vetoed_terms:
        if not term:
            continue
        idx = summary.find(term)
        if idx == -1:
            continue
        window = summary[max(0, idx - _VETO_WINDOW): idx + len(term) + _VETO_WINDOW]
        if any(m in window for m in VETO_MARKERS):
            continue
        neg_ctx = summary[max(0, idx - _NEG_LOOKBACK):idx]
        if any(m in neg_ctx for m in _NEG_MARKERS):
            continue  
        hits.append(term)
    return hits
