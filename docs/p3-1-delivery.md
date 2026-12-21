# P3.1 交付说明 · 规范字段模型 + 统一校验服务

- 日期：2026-12-20（2026-12-21 规则修订，见 §0；2026-12-21 独立验收返修 P3.1.1，见 §0.5）
- 仓库 / 分支 / 基线：`C:\AI\GPT\Anylo` · `codex/continued-development` · 基线提交 `14fa3e1`（2026-12-20 22:06，P3.1 工作树基线）；修订前基线 `1652c58`
- 决策依据：Q1-A（六类实体）、Q2-A（S&OP 四表不纳入首期）、Q6-A（落点 `engine/schema_registry.py`）、Q8-A（零破坏迁移）；评审定稿的运行门禁硬阻断、严重级别语义与冲突整批拒绝
- 状态：**已实现、独立验收主体通过；P3.1.1 两项返修已完成并局部回归（2026-12-21），待复核**；复核通过后关闭 P3.1、进入 P3.2
- 证据目录：`docs/evidence/p31/`（12 张浏览器截图 + 3 份断言 JSON + 数据体检 JSON + 全量复跑日志 + P3.1.1 回归与反向验证日志）

---

## 0. 修订记录（2026-12-21）

本轮在 P3.1 已交付基础上做规则修订、回写保护与评审意见处理；改动随本次提交纳入仓库（提交信息：`feat(p3.1): tighten product/timezone/FTL rules, preserve unregistered CSV columns`）。

### 0.1 规则修订

| 项 | 修订前 | 修订后 |
|---|---|---|
| `products.unit_weight_kg / unit_volume_m3 / units_per_pallet` | `>= 0` | `> 0`（data-dictionary §2.2 口径，见 C1） |
| `sites.timezone` | 无格式约束 | IANA 校验（`FieldRule.validator="iana_timezone"`，稳定错误码 `E_TIMEZONE`，`ERROR`，区分大小写） |
| `transport_lanes` FTL 零载重条件规则 | `WARNING`（不阻断） | `ERROR`（阻断保存 / 确认 / 运行） |

实现要点：规则仍只定义在 `engine/schema_registry.py`；`engine/validation_service.py` 新增 `_iana_timezones()`（`zoneinfo.available_timezones()`，`lru_cache`）、`_exec_iana_timezone()`、`_VALIDATORS`（标识 → 执行函数表）与导入期一致性校验 `_assert_declared_validators_implemented()`（声明了未实现的校验器即失败，避免规则被静默跳过）；`engine/contracts.SiteRecord` 新增 `timezone` 的 before-validator 并委托 `validate_value`，契约不维护第二份规则；`pyproject.toml` 增加 `tzdata>=2024.1`；`web/ui/src/api/types.ts` 的 `TableColumnSchema` 增加 `validator?: string | null`。

### 0.2 数据体检（只读，无修复）

`scripts/p31_data_health_scan.py`（规则口径全部取自 registry；工程库用 `file:…?mode=ro` 只读 URI，避免 `create_all` 写入）：扫描 10 个案例包（`cases/benchmarks/*`、`cases/examples/sandbox_24w`、`cases/LOK_223`）与 `output/project.sqlite` 的 3 个场景（sandbox_24w / SIM、Mitigation、Shock）。三类违规（products 非正值、FTL 零载重、非 IANA timezone）**均为 0 条**，因此数据修复为空操作。报告：`docs/evidence/p31/data-health-2026-12-21.json`。

### 0.3 回写 CSV 保留未登记列（评审 P1 · `demand_wave`）

`customer_demand_orders.csv` 含 `demand_wave` 列，但规范字段模型与 ORM 的 `demand_orders` 只有 6 列；原实现回写时用只含 registry 列的规范化数据框覆盖 CSV，会静默删除该列。

裁决（用户 2026-12-21 确认，方案 A）：`engine/storage/repository.py` 新增 `_merge_unregistered_csv_columns()`，回写 `base/*.csv` 时把未登记列按主键对齐原样带回，新增行该列留空；未登记列只读、不接受提交行覆盖（与 `I_UNKNOWN_FIELD`“未登记字段已忽略”口径一致）；列顺序保持原 CSV 顺序；无法安全对齐时抛 `ValueError` → API 400，且不改动磁盘文件、不写入工程库。不改 schema、无迁移（符合 Q8-A）。回归测试 2 项见 §5.2。

> 2026-12-21 独立验收（P1-01）发现该实现仍保留「现有 CSV 缺主键但行数相同时按行位置匹配」的回退分支，会造成未登记列错配且不报错；已在 P3.1.1 中删除该分支并补齐守卫，**现行口径以 §0.5 为准**。

### 0.4 评审意见处理

| 评审项 | 处理 |
|---|---|
| P1 运行门禁“仍要运行”逃生舱 | 按硬阻断实现，P3.1 不提供运行入口；UI 实测存在 ERROR 时“保存入库”被阻断（`11-save-blocked-ftl.png`） |
| P1 schema 权威不统一 | 规范字段模型为规则唯一定义来源，校验器只执行、契约只派生（§4） |
| P1 首期范围与阶段状态矛盾 | Q1-A / Q2-A 已裁决；本文件与 `implementation-plan.md` 状态统一为“已实现、待独立验收” |
| P1 `demand_wave` 回写丢字段 | 见 §0.3 |
| P2 迁移建议不充分 | 本轮无 DDL；`create_all` 不会给已有表加列的限制已在 handoff 中修订 |
| P2 校验级别与冲突行为不可执行 | §4 固化阻断语义；主键冲突整批拒绝 |
| P2 工作树数字易过期 | 本文件不再记录未提交改动计数 |
| P2 候选数量证据过时（1140 / 608） | 已用最终代码重采，见 §6.3 |
| P2 基线失败证据不可复核 | 结论限定为“本次复跑观察结果”，并保存复跑日志（§5.5） |

### 0.5 P3.1.1 · 独立验收返修（2026-12-21）

独立验收结论：**主体功能通过**（六类实体规范字段模型、统一校验服务、产品约束、IANA 时区、FTL 零载重阻断、主键冲突整批拒绝、Excel 导入兼容性、OTIF 断言修复、提交 `7007d80` 与工作树干净均通过；独立复跑 33 项全通过），但发现两项新的实质性问题，要求作为 **P3.1.1 收尾任务**修复并补充回归测试与交付记录，**无需再跑耗时的 GraphHopper 全量集成测试**。

| 验收项 | 结论 | 本轮处理 |
|---|---|---|
| P1-01 CSV 回写可能造成订单波次错配（缺主键 + 等行数时退化为按行位置匹配，实测 TRC-12-0166 / TRC-01-0001 波次互换且不报错） | 缺陷 | **已修复**：删除位置匹配分支；现有 CSV / 提交数据缺主键列、空主键、重复主键一律阻断；未纳入规范字段模型的表存在未登记列一律阻断；阻断时 CSV 与工程库均不变。新增 4 项回归用例 |
| P1-02 统一校验通过但情景加载失败（需求乘子 `{"W1": null}`、事件列表 `null`、换型时间乘子 `""` 三例均“校验通过、加载失败”） | 缺陷 | **已修复**：`validate_scenario_overlay()` 末尾追加加载契约一致性复核，用派生自规范字段模型的 `ScenarioOverlay` 复核并登记 `ERROR`（不新增业务规则、不维护第二份定义）；新增 2 项回归用例（含 31 组输入的双向一致性矩阵） |

详细现象、根因、修复、测试与证据见 **`docs/p3-1-1-review-fixes.md`**；回归结果见 §5.6。

