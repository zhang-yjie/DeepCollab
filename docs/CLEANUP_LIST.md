# 开源前清理清单

扫描时间：2026-12-11。扫描范围：仓库根目录 + 已被 git 追踪的调试目录。

## 结论

| 项 | 数量 | 占用 |
| --- | --- | --- |
| 根目录保留 | 9 | - |
| 根目录移到 scripts/ | 3 | - |
| 根目录移到 docs/ | 1 | - |
| 根目录删除 | 236 | 11.0 MB |
| `.tmp/` 整个删除 | 30 | 2765.5 MB |
| `_repro/` 整个删除 | 5 | 240.5 MB |
| `.tmp_probe/` 整个删除 | 7 | 0.8 MB |
| `.reasonix/` 整个删除 | 182 | 0.1 MB |
| backend/src 下测试输出 | 3 | <1 MB |

删除文件合计 **463 个，工作区释放约 3.0 GB**。

注意：`.git` 目录本身 115.6 MB，删掉工作区文件不会让它缩小——历史提交里的对象仍然存在，
必须按第八节重写历史才能真正清掉。

---

## 一、保留（根目录 9 个）

- `.gitignore`
- `AGENTS.md`
- `index.html`
- `package-lock.json`
- `package.json`
- `pytest.ini`
- `tsconfig.json`
- `vite.config.ts`
- `vitest.config.ts`

## 二、移动（4 个，不删除）

移到 `scripts/`：

- `analyze_failures.ps1`
- `run_backend_tests.ps1`
- `start_deep_collab.bat`

移到 `docs/`：

- `collab_flow.svg`

---

## 三、删除：含真实业务数据（P0，68 个，3.8 MB）

这批文件一旦推到公开仓库，等于公开客户数据和真实对话记录。

