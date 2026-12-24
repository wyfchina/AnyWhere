# P3.2 Slice A + B 首轮验收证据（2026-12-22）

对应规格 `docs/p3-2-data-studio-redesign-spec.md` §7.3 六条门槛。**未验证项一律不记 PASS**；接口桩模拟项在下方与 `ui-evidence-run3-2026-12-22.json` 中均标注 `simulated: true`。

## 1. 环境与基线

| 项 | 值 |
| --- | --- |
| 分支 / 基线 | `feat/p3-2-data-studio-ab`，基于 `main@3675fd6` |
| 后端 | `python -m uvicorn web.api.main:app --host 127.0.0.1 --port 8011`（工作目录 `C:\AI\Anylo`） |
| 隔离环境 | 独立工程库 + 案例副本（`ANYLO_PROJECT_DB` / `ANYLO_CASES_DIR` / `ANYLO_RUNS_DIR` / `ANYLO_EXPORTS_DIR` 指向隔离目录，`ANYLO_AUTO_BOOTSTRAP=0`，`ANYLO_UI_DIST_DIR=web/ui/dist`） |
| 被测对象 | 工程 `LOK_223`、场景 `LOK_223_Baseline`（制造工程，16 张库表均有数据） |
| 浏览器 | Playwright + Edge headless，视口 1680×1050（本机内置浏览器 viewport 不可用，故不采用） |
| 采集脚本 | `ui-evidence-script.mjs`（依赖 `playwright-core`；隔离库 / 案例副本路径需按本机调整） |

自动化证据：`pytest-p32-ab-2026-12-22.log`（9 个测试文件 84 项，退出码 0）、`ruff-changed-files-2026-12-22.txt`（`All checks passed!`）。

## 2. 六条门槛逐条证据

| 门槛 | 结论 | 证据 | 可复现步骤 |
| --- | --- | --- | --- |
| ① 导航直觉性 | PASS（纯分销折叠为**模拟**） | `00-project-loaded.png`、`01-studio-entered.png`、`01b-pure-distribution-collapsed-simulated.png` | 打开工程 → 侧栏第 1 组「概览与数据」点「模型数据与校准」（1 次点击）→ 观察对象树第 4 组展开；纯分销折叠由接口桩把 `is_pure_distribution` 置 true 后重渲染观察 |
| ② 双视角一致性 | PASS | `02-business-view.png`、`02b-engineering-view.png` | 进入「运输通道与运价」→ 默认业务视角检查表头（中文业务名 + 单位 + 必填/主键，英文名仅在悬浮 title）→ 切「工程视角」检查双行规范列名与对象树底层表名 |
| ③ 高频录入与联动 | PASS | `03-frozen-scroll.png`、`03b-reference-combobox.png`、`03c-drawer-ftl.png`、`03d-drawer-rate-linkage.png`、`03e-ftl-error-jump.png`、`03f-save-blocked-422.png` | 切「全部字段」→ 横向滚动 600px 复测冻结列位置 → 起点站点输入「备份」选中下拉项 → 打开抽屉看 FTL 三项容量与单票运费试算 → 改 `rate_type` 观察费率字段与试算联动 → 把 FTL 载重改 0 → 点击底部报错面板定位单元格 → 保存（应 422 且库内仍为 12000） |
| ④ 最新设计基线对齐 | PASS（自产半成品硬阻断、无供给原料门禁为**模拟**） | `04-line-weekly-capacity.png`、`04b-shift-tiers-pending.png`、`04c-inventory-gate-real.png`、`04d-bom-gate.png`、`04e-semi-finished-hard-block-simulated.png`、`04f-no-supply-kpi-gate-simulated.png` | 打开「产线、加工与换型」→ 产线抽屉看 5 天工作制周名义产能 → 第 4 子页签看「规范已登记 · 待入库接入」只读说明 → 打开「库存补货策略」「BOM 物料清单」抽屉看门禁提示（真实数据）→ 自产半成品 / 无供给原料两条分支由接口桩 + 草稿期初改 0 触发（未保存） |
| ⑤ 跨存储回写恢复 | PASS（`csv_sync_pending` 字段路径未触发，见 §4） | `05-locally-edited-pending.png`、`05b-csv-sync-pending-injected.png`、`05c-csv-resynced.png` | 「产品与包装计量」改 `unit_value` → 不勾回写保存 → 状态条应提示「仅库内修改（待回写 CSV）」并出现重试按钮（库内 181 / CSV 仍 180）→ 把隔离副本 `products.csv` 置只读后再次保存触发回写失败 → 状态条「工程库已保存，CSV 待同步」并带错误详情 → 恢复权限后点「重试回写 CSV」→ 状态条恢复同步、CSV 含 181、`locally_edited=false` |
| ⑥ 兼容性不退化 | PASS | `06-paste-import.png`、`ui-evidence-run3-2026-12-22.json`（16 表 GET + PUT `dry_run` 全部 `valid`、导出 xlsx 43,374 字节） | 对 16 张表逐表 `GET .../tables/{name}` 与 `PUT .../tables/{name}`（`dry_run=true`）→ 网格内 Excel 粘贴追加 1 行（草稿 3 行）→ 「放弃改动」恢复 2 行 → 点「导出多表 Excel」并校验返回 xlsx |