> 口径说明：验收方认可组合回归结论，但指出其**不等同于重新全量通过**；本轮按其要求不重跑 GraphHopper 全量，因此不写“单次全量 N/N”。

---

## 1. 变更清单

| # | 文件 | 类型 | 关键内容 |
|---|---|---|---|
| 1 | `engine/schema_registry.py` | 新建 | 唯一业务规则定义来源（仅标准库）。严重级别 `ERROR/WARNING/INFO`；11 个稳定错误码；`FieldRule`/`CrossFieldRule`/`ConditionalRule`/`TableRule`；`TABLES` 共 9 条规则（5 张实体表 + 情景参数对象 + 3 个对象子项）；`APPROVED_TABLE_NAMES`（5 表）、`DEFERRED_ENTITIES`（15 项，含 S&OP 四表）；访问器 `has_table/get_table/get_field/list_table_names/is_deferred`；`describe_table`/`describe_table_meta`；`enum_values()`、`pydantic_field_kwargs()`（供 Pydantic 派生约束） |
| 2 | `engine/validation_service.py` | 新建 | 规则**执行者**。`ValidationIssue`（含 0 基 `row_index`）；`InputValidationReport`（`row_index_map`、`add/extend/by_severity/errors/warnings/infos/blocking/counts/messages/error_messages/warning_messages/to_dict/log_warnings`）；`ROW_LEVEL_CODES`；`coerce_rows`、`validate_frame`、`validate_bundle`、`validate_scenario_overlay`、`validate_value`（供 Pydantic 复用）、`rebase_table_issues`（行号回映射 + 按码去重）；P3.1.1 起 `validate_scenario_overlay` 追加加载契约一致性复核（`_loader_contract_issues`，见 §0.5） |
| 3 | `engine/storage/repository.py` | 修改 | `get_scenario_table_schema`（registry 表返回 registry 元数据，其余 ORM 推导并标 `in_registry: False`）；`_coerce_table_rows_with_report`（`_coerce_table_rows` 保持兼容）；`_audit_deferred_tables`（遗留口径归集为 `E_LEGACY_RULE`）；`audit_case_bundle_report`（`audit_case_bundle` 兼容）；`update_scenario_table_in_db`（以 `report.blocking` 判定，三个返回分支均带 `warnings` 与 `report`；跨表报告按 `ROW_LEVEL_CODES` 去重并回映射提交行号） |
| 4 | `engine/storage/__init__.py` | 修改 | 导出 `audit_case_bundle_report` |
| 5 | `engine/excel_onboarding.py` | 修改 | sheet 报告结构化（新增 `warnings`/`issues`）；返回体新增 `cross_table_warnings`/`cross_table_issues`；逐表 `rebase_table_issues` + `ROW_LEVEL_CODES` 去重；删除硬编码的“订单交期不得早于下单时间”（已由 registry 跨字段规则覆盖） |
| 6 | `engine/contracts.py` | 修改 | `SiteRecord`/`ProductRecord` 的必填、枚举、范围全部派生自 registry；`open_hours_json` 的 JSON 合法性改走 `validate_value` |
| 7 | `engine/scenario_loader.py` | 修改 | `InventoryScaleRule`/`FacilityExpenseSpec`/`EventSpec`/`ScenarioOverlay` 的约束、枚举、默认值派生自 registry |
| 8 | `web/api/routers/projects.py` | 修改 | 预览接口补 `table_meta` 与 `reference_options`（外键候选，去重排序取前 500）；保存接口 422 的 `detail` 补 `warnings` 与 `report`；`import-excel` 返回体补 `cross_table_warnings`/`cross_table_issues`，422 `detail` 补 `warnings` |
| 9 | `web/ui/src/api/types.ts` | 修改 | 新增 `ValidationSeverity`/`ValidationIssue`/`InputValidationReport`/`TableColumnConstraints`/`TableRuleMeta`/`TableCrossFieldRule`/`TableConditionalRule`/`TableMeta`；扩展 `TableColumnSchema`；`TablePreviewResponse` 补 `table_meta`/`reference_options`；`UpdateTableResponse` 补 `warnings`/`report` |
| 10 | `web/ui/src/api/client.ts` | 修改 | 新增 `ApiError`（保留 `status` 与结构化 `detail`，`message` 仍可直接展示） |
| 11 | `web/ui/src/pages/DataStudioPage.tsx` | 修改 | registry 元数据表头（显示名/单位/必填星号/主键徽标）、枚举下拉、外键候选 `datalist`、只读字段、按 `row_index|field` 的单元格级错误/警告高亮、行级问题徽标、按严重级别分组的校验面板（含“其他表体检问题”）、表级“规范字段模型已覆盖/未纳入首期”徽标；422 时从 `ApiError.detail.report` 还原结构化报告 |
| 12 | `tests/test_p31_input_validation.py` | 新建 | 19 项（registry 范围与元数据、稳定错误码、未知列 INFO 聚合、主键冲突整批拒绝、跨字段阻断、条件规则仅 WARNING、外键与 bundle 校验、情景参数对象与嵌套项、行号映射、Pydantic 派生、`validate_value`、既有案例包不被新规则阻断、API 元数据与候选值、阻断保存且库未写入、外键错误定位提交行号、行级 ERROR 时跳过跨表体检、WARNING 不阻断且不重复计数） |
| 13 | `tests/test_excel_onboarding.py` | 修改 | 断言位置由 `cross_table_errors` 调整为 sheet 级结构化问题（契约变化，见 §5.3） |
| 14 | `docs/p3-input-experience-handoff.md` | 修改 | §3.2 “触及文件”清单与实现现状对齐 |
| 15 | `docs/evidence/p31/` | 新增 | 浏览器截图 9 张 + `ui-evidence-run1.json` / `ui-evidence-run2.json` |
| — | `web/ui/tsconfig.app.tsbuildinfo` | 副作用 | `npm run build` 引起的构建产物变化（被 git 跟踪） |

**未产生**：任何 DDL（Q8-A 零破坏，本切片不新增表/列）、schema 版本标记。

### 1.1 本轮变更（2026-12-21 规则修订与回写保护）

| # | 文件 | 类型 | 关键内容 |
|---|---|---|---|
| 16 | `engine/schema_registry.py` | 修改 | `FieldRule.validator`（声明式校验器标识）；`sites.timezone` 声明 `validator="iana_timezone"`；FTL 条件规则 `severity=ERROR`；新增稳定错误码 `E_TIMEZONE`；`describe_table` 输出 `validator` |
| 17 | `engine/validation_service.py` | 修改 | `_iana_timezones()` / `_exec_iana_timezone()` / `_VALIDATORS` / 导入期 `_assert_declared_validators_implemented()`；`_validate_record` 在 pattern 之后执行字段级 `validator`；`ROW_LEVEL_CODES` 含 `E_TIMEZONE` |
| 18 | `engine/contracts.py` | 修改 | `SiteRecord` 新增 `timezone` 的 `field_validator(mode="before")`，只委托 `_validate_value("sites","timezone",…)` |
| 19 | `engine/storage/repository.py` | 修改 | 新增 `_merge_unregistered_csv_columns()`；`update_scenario_table_in_db` 回写 CSV 时改为写出“登记列 + 按主键对齐的未登记列”，无法对齐时抛 `ValueError` 阻止回写（见 §0.3）；P3.1.1 起**禁止按行位置匹配**并补齐缺主键列/空主键/重复主键/遗留表守卫（见 §0.5） |
| 20 | `pyproject.toml` | 修改 | 依赖增加 `tzdata>=2024.1`（IANA 时区库） |
| 21 | `web/ui/src/api/types.ts` | 修改 | `TableColumnSchema` 增加 `validator?: string \| null` |
| 22 | `tests/test_p31_input_validation.py` | 修改 | 由 19 项增至 **22 项**：新增 `test_ftl_zero_capacity_is_blocking_error`、`test_timezone_requires_iana_identifier`、`test_csv_write_back_preserves_unregistered_columns`、`test_csv_write_back_blocked_when_unregistered_columns_cannot_be_aligned`；`test_conditional_rule_is_warning_only` 改为 `test_warning_does_not_block_save`（用 `monkeypatch` 临时降级 FTL 规则验证 WARNING 不阻断）；`test_validate_value_executes_single_field_rule` 增补 timezone 断言 |
| 23 | `scripts/p31_data_health_scan.py` | 新建 | 只读数据体检脚本（规则口径取自 registry，支持 `--json`） |
| 24 | `docs/evidence/p31/` | 新增 | `data-health-2026-12-21.json`、`ui-evidence-run3.json`、`10-lanes-ftl-error.png`、`11-save-blocked-ftl.png`、`12-sites-timezone-error.png`、全量复跑日志 |
| 25 | `docs/implementation-plan.md` | 修改 | P3.1 状态与下一步统一为“已实现、待独立验收”，新增 2026-12-21 修订小节 |

