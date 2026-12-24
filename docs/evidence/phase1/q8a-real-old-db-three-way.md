# P3.3 Q8-A 真实旧库三向验证证据

- 执行时间：2026-12-24T21:38:13
- 源库：`C:\AI\Anylo\output\project.sqlite`（35,422,208 字节，SHA-256 `dc4534eba4c871425e6c8ce13d8dce9158b02d82db4c20651a7c2ddf3346015d`，只读）
- 临时副本：`C:\Users\吴一帆\AppData\Local\Temp\p33_q8a_real_copy.sqlite`（升级 / 回滚 / 再次升级）、`C:\Users\吴一帆\AppData\Local\Temp\rebuild.sqlite`（重建）
- 运行环境：Python 3.12.0，仓库 `C:\AI\Anylo`
- 结果：PASS 16 / FAIL 0

| # | 检查项 | 结果 | 观察值 |
| --- | --- | --- | --- |
| 1 | 源库副本为升级前状态（无 scenario_confirmations） | PASS | `{"tables": 38, "size_bytes": 35422208}` |
| 2 | 升级只新增 scenario_confirmations 一张表 | PASS | `{"added": ["scenario_confirmations"], "removed": []}` |
| 3 | 既有表 DDL 与列顺序零改动 | PASS | `{"ddl": [], "cols": []}` |
| 4 | 既有表行数零变化 | PASS | `{}` |
| 5 | 读取真实旧库情景 | PASS | `{"project_id": "LOK_223", "scenario_id": "LOK_223_Baseline", "sites_rows": 10}` |
| 6 | 升级后未确认情景读取返回 None | PASS | `` |
| 7 | 确认记录可写入并读回 | PASS | `{"saved": {"project_id": "LOK_223", "scenario_id": "LOK_223_Baseline", "data_hash": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "validation_summary": {"counts": {"ERROR": 0}}, "confirmed_at": "202…` |
| 8 | 重新确认覆盖同一行（每情景仍为 1 行） | PASS | `{"rows": 1}` |
| 9 | 升级后既有读取链路正常（load_bundle_from_db） | PASS | `{"sites": 10}` |
| 10 | 回滚（删除新表）后表集合回到升级前 | PASS | `{"diff": []}` |
| 11 | 回滚后既有表行数与列零变化 | PASS | `{}` |
| 12 | 回滚后既有读取链路不受影响 | PASS | `{"sites": 10}` |
| 13 | 再次升级幂等（新表回来、旧表不变） | PASS | `{"diff": []}` |
| 14 | 再次升级后既有表行数仍零变化 | PASS | `{}` |
| 15 | 重建库包含新表 | PASS | `{"tables": 39, "missing_vs_old_db": []}` |
| 16 | 源库文件未被改动（SHA-256 前后一致） | PASS | `{"sha256": "dc4534eba4c871425e6c8ce13d8dce9158b02d82db4c20651a7c2ddf3346015d"}` |

说明：回滚一步用原生 SQL 删除新表模拟「升级前」状态；随后调用既有读取链路 `load_bundle_from_db` 时，
仓储层 `init_project_db` 会幂等补回新表（这正是 Q8-A「只增新表、随时可补」的表现），故再次升级检查通过。
