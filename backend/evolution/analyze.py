"""迭代 20（详细设计 11 §3.3）：会话对话分析——用户手动触发（点击「系统优化」按钮）。

输入：会话消息（memory.get_messages）+ 场景；
分析：主模型 LLM 读会话摘要 → 返回分析报告（对话分析和总结 + 问题清单，Q6 拍板：主模型 + 熔断）；
熔断：ANALYZE_MAX_TOKENS（输出上限）+ COST_CAP（预估成本超限跳过）；
产物：返回报告 dict（summary/issues/model），由 API 层创建「系统优化分析会话」绑定会话 id
      （v3.32 方案演进：去掉 optimization.enabled 开关，不再会话收尾自动分析，改为手动触发）。
异常/熔断静默留痕，返回 (None, 失败原因)，不影响调用方。
"""
import json
import logging
import unicodedata

logger = logging.getLogger(__name__)



ANALYZE_MAX_TOKENS = 16000
COST_CAP = 2.0

_ANALYZE_SYSTEM = (
    "你是 Deep Collab 的系统优化分析器。下面是某个已完成会话的对话记录（截断摘要）+ 会话链路活动。\n"
    "请对该会话做一次对话分析与总结，并重点基于「会话链路活动」分析程序本身存在的缺陷：\n"
    "1. summary：用一段话总结这次对话做了什么、结果如何、有哪些值得注意的点；\n"
    "2. issues：找出会话中出现的问题——agent 回答错误/答非所问、用户表达不满或纠正、\n"
    "   评审失败、机械测试反复失败、工具调用空转、需求理解偏差、成本超支，以及\n"
    "   链路活动暴露的程序缺陷：子任务委派超时/失败、LLM 调用被截断、回合未正常结束"
    "（无 done/停在等待确认）、流程状态卡在 gate、计划重复确认、模式判定异常（复杂任务被判 solo）等。\n"
    "   每条 issue 的 evidence 要引用链路活动中的具体事件（类型/次数/内容）。\n"
    "   每条 issue 还必须标注 issue_type：\n"
    "   - \"prompt\"：问题可以通过修改提示词/prompt/skill 解决（描述不清、缺示例、边界说明不足等）；\n"
    "   - \"code\"：问题根源在 Python 源码逻辑（超时处理、参数校验、异常分支、调度策略等），修改提示词无法根治。\n"
    "只输出 JSON 对象，不要任何其他文字（没有问题时 issues 为空数组）：\n"
    '{"summary": "对话分析和总结……", '
    '"issues": [{"severity": "high|medium|low", "problem": "一句话描述问题", '
    '"evidence": "会话或链路中的证据摘要", "suggestion": "改进方向（可选）", '
    '"issue_type": "prompt|code"}]}'
)


_ANALYZE_INPUT_CHARS = 6000

_MSG_CHARS = 400


def _clip_msg(role: str, content: str, chars: int = _MSG_CHARS) -> str:
    """单条消息裁剪：user 取前部；assistant 取「头+尾」（结论/对比表常在尾部，
    纯取头会丢关键信息）。截断处显式标注字数——分析器需知道这是摘要而非完整
    内容，否则会把「摘要截断」误判为「回答被截断」（v3.34 修复误报根因）。"""
    if len(content) <= chars:
        return f"{'用户' if role == 'user' else '助手'}: {content}"
    if role == "assistant":
        head = int(chars * 0.6)
        tail = chars - head
        omitted = len(content) - chars
        return (f"助手: {content[:head]}…〔中部省略 {omitted} 字，"
                f"原文共 {len(content)} 字，详见对话记录〕…{content[-tail:]}")
    return f"用户: {content[:chars]}…〔已截断，原文共 {len(content)} 字〕"


def _build_analysis_input(msgs: list[dict], limit_chars: int = _ANALYZE_INPUT_CHARS) -> str:
    """消息 → 摘要文本：只取 user/assistant 正文（跳过 internal/归档/摘要等），超长取最近部分。"""
    skip_types = ("internal", "archived", "summary", "pipeline", "delegate", "reading")
    parts: list[str] = []
    total = 0
    for m in reversed(msgs or []):
        role = m.get("role") or ""
        content = (m.get("content") or "").strip()
        if not content or role not in ("user", "assistant"):
            continue
        if m.get("msg_type") in skip_types:
            continue
        line = _clip_msg(role, content)
        if total and total + len(line) > limit_chars:
            break
        parts.append(line)
        total += len(line)
    if not parts:
        return ""
    parts.reverse()
    return "\n".join(parts)