**仍未产生**：任何 DDL、schema 版本标记。

---

## 2. 字段映射表（registry ↔ ORM ↔ CSV ↔ Excel ↔ Pydantic）

registry 字段与 ORM 列在 5 张首期表上**一一对应（双向差集为空）**；CSV/Excel 为交换映射，Pydantic 契约由 registry 派生。

### 2.1 `sites` · 站点主数据（主键 `site_id`；ORM 11 列；CSV `sites.csv`；sheet 站点主数据）

| 字段 | 显示名 | 类型 | 必填 | 约束 | 单位 | ORM |
|---|---|---|---|---|---|---|
| site_id | 站点编码 | string | 是 | 主键 | — | 是 |
| site_name | 站点名称 | string | 是 | — | — | 是 |
| site_type | 站点类型 | string | 是 | enum `SUPPLIER/FACTORY/DC/CROSS_DOCK/CUSTOMER` | — | 是 |
| latitude | 纬度 | float | 是 | `[-90, 90]` | ° | 是 |
| longitude | 经度 | float | 是 | `[-180, 180]` | ° | 是 |
| timezone | 时区 | string | 是 | IANA 校验（`validator="iana_timezone"`，稳定错误码 `E_TIMEZONE`，`ERROR`，区分大小写） | — | 是 |
| open_hours_json | 营业时间 JSON | json | 否 | 必须为合法 JSON | — | 是 |
| dock_gates_count | 装卸月台数 | int | 否 | `>= 0` | — | 是 |
| city / region / country | 城市 / 区域 / 国家 | string | 否 | — | — | 是 |

### 2.2 `products` · 物料主数据（主键 `sku_id`；ORM 8 列；CSV `products.csv`；sheet 物料主数据）

| 字段 | 显示名 | 类型 | 必填 | 约束 | 单位 |
|---|---|---|---|---|---|
| sku_id | 物料编码 | string | 是 | 主键 | — |
| sku_name | 物料名称 | string | 是 | — | — |
| product_family | 物料组 | string | 是 | — | — |
| base_unit | 基准计量单位 | string | 是 | enum `pcs/kg/m3/pallet` | — |
| unit_weight_kg | 单件重量 | float | 是 | `> 0` | kg |
| unit_volume_m3 | 单件体积 | float | 是 | `> 0` | m³ |
| units_per_pallet | 每托盘件数 | float | 是 | `> 0` | 件/托盘 |
| unit_value | 单件货值 | float | 否 | `>= 0` | CNY |

### 2.3 `transport_lanes` · 运输通道与运价（主键 `lane_id`；ORM 16 列；CSV `transport_lanes_and_rates.csv`；sheet 运输通道与运价）

| 字段 | 显示名 | 类型 | 必填 | 约束 | 单位 |
|---|---|---|---|---|---|
| lane_id | 运输通道编码 | string | 是 | 主键 | — |
| origin_site_id / dest_site_id | 起点 / 终点站点 | string | 是 | 外键 `sites.site_id` | — |
| transport_mode | 运输方式 | string | 是 | enum `FTL/LTL/VAN/RAIL/PARCEL` | — |
| vehicle_type | 车型 | string | 是 | — | — |
| rate_type | 计费方式 | string | 是 | enum `PER_KG_WITH_MIN/FIXED_PER_TRIP/DISTANCE_AND_FIXED` | — |
| distance_km | 公路里程 | float | 是 | `>= 0` | km |
| capacity_weight_kg / capacity_volume_m3 / capacity_pallets | 载重 / 容积 / 托盘位上限 | float | 是 | `>= 0` | kg / m³ / 托盘 |
| min_charge_cny / fixed_trip_cost_cny / rate_per_km_cny / rate_per_kg_cny | 最低收费 / 单程固定费 / 每公里费率 / 每公斤费率 | float | 是 | `>= 0` | CNY / CNY/km / CNY/kg |
| transit_hours | 在途时长 | float | 是 | `>= 0` | 小时 |
| cutoff_time_hhmm | 截单时刻 | string | 是 | 正则 `^([01]?\d|2[0-3]):[0-5]\d$` | — |

条件规则：`transport_mode == FTL` 且 `capacity_weight_kg <= 0` → `E_CONDITIONAL`（**ERROR**，阻断保存 / 确认 / 运行；2026-12-21 由 `WARNING` 升级，见 §0.1 与 C5）。

### 2.4 `inventory_policies` · 库存策略（唯一键 `facility_id + sku_id`；ORM 7 列；CSV `inventory_policies.csv`；sheet 库存策略）

| 字段 | 显示名 | 类型 | 必填 | 约束 | 单位 |
|---|---|---|---|---|---|
| facility_id | 设施站点 | string | 是 | 唯一键组成部分；外键 `sites.site_id` | — |
| sku_id | 物料编码 | string | 是 | 唯一键组成部分；外键 `products.sku_id` | — |
| initial_on_hand | 期初库存 | float | 是 | `>= 0` | 件 |
| safety_stock_s | 安全库存 s | float | 是 | `>= 0` | 件 |
| target_max_S | 目标上限 S | float | 是 | `>= 0` | 件 |
| annual_holding_rate | 年持货费率 | float | 是 | `>= 0` | 比率 |
| stockout_penalty_cny_per_unit | 缺货损失单价 | float | 是 | `>= 0` | CNY/件 |

跨字段规则：`target_max_S >= safety_stock_s` → `E_CROSS_FIELD`（**ERROR**）。

### 2.5 `demand_orders` · 客户需求订单（主键 `trace_id`；ORM 6 列；CSV `customer_demand_orders.csv`；sheet 客户需求订单）

| 字段 | 显示名 | 类型 | 必填 | 约束 | 单位 |
|---|---|---|---|---|---|
| trace_id | 订单追溯号 | string | 是 | 主键 | — |
| customer_id | 客户编码 | string | 是 | 外键 `sites.site_id` | — |
| sku_id | 物料编码 | string | 是 | 外键 `products.sku_id` | — |
| order_qty | 订单数量 | float | 是 | `> 0` | 件 |
| order_created_at | 下单时间 | datetime | 是 | ISO-8601 | — |
| customer_due_at | 期望交期 | datetime | 是 | ISO-8601 | — |

