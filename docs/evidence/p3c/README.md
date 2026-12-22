# P3.2 Slice C1 验收证据：产线班次阶梯 Q8-A 入库与在线编辑（2026-12-22）

对应任务：Slice C 第 1 段 **C1**（`production_shift_tiers` 按 Q8-A 新增独立库表并开放在线编辑）。**未验证项一律不记 PASS**；接口桩 / 模拟项在下方明确标注。

## 1. 环境与基线

| 项 | 值 |
| --- | --- |
| 分支 / 基线 | `feat/p3-2-data-studio-ab`（基于 `main@3675fd6`）；本轮改动**未 push** |
| 后端 | `python -m uvicorn web.api.main:app --host 127.0.0.1 --port 8012`（工作目录 `C:\AI\Anylo`） |
| 隔离环境 | 独立工程库 + 案例副本（`ANYLO_PROJECT_DB` / `ANYLO_CASES_DIR` / `ANYLO_RUNS_DIR` / `ANYLO_EXPORTS_DIR` 指向隔离目录，`ANYLO_AUTO_BOOTSTRAP=0`，`ANYLO_UI_DIST_DIR=web/ui/dist`）；隔离库由 Slice A+B 验收环境的旧库复制而来 |
| 被测对象 | 工程 `sandbox_24w`、场景 `Anylo_Sandbox_24W_SIM`；表 `production_shift_tiers`（Q8-A 独立库表，**无案例 CSV 映射**） |
| 浏览器 | Playwright + Edge headless，视口 1680×1050（本机内置浏览器 viewport 不可用，故不采用） |
| 采集脚本 | `ui-evidence-script.mjs`（依赖 `playwright-core`；隔离库 / 案例副本路径需按本机调整） |

## 2. 自动化验证

| 命令 | 结果 | 证据 |
| --- | --- | --- |
| `pytest tests/test_p3c_shift_tiers.py tests/test_p32_data_studio_api.py -q` | **36 项通过，退出码 0** | 本轮实测（未单独留日志，已含在核心回归内） |
| `pytest` 核心回归 7 文件（C1 两文件 + P3.1 校验 + 阻尼粒度 + 引擎解耦 + S&OP 18 月 + ALX 标定） | **92 项通过，退出码 0** | `pytest-p3c-core-2026-12-22.log` |
| `pytest` 广域回归 5 文件（黑盒不变量 + Excel 导入导出 + API + 契约 + 工程模板） | **20 项通过，退出码 0** | `pytest-p3c-wide-2026-12-22.log` |
| `ruff check`（7 个后端改动文件） | **All checks passed!** | `ruff-changed-files-2026-12-22.txt` |
| `npm run build`（`tsc -b && vite build`） | **通过，2273 modules transformed** | 本轮实测（构建产物 `web/ui/dist` 已用于 UI 取证；`tsconfig.app.tsbuildinfo` 提交前已还原） |

> 留证说明：本环境 pytest 未向管道输出末行汇总行，因此两份日志末尾由脚本按进度点补记「共 N 项、失败/错误/跳过标记 0 个、进程退出码 0」。

## 3. 旧库三向验证（真实旧库副本，零破坏）

脚本 `verify_old_db_three_way.py`，日志 `old-db-three-way-2026-12-22.log`。脚本只操作**副本**，不修改传入的旧库与案例目录。

| 方向 | 结论 | 关键证据 |
| --- | --- | --- |
| ① 升级 | PASS | 旧库 31 张表、无新表 → 首次访问按需建表；新表 17 列（`id` + `scenario_pk` + 15 业务列）与规范字段模型一致；**既有 16 张表建表 SQL / 列集合 / 行数全部不变** |
| ① 升级后写入 | PASS | 只填 `line_id`、留空 `period_id` → 服务端回填 `DEFAULT` / `2` / `3` / `192.0` / `0.94` / `subcontract_allowed=true` 并落盘；既有 16 表仍零变化 |
| ② 删表降级 | PASS | `DROP TABLE production_shift_tiers` 后既有表预览仍 200 且有数据（缺表不阻塞既有功能）；下一次访问按需重建（自愈）；**删表会丢失该表数据，回滚需先备份** |
| ③ 重建 | PASS | 重建后写入 2 行成功（整表替换语义）；跨字段错误（`max_shifts < base_shifts`）返回 422 且库内仍为 2 行；全程既有 16 表零 DDL、零行数变化 |

## 4. UI 逐项证据（两轮采集）

* **第 1 轮：29 PASS / 1 FAIL / 1 INFO**（`ui-evidence-run1-2026-12-22.log`）。唯一 FAIL 为**脚本断言过宽**：对象树图例常驻渲染 🔵「规范已登记 · 待入库接入」等级说明，被误判为页面残留只读面板。已把断言改为只读状态说明面板独有的句子（`本轮只读` / `尚未建立库表` / `只读展示状态`）。
* **第 2 轮（重置隔离库后重跑）：30 PASS / 0 FAIL / 2 INFO**（`ui-evidence-run2-2026-12-22.log`、`ui-evidence-p3c.json`）；`consoleErrors=2` 为门槛 C1-6 / C1-7 故意触发的两次 422，`pageErrors=0`。

