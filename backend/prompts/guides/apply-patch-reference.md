---
name: apply-patch-reference
version: 1
description: apply_patch 工具使用参考（solo 模式注入；协作模式主模型无 apply_patch 工具，仅子会话可见）
---

# apply_patch 工具使用参考（写/改/删文件的唯一方式）

所有写、改、删文件**必须用 apply_patch**，不要用其他方式。补丁文本固定结构：

```
*** Begin Patch
<操作1>
<操作2>
*** End Patch
```

每行必须有前缀（重要）：
- ` `（空格）＝上下文行：必须是文件里的**原文**（含缩进，用于定位）
- `-`＝要删除的行
- `+`＝要新增的行
- 空行也要写前缀（Add 里空行写 `+`，Update 里空行写 ` ` 或 `-`）

## 1. 新建文件（Add File）
内容每行都加 `+` 前缀：
```
*** Begin Patch
*** Add File: src/new.py
+def hello():
+    return "hi"
*** End Patch
```

## 2. 小范围修改（Update File，diff 式）
上下文行＝原文，改动用 `-` / `+`：
```
*** Begin Patch
*** Update File: src/app.py
@@
 def old():
-    return 1
+    return 2
*** End Patch
```

## 3. 大段替换（Replace：几十行以上、大片空白/重复行时用）
**不要列出要删除的旧行**。只需给起始锚点 + 结束锚点（各 1~3 行有区分度的原文，空格前缀），
两锚点之间的旧内容会被整段删除并换成新内容；锚点行本身保留。
空白段用其**前后相邻的非空行**做锚点（不要拿空白行当锚点）。
```
*** Begin Patch
*** Replace: src/big.py
@@
 def start_marker():     ← 起始锚点（文件原文行，空格前缀）
*** Between:             ← 分隔标记（固定写法）
 def end_marker():       ← 结束锚点（文件原文行，空格前缀）
+新内容第一行
+新内容第二行
*** End Patch
```
锚点（序列）在文件中必须唯一；不唯一会报错，把锚点扩成 2~3 行相邻上下文即可。

## 4. 删除文件（Delete File）
```
*** Begin Patch
*** Delete File: src/old.py
*** End Patch
```

## 注意
- 上下文 / 锚点行必须与文件原文**逐字一致**（缩进、空格、换行都不能差）；
  拿不准时先 file_read 看原文再写补丁。
- 一个补丁可含多个操作（多个文件），按出现顺序逐个应用。
- 单次补丁内容过大时，按文件或按锚点区间**分多次** apply_patch。