跨字段规则：`customer_due_at >= order_created_at` → `E_CROSS_FIELD`（**ERROR**）。

### 2.6 情景参数 `scenario_overlay`（对象 + 3 个子项规则；Pydantic 为映射载体）

| 规则 | 关键字段与约束 |
|---|---|
| `scenario_overlay`（对象） | `scenario_id`（必填）；`description` 默认 `""`；`period_demand_multipliers` / `path_co2_per_unit` 为 `number_map`（值必须为数字，默认 `{}`）；`inventory_multipliers` / `facility_expenses` / `events` 为 `object_list`（默认 `[]`）；`changeover_time_multiplier` 默认 `1.0`、`> 0`；`facility_expenses_mode` enum `append/replace`，默认 `append` |
| `scenario_overlay.inventory_scale_rule` | 匹配维度 `site_type/facility_id/sku_family/sku_id`（均可空）；三个乘子默认 `1.0`、`> 0` |
| `scenario_overlay.event_spec` | `event_id`/`name`/`target_kind`/`target_object` 必填；`event_type` enum `FacilityStateChange/DemandCoefficient/PathStateChange`；`occurrence_type` enum `Date/Delay/Random`（默认 `Date`）；`probability` `[0,1]` 默认 `1.0` |
| `scenario_overlay.facility_expense_spec` | `facility_id` 必填；`expense_type` enum `otherCost/facilityCost/carryingCost`；`value_cny >= 0`；`time_unit` 默认 `day`；`time_period` 默认 `(All periods)` |

### 2.7 Pydantic 契约派生关系

| 契约 | 派生方式 | 备注 |
|---|---|---|
| `engine/contracts.SiteRecord` | 必填/枚举/范围来自 registry；`open_hours_json` 走 `validate_value` | 字段集 8 个，**小于** registry 的 11 个（缺 `city/region/country`），见冲突 C7 |
| `engine/contracts.ProductRecord` | 同上 | 8 字段，与 registry 一致 |
| `engine/scenario_loader.InventoryScaleRule / FacilityExpenseSpec / EventSpec / ScenarioOverlay` | 约束、枚举、默认值来自 registry | — |

---

## 3. 冲突清单与裁决

| # | 冲突 | 裁决 | 影响 |
|---|---|---|---|
| C1 | `products.unit_weight_kg / unit_volume_m3 / units_per_pallet`：旧体检口径 `>= 0`，data-dictionary §2.2 为 `> 0` | 按字典执行 `> 0` | 用户历史工程库中为 0 的记录在**保存/导入时会被阻断**（需修正数据） |
| C2 | 枚举来源分散（Excel 列注释、案例数据、字典），ORM 列无 CHECK 约束 | registry 为唯一约束来源；ORM/CSV/Excel 仅作映射 | 新增枚举值需走 registry 登记 |
| C3 | `demand_orders` 的 data-dictionary 实体含场景维度，ORM 持久化表无 `scenario_id` 列 | registry 按持久化映射建模（6 字段），`source` 注明差异 | 不改表结构（Q8-A） |
| C4 | 唯一键口径 | `sites.site_id`、`products.sku_id`、`transport_lanes.lane_id`、`demand_orders.trace_id` 单列主键；`inventory_policies` 为 `(facility_id, sku_id)` | 首期冲突**整批拒绝**（无覆盖/跳过/合并） |
| C5 | FTL 零载重、timezone 时区库 | **2026-12-21 裁决**：FTL 零载重由 `WARNING` 升级为 `ERROR`（阻断保存 / 确认 / 运行）；`timezone` 接入 IANA 校验（`E_TIMEZONE`，`ERROR`） | 既有案例包与工程库体检 **0 行违规**（见 §0），无需数据修复；`WARNING` 级业务规则当前为空 |
| C6 | 未纳入首期的 15 个实体 | 仍由遗留校验器覆盖，问题归集为 `E_LEGACY_RULE`；表级徽标显示“未纳入首期字段模型（遗留校验）” | 规则迁移列第二批 |
| C7 | `SiteRecord` 字段集小于 registry | registry 为规则权威；契约仅覆盖求解所需子集 | 契约缺字段不产生校验规则 |
| C8 | 行级报告与跨表体检对同一表**重复计数**（UI 实测发现：同一条 `E_CONDITIONAL` 出现两次） | 合并时对已做行级校验的表丢弃 `ROW_LEVEL_CODES`（字段/跨字段/条件/唯一键/未知列），仅保留外键与遗留口径 | 已修复并加回归断言 |
| C9 | 既有验收测试断言旧消息串 `target_max_S < safety_stock_s` | 在 registry 跨字段消息中补技术关系（`目标上限 S 不得小于安全库存 s（target_max_S < safety_stock_s）`），**未改测试** | 消息更长但兼容 |
| C10 | Excel 导入：存在 sheet 级 ERROR 时跳过跨表体检，`cross_table_errors` 为空 | 保留该行为（避免对不完整数据框误报外键）；既有测试断言位置改为 sheet 级结构化问题 | 见 §5.3 |
| C11 | 存在行级 ERROR 时不执行跨表/外键体检 | 保留；需修复后复检 | `rebase_table_issues` 在当前调用路径为恒等映射（防御性保留） |

---

## 4. 校验语义（实现口径）

- 严重级别：`ERROR` 阻断保存/确认/运行；`WARNING` 不阻断但必须展示并留痕（当前写应用日志）；`INFO` 仅提示。
- 稳定错误码：`E_REQUIRED`、`E_TYPE`、`E_ENUM`、`E_RANGE`、`E_FORMAT`、`E_TIMEZONE`（2026-12-21 新增）、`E_DUPLICATE_KEY`、`E_FK_NOT_FOUND`、`E_CROSS_FIELD`、`E_CONDITIONAL`、`E_LEGACY_RULE`、`I_UNKNOWN_FIELD`。
- 声明式校验器：规则**定义**在规范字段模型（`FieldRule.validator`），统一校验服务只维护“标识 → 执行函数”实现表（当前仅 `iana_timezone`）；声明了未实现的校验器时在导入期失败，避免规则被静默跳过。
- 报告结构：`{table, row_id, field, severity, code, message, hint}` + 0 基 `row_index`（提交顺序），前端据此做单元格定位。
- 主键/唯一键冲突：首期整批拒绝。
- 情景参数（`scenario_overlay`）：在规范字段模型规则执行完毕后，追加一次**加载契约一致性复核**（`ScenarioOverlay.model_validate`，Pydantic 错误类型映射到 `E_REQUIRED` / `E_RANGE` / `E_ENUM` / `E_TYPE`，并按 `(table,row_id,field)` 与已有 ERROR 去重），保证**统一校验不阻断 ⇔ 情景可加载**；规则定义仍只在规范字段模型，校验器与 Pydantic 契约都不维护第二份定义（见 §0.5）。
- 运行门禁：P3.1 不实现运行入口；P3.3 硬阻断，无“仍要运行”开关。

---

## 5. 测试命令与实测结果

### 5.1 全量回归

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests" -v --no-header -p no:cacheprovider --durations=10
```

- 历史基线（2026-12-20 记录）：全量 114 项、4 项既有失败（`test_m41_api.py::test_fastapi_end_to_end_workbench_flow`、`test_m51_simio_adapter.py::test_simio_live_mcp_readonly_safety_gate`、`test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines`、`test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`）。**该次基线的命令输出未保存，无法复核**；因此下文所有“既有失败 / 与本次改动无关”的判断，一律限定为**本次复跑观察到的结果**，不再把未能复现的失败永久标记为既有问题。
- 2026-12-21 复跑（最终代码，含真实 GraphHopper 路由服务）：**实际执行的命令与结果见 §5.5.1**（`-q -u`，136 项 / 134 通过 / 2 失败），日志保存在 `docs/evidence/p31/`（`pytest-full-2026-12-21.log`、`pytest-collect-only-2026-12-21.log`、`pytest-two-failures-2026-12-21.log`）。

### 5.2 P3.1 专项

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_p31_input_validation.py" -q
```