| 门槛 | 结论 | 证据 | 可复现步骤 |
| --- | --- | --- | --- |
| C1-1 子页签由只读 🔵 升为可编辑 🟢 | PASS | `01-shift-tiers-editable.png` | 打开工程 →「模型数据与校准」→ 对象树「产线、加工与换型」→ 第 4 子页签「产线班次阶梯与有效产能」→ 观察编辑工具条、独立库表提示、无回写复选框；汇总接口如实返回 `db_editable=true / in_registry=true / csv_file=null` |
| C1-2 新增行 + 外键下拉 + 布尔下拉 | PASS | `02-new-row-combobox-bool.png` | 点「新增行」→ 产线列输入「苏州一号」选中下拉项（写回 `LINE_SZ_1`）→ 允许委外列应为「（空）/ 是 / 否」下拉 |
| C1-3 抽屉提示 | PASS | `03-drawer-hints.png` | 点击该行 → 抽屉应显示 🟢 规范覆盖、留空字段回填默认值提示、服务端跨字段规则、5 天工作制、系数来源 / 代表周数量 / 季节字段 |
| C1-4 保存与默认值回填 | PASS | `04-saved-draft-view.png` | 点「保存入库」→ 接口核对库内 1 行且 `period_id=DEFAULT`、`base_shifts=2`、`max_shifts=3`、`hours_per_shift_month=192`、`calibrated_effective_cap_ratio=0.94`、`subcontract_allowed=true` |
| C1-5 刷新持久化 + 产能换算 | PASS | `05-drawer-capacity.png` | 刷新页面重进该子页签 → 行仍在；打开抽屉应显示 384.0 h（2 班 × 192 h）、576.0 h（3 班 × 192 h）、361.0 h（384 × 0.94） |
| C1-6 跨字段规则阻断与定位 | PASS | `06-crossfield-blocked.png` | 把最大班次数改为 1（小于基础班次数 2）→「保存入库」应 422、面板提示「保存已被服务端阻断，未写库」、库内仍为 3；展开面板点击报错应聚焦到出错单元格 |
| C1-7 批内主键冲突整批拒绝 | PASS | `07-duplicate-key-blocked.png`、`08-two-rows-saved.png` | 新增第 2 行并选同一产线、期间留空（回填 DEFAULT 后与第 1 行同键）→ 保存应 422 且库内仍 1 行；把第 2 行期间改为 `2027-02` → 保存成功、库内 2 行 |
| C1-8 产线抽屉跳转 | PASS | `09-line-drawer-jump.png`、`10-after-jump.png` | 切「产线资源」→ 点击产线行 → 抽屉应显示「已入库 · 可按期间编辑」与「打开该产线的班次阶梯」按钮 → 点击后进入班次阶梯并带筛选 |
| C1-9 工程视角 | PASS | `11-engineering-view.png` | 切「工程视角」→ 表头应出现规范英文列名（如 `calibrated_effective_cap_ratio`），且仍无回写复选框 |

采集结束后隔离库保留 2 行班次阶梯数据（仅隔离环境），未触及仓库案例目录与真实工程库。

## 5. 本轮对已登记规则的改动（显式披露）

1. `PRODUCTION_SHIFT_TIERS.line_id` 增加外键声明 `references="production_lines.line_id"`。
2. `subcontract_allowed` 由字符串改为 `dtype="bool"`（默认值仍为 `True`）；`engine/validation_service.py` 新增 bool 分支（接受 bool / 0·1 / `"true"`·`"false"`，大小写不敏感）。
3. 新增跨字段规则 `max_shifts >= base_shifts`（`E_CROSS_FIELD`），与 S&OP 契约 `ProductionShiftTierRecord` 一致。
4. **9 个已声明 `has_default=True` 的字段补 `required=False`**（`base_shifts` / `max_shifts` / `hours_per_shift_month` / `calibrated_effective_cap_ratio` / `extra_shift_fixed_cost_cny_per_month` / `max_overtime_hours_per_month` / `overtime_cost_cny_per_hour` / `subcontract_max_units_per_month` / `subcontract_premium_cny_per_unit`）。此前 registry 声明自相矛盾（有默认值却仍必填），只填主键的行会被 `E_REQUIRED` 整批阻断；按既有表约定与 S&OP 契约修正。
5. `coerce_rows` 新增关键字参数 `apply_defaults: bool = False`；**既有 16 张表不传该参数，行为不变**；仅 Q8-A 新表保存时启用默认值回填。

## 6. 已知限制与遗留项

1. **保存成功后网格仍显示提交前草稿**：服务端回填的默认值（如 `DEFAULT` / 2 / 3）需刷新页面才可见。这是既有保存流程对所有表的行为，本轮未改动；建议后续批次在保存成功后用服务端返回行刷新草稿（注意不要清空校验报告）。
2. **派生场景不继承班次阶梯行**：新表不在 `_SCENARIO_TABLE_BINDINGS`，derive 出的新情景该表为空。
3. **未接入案例侧**：该表未进入 CaseBundle / Excel 模板 / 案例 CSV，也未接入 S&OP 包与 ALX 导出；S&OP 侧仍从案例 CSV 读取、缺省时推导。
4. 该表不在 `APPROVED_TABLE_NAMES`（仍是 5 张首期表），本轮未改动该元组。
5. **删表会丢失该表数据**：系统会按需自愈重建空表，回滚前需先备份。
6. **未在本轮覆盖**：全量测试与 GraphHopper 集成未跑（与 Slice A+B 一致）；UI 证据在隔离库上采集，未在真实工程库上复验。

## 7. 文件清单

* `verify_old_db_three_way.py` / `old-db-three-way-2026-12-22.log` — 旧库三向验证脚本与日志
* `ui-evidence-script.mjs` — UI 取证脚本（两轮共用）
* `ui-evidence-run1-2026-12-22.log` / `ui-evidence-run2-2026-12-22.log` / `ui-evidence-p3c.json` — 两轮运行日志与第 2 轮结构化结果
* `01`–`11` 共 11 张截图 — 第 2 轮（干净库）采集
* `pytest-p3c-core-2026-12-22.log` / `pytest-p3c-wide-2026-12-22.log` / `ruff-changed-files-2026-12-22.txt` — 自动化留证