def _build_trace_digest(conv_id: str) -> str:
    """链路活动摘要（v3.34）：基于 conversation_trace + pipeline_state 的程序级分析输入。

    与对话内容互补：事件类型分布、异常/失败事件明细、流程状态（mode/gate/确认种类/
    回合完成度）、plan 步骤数。分析器据此识别程序缺陷（委派超时、LLM 截断、回合未
    正常结束、gate 卡死、重复确认、模式判定异常等）。

    v3.34 修复三误报根因（2026-08-11 实测）：
    - 「回答被截断」误报：llm_response 落库 content 仅 200 字符摘要，无 completion_tokens
      → 现补 usage.completion_tokens 累计与 llm_truncated 有无（有 usage 完整值，
      分析器可据 token 数判断输出完整，而非看截断的文本）；
    - 「done 与最终状态不一致」误报：聚合计数把多轮事件混读 → 现按 start 事件切回合，
      每回合单独列 done/llm/error/gate 落点，done 归属其所在回合；
    - 「重复 start」误报：start=每条用户消息一次（正常）→ 现显式标注 start 语义与
      回合数（=用户消息条数）。

    注：trace 有 ≤1s 内存写缓冲滞后（flush_loop 1s 落库），刚发生的事件此处可能
    读不到——分析是低频手动操作，可接受。
    """
    import json as _json
    import os as _os

    lines: list[str] = []
    try:
        from backend.config import get_data_dir

        _db = _os.path.join(get_data_dir(), "chat.db")
        import sqlite3 as _sq

        _con = _sq.connect(_db)
        try:
            
            
            _rows = _con.execute(
                "SELECT conv_id, kind, payload_json FROM conversation_trace "
                "WHERE conv_id=? OR parent_conv_id=? ORDER BY rowid",
                (conv_id, conv_id),
            ).fetchall()
            
            _msg_rows = _con.execute(
                "SELECT content FROM messages WHERE conversation_id=? AND role='assistant' "
                "AND content IS NOT NULL AND length(content) > 0",
                (conv_id,),
            ).fetchall()
        finally:
            _con.close()
    except Exception:
        return ""
    events: list[dict] = []
    for _c, _kind, _payload_json in _rows:
        try:
            _p = _json.loads(_payload_json or "{}")
        except Exception:
            _p = {}
        events.append({"kind": _kind, "conv_id": _c, **_p})
    if not events:
        return "（无链路事件）"

    
    
    pre: list[dict] = []
    turns: list[list[dict]] = []
    cur: list[dict] | None = None
    for ev in events:
        if ev.get("kind") == "start" and ev.get("conv_id") == conv_id:
            cur = []
            turns.append(cur)
        if cur is None:
            pre.append(ev)
        else:
            cur.append(ev)
    if not turns:
        turns = [events]

    def _llm_stats(turn: list[dict]) -> str:
        """该回合 LLM 调用统计：成功次数 + completion_tokens 累计 + 截断/错误。"""
        req = sum(1 for e in turn if e.get("kind") == "llm_request")
        resp = [e for e in turn if e.get("kind") == "llm_response"]
        trunc = sum(1 for e in turn if e.get("kind") == "llm_truncated")
        err = sum(1 for e in turn if e.get("kind") == "llm_error")
        toks = []
        for e in resp:
            u = e.get("usage") or {}
            if u.get("completion_tokens"):
                toks.append(u["completion_tokens"])
        parts = []
        if resp or req:
            parts.append(f"LLM 调用 {req} 次成功 {len(resp)} 次")
            if toks:
                parts.append(f"completion_tokens 累计 {sum(toks)}")
        if trunc:
            parts.append(f"截断 {trunc} 次")
        if err:
            parts.append(f"错误 {err} 次")
        return "；".join(parts) if parts else "无 LLM 调用"

    def _turn_end(turn: list[dict]) -> str:
        """该回合收尾判定：done 正常 / 落 gate 等确认 / abort / 异常未收尾。"""
        has_done = any(e.get("kind") == "done" for e in turn)
        gates = [e for e in turn if e.get("kind") == "pipeline_progress" and e.get("gate")]
        last_gate = gates[-1].get("gate") if gates else None
        if has_done:
            return "正常完成（回合内 done 事件已发）"
        if last_gate:
            return f"未收尾：最后停在 gate={last_gate}"
        aborted = any(e.get("kind") == "abort" for e in turn)
        if aborted:
            return "中断（abort）"
        return "未检测到 done/abort/gate——需人工关注"

    kinds: dict[str, int] = {}
    for ev in events:
        k = ev.get("kind") or ""
        kinds[k] = kinds.get(k, 0) + 1
    lines.append(f"链路事件总量 {len(events)}；回合数 {len(turns)}（=用户消息条数，start 事件每条消息发一次属正常）")
    lines.append(f"类型分布 {_json.dumps(kinds, ensure_ascii=False)}")
    if pre:
        lines.append(f"前置段（首条 start 之前，{len(pre)} 事件）：")
        for e in pre:
            k = e.get("kind")
            detail = (e.get("error") or e.get("content") or e.get("message")
                      or str(e.get("partial_content") or "")[:80])
            lines.append(f"  {k}: {detail}" if detail else f"  {k}")
    for i, turn in enumerate(turns, 1):
        content = next((e.get("content") or "" for e in turn if e.get("kind") == "start"), "")
        head = str(content)[:60]
        lines.append(f"回合 {i}：用户消息「{head or '（无 start 事件）'}」")
        lines.append(f"  收尾: {_turn_end(turn)}")
        lines.append(f"  {_llm_stats(turn)}")
        for e in turn:
            k = e.get("kind")
            if k in ("error", "llm_error", "llm_truncated"):
                detail = (e.get("error") or e.get("content") or e.get("message")
                          or str(e.get("partial_content") or "")[:80])
                lines.append(f"  ⚠ {k}: {detail}" if detail else f"  ⚠ {k}")
            elif k == "shape_switch_confirm":
                d = e.get("decision") or {}
                lines.append(f"  ⚠ shape_switch_confirm: {d.get('rule')} "
                             f"{d.get('from_shape')}→{d.get('to_shape')} need_confirm={d.get('need_confirm')}")

    fails: list[str] = []
    for ev in events:
        k = ev.get("kind") or ""
        if k in ("subtask_timeout", "subtask_error", "llm_truncated", "llm_error", "error", "abort"):
            detail = (ev.get("reason") or ev.get("error") or ev.get("message")
                      or str(ev.get("partial_content") or "")[:80])
            fails.append(f"{k}:{detail}" if detail else k)
    if fails:
        lines.append("异常/失败事件（全会话）：\n- " + "\n- ".join(fails[:10]))
    if kinds.get("done", 0) == 0:
        lines.append("检测：本会话没有任何 done（回合完成）事件——最后回合可能未正常收尾")
    if kinds.get("plan_confirm_request", 0) > 1:
        lines.append(f"检测：plan_confirm_request 出现 {kinds.get('plan_confirm_request')} 次——可能存在重复确认卡")
    
    
    if _msg_rows:
        longest = max(len(str(r[0])) for r in _msg_rows)
        lines.append(f"检测：assistant 消息已完整落库 {len(_msg_rows)} 条（单条最长 {longest} 字符）——"
                     f"正文完整度以 messages 表为准（trace 中 llm_response 仅 200 字符摘要）")
    if not kinds.get("llm_truncated"):
        lines.append("检测：无 llm_truncated 事件——各回合 LLM 输出未发生截断")

    
    try:
        from backend.config import get_data_dir

        _db = _os.path.join(get_data_dir(), "chat.db")
        import sqlite3 as _sq

        _con = _sq.connect(_db)
        try:
            _row = _con.execute(
                "SELECT mode, gate, confirm_kind, turn_done, requirement_confirmed, plan_list "
                "FROM pipeline_state WHERE conv_id=?", (conv_id,)
            ).fetchone()
        finally:
            _con.close()
        if _row:
            mode, gate, ck, td, rc, plan_list = _row
            try:
                _n = len(_json.loads(plan_list or "[]"))
            except Exception:
                _n = -1
            lines.append(
                f"流程状态：mode={mode or '-'} gate={gate or '-'} confirm_kind={ck or '-'} "
                f"turn_done={td} requirement_confirmed={rc} plan_steps={_n}"
            )
            if gate == "wait_confirm":
                lines.append("检测：流程停在等待用户确认（gate=wait_confirm）——若对应回合有"
                             "shape_switch_confirm/plan_confirm_request 事件且无 done，属等确认的"
                             "正常状态；仅当界面无确认卡片才是确认事件未送达前端")
    except Exception:
        pass
    return "\n".join(lines)