结果（2026-12-21，最终代码）：**22 passed**。较 2026-12-20 的 19 项净增 3 项：新增 `test_ftl_zero_capacity_is_blocking_error`、`test_timezone_requires_iana_identifier`、`test_csv_write_back_preserves_unregistered_columns`、`test_csv_write_back_blocked_when_unregistered_columns_cannot_be_aligned`；原 `test_conditional_rule_is_warning_only` 改写为 `test_warning_does_not_block_save`（首期已无 WARNING 级业务规则，用 `monkeypatch` 临时降级 FTL 条件规则验证语义）。

**P3.1.1 之后（2026-12-21，独立验收返修）：28 passed**（22 → 28，净增 6 项）：

- P1-01：`test_csv_write_back_aligns_by_key_when_existing_rows_are_reordered`、`test_csv_write_back_blocked_when_primary_key_column_missing`、`test_csv_write_back_blocked_when_existing_primary_key_blank`、`test_merge_unregistered_columns_guards`；
- P1-02：`test_scenario_overlay_validation_rejects_loader_incompatible_empty_values`、`test_scenario_overlay_validation_matches_loader_contract`（31 组输入双向一致性矩阵）。

回归与反向验证见 §5.6 与 `docs/p3-1-1-review-fixes.md`。

回写相关回归（与既有回写用例一起复跑）：

```powershell
& "...\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_blackbox_invariants.py" "C:\AI\GPT\Anylo\tests\test_project_templates.py" -q -p no:cacheprovider
```

结果：**7 passed**（含既有 `write_back_csv=True` 端到端用例）。

### 5.3 回归修复与复测

| 失败项（首次全量回归） | 原因 | 处理 | 复测 |
|---|---|---|---|
| `test_engine_decoupling.py::test_engine_has_zero_case_hardcoding` | `schema_registry.py` 的字段说明里写了案例站点编码示例 | 改为与案例无关的示例（`S001 / F001 / D001`） | 通过 |
| `test_blackbox_invariants.py::test_online_table_editor_api_validation_persistence_and_sync_protection` | 断言旧消息串 `target_max_S < safety_stock_s` | registry 消息补技术关系（**未改测试**） | 通过 |
| `test_excel_onboarding.py::test_excel_template_validate_commit_and_roundtrip` | 行级 registry 错误在 sheet 级报告，跨表体检被跳过，`cross_table_errors` 为空 | **改测试**：断言 sheet 级 `errors` + 结构化 `issues`（`E_ENUM`/`E_CROSS_FIELD`、行号非空），并断言 `cross_table_errors/warnings/issues` 为空 | 通过 |

复测命令与结果：

```powershell
& "...\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_p31_input_validation.py" "C:\AI\GPT\Anylo\tests\test_excel_onboarding.py" "C:\AI\GPT\Anylo\tests\test_blackbox_invariants.py" "C:\AI\GPT\Anylo\tests\test_engine_decoupling.py" -q --no-header -p no:cacheprovider
```

结果：**30 passed**（19 + 1 + 6 + 4）。

### 5.4 前端构建

```powershell
npm --prefix C:\AI\GPT\Anylo\web\ui run build
```

结果（2026-12-21，最终代码）：`tsc -b && vite build` 成功，产物写入被 gitignore 的 `web/ui/dist`（`index-D8ifhpyB.js` 等）；本轮新增的 `TableColumnSchema.validator` 通过类型检查。

### 5.5 全量回归结果

#### 5.5.1 2026-12-21 复跑（最终代码，权威结果）

命令（仓库根目录、最终工作树）：

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -u -m pytest -q -p no:cacheprovider --durations=10
```

- 运行时间：2026-12-21 05:23:23 → 06:35:37（约 72 分钟）。日志：`docs/evidence/p31/pytest-full-2026-12-21.log`。
- 环境：用户启动的 `anylo-graphhopper` 容器（`127.0.0.1:8989`，`/health=OK`，GraphHopper 9.0，profiles `car/truck`），路由测试走**真实算路**（truck 需 `ch.disable=true`）；本轮**未使用**任何模拟路由插件或地址改写。
- 收集项数：**136**（`pytest --collect-only -q` 逐文件计数合计，见 `docs/evidence/p31/pytest-collect-only-2026-12-21.log`；其中 `tests/test_p31_input_validation.py` 为 22 项）。
- 结果：**134 通过、2 失败**。进度行显示 `[100%]`，short test summary 仅列出下列 2 项 FAILED。
  - 如实说明：该日志末尾**缺少 pytest 的最终计数行**（进程在打印 short test summary 后结束）。因此通过/失败计数由进度行（136 项、其中 2 个 `F`）与 collect-only 计数推导，**未**把缺失的那一行当作证据。
- 失败项（仅表述为**本次复跑观察到的结果**）：
  1. `tests/test_m51_simio_adapter.py::test_simio_live_mcp_readonly_safety_gate`（`@pytest.mark.simio_live`）：`httpx.ConnectError: [WinError 10061] 由于目标计算机积极拒绝，无法连接`——本机 Simio MCP（`localhost:51310`）无监听，而测试期望 `SimioSafetyGateError`。属外部服务依赖，本轮未触及相关文件。
  2. `tests/test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines`：`tests/test_pure_distribution_pipelines.py:70` 断言 `des_data["service_level_summary"]["otif"]` 触发 `KeyError: 'otif'`。**已修复（2026-12-21，方案 A）**：根因是测试断言键名错误，run 摘要的订单级 OTIF 键为 `orders_end_mean`；修复后局部复跑通过，见 §5.5.1.2 与 `docs/p3-1-otif-assertion-fix.md`。
  - 两项均已单独复现，输出见 `docs/evidence/p31/pytest-two-failures-2026-12-21.log`。**不**将其标记为"基线既有失败"：2026-12-20 改动前的基线日志未保存，无法复核（见 §5.1）。
- 路由相关（本轮重点）：`tests/test_routing_and_gfa.py` **5 项全部通过**，含此前因环境阻塞未完成的 `test_routing_and_gfa_api_endpoints`（耗时 2869.97s）；另两项 GFA 测试为 733.04s 与 341.51s。运行期间 GraphHopper 共收到 1766 次 `/route` 请求，其中 51 次带 `calc_points=true`（对应 GIS 折线）。
- 最慢 10 项（`--durations=10`）：2869.97s / 733.04s / 341.51s（三项路由与 GFA），其后为 41.64s（`test_m41_api.py::test_fastapi_end_to_end_workbench_flow`）等，其余均 < 45s。
- 结论：P3.1 相关测试（22 项专项、回写回归 7 项，以及全量中对应文件）在最终工作树上全部通过；全量未出现 P3.1 相关失败。

##### 5.5.1.1 MCP 启动后的补充验证（2026-12-21，局部补跑，未重跑全量）

全量复跑时本机 Simio MCP 未启动，导致第 1 项失败。用户启动 MCP（`localhost:51310`，监听进程 `Simio`）后**只做局部补跑**：

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_m51_simio_adapter.py" -v -p no:cacheprovider --no-header -W ignore::DeprecationWarning
```