| 文件 | 大小 | 内容 |
| --- | --- | --- |
| `_replay.json` | 2478.5 KB | WebSocket 事件全量回放，含模型思考原文、会话/分段 id |
| `_scan_prod4.txt` | 347.1 KB | 生产日志扫描，含 401 等故障细节 |
| `_extract3.txt` | 249.8 KB | 生产日志提取 |
| `_extract2.txt` | 217.3 KB | 生产库提取，含会话标题与 UUID |
| `_g_conv.txt` | 216.2 KB | 生产日志，含真实 API 端点与 token 用量 |
| `5400` | 66.7 KB | messages 表 SELECT 结果，含 conversation id 与时间戳 |
| `_scan_l2.txt` | 59.1 KB | 生产日志按小时统计 |
| `_q3.txt` | 46.9 KB | 生产日志摘录，含真实 conv id |
| `_dbg_hist_out.txt` | 38.0 KB | messages 表导出，含客户项目名与内部类名 |
| `_extract.txt` | 27.7 KB | 生产库提取，含会话标题与 UUID |
| `_q4.txt` | 27.7 KB | 生产日志/库查询输出 |
| `_scan_dev.txt` | 12.9 KB | 开发库日志扫描 |
| `_q7.txt` | 11.6 KB | 生产日志摘录，含真实 conv id 与工具调用 |
| `_opt_conv_dump.txt` | 10.5 KB | 会话内容导出 |
| `_dbg_hist5_out.txt` | 9.5 KB | messages 表导出 |
| `_q5.txt` | 9.4 KB | 生产日志/库查询输出 |
| `_dbg_hist2_out.txt` | 7.7 KB | messages 表导出，含 32 个 UUID |
| `_scan_dev3.txt` | 4.7 KB | 开发库日志扫描 |
| `_q1.txt` | 4.4 KB | 会话标题与 UUID 列表 |
| `_q_active_role.txt` | 3.5 KB | 库表结构 + 会话 UUID |
| `_dbg_hist4_out.txt` | 2.5 KB | messages 表导出 |
| `_db_probe_out3.txt` | 2.3 KB | 库表结构与行数 |
| `_dbg_hist2.py` | 1.7 KB | 库里 messages 表的调试脚本 |
| `_q_role_probe.py` | 1.7 KB | 角色状态查询脚本 |
| `_dbg_hist.py` | 1.5 KB | 库里 messages 表的调试脚本 |
| `_scan_dev_data.py` | 1.4 KB | 开发数据扫描脚本 |
| `_q_inst2.py` | 1.3 KB | 实例查询脚本 |
| `_dbg_hist4.py` | 1.2 KB | 库里 messages 表的调试脚本 |
| `_q_conv_msgs.py` | 1.1 KB | 会话消息查询脚本 |
| `_q2.py` | 1.1 KB | 硬编码生产库路径 D:\soft\deepCollab\...\data\chat.db |
| `_q8.py` | 1.1 KB | 直连生产库查询脚本 |
| `_dump_opt_conv.py` | 1.0 KB | 会话导出脚本 |
| `_q1.py` | 1.0 KB | 直连生产库查询脚本 |
| `_query_reasoning.py` | 1.0 KB | 思考内容查询脚本 |
| `_dbg_hist5.py` | 0.9 KB | 库里 messages 表的调试脚本 |
| `_db_probe_out.txt` | 0.9 KB | 库表结构 |
| `_q3.py` | 0.9 KB | 直连生产库查询脚本 |
| `_q6.py` | 0.9 KB | 直连生产库查询脚本 |
| `_dbq4.py` | 0.8 KB | 库查询脚本 |
| `_find_opt_conv.py` | 0.8 KB | 会话查找脚本 |
| `_dbq5.py` | 0.8 KB | 库查询脚本 |
| `_dbg_hist3.py` | 0.7 KB | 库里 messages 表的调试脚本 |
| `_dbq8.py` | 0.7 KB | 库查询脚本 |
| `_scan_prod_msgs.py` | 0.7 KB | 生产消息扫描脚本 |
| `_scan_prod4.py` | 0.7 KB | 生产日志扫描脚本 |
| `_q4.py` | 0.7 KB | 直连生产库查询脚本 |
| `_scan_prod5.py` | 0.7 KB | 生产日志扫描脚本 |
| `_scan_prod5.txt` | 0.7 KB | 生产日志扫描输出 |
| `_scan_prod_src.py` | 0.6 KB | 生产源码扫描脚本 |
| `_dbq2.py` | 0.6 KB | 库查询脚本 |
| `_db_probe_out2.txt` | 0.6 KB | 库表结构 |
| `_scan_l2.py` | 0.6 KB | 日志扫描脚本 |
| `_q_convtitle.py` | 0.6 KB | 会话标题查询脚本 |
| `_dbq7.py` | 0.5 KB | 库查询脚本 |
| `_q5.py` | 0.5 KB | 直连生产库查询脚本 |
| `_dbq3.py` | 0.5 KB | 库查询脚本 |
| `_q7.py` | 0.5 KB | 直连生产库查询脚本 |
| `_q_conv_msgs2.py` | 0.5 KB | 会话消息查询脚本 |
| `_scan_prod3.py` | 0.4 KB | 生产日志扫描脚本 |
| `_scan_prod2.py` | 0.4 KB | 生产日志扫描脚本 |
| `_dbq6.py` | 0.4 KB | 库查询脚本 |
| `_scan_dev2.py` | 0.4 KB | 开发库扫描脚本 |
| `_dbq9.py` | 0.4 KB | 库查询脚本 |
| `_dbq.py` | 0.3 KB | 库查询脚本 |
| `$($sw.ElapsedMilliseconds)ms` | 0.2 KB | curl 输出误重定向，含真实 conversation id |
| `_dbg_convs.json` | 0.1 KB | 会话列表导出 |
| `_dbg_projs.json` | 0.1 KB | 项目列表导出 |
| `_reasoning_query.txt` | 0.0 KB | 思考内容查询输出 |

## 四、删除：临时探针脚本与输出（根目录 168 个，7.2 MB）