def _estimate_tokens(text: str) -> int:
    """粗略 token 估算（中文 1.8 系数，宁高勿低，对齐 context._estimate_tokens 口径）。"""
    n = 0.0
    for ch in text:
        n += 1.8 if unicodedata.east_asian_width(ch) in ("W", "F") else 1.0
    return max(1, int(n))


def _clip_digest(text: str, limit: int = 6000) -> str:
    """链路摘要裁剪：超长时保留头尾（头含事件分布，尾含最近回合），防输入与成本膨胀。"""
    if len(text) <= limit:
        return text
    head = limit // 2
    tail = limit - head
    return f"{text[:head]}\n…〔链路摘要中部省略 {len(text) - limit} 字〕\n{text[-tail:]}"


def _estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float:
    """预估单次分析成本（元）：输入 + 输出，均按上限估（熔断用，宁高勿低）。"""
    from backend.llm.pricing import MODEL_PRICING

    p = MODEL_PRICING.get(model) or {}
    return (input_tokens / 1e6) * p.get("input", 0.0) + (output_tokens / 1e6) * p.get("output", 0.0)


def _main_model_credentials(cfg: dict):
    """主角色（main）的模型凭证——Q6 拍板：分析用主模型（复用 fsm.build_role_context 同款解析）。"""
    from backend.llm.providers import resolve_main_model_credentials

    return resolve_main_model_credentials(cfg)