- 结果：**6 passed in 5.92s**；其中 `test_simio_live_mcp_readonly_safety_gate` 单独复跑为 **1 passed in 2.70s**（安全门禁按预期抛出 `SimioSafetyGateError`）。证据：`docs/evidence/p31/pytest-simio-mcp-open-2026-12-21.log`。
- 口径：该失败项的根因是**外部服务未启动**，现已消除；**未重跑全量**，因此不把结论改写为"全量 135/136"，而是记录为"全量复跑 134 通过 / 2 失败 + MCP 启动后 Simio 文件 6 项补跑通过"。
- 仍未通过项仅剩 `test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines`（`otif` KeyError），与 MCP 无关；该项已在 §5.5.1.2 修复并复跑通过。
- 附注：本机 `-q` 模式下 pytest 的最终计数行在重定向到文件时会丢失（`--durations` 全量日志与本次 `-q` 补跑均如此），`-v` 模式可正常输出；因此**证据以 `-v` 输出为准**。

##### 5.5.1.2 OTIF 断言修复后的补充验证（2026-12-21，局部补跑，未重跑全量）

第 2 项失败经排查为**测试断言键名错误**（run 摘要的订单级 OTIF 键是 `orders_end_mean`，`otif` 仅为 optimize / variation 的别名），按方案 A 只改测试、不动 API：

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_pure_distribution_pipelines.py" -v -p no:cacheprovider --no-header -W ignore::DeprecationWarning
```

- 结果：**1 passed, 2 warnings in 120.32s**（真实 GraphHopper + CBC）；实测 `orders_end_mean = 1.0 ≥ 0.90`。证据：`docs/evidence/p31/pytest-pure-distribution-2026-12-21.log`。
- 该测试覆盖的 5 条管线（DES 实验 / S&OP 18 月 + IIS / 快循环 + VRP / 真实路网 OD + GFA / 治理 + 分析 + 报告 + 数字孪生）在修复后全部跑通；此前一直卡在第 70 行，后面从未真正执行。
- 详细根因、契约旁证、变更与口径见 `docs/p3-1-otif-assertion-fix.md`。
- 当前状态：全量中仅有的 2 个失败项已分别由 §5.5.1.1、§5.5.1.2 局部补跑消除，**无剩余未通过项**；但**未重跑全量**，因此不写"单次全量 136/136"。

#### 5.5.2 2026-12-20 历史记录（v3 停跑与路由阻塞；已被 §5.5.1 取代）

> 本节为**历史背景**，不作为验收依据；其中"基线既有失败"的表述沿用当时记录，因改动前基线日志未保存而**不可复核**，请以 §5.5.1 的口径为准。2026-12-21 复跑中 `test_routing_and_gfa_api_endpoints` 已通过（真实 GraphHopper），该阻塞已消除。

结论（2026-12-20 记录）：**133 项中 131 项通过、1 项既有失败、1 项因环境阻塞未完成；无新增失败。**

| 范围 | 项数 | 结果 |
|---|---|---|
| 全量 v3（运行至 `test_pure_distribution_pipelines.py`） | 123 | 122 通过；1 失败：`test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines`（基线既有失败，原因见下） |
| `tests/test_solver_backends_and_iis.py`（单独补跑） | 5 | **5 passed**（5.17s） |
| `tests/test_routing_and_gfa.py`（单独补跑） | 5 | 4 通过（模拟基线环境，见下）；1 项 **BLOCKED（环境）**：`test_routing_and_gfa_api_endpoints`（基线既有失败） |

补跑命令：

```powershell
# 求解器后端与 IIS（标准命令）
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_solver_backends_and_iis.py" -v --no-header -p no:cacheprovider

