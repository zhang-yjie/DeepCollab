"""迭代 20 · 系统优化（详细设计 11：Agent 进化 L1 落地）+ 迭代 21（详细设计 16：后端源码进化 L2）。

模块职责：
- issues.py    问题清单读写 + 状态流转 + issue_type 分类（prompt/code）
- analyze.py   会话收尾后台 LLM 问题分析（开关控制 + 预算熔断 + Prompt/Code 分流）
- whitelist.py prompts 写白名单校验（L1 落盘受限）
- code_whitelist.py  代码白名单配置 + 校验（L2 后端源码白名单）
- version_backup.py  git tag 已知良好版本标记 + 回滚 + 5 版本管理（L2）
- code_evolve.py     核心进化管线：校验→备份→应用diff→金标集→增量测试（L2）
- test_generator.py  LLM 增量测试生成 + 有效性校验（L2）

设计依据：docs/详细设计/11-未实施-系统优化（会话问题分析与优化会话）.md、
docs/详细设计/16-未实施-后端源码自我进化（代码修改-测试-部署-重启）.md、
docs/研究/agent-evolution/（Q1~Q6 拍板，2026-08-09/11 方案演进）。
"""