- `_seg1445.txt` 1146.7 KB
- `_seg1450.txt` 1146.2 KB
- `_seg1445b.txt` 907.8 KB
- `_seg1450b.txt` 906.5 KB
- `_seg1448c_head.txt` 805.2 KB
- `_seg1448c.txt` 805.2 KB
- `_seg1448.txt` 783.8 KB
- `_seg1448k.txt` 151.1 KB
- `_scan_win4.txt` 67.9 KB
- `_log_scan.txt` 41.2 KB
- `_g_win.txt` 40.1 KB
- `_g_b3.txt` 39.5 KB
- `_risk_probe_trace2.txt` 37.4 KB
- `_accept_vitest_exp.txt` 34.1 KB
- `_ws_vitest.txt` 33.4 KB
- `_degen_vitest.txt` 33.3 KB
- `_g_484.txt` 25.2 KB
- `_accept_vitest.txt` 21.7 KB
- `_reverify_vitest.txt` 18.6 KB
- `_vt_newer3_raw.txt` 16.7 KB
- `_accept_exp.txt` 13.4 KB
- `_vt_clean.txt` 11.4 KB
- `_scan_win3.txt` 11.3 KB
- `_opt_deep2_out.txt` 10.8 KB
- `_opt_inst_out2.txt` 9.1 KB
- `_opt_inst_out.txt` 8.8 KB
- `_ws_regress.txt` 8.0 KB
- `_ws_regress2.txt` 8.0 KB
- `_prodcmp.txt` 7.1 KB
- `.tmp_test_experience.py` 6.9 KB
- `_accept_pytest.txt` 6.8 KB
- `_d_skillturn.txt` 6.8 KB
- `_cache_probe3.py` 6.6 KB
- `_turnin_probe.py` 6.3 KB
- `_risk_probe_trace3.txt` 6.2 KB
- `tsconfig.tsbuildinfo` 5.8 KB
- `_tmp_messages_hack_backup.patch` 5.2 KB
- `_risk_probe_turnin.py` 5.0 KB
- `_risk_probe_states.py` 4.8 KB
- `_probe3.txt` 4.8 KB
- `_opt_deep.py` 4.7 KB
- `_degen_all.txt` 4.5 KB
- `_ui_probe1.txt` 4.3 KB
- `_ui_probe2.txt` 4.2 KB
- `_tmp_inspect_m2.py` 4.0 KB
- `_scan_win2.txt` 4.0 KB
- `_degen_base.txt` 3.9 KB
- `_ui_probe3.txt` 3.9 KB
- `.tmp_test_reshape.py` 3.9 KB
- `_tmp_inspect_m.py` 3.7 KB
- `_degen_mine.txt` 3.6 KB
- `_risk_probe_db.txt` 3.5 KB
- `_degen_calibrate.py` 3.4 KB
- `_degen_regress.txt` 3.4 KB
- `_degen_calibrate2.py` 3.3 KB
- `_opt_deep2.py` 3.2 KB
- `tmp_dirty_inventory.py` 2.9 KB
- `_risk_probe_trace.txt` 2.7 KB
- `_degen_verify_tmp.py` 2.6 KB
- `.tmp_test_inject.py` 2.5 KB
- `_tmp_inspect_m3.py` 2.4 KB
- `_ws_tail.txt` 2.4 KB
- `_repro_analyze_empty.py` 2.3 KB
- `_ws_one.txt` 2.3 KB
- `_ws_one_tail.txt` 2.3 KB
- `_cache_probe5.py` 2.3 KB
- `_risk_probe_semtools.py` 2.2 KB
- `tmp_q_inspect.py` 2.1 KB
- `_tmp_inspect_m4.py` 2.0 KB
- `_scan_stats.py` 1.8 KB
- `tmp_db_cleanup.py` 1.8 KB
- `_risk_probe_trace2.py` 1.8 KB
- `_opt_inst.py` 1.8 KB
- `_risk_probe_trace3.py` 1.7 KB
- `_cache_probe3_out.json` 1.7 KB
- `_bug_probe.txt` 1.7 KB
- `_opt_flow_state.py` 1.6 KB
- `_timeline.py` 1.5 KB
- `_risk_probe_semtools.txt` 1.5 KB
- `_timeline.txt` 1.5 KB
- `_risk_probe_trace.py` 1.5 KB
- `_turnin_state_probe.py` 1.5 KB
- `_check_skill_flow_tmp.py` 1.4 KB
- `_verify_fix.txt` 1.4 KB
- `_risk_probe_db.py` 1.4 KB
- `_turnin_prod_cmp.py` 1.4 KB
- `.tmp_probe_exp_skill.py` 1.4 KB
- `_scan_win4.py` 1.3 KB
- `_ui_probe1.py` 1.3 KB
- `.tmp_probe_sm_turn.py` 1.2 KB
- `_turn_gap_probe.py` 1.2 KB
- `_replay_scan.py` 1.2 KB
- `.tmp_probe_builtin_disabled.py` 1.2 KB
- `_turnin_kinds.py` 1.2 KB
- `_dbg_api.py` 1.1 KB
- `_scan_win4_a.txt` 1.1 KB
- `_cfg_probe.txt` 1.0 KB
- `_dbg_extract.txt` 1.0 KB
- `.smoke_fts_test.py` 0.9 KB
- `_ui_probe2.py` 0.9 KB
- `_bug_probe.py` 0.9 KB
- `.tmp_check_exp_switch.py` 0.9 KB
- `.tmp_probe_exp_inject.py` 0.9 KB
- `_scan_win2.py` 0.8 KB
- `_scan_pure_thinking.py` 0.8 KB
- `_dbg_cmp.py` 0.8 KB
- `_verify_fix.py` 0.8 KB
- `_scan_window.py` 0.8 KB
- `_log_scan.py` 0.7 KB
- `_extract.py` 0.7 KB
- `_ctx_check.py` 0.7 KB
- `_scan_log.py` 0.7 KB
- `_turn_dur_probe.py` 0.7 KB
- `_scan_win5.txt` 0.7 KB
- `_flow_probe.py` 0.7 KB
- `_scan_bl_93.py` 0.7 KB
- `_scan_convbyhour.py` 0.7 KB
- `_risk_probe_turnin.txt` 0.7 KB
- `_scan_trace_gap.py` 0.7 KB
- `_scan_win3.py` 0.7 KB
- `_step4_out.txt` 0.6 KB
- `_scan_win5.py` 0.6 KB
- `_lock_fifo_probe.py` 0.6 KB
- `_probe2.txt` 0.6 KB
- `_cache_probe5_out.json` 0.5 KB
- `_snapshot.py` 0.5 KB
- `_ui_probe3.py` 0.5 KB
- `.tmp_replace_hooks.py` 0.5 KB
- `_ctx_check.txt` 0.5 KB
- `_extract2.py` 0.5 KB
- `_extract3.py` 0.5 KB
- `_dbg_extract.py` 0.5 KB
- `_probe2.py` 0.5 KB
- `vitest-out.txt` 0.5 KB
- `_risk_probe_states.txt` 0.5 KB
- `_scan_win.py` 0.5 KB
- `_log_tail.py` 0.5 KB
- `_probe3.py` 0.4 KB
- `_ws_tail2.txt` 0.4 KB
- `_wsconn2.py` 0.4 KB
- `_wsconn.py` 0.4 KB
- `_scan_dev3.py` 0.4 KB
- `tmp_db_inspect.py` 0.4 KB
- `_scan_dev.py` 0.3 KB
- `_reverify_pytest.txt` 0.3 KB
- `_wsconn2.txt` 0.3 KB
- `_schtasks_job.bat` 0.2 KB
- `_opt_inst_err.txt` 0.2 KB
- `_pybg.bat` 0.2 KB
- `_ws_vt_tail.txt` 0.1 KB
- `_degen_pytest.txt` 0.1 KB
- `_scan_convbyhour.txt` 0.1 KB
- `_scan_bl_93.txt` 0.1 KB
- `_scan_err.txt` 0.0 KB
- `'2026-10-20T07` 0.0 KB
- `_accept_tsc.txt` 0.0 KB
- `_accept_tsc_exp.txt` 0.0 KB
- `_combined.txt` 0.0 KB
- `_degen_tsc.txt` 0.0 KB
- `_extract2_1440.txt` 0.0 KB
- `_extract_err.txt` 0.0 KB
- `_ps_py_test.txt` 0.0 KB
- `_scan_dev2.txt` 0.0 KB
- `_scan_out.txt` 0.0 KB
- `_scan_prod2.txt` 0.0 KB
- `_scan_prod3.txt` 0.0 KB
- `_wsconn.txt` 0.0 KB
- `tsc-out.txt` 0.0 KB

