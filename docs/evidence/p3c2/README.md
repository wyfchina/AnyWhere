# P3.2 Slice C2 验收证据：CSV 回写失败待同步状态落库 + 汇总/预览如实返回 + 可交接的库内重试回写（2026-12-22）

对应任务：Slice C 第 2 段 **C2**。**未验证项一律不记 PASS**；接口桩 / 模拟项在下方明确标注。

## 1. 环境与基线

| 项 | 值 |
| --- | --- |
| 分支 / 基线 | `feat/p3-2-data-studio-ab`（基于 `main@3675fd6`）；本轮改动**未 push** |
| 后端 | `python -m uvicorn web.api.main:app --host 127.0.0.1 --port 8012`（工作目录 `C:\AI\Anylo`） |
| 隔离环境 | 独立工程库 + 案例副本（`ANYLO_PROJECT_DB` / `ANYLO_CASES_DIR` / `ANYLO_RUNS_DIR` / `ANYLO_EXPORTS_DIR` 指向隔离目录，`ANYLO_AUTO_BOOTSTRAP=0`，`ANYLO_UI_DIST_DIR=web/ui/dist`）；隔离库由 Slice A+B 验收环境的**旧库副本**（31 张表、无 `scenario_csv_sync_states`、无 `production_shift_tiers`）复制而来 |
| 隔离库准备 | 复制后把 `projects.case_dir` 改指向隔离案例副本，并清空历史 `scenario_table_edits`（旧库残留 1 行标记），以得到干净基线；**未触碰仓库案例目录与真实工程库** |
| 被测对象 | 工程 `sandbox_24w`、场景 `Anylo_Sandbox_24W_SIM`；表 `demand_orders`（CSV 映射 `base/customer_demand_orders.csv`） |
| 故障注入方式 | **真实文件系统拒绝**：把隔离案例的 `base/customer_demand_orders.csv` 设为只读（`chmod 0444`），使原子写盘的 `os.replace` 抛 `[WinError 5] 拒绝访问`；未使用接口桩或 mock |
| 浏览器 | Playwright + Edge headless，视口 1680×1050（本机内置浏览器 viewport 不可用，故不采用） |
| 采集脚本 | `ui-evidence-script.mjs`（依赖 `playwright-core`；CSV 绝对路径由环境变量 `C2_CSV_PATH` 传入，输出目录 `C2_OUT`，默认 `evidence_p3c2`） |

## 2. 自动化验证

| 命令 | 结果 | 证据 |
| --- | --- | --- |
| `pytest tests/test_p3c2_csv_sync_state.py tests/test_p3c_shift_tiers.py tests/test_p32_data_studio_api.py tests/test_p31_input_validation.py tests/test_p32_damping_materials_granularity.py tests/test_engine_decoupling.py tests/test_m_s1_sop_18m.py tests/test_m_s2_sop_alx_calibration.py -q`（核心回归 8 文件） | **103 项通过，退出码 0**（C1 基线 7 文件 92 项 + 本轮新增文件 11 项） | `pytest-p3c2-core-2026-12-22.log` |
| `pytest tests/test_blackbox_invariants.py tests/test_excel_onboarding.py tests/test_m41_api.py tests/test_contracts.py tests/test_project_templates.py -q`（广域回归 5 文件） | **20 项通过，退出码 0** | `pytest-p3c2-wide-2026-12-22.log` |
| `ruff check engine/storage/models.py engine/storage/repository.py web/api/routers/projects.py tests/test_p3c2_csv_sync_state.py tests/test_p32_data_studio_api.py docs/evidence/p3c2/verify_old_db_three_way.py` | **All checks passed!** | `ruff-changed-files-2026-12-22.txt` |
| `npm run build`（`tsc -b && vite build`） | **通过，2273 modules transformed，built in 14.16s，退出码 0** | `npm-build-2026-12-22.log`（构建产物 `web/ui/dist` 用于 UI 取证；`tsconfig.app.tsbuildinfo` 提交前已还原） |

> 留证说明：本环境 pytest 不向管道输出末行汇总行，因此两份日志末尾由脚本按进度点补记「共 N 项、失败/错误/跳过标记 0 个、进程退出码 0」。

## 3. 旧库三向验证（真实旧库副本，零破坏）

脚本 `verify_old_db_three_way.py`，日志 `old-db-three-way-2026-12-22.log`，进程退出码 0。

脚本只操作**副本**：旧库复制到临时目录；逐工程把案例目录复制到临时目录并把副本库 `case_dir` 改指向副本；结束时校验**传入案例目录逐文件 sha256 未变**。
说明：传入旧库记录的 `case_dir`（`C:\AI\Anylo\cases\sandbox_24w`）在本机已不存在，脚本按工程名回退定位到 `C:\AI\Anylo\cases\examples\sandbox_24w` 并**只读复制**，未写入该目录（已由哈希校验证明）。

