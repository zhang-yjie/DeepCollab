/**
 * 工具调用 XML 泄漏净化的前端最终防线（v3.73）。
 *
 * 后端主会话已有多层兜底（role_runner 重试 + 提取 + 净化），但子会话输出、
 * 历史消息等路径仍可能把 <tool_calls>/<~DSML~invoke>/<invoke name="...">/
 * <function=...> 等
 * 未执行工具调用文本原样展示给用户。本函数在渲染层做同口径兜底：从正文中
 * 第一个泄漏标签处截断，保留标签之前的正文。
 *
 * 口径与 backend/orchestration/role_runner.py 的 _is_unexecuted_toolcall_xml /
 * _leak_tag_start 保持一致（含全角尖括号 U+FF1C/U+FF1E、全角竖线 U+FF5C 污染
 * 变体、invoke/parameter 前缀缺失的模糊形态、Qwen 风格 <function=> 方言）。
 */

// 与 role_runner.py 正则同口径：
// _TOOLCALL_TAG_RE / _DSML_TAG_RE / _TOOLCALL_BARE_RE / _TOOLCALL_FUZZY_RE /
// _EQ_FUNC_PARAM_RE
const TOOLCALL_TAG_RE = /<[to][^>\n]{0,12}alls?>/i
const DSML_TAG_RE = /<[~\-_]{0,8}dsml[~\-_]{0,8}\s{0,16}(tool_calls|invoke)\b/i
const BARE_RE = /<invoke\s+name="\w+"\s*>|<parameter\s+name="\w+"\s+string="(?:true|false)"/i
const INVOKE_FUZZY = '(?:invoke|nvoke|voke|oke)'
const PARAM_FUZZY = '(?:parameter|arameter|rameter|ameter|meter)'
const FUZZY_RE = new RegExp(`<${INVOKE_FUZZY}\\s+name="\\w+"|<${PARAM_FUZZY}\\s+name="\\w+"\\s+string="(?:true|false)"`, 'i')
// v3.88: Qwen 风格方言（<tool_call>/<function=NAME>/<parameter=KEY>value</parameter>），
// 兼容双尖括号 <<parameter= 污染形态。
const EQ_FUNC_PARAM_RE = /<{1,2}(?:function|parameter)\s*=\s*"?[\w.-]+"?\s*>/i

function normalizeWindow(s: string): string {
  return s.replace(/\uff5c/g, '').replace(/\uff1c/g, '<').replace(/\uff1e/g, '>')
}

/** 返回第一个泄漏标签的起始下标；无泄漏返回 -1。 */
export function findToolLeakStart(text: string): number {
  if (!text) return -1
  const window = 64
  for (let i = 0; i < text.length; i++) {
    const ch = text[i]
    if (ch !== '<' && ch !== '\uff1c') continue
    const sub = normalizeWindow(text.slice(i, i + window))
    if (
      TOOLCALL_TAG_RE.test(sub) ||
      DSML_TAG_RE.test(sub) ||
      BARE_RE.test(sub) ||
      FUZZY_RE.test(sub) ||
      EQ_FUNC_PARAM_RE.test(sub)
    ) {
      return i
    }
  }
  return -1
}

/** 净化正文：命中泄漏标签则截断（保留标签前正文），未命中原样返回。 */
export function sanitizeToolLeak(text: string): string {
  if (!text) return text
  const start = findToolLeakStart(text)
  if (start < 0) return text
  return text.slice(0, start).replace(/\s+$/, '')
}