---

## 五、删除：调试目录（整目录，224 个文件，3006.9 MB）

### `.tmp/`（30 个，2765.5 MB）

里面是 11 份数据库副本，全是 chat.db。

- `.tmp/A_or_style/chat.db` 246220.0 KB
- `.tmp/B_index_only/chat.db` 246220.0 KB
- `.tmp/_cache_probe.txt` 2547.5 KB
- `.tmp/_cache_stats.txt` 14.9 KB
- `.tmp/_dump_bodies.py` 0.4 KB
- `.tmp/_leak_scan.mjs` 0.8 KB
- `.tmp/_ui_probe.py` 0.7 KB
- `.tmp/_ui_probe2.py` 1.6 KB
- `.tmp/_ui_probe3.py` 0.9 KB
- `.tmp/bodies.json` 2069.2 KB
- `.tmp/facts_dump.txt` 0.3 KB
- `.tmp/leak.mjs` 1.3 KB
- `.tmp/msgwin.py` 0.8 KB
- `.tmp/probe/chat.db` 246220.0 KB
- `.tmp/probe_a/chat.db` 246220.0 KB
- `.tmp/probe_b/chat.db` 246220.0 KB
- `.tmp/probe_facts.py` 0.5 KB
- `.tmp/probe_real/chat.db` 246220.0 KB
- `.tmp/probe_steps/chat.db` 246220.0 KB
- `.tmp/prod_copy/chat.db` 347932.0 KB
- `.tmp/prod_facts.txt` 12.3 KB
- `.tmp/prod_stats.txt` 0.3 KB
- `.tmp/scan_kw.py` 0.8 KB
- `.tmp/test_project_soft_delete.py` 4.6 KB
- `.tmp/turn_detail.py` 0.8 KB
- `.tmp/uidbg/chat.db` 263272.0 KB
- `.tmp/verify_after/chat.db` 246220.0 KB
- `.tmp/verify_before/chat.db` 246220.0 KB
- `.tmp/verify_before/chat.db-shm` 32.0 KB
- `.tmp/verify_before/chat.db-wal` 0.0 KB