| 方向 | 结论 | 关键证据 |
| --- | --- | --- |
| ① 升级 | PASS | 旧库 31 张表、无新表 → 首次访问按需建表；新表 7 列（`id` / `scenario_pk` / `table_name` / `error_text` / `attempt_count` / `first_failed_at` / `last_attempt_at`）；**既有 16 张表建表 SQL / 列集合 / 行数全部不变** |
| ① 升级后失败状态落库 | PASS | 注入写盘失败后：汇总如实返回 `csv_sync_pending=true`、`csv_sync_attempts=1`、含失败原因与最近尝试时间；**新建应用实例（模拟重启/交接）仍能看到待同步状态** |
| ② 删表降级 | PASS | `DROP TABLE scenario_csv_sync_states` 后既有表预览仍 200 且有数据（缺表不阻塞既有功能）；下一次访问按需重建（自愈）；**删表会丢失状态行，回滚需先备份** |
| ③ 重建 | PASS | 重建后再次失败次数递增到 2、错误文本更新；库内重试回写成功后状态与「库内已改」标记同时清除、汇总回到 `pending=false`；无差异表返回 409、Q8-A 独立表返回 400；全程既有 16 表零 DDL、零行数变化 |

## 4. UI 逐项证据（隔离库，真实故障注入）

**第 1 轮即通过：49 PASS / 0 FAIL / 1 INFO**（`ui-evidence-run1-2026-12-22.log`、`ui-evidence-p3c2.json`）；`consoleErrors=1` 为门槛 C2-8 故意触发的 1 次 422，`pageErrors=0`。

| 门槛 | 结论 | 证据 | 可复现步骤 |
| --- | --- | --- | --- |
| C2-1 干净态 | PASS | `01-clean-state.png` | 打开工程 →「模型数据与校准」→ 对象树「客户订单与需求」→ 状态条应显示「已同步」、工具栏与对象树无失败/待回写徽标；汇总接口 `pending=false / error=null / attempts=0 / last_attempt=null / locally_edited=false` |
| C2-2 写盘失败后状态落库并如实返回 | PASS | `02-write-failure-pending.png` | 把 `base/customer_demand_orders.csv` 设为只读 →「开启在线编辑」→ 勾选「同时回写案例 CSV」→ 改第 1 行订单数量 →「保存入库」→ 应出现工具栏「CSV 回写失败 · 待同步」、对象树红色「回写失败」、状态条「工程库已保存，CSV 待同步」+ 失败原因 +「第 1 次失败」+「最近尝试」；汇总如实返回 4 个同步字段；**工程库已保存（该行值已变）且案例 CSV 未被截断** |
| C2-3 刷新后状态仍在（交接场景）+ 按钮分流 | PASS | `03-after-reload-persisted.png` | 刷新页面重进同表 → 状态条、工具栏、对象树仍显示待同步；此时无草稿改动 → 按钮应为「从工程库重试回写」，不出现「保存并回写 CSV」 |
| C2-4 库内重试回写成功 | PASS | `04-resync-success.png` | 恢复 CSV 可写 → 点「从工程库重试回写」→ 状态条回到「已同步」、徽标消失、汇总回到干净态；**工程库数据未被改动**（重试只写 CSV），案例 CSV 该行已与库内一致 |
| C2-5 仅库内修改（黄色）与回写失败（红色）区分 | PASS | `05-locally-edited-only.png` | 开启编辑 → **取消勾选**回写复选框 → 改值 →「保存入库」→ 状态条「仅库内修改（待回写 CSV）」、工具栏黄色「待回写 CSV」、对象树「待回写」；汇总 `locally_edited=true` 且 `pending=false` |
| C2-6 有草稿改动时按钮分流为「保存并回写 CSV」 | PASS | `06-draft-retry-label.png`、`07-draft-save-writeback.png` | 在 C2-5 基础上再改一个单元格 → 按钮应切换为「保存并回写 CSV」（不出现「从工程库重试回写」）→ 点击后保存并回写成功、回到「已同步」、CSV 含草稿值 |
| C2-7 失败次数递增 + 重试仍失败 + 恢复后成功 | PASS | `08-attempts-increment.png` | 再次设为只读 → 勾选回写 → 改值保存（次数=1）→ 点「从工程库重试回写」（仍失败，次数递增到 2，状态条「第 2 次失败 · 最近尝试 …」）→ 恢复可写后重试成功、状态清除、CSV 与库一致 |
| C2-8 阻断（422）不写状态、不动 CSV、不写库 | PASS | `09-blocked-422.png` | CSV 设为只读 + 勾选回写 → 清空主键「订单追溯号」→ 保存 → 应被 422 阻断；汇总仍 `pending=false / attempts=0`，案例 CSV 哈希未变，库内数据未变 |
| C2-9 重试接口保护 | PASS | `ui-evidence-p3c2.json` | `POST .../tables/products/csv-resync`（无差异）→ 409；`.../production_shift_tiers/csv-resync`（Q8-A 独立表）→ 400；`.../not_a_table/csv-resync` → 400 |