# 路由文件：模拟基线环境（路由服务不可达），插件在工作区、不在仓库内
$env:PYTHONPATH = "<agent workspace>;C:\AI\GPT\Anylo"
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_routing_and_gfa.py" -v --no-header -p no:cacheprovider -p routing_env_plugin
```

与基线对比（改动前 114 项：110 通过 / 4 项既有失败）：改动后**无新增失败**；`test_m41_api`（4 项）与 `test_m51_simio_adapter`（6 项）在 v3 中通过（基线为既有失败，疑与环境相关）。

**v3 停跑原因与证据**

- v3 运行至 92%（123/133）后，在 `tests/test_routing_and_gfa.py` 内约 9 分钟无输出（进程 CPU 约 11%，快照时无已建立的 TCP 连接），手动停止；随后单独补跑该文件。
- 补跑时用 `faulthandler` 抓取线程栈，阻塞点如下：

```
engine/routing/providers.py:258  route            ← GraphHopperProvider.route
engine/routing/providers.py:336  matrix
engine/routing/providers.py:829  get_matrix
engine/routing/gfa.py:552        run_greenfield_analysis
tests/test_routing_and_gfa.py:303 test_gfa_closed_form_two_cluster_and_service_radius
httpcore/_backends/sync.py:128   read             ← 等待 HTTP 响应
```

- 根因（环境）：本机 `127.0.0.1:8989`（GraphHopper 默认地址）被 **Docker Desktop 后端 / WSL relay** 监听（`com.docker.backend` pid 33972、`wslrelay` pid 38656），TCP 握手成功但 HTTP 无响应，每个路由请求都要等到读超时（10s）才回退；GFA 多次调用 `get_matrix`，耗时被数量级放大。`127.0.0.1:5000`（OSRM）无监听。
- 与 P3.1 无关：`engine/routing/*`、`web/api/routers/routing.py`、`web/api/routers/analytics.py`、`tests/test_routing_and_gfa.py` 的最后修改时间均早于本次改动（07:50–14:20；P3.1 文件为 20:47–21:04），本轮未触及这些文件。该文件中的 `test_routing_and_gfa_api_endpoints` 在改动前基线即为既有失败。
- 环境侧排查与复现（均不改仓库代码）：
  - `SSL_CERT_FILE` 指向仅含 1 张证书的 CA 文件，使 httpx 客户端创建从 0.60s 降到 0.01s——可排除 SSL 上下文开销，阻塞点仍在上述 HTTP 读超时。
  - 用工作区内的 pytest 插件（`routing_env_plugin.py`，不在仓库内）把 GraphHopper/OSRM 的**默认**地址改为不可达端口（19991/19992），复现“本机无路由服务”的基线环境：4 项非 API 路由测试 **全部通过**（`test_routing_providers_graphhopper_osrm_and_sqlite_cache`、`test_gfa_closed_form_two_cluster_and_service_radius`、`test_gfa_k_sweep_monotonicity_on_sandbox`、`test_lastmile_vrp_with_routing_service`）。在当前环境（8989 被占用）下这 4 项只是被读超时拖慢，逻辑与基线一致。
  - `test_routing_and_gfa_api_endpoints` 在测试内直接构造 `AppConfig`（地址取默认值 8989），无法用环境变量改写，仍被阻塞；该项在改动前基线即为既有失败（断言 `route_status == "available"`，需要真实路由服务）。
  - 未处置用户环境：未停止或改动 Docker / WSL 相关进程。
- `test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines` 的失败与路由无关：断言 `des_data["service_level_summary"]["otif"]` 触发 `KeyError: 'otif'`（`tests/test_pure_distribution_pipelines.py:70`），在模拟基线环境下同样失败；改动前基线即为既有失败。

### 5.6 P3.1.1 收尾回归（2026-12-21，独立验收返修后）

按验收方要求**不重跑 GraphHopper 全量**，只做局部回归：

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -u -m pytest `
  "C:\AI\GPT\Anylo\tests\test_p31_input_validation.py" `
  "C:\AI\GPT\Anylo\tests\test_excel_onboarding.py" `
  "C:\AI\GPT\Anylo\tests\test_blackbox_invariants.py" `
  "C:\AI\GPT\Anylo\tests\test_engine_decoupling.py" `
  "C:\AI\GPT\Anylo\tests\test_project_templates.py" `
  "C:\AI\GPT\Anylo\tests\test_contracts.py" `
  -o addopts="" -v -p no:cacheprovider --no-header --durations=10
```

- 结果：**48 passed, 15 warnings in 46.10s**（分文件 28 + 1 + 6 + 4 + 1 + 8）。证据：`docs/evidence/p31/pytest-p311-regression-2026-12-21.log`。
- 反向验证（证明新增用例能捕获缺陷）：把两个源文件临时还原为修复前版本后仅跑 6 项新增用例 → **5 failed, 1 passed**（唯一通过的是“乱序必须按主键对齐”用例，用于锁定既有正确行为）；随后恢复修复版本并复跑 48 项全通过。证据：`docs/evidence/p31/pytest-p311-prefix-sensitivity-2026-12-21.log`。
- 口径：全量收集项数由 136 变为 **142**（新增 6 项），但本轮**未重跑全量**，因此不写“单次全量 142/142”。

---

## 6. UI 验证证据

### 6.1 环境与限制（如实记录）

- **内置浏览器（BUA）在本机 viewport 不可用**：`screenshot()` 报 “The BUA page viewport is unavailable for screenshot capture”，`click`/`selectOption` 亦失败；仅 AX 读取与 `evaluate` 可用。因此改用 **Playwright 1.66.1 + 本机 Edge（headless）** 采集真实浏览器渲染证据。
- 后端：`uvicorn web.api.main:app --port 8010`，工程库使用 `output/project.sqlite` 的**副本**（`ANYLO_PROJECT_DB` 指向工作区副本），未写入用户工程库；前端为 `web/ui/dist` 构建产物。采集结束后服务已停止。
- 覆盖范围：`sandbox_24w` / 情景 `Anylo_Sandbox_24W_SIM`。
- 第三轮（2026-12-21）使用**最终代码**重启后端（`ANYLO_AUTO_BOOTSTRAP=0`，runs/exports/路由缓存均指向工作区），GraphHopper 容器（`anylo-graphhopper`，8989 healthy）已由用户启动；采集的保存请求全部被 422 阻断，未写入工程库副本。

### 6.2 断言结果

第一轮（`ui-evidence-run1.json`）：7 项通过；1 项失败为**脚本缺陷**（前 30 行未找到 FTL 行，随后点击已禁用的“放弃改动”超时退出）。

| 断言 | 结果 | 证据 |
|---|---|---|
| 首期表显示“规范字段模型已覆盖 · 主键 …”徽标 | PASS | `01-studio-readonly.png` |
| sites 表头渲染字段名/显示名/单位/必填星号/主键徽标 | PASS（`site_id * 主键 站点编码`；`latitude * 纬度（°）`） | `02-sites-edit-metadata.png` |
| `site_type` 渲染为枚举下拉（5 个枚举值） | PASS | `02-sites-edit-metadata.png` |
| 清空必填字段 → `E_REQUIRED` 并定位单元格 | PASS | `03-sites-required-error.png` |
| 外键候选 `datalist`（单元格为候选输入框） | PASS | `04-inventory-crossfield-error.png`；**候选数量断言已作废**：`ui-evidence-run1.json` 记录的 1140 / 608 属旧实现，已用最终代码重采，见 §6.3 |
| `target_max_S < safety_stock_s` → `E_CROSS_FIELD` 定位单元格 | PASS | `04-inventory-crossfield-error.png` |
| 存在 ERROR 时“保存入库”被 **422** 阻断、面板保留结构化报告 | PASS | `05-save-blocked-422.png` |

第二轮（`ui-evidence-run2.json`，去重修复后）：**6/6 PASS**。

| 断言 | 结果 | 证据 |
|---|---|---|
| 422 阻断后工程库未被写入（`safety_stock_s=160 / target_max_S=416` 仍为原值） | PASS | `ui-evidence-run2.json` |
| FTL 零载重仅 WARNING、体检不阻断、同一问题不重复计数（列表项 = 1） | **历史证据**（规则已于 2026-12-21 升级为 `ERROR`，该截图不再代表当前行为；本轮未重采） | `06-lanes-ftl-warning.png` |
| WARNING 在单元格下方留痕（`E_CONDITIONAL`） | **历史证据**（同上；“同一问题不重复计数”的结论仍有效） | `06-lanes-ftl-warning.png` |
| 纬度 95 → `E_RANGE` 并定位单元格 | PASS | `07-sites-range-error.png` |
| 未纳入首期实体（bom）显示“未纳入首期字段模型（遗留校验）” | PASS | `08-bom-deferred-badge.png` |
| `demand_orders` 显示“规范字段模型已覆盖” | PASS | `09-demand-orders-covered.png` |

> 说明：第二轮首次执行时截图显示同一条 `E_CONDITIONAL` 警告出现两次（行级报告与跨表体检重复计数），据此定位并修复（冲突 C8），重启服务后复测为 1 条；`06-lanes-ftl-warning.png` 为修复后的截图。截图 07/08 右下角残留的提示来自上一步操作（toast 4.5 秒自动消失，脚本连续截图的间隔更短），不代表当前表的状态。
>
> `06-lanes-ftl-warning.png` 与 `ui-evidence-run1/2.json` 仅作为 **2026-12-20 状态的历史记录**；新规则的 UI 表现已在第三轮重采，见 §6.3。

### 6.3 第三轮（2026-12-21 规则修订后，最终代码）

`ui-evidence-run3.json`：**9/9 PASS**（API 5 项 + UI 4 项）。

| 断言 | 结果 | 证据 |
|---|---|---|
| API：外键候选数量按现实现返回（上限 500，`sorted(values)[:500]`） | PASS。实测 `transport_lanes.origin_site_id=30 / dest_site_id=30`、`inventory_policies.facility_id=30 / sku_id=16`、`demand_orders.customer_id=30 / sku_id=16`；`sites` / `products` 无外键候选 | `ui-evidence-run3.json` |
| API：`sites.timezone` 元数据声明 `validator="iana_timezone"`（`severity=ERROR`、必填） | PASS | `ui-evidence-run3.json` |
| API dry_run：FTL 零载重为 `ERROR` 且阻断（`counts.ERROR=1`，同一问题不重复计数） | PASS（问题定位 `row_index=40`、`capacity_weight_kg`） | `ui-evidence-run3.json` |
| API 保存：FTL 零载重被 **422** 阻断 | PASS | `ui-evidence-run3.json` |
| API dry_run：非法 timezone（`CST`）触发 `E_TIMEZONE`（`ERROR`、阻断、定位 `timezone`） | PASS | `ui-evidence-run3.json` |
| UI：FTL 零载重“保存前体检”显示“校验未通过”，`E_CONDITIONAL` 列表项 = 1 | PASS | `10-lanes-ftl-error.png` |
| UI：单元格下方留痕 `E_CONDITIONAL`（“FTL 通道载重上限为 0，无法支撑载重折算与吨公里计费”） | PASS | `10-lanes-ftl-error.png` |
| UI：存在 ERROR 时“保存入库”被阻断（面板“校验未通过（错误 1 项，已阻止写入；存在错误时不可保存、确认或运行）”） | PASS | `11-save-blocked-ftl.png` |
| UI：非法 timezone 触发 `E_TIMEZONE` 并定位单元格 | PASS | `12-sites-timezone-error.png` |

> 第三轮首次执行时“保存被阻断”一项为 FAIL，原因是**取证脚本选择器缺陷**（读取了侧栏 `section` 而非数据工坊面板）；截图 `11-save-blocked-ftl.png` 显示面板与 toast 均已明确阻断，修正选择器后复跑 9/9 PASS。

---

## 7. 已知限制 / 未验证项

**未验证（不得视为 PASS）**

- 全量复跑中的 2 项失败均已消除，**无剩余未通过项**：Simio 实连门禁在 MCP 启动后局部补跑通过（§5.5.1.1）；纯分销全管线的 `otif` KeyError 为测试断言键名错误，按方案 A 修复后局部补跑通过（§5.5.1.2）。**未重跑全量**，因此不写"单次全量 136/136"；改动前基线日志未保存，仍**不能**把任何一项断言为"既有失败"。
- P3.1.1 两项返修后**同样未重跑全量**（验收方明确无需重跑 GraphHopper 全量），只做 48 项局部回归与反向验证（§5.6）；全量收集项数现为 **142**（136 + 新增 6 项），本轮**不写**“单次全量 142/142”。
- P3.1.1 两项修复的**浏览器实测**未做（本轮为后端行为修复，前端未改动；UI 证据沿用 §6.3 第三轮结果）。
- 路由相关测试已全部通过（真实 GraphHopper 环境），**不再存在 BLOCKED 项**；2026-12-20 的阻塞记录保留在 §5.5.2，仅作历史背景。
- Excel 导入弹窗（`ImportExcelProjectModal`）与 Excel 模板下载的**浏览器实测**未做（本轮仅 API 层测试 + 数据工坊页面实测）。
- 主键/唯一键冲突“整批拒绝”的**浏览器实测**未做（仅测试与 API 层验证）。
- 行级问题徽标（“行问题 N”）的触发场景未实测到：跨字段问题归属单元格，不产生行级徽标。
- 多工程 / 多情景切换、`LOK_223` 工程的 UI 未实测。
- 前端无单元测试框架，仅 `tsc -b && vite build` + 浏览器实测。

**行为限制**

- 存在行级 `ERROR` 时不执行跨表/外键体检，需修复后复检。
- `WARNING` 留痕当前只写应用日志，持久化审计随 P3.3。
- 新增枚举/格式/唯一键规则与 `products` 重量体积 `> 0` 可能阻断历史数据保存（见 C1）；2026-12-21 体检确认现有案例包与工程库 0 行违规。
- `timezone` 的 IANA 校验依赖 `tzdata`（已加入 `pyproject.toml` 依赖；本机为 2025.3，598 个时区）；缺失时校验服务在导入期显式报错，不静默跳过规则。
- `WARNING` 级业务规则当前为空（FTL 零载重已升级为 `ERROR`）；严重级别语义保留，`WARNING` 不阻断路径由测试以临时降级方式验证。
- 未纳入首期实体仍走遗留校验器（`E_LEGACY_RULE`）；`engine/sop/contracts.py`、`engine/des/contracts.py` 与 `CaseManifest` 未改为 registry 派生。
- 回写 CSV 时未登记列（如 `demand_wave`）**只读保留**：**只允许按主键对齐，禁止按行位置匹配**（P3.1.1）；按主键从磁盘现有 CSV 取值，不接受提交行覆盖；新增行该列留空；现有 CSV 或提交数据缺主键列、存在空主键或重复主键，以及未纳入规范字段模型的表存在未登记列时，一律抛 `ValueError` → API 400，磁盘文件与工程库均不改动（见 §0.3、§0.5）。未登记列仍未纳入规范字段模型，UI 不展示、不可编辑。
- 遗留表 `benchmarks/bm_t7_lmo_vrp/base/fleets.csv` 含未登记列 `fleet_id`（`fleets` 未纳入首期、无主键）：**回写该表会被 400 阻断**，需先在规范字段模型登记该列或移除未登记列。
- P3.1 未新增任何表/列，schema 版本标记未落地（Q8-A）。
- 内置浏览器截图能力在本机不可用（环境限制）。
- 2026-12-21 起 `anylo-graphhopper` 容器由用户启动并保持 healthy（8989，`/health=OK`、profiles `car/truck`、GraphHopper 9.0）；路由相关测试因此走真实算路（truck 无 CH，需 `ch.disable=true`，单次长距离 `/route` 可达数秒），耗时显著高于路由不可达时的 Haversine 回退环境（见 §5.5.1）。

**回滚风险**

- P3.1 全部改动已纳入基线提交 `14fa3e1`（2026-12-20 22:06），可 `git revert` / `git reset` 回滚；2026-12-21 规则修订与回写保护（registry / 校验服务 / 契约 / repository / 测试 / 文档 / `pyproject.toml` / 体检脚本与证据）**已随本轮提交纳入仓库**（提交主题：`feat(p3.1): tighten product/timezone/FTL rules, preserve unregistered CSV columns`，分支 `codex/continued-development`，哈希以 `git log` 为准）。
- 无 DDL 变更，因此**无需数据回滚**；数据体检为只读扫描，未写入任何数据。
- 回滚回写保护（`_merge_unregistered_csv_columns`）会恢复“回写 CSV 时丢弃未登记列”的旧行为，历史 CSV 中未被登记的列（如 `demand_wave`）在下次回写时会丢失，回滚前应先备份 `cases/**/base/*.csv`。

---

## 8. 未决问题

1. ~~`products` 重量/体积/每托件数由 `>= 0` 收紧为 `> 0` 后，是否对历史工程库做一次性数据体检与修复？~~ **已关闭（2026-12-21）**：只读体检 0 行违规，无需修复；报告 `docs/evidence/p31/data-health-2026-12-21.json`。
2. ~~`timezone` 是否接入 IANA 校验？FTL 零载重是否由 WARNING 升级为 ERROR？~~ **已关闭（2026-12-21）**：均已实现，见 §0 与 C5。
3. ~~是否为当前工作树建立提交基线？~~ **已关闭（2026-12-20）**：基线提交 `14fa3e1`。
4. ~~`demand_orders` 的 `demand_wave` 列未登记在规范字段模型（CSV 有、ORM 无），回写 CSV 时会被丢弃。~~ **已关闭（2026-12-21，用户确认方案 A）**：回写时按主键保留未登记列、新增行留空、无法对齐时显式阻断；见 §0.3 与 §5.2 回归测试。
5. ~~2026-12-21 规则修订是否单独提交？~~ **已关闭（2026-12-21）**：本轮规则修订、回写保护、体检脚本与证据已随本次提交纳入仓库。
6. `demand_wave` 是否在 P3.2 正式登记为规范字段（含枚举/校验与 ORM 列）？当前按“未登记列只读保留”处理，登记需走 Q8-A 迁移流程（新增列 + 旧库升级/回滚/重建验证）。
7. 回写无法对齐未登记列时的 400 提示是否需要前端专门文案（当前直接展示后端 `detail`）？
8. P3.1.1 两项修复（CSV 回写对齐 P1-01、情景参数校验一致性 P1-02）已实现并完成局部回归与反向验证（§0.5、§5.6、`docs/p3-1-1-review-fixes.md`），**待复核**；复核通过后正式关闭 P3.1、进入 P3.2。
9. 遗留表 `fleets`（`benchmarks/bm_t7_lmo_vrp`）的未登记列 `fleet_id` 如何处理：登记为规范字段（需走 Q8-A 迁移流程），还是从案例 CSV 移除？当前回写该表会被 400 阻断（P3.1.1 起）。