采集结束后已把 `products.unit_value` 还原为 180 并回写 CSV（`locally_edited=false`），隔离库无残留改动。

## 3. 采集过程与真实缺陷（不隐瞒）

* 第 1 轮 **20 PASS / 8 FAIL**：8 项中 7 项为脚本断言 / 选择器问题（查了精简核心列下不可见的列、外键选中期望裸编码、撤销只点一次、外键行键未兼容「业务名 (编码)」显示格式、冻结列在无横向溢出时无法验证）；1 项为**真实偏差**——业务视角编辑工具条直接显示 `base/transport_lanes_and_rates.csv`。已改为业务视角只显示「同时回写案例 CSV（目标文件见悬浮提示）」，工程视角仍显示完整路径。
* 第 2 轮 **29 PASS / 1 FAIL**：冻结列 FAIL 为**真实缺陷**——操作列实际渲染宽度 64px，而冻结偏移常量 `OP_WIDTH=56`，横向滚动后第 1 个冻结列压住操作列右侧 8px。已把 `OP_WIDTH` 修正为 64 并加注释；探针复测 sticky 表头在 scrollLeft=0/100/300/600 时位置恒为 `[295, 359, 509, 659]`。
* 第 3 轮（本目录证据）**30 PASS / 0 FAIL / 1 INFO**；`consoleErrors=1` 为门槛 ③ 故意触发的 `422 Unprocessable Entity`，`pageErrors=0`。

## 4. 已知限制与未验证项

1. **⑤ 的 `csv_sync_pending` 字段本身未被验证**：该字段不落库、汇总接口恒为 `false`，「待回写」依据 `locally_edited` 派生，「CSV 待同步」仅在回写失败后的 PUT 响应中出现。是否在 Slice C 用 Q8-A 持久化需产品确认。
2. **模拟项**：纯分销折叠、多级工艺自产半成品缺料硬阻断、无供给原料 `kpi_publishable=False` 三项为接口桩 + 草稿改动证据，未用真实数据端到端验证。
3. **业务视角仍会出现的英文**：Excel 粘贴面板按规范列名对齐（有意保留）；⚪ 兼容表（未纳入规范字段模型）业务视角暂显示规范英文列名，待二批迁入。
4. **外键下拉键入即写草稿**：检索过程中输入的查询文本会写入单元格草稿，撤销按每次单元格变更入栈（需撤销两次才回到原值）。
5. **其他设计取舍**：筛选仅影响显示、保存仍提交全表；>5000 行拒绝进入在线编辑且不支持校验定位；`reference_items` 上限 500；3 张 S&OP 规划表不入 API、以虚线「规划扩展」展示；对象树「情景参数配置」按接口如实显示 🔵（Slice D 才接通）；汇总接口 `csv_file` 返回裸文件名。
6. **未在本轮覆盖**：全量测试与 GraphHopper 集成未跑；`production_shift_tiers` 未入库（Slice C）；统一工作日历机制按用户决定「先不做」。