INFO：保存成功后网格仍显示提交前草稿（服务端归一化值需刷新可见）——既有保存流程行为，本轮未改动。

## 5. 本轮对已登记契约的改动（显式披露）

1. **汇总/预览条目新增 4 个字段**：`csv_sync_pending` 由「恒 false」改为「按持久化状态如实返回」，并新增 `csv_sync_error` / `csv_sync_attempts` / `csv_sync_last_attempt_at`；Q8-A 表与未入库实体恒为 `False / None / 0 / None`。`tests/test_p32_data_studio_api.py::test_tables_summary_field_contract_and_registry_flags` 原断言「key 集合严格相等 + `csv_sync_pending` 恒 false」已按 C2 更新。
2. **新增独立库表** `scenario_csv_sync_states`（7 列，唯一约束 `(scenario_pk, table_name)`；**有行即待同步**，成功回写后整行删除）；未对既有 `scenario_table_edits` 做 ALTER，零 DDL。
3. **新增接口** `POST /api/projects/{project_id}/scenarios/{scenario_id}/tables/{table_name}/csv-resync`：不改动工程库业务数据（响应 `saved=false`），从库内当前数据重写案例 CSV；仅在存在「库内已改」标记或待同步状态时允许，否则 **409**；Q8-A 表与未知表 **400**；写盘失败返回 200 + `csv_sync_pending=true` 并递增次数。`docs/p3-1-2-cross-store-dualwrite.md` 中「是否新增独立重新同步入口」的旧未决项本次落地。
4. **保存链路语义**：写盘失败记录状态（独立小事务，落库失败只追加 warning，不影响已提交数据）；写盘成功清除状态；阻断（422）与 dry-run 也按持久化状态如实返回，且不写状态、不动 CSV。
5. **前端重试分流**：有本地草稿改动 → 仍走「保存并回写 CSV」（保持既有语义，避免库内旧数据覆盖草稿）；无草稿改动（含刷新后 / 他人交接）→ 走库内重试接口。

## 6. 已知限制与遗留项

1. **删表会丢失待同步状态行**：系统按需自愈重建空表，回滚前需先备份。
2. **`csv-resync` 不是通用「库 → CSV 推送」入口**：仅在存在「库内已改」标记或待同步状态时允许（否则 409），以避免覆盖案例目录中的手工改动。
3. **状态落库为独立小事务**：落库失败只追加 warning，不影响已提交的库内数据（此时界面可能看不到待同步状态）。
4. **保存成功后网格仍显示提交前草稿**：服务端回填/归一化值需刷新可见（既有行为，本轮未改动）。
5. **未在本轮覆盖**：全量测试与 GraphHopper 集成未跑（与 Slice A+B / C1 一致）；UI 证据在隔离库上采集，未在真实工程库上复验。
6. **C1 遗留仍有效**：派生场景不继承班次阶梯行；`production_shift_tiers` 未接入 CaseBundle / Excel 模板 / 案例 CSV / S&OP 包与 ALX 导出；不在 `APPROVED_TABLE_NAMES`。

## 7. 待拍板（本轮由实现方按推荐方案推进，均可回退）

1. C2 状态存储采用「Q8-A 新增独立表」而非「复用 `scenario_table_edits` 加列」（理由：零破坏、避免对既有表 ALTER；如需改为加列可回退）。
2. 保留独立的库内重试入口 `csv-resync`（旧文档未决项）。
3. 是否单独修「保存成功后草稿不回填服务端值」——本轮未做。

## 8. 文件清单

* `verify_old_db_three_way.py` / `old-db-three-way-2026-12-22.log` — 旧库三向验证脚本与日志
* `ui-evidence-script.mjs` — UI 取证脚本
* `ui-evidence-run1-2026-12-22.log` / `ui-evidence-p3c2.json` — 第 1 轮运行日志与结构化结果
* `01`–`09` 共 9 张截图 — 第 1 轮采集
* `pytest-p3c2-core-2026-12-22.log` / `pytest-p3c2-wide-2026-12-22.log` / `ruff-changed-files-2026-12-22.txt` / `npm-build-2026-12-22.log` — 自动化留证
