"""为 fixtures/nav/typescript/* 生成 golden 标注（人工逐文件核对行号后硬编码）。

golden 规则（docs/file-navigation-design.md §8）：命名函数（含 async）、类方法、
类、interface、enum；不含匿名函数、lambda、变量、import、type alias、属性声明。
"""

import json
import os


GOLDEN = {
    "f01_lib_dur.ts": [("fmtDur", "function", 3)],
    "f02_main.tsx": [],
    "f03_components_TestResultRow.tsx": [("TestResultRow", "function", 4)],
    "f04_hooks_useWs.ts": [("UseWsResult", "interface", 11), ("useWs", "function", 17)],
    "f05_hooks_useWsEvent.ts": [("useWsEvent", "function", 8)],
    "f06_api.ts": [("apiFetch", "function", 11)],
    "f07_components_RoleBadge.tsx": [("RoleBadge", "function", 6)],
    "f08_electron.d.ts": [("ElectronAPI", "interface", 3), ("Window", "interface", 17)],
    "f09_components_ReviewCard.tsx": [("ReviewCard", "function", 4)],
    "f10_components_MessageGroup.tsx": [("Props", "interface", 8), ("MessageGroup", "function", 17)],
    "f11_lib_groupMessages.ts": [("MessageGroup", "interface", 7), ("groupMessages", "function", 21),
                                 ("flush", "function", 26)],
    "f12_store_tests.ts": [
        ("TestRow", "interface", 7), ("TestsState", "interface", 14),
        ("testResultToStore", "function", 20), ("useTests", "function", 47),
    ],
    "f13_components_PermissionModal.tsx": [("PermissionModal", "function", 5)],
    "f14___tests___role-models.test.ts": [],
    "f15_components_ErrorBoundary.tsx": [
        ("Props", "interface", 5), ("State", "interface", 8),
        ("ErrorBoundary", "class", 12), ("getDerivedStateFromError", "method", 15),
        ("componentDidCatch", "method", 19), ("render", "method", 23),
    ],
    "f16_store_createStore.ts": [
        ("Store", "interface", 12), ("createStore", "function", 18),
        ("get", "function", 22), ("set", "function", 24),
        ("subscribe", "function", 30), ("useStore", "function", 40),
    ],
    "f17___tests___event-subscription.test.ts": [
        ("extractCases", "function", 11), ("extractSubscriptions", "function", 20),
    ],
    "f18___tests___conversation-title-store.test.ts": [("mkConv", "function", 6)],
    "f19_components_MessageHeader.tsx": [("formatTime", "function", 12), ("MessageHeader", "function", 24)],
    "f20_store_cost.ts": [
        ("CostState", "interface", 4), ("useCost", "function", 28),
        ("startTurnBudgetBase", "function", 33), ("resetTurnBudgetBase", "function", 42),
        ("costEventToStore", "function", 47), ("applyBudgetSet", "function", 57),
    ],
}


def main() -> None:
    here = os.path.dirname(os.path.abspath(__file__))
    src_dir = os.path.join(here, "typescript")
    total = 0
    for name, symbols in sorted(GOLDEN.items()):
        path = os.path.join(src_dir, name)
        if not os.path.exists(path):
            print(f"[missing] {name}")
            continue
        items = [{"name": n, "kind": k, "start_line": s} for n, k, s in symbols]
        golden = {"file": name, "language": "typescript",
                  "symbols": sorted(items, key=lambda x: x["start_line"])}
        with open(path + ".golden.json", "w", encoding="utf-8") as f:
            json.dump(golden, f, ensure_ascii=False, indent=2)
        total += len(items)
        print(f"{name}: {len(items)} symbols")
    print(f"total {total}")


if __name__ == "__main__":
    main()
