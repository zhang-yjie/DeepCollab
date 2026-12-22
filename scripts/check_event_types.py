# -*- coding: utf-8 -*-
"""C18 验收闭环（验收文档 §12 J3 / 附录 C18）：前后端事件类型同源校验。

背景：`docs/事件映射核对表.md` 记载 9 处事件协议漂移教训（前端 types.ts 与后端
事件分发曾漂移）。此前"同源"仅为纸面约定（P2-4 未闭环），本脚本将其机械化：

规则（防「后端新增事件前端未接」——漂移的主要方向）：
1. 后端 emit(websocket, {"type": "xxx", ...}) 的每个事件类型必须在 src/types.ts
   有同名 `type: 'xxx'` 定义（AST 精确提取，工具 schema 的 type 字段不误报）；
2. 允许豁免列表（_WHITELIST）：后端内部/调试事件，须附理由；
3. 反向不强制：types.ts 中定义的客户端→服务端消息类型（chat/stop 等）允许后端无 emit。

用法：python scripts/check_event_types.py   （退出码 0 = 通过；1 = 漂移）
接入：scripts/run_ci.ps1 + .github/workflows/ci.yml（与 vitest 同一步骤）。
"""

import ast
import os
import re
import sys


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TYPES_TS = os.path.join(ROOT, "src", "types.ts")
BACKEND_DIR = os.path.join(ROOT, "backend")
APP_TSX = os.path.join(ROOT, "src", "App.tsx")


_WHITELIST = set()  


_SUBSCRIBE_WHITELIST = {
    "start",             
    "tool_event",        
    "reasoning_end",     
}


_EXCLUDE_DIRS = {"__pycache__"}


def _frontend_types() -> set:
    """从 src/types.ts 提取事件类型字面量：`type: 'xxx'`。"""
    src = open(TYPES_TS, encoding="utf-8").read()
    return set(re.findall(r"type:\s*'([a-z_0-9]+)'", src))


def _backend_emit_types() -> set:
    """AST 精确提取 emit(...) 调用中 {"type": "xxx"} 字面量。"""
    found = set()
    for dirpath, dirnames, filenames in os.walk(BACKEND_DIR):
        dirnames[:] = [d for d in dirnames if d not in _EXCLUDE_DIRS]
        for fn in filenames:
            if not fn.endswith(".py"):
                continue
            path = os.path.join(dirpath, fn)
            try:
                tree = ast.parse(open(path, encoding="utf-8").read())
            except SyntaxError:
                continue
            for node in ast.walk(tree):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.id if isinstance(func, ast.Name) else (
                    func.attr if isinstance(func, ast.Attribute) else None)
                if name != "emit":
                    continue
                for arg in node.args:
                    if isinstance(arg, ast.Dict):
                        for k, v in zip(arg.keys, arg.values):
                            if (isinstance(k, ast.Constant) and k.value == "type"
                                    and isinstance(v, ast.Constant) and isinstance(v.value, str)):
                                found.add(v.value)
    return found


def _frontend_subscriptions() -> set:
    """从 src/App.tsx 提取 useWsEvent('xxx') 注册的事件类型。"""
    src = open(APP_TSX, encoding="utf-8").read()
    return set(re.findall(r"useWsEvent\(\s*'([a-z_0-9]+)'", src))


def main() -> int:
    front = _frontend_types()
    back = _backend_emit_types()
    subs = _frontend_subscriptions()
    missing = sorted((back - front) - _WHITELIST)
    unsubscribed = sorted((back - subs) - _WHITELIST - _SUBSCRIBE_WHITELIST)
    print(f"前端 types.ts 定义事件类型: {len(front)}")
    print(f"后端 emit 事件类型: {len(back)}")
    print(f"前端 App.tsx 订阅事件类型: {len(subs)}")
    if missing:
        print("\n[FAIL] 以下后端 emit 的事件类型在前端 types.ts 无定义（协议漂移）：")
        for t in missing:
            print(f"  - {t}")
        print("修复：在 src/types.ts 补定义，或在 _WHITELIST 登记（须附理由）。")
        return 1
    if unsubscribed:
        print("\n[WARN] 以下后端 emit 的事件类型 App.tsx 未注册 useWsEvent（前端可能漏接）：")
        for t in unsubscribed:
            print(f"  - {t}")
        print("修复：在 App.tsx 注册订阅，或在 _SUBSCRIBE_WHITELIST 登记（须附理由）。")
    print("[OK] 前后端事件类型同源（后端 emit 集合 ⊆ 前端 types 集合，无漂移）".encode("utf-8", "replace").decode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