def _parse_report(resp: str) -> dict | None:
    """解析 LLM 返回的 {summary, issues} JSON 对象（容错：截取 {..} 段，坏 JSON → None）。"""
    if not resp:
        return None
    text = resp.strip()
    try:
        data = json.loads(text)
    except Exception:
        s = text.find("{")
        e = text.rfind("}")
        if s < 0 or e <= s:
            return None
        try:
            data = json.loads(text[s : e + 1])
        except Exception:
            return None
    if not isinstance(data, dict):
        return None
    summary = str(data.get("summary") or "").strip()
    raw_issues = data.get("issues")
    issues = []
    if isinstance(raw_issues, list):
        for d in raw_issues:
            if isinstance(d, dict) and str(d.get("problem") or "").strip():
                issues.append({
                    "severity": str(d.get("severity") or "medium"),
                    "problem": str(d.get("problem") or "").strip(),
                    "evidence": str(d.get("evidence") or ""),
                    "suggestion": str(d.get("suggestion") or ""),
                })
    if not summary and not issues:
        return None
    return {"summary": summary, "issues": issues}


async def analyze_conversation(conv_id: str, memory, scene: str = "", data_dir: str | None = None) -> tuple[dict | None, str]:
    """手动触发：LLM 分析会话对话 → 返回 (报告 dict, 失败原因)。

    成功 → (report, "")；无内容/失败/熔断 → (None, 失败原因)（供 API 层拼用户可见 message，
    替代此前笼统的「分析失败或超出成本上限」）。v3.32：不再读 optimization.enabled
    开关（开关已移除），由 API 层在用户点击「系统优化」时调用；异常内部消化，
    logger.warning 留痕。
    """
    if memory is None or not conv_id:
        return None, "后端未完成初始化"
    try:
        msgs = memory.get_messages(conv_id) or []
        text = _build_analysis_input(msgs)
        if not text:
            return None, "会话还没有对话内容，请先进行对话"
        
        try:
            import asyncio as _asyncio

            digest = await _asyncio.to_thread(_build_trace_digest, conv_id)
            if digest:
                text = f"{text}\n\n【会话链路活动（程序级，非对话内容）】\n{_clip_digest(digest)}"
        except Exception:
            pass

        
        
        from backend.config import load_config

        cfg = load_config()
        model, api_key, base_url, api_format, provider_id = _main_model_credentials(cfg)
        max_tokens = ANALYZE_MAX_TOKENS
        cost_cap = COST_CAP

        
        est_cost = _estimate_cost(model, _estimate_tokens(text), max_tokens)
        if est_cost > cost_cap:
            logger.warning("evolution analyze skipped（成本熔断）: conv=%s est_cost=%.4f > cap=%.2f",
                           conv_id, est_cost, cost_cap)
            return None, f"分析预估成本 ¥{est_cost:.2f} 超出上限 ¥{cost_cap:.2f}，已跳过（可稍后重试）"

        from backend.llm.client import LLMManager

        llm = LLMManager()
        report = None
        fail_reason = ""
        budget = max_tokens
        for _attempt in range(2):
            resp = await llm.chat_completion(
                [
                    {"role": "system", "content": _ANALYZE_SYSTEM},
                    {"role": "user", "content": text},
                ],
                model=model,
                api_key=api_key,
                base_url=base_url,
                api_format=api_format,
                temperature=0.2,
                max_tokens=budget,
                reasoning_effort="high",
                provider_id=provider_id,
            )
            report = _parse_report(resp)
            if report:
                break
            if not resp or not resp.strip():
                fail_reason = "分析调用无返回内容（模型输出为空，思考型模型可能耗尽输出预算），请重试"
            else:
                fail_reason = "分析结果解析失败（模型输出格式异常或被截断），请重试"
            budget *= 2
        if not report:
            return None, fail_reason
        report["model"] = model
        report["conv_id"] = conv_id
        report["scene"] = scene or ""
        return report, ""
    except Exception as e:
        logger.warning("evolution analyze failed: conv=%s err=%s", conv_id, e)
        return None, f"分析调用失败：{e}"