### `_repro/`（5 个，240.5 MB）

`_repro/db/config.json` 已核对：所有 api_key 字段为空，没有密钥泄露。数据库本身是生产库副本。

- `_repro/db/chat.db` 246220.0 KB
- `_repro/db/config.json` 11.0 KB
- `_repro/db/config.json.bak` 11.0 KB
- `_repro/start_repro.bat` 0.3 KB
- `_repro/ws_send.py` 1.5 KB

### `.tmp_probe/`（7 个，0.8 MB）

- `.tmp_probe/fetch_samples.py` 1.5 KB
- `.tmp_probe/list_around.py` 0.4 KB
- `.tmp_probe/probe_db.py` 0.4 KB
- `.tmp_probe/sample_bad.txt` 21.5 KB
- `.tmp_probe/sample_body.json` 236.2 KB
- `.tmp_probe/sample_good.json` 542.7 KB
- `.tmp_probe/scan_subtask.py` 1.1 KB

### `.reasonix/`（182 个，0.1 MB）

AI 工具的会话元数据：61 个 json、60 个 jsonl、58 个 lock、2 张剪贴板截图。
.gitignore 里已有 `.reasonix/` 规则，但这些文件在规则生效前就入库了，所以仍被追踪。

### 源码目录里的测试输出（3 个）

- `backend/_pytest_out.txt`
- `backend/pytest_out.txt`
- `src/vitest_out.txt`

---

## 六、本地构建产物（不在 git 里，磁盘上可清）

| 目录 | 占用 |
| --- | --- |
| `node_modules/` | 392.8 MB |
| `scripts/.portable/` | 约 23 MB |
| `logs/` | 7.9 MB |
| `.trash/` | 4.7 MB |
| `checkpoints/` | 2.0 MB |
| `dist/` | 0.6 MB |
| `.pytest_cache/` | 0.4 MB |

这些已在 `.gitignore` 里，不影响仓库内容，只是本地磁盘占用。开源时不需要打包进去。

`.trash/` 是 `safe_delete.py` 的备份目录，等全部清理确认无误、不再需要回滚时再清空。

## 七、`.gitignore` 需要补的规则

现在只挡了 `/_probe_*` 和 `/_tmp_*`，挡不住实际大量存在的 `_accept_*`、`_dbq*`、`_scan_*`、`_seg*`、`_extract*`、`_q*`。建议改成：

```
/_*
/tmp_*
/.tmp*/
/_repro/
*.log
*_out.txt
tsconfig.tsbuildinfo
```

同时把文件本身从 GBK 转成 UTF-8，否则里面的中文注释打开是乱码。

## 八、执行前必须决定：git 历史怎么处理

上面 236 个文件里，全部都在 git 历史中。`git rm` 只能让它们从最新提交消失，历史提交里仍然能翻到，包括那 11 份数据库副本和客户数据。

- **方案 A（推荐）**：新建干净仓库，只把保留的文件带过去，做一次全新的首次提交。
  历史当前清一色是「ok」这类提交信息，本身没多少价值，丢掉不心疼。
- **方案 B**：保留历史，用 `git filter-repo` 重写全部提交。操作复杂，效果一样但容易出错。

## 九、执行方式

按项目规则，删除走 `python scripts/safe_delete.py`，自动备份到 `.trash/` 可恢复。

```
python scripts/safe_delete.py <文件> [<文件> ...]
```

建议顺序：先删第三节 P0 文件，再删第四、五节，最后改 `.gitignore`。
