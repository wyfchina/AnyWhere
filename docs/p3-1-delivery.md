# P3.1 交付说明 · 规范字段模型 + 统一校验服务

- 日期：2026-12-20
- 仓库 / 分支 / 基线：`C:\AI\GPT\Anylo` · `codex/continued-development` · `1652c58`
- 决策依据：Q1-A（六类实体）、Q2-A（S&OP 四表不纳入首期）、Q6-A（落点 `engine/schema_registry.py`）、Q8-A（零破坏迁移）；评审定稿的运行门禁硬阻断、严重级别语义与冲突整批拒绝
- 状态：**已实现，未提交**（工作树 133 行改动，其中 52 项未跟踪；`git diff --stat` = 81 files, +7626/-2690）
- 证据目录：`docs/evidence/p31/`（9 张浏览器截图 + 2 份断言 JSON）

---

## 1. 变更清单

| # | 文件 | 类型 | 关键内容 |
|---|---|---|---|
| 1 | `engine/schema_registry.py` | 新建 | 唯一业务规则定义来源（仅标准库）。严重级别 `ERROR/WARNING/INFO`；11 个稳定错误码；`FieldRule`/`CrossFieldRule`/`ConditionalRule`/`TableRule`；`TABLES` 共 9 条规则（5 张实体表 + 情景参数对象 + 3 个对象子项）；`APPROVED_TABLE_NAMES`（5 表）、`DEFERRED_ENTITIES`（15 项，含 S&OP 四表）；访问器 `has_table/get_table/get_field/list_table_names/is_deferred`；`describe_table`/`describe_table_meta`；`enum_values()`、`pydantic_field_kwargs()`（供 Pydantic 派生约束） |
| 2 | `engine/validation_service.py` | 新建 | 规则**执行者**。`ValidationIssue`（含 0 基 `row_index`）；`InputValidationReport`（`row_index_map`、`add/extend/by_severity/errors/warnings/infos/blocking/counts/messages/error_messages/warning_messages/to_dict/log_warnings`）；`ROW_LEVEL_CODES`；`coerce_rows`、`validate_frame`、`validate_bundle`、`validate_scenario_overlay`、`validate_value`（供 Pydantic 复用）、`rebase_table_issues`（行号回映射 + 按码去重） |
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

**未产生**：任何 DDL（Q8-A 零破坏，本切片不新增表/列）、schema 版本标记、git 提交。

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
| timezone | 时区 | string | 是 | 仅必填（不校验 IANA 库） | — | 是 |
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

条件规则：`transport_mode == FTL` 且 `capacity_weight_kg <= 0` → `E_CONDITIONAL`（**WARNING**，不阻断）。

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
| C5 | FTL 零载重、timezone 时区库 | FTL 零载重仅 `WARNING`；`timezone` 仅必填、不校验 IANA | 需在 P3.2/后续决定是否升级为 ERROR 或接入时区库 |
| C6 | 未纳入首期的 15 个实体 | 仍由遗留校验器覆盖，问题归集为 `E_LEGACY_RULE`；表级徽标显示“未纳入首期字段模型（遗留校验）” | 规则迁移列第二批 |
| C7 | `SiteRecord` 字段集小于 registry | registry 为规则权威；契约仅覆盖求解所需子集 | 契约缺字段不产生校验规则 |
| C8 | 行级报告与跨表体检对同一表**重复计数**（UI 实测发现：同一条 `E_CONDITIONAL` 出现两次） | 合并时对已做行级校验的表丢弃 `ROW_LEVEL_CODES`（字段/跨字段/条件/唯一键/未知列），仅保留外键与遗留口径 | 已修复并加回归断言 |
| C9 | 既有验收测试断言旧消息串 `target_max_S < safety_stock_s` | 在 registry 跨字段消息中补技术关系（`目标上限 S 不得小于安全库存 s（target_max_S < safety_stock_s）`），**未改测试** | 消息更长但兼容 |
| C10 | Excel 导入：存在 sheet 级 ERROR 时跳过跨表体检，`cross_table_errors` 为空 | 保留该行为（避免对不完整数据框误报外键）；既有测试断言位置改为 sheet 级结构化问题 | 见 §5.3 |
| C11 | 存在行级 ERROR 时不执行跨表/外键体检 | 保留；需修复后复检 | `rebase_table_issues` 在当前调用路径为恒等映射（防御性保留） |

---

## 4. 校验语义（实现口径）

- 严重级别：`ERROR` 阻断保存/确认/运行；`WARNING` 不阻断但必须展示并留痕（当前写应用日志）；`INFO` 仅提示。
- 稳定错误码：`E_REQUIRED`、`E_TYPE`、`E_ENUM`、`E_RANGE`、`E_FORMAT`、`E_DUPLICATE_KEY`、`E_FK_NOT_FOUND`、`E_CROSS_FIELD`、`E_CONDITIONAL`、`E_LEGACY_RULE`、`I_UNKNOWN_FIELD`。
- 报告结构：`{table, row_id, field, severity, code, message, hint}` + 0 基 `row_index`（提交顺序），前端据此做单元格定位。
- 主键/唯一键冲突：首期整批拒绝。
- 运行门禁：P3.1 不实现运行入口；P3.3 硬阻断，无“仍要运行”开关。

---

## 5. 测试命令与实测结果

### 5.1 全量回归

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests" -v --no-header -p no:cacheprovider --durations=10
```

- 改动前基线：全量 114 项，**4 项既有失败**（与本次改动无关）：`test_m41_api.py::test_fastapi_end_to_end_workbench_flow`、`test_m51_simio_adapter.py::test_simio_live_mcp_readonly_safety_gate`、`test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines`、`test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`；其余 110 项通过。
- 改动后（收集 133 项 = 114 + 新增 19）：**结果见 §5.5**。

### 5.2 P3.1 专项

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_p31_input_validation.py" -q
```

结果：**19 passed**。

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

结果：`tsc -b && vite build` 成功（产物写入被 gitignore 的 `web/ui/dist`）。

### 5.5 改动后全量回归最终结果

结论：**133 项中 131 项通过、1 项既有失败、1 项因环境阻塞未完成；无新增失败。**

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

---

## 6. UI 验证证据

### 6.1 环境与限制（如实记录）

- **内置浏览器（BUA）在本机 viewport 不可用**：`screenshot()` 报 “The BUA page viewport is unavailable for screenshot capture”，`click`/`selectOption` 亦失败；仅 AX 读取与 `evaluate` 可用。因此改用 **Playwright 1.66.1 + 本机 Edge（headless）** 采集真实浏览器渲染证据。
- 后端：`uvicorn web.api.main:app --port 8010`，工程库使用 `output/project.sqlite` 的**副本**（`ANYLO_PROJECT_DB` 指向工作区副本），未写入用户工程库；前端为 `web/ui/dist` 构建产物。采集结束后服务已停止。
- 覆盖范围：`sandbox_24w` / 情景 `Anylo_Sandbox_24W_SIM`。

### 6.2 断言结果

第一轮（`ui-evidence-run1.json`）：7 项通过；1 项失败为**脚本缺陷**（前 30 行未找到 FTL 行，随后点击已禁用的“放弃改动”超时退出）。

| 断言 | 结果 | 证据 |
|---|---|---|
| 首期表显示“规范字段模型已覆盖 · 主键 …”徽标 | PASS | `01-studio-readonly.png` |
| sites 表头渲染字段名/显示名/单位/必填星号/主键徽标 | PASS（`site_id * 主键 站点编码`；`latitude * 纬度（°）`） | `02-sites-edit-metadata.png` |
| `site_type` 渲染为枚举下拉（5 个枚举值） | PASS | `02-sites-edit-metadata.png` |
| 清空必填字段 → `E_REQUIRED` 并定位单元格 | PASS | `03-sites-required-error.png` |
| 外键候选 `datalist`（`facility_id` 1140 项、`sku_id` 608 项） | PASS | `ui-evidence-run1.json`（候选数量断言）；`04-inventory-crossfield-error.png`（单元格为候选输入框） |
| `target_max_S < safety_stock_s` → `E_CROSS_FIELD` 定位单元格 | PASS | `04-inventory-crossfield-error.png` |
| 存在 ERROR 时“保存入库”被 **422** 阻断、面板保留结构化报告 | PASS | `05-save-blocked-422.png` |

第二轮（`ui-evidence-run2.json`，去重修复后）：**6/6 PASS**。

| 断言 | 结果 | 证据 |
|---|---|---|
| 422 阻断后工程库未被写入（`safety_stock_s=160 / target_max_S=416` 仍为原值） | PASS | `ui-evidence-run2.json` |
| FTL 零载重仅 WARNING、体检不阻断、同一问题不重复计数（列表项 = 1） | PASS | `06-lanes-ftl-warning.png` |
| WARNING 在单元格下方留痕（`E_CONDITIONAL`） | PASS | `06-lanes-ftl-warning.png` |
| 纬度 95 → `E_RANGE` 并定位单元格 | PASS | `07-sites-range-error.png` |
| 未纳入首期实体（bom）显示“未纳入首期字段模型（遗留校验）” | PASS | `08-bom-deferred-badge.png` |
| `demand_orders` 显示“规范字段模型已覆盖” | PASS | `09-demand-orders-covered.png` |

> 说明：第二轮首次执行时截图显示同一条 `E_CONDITIONAL` 警告出现两次（行级报告与跨表体检重复计数），据此定位并修复（冲突 C8），重启服务后复测为 1 条；`06-lanes-ftl-warning.png` 为修复后的截图。截图 07/08 右下角残留的提示来自上一步操作（toast 4.5 秒自动消失，脚本连续截图的间隔更短），不代表当前表的状态。

---

## 7. 已知限制 / 未验证项

**未验证（不得视为 PASS）**

- 路由相关 1 项测试未完成（环境阻塞，非 P3.1 改动所致）：`test_routing_and_gfa_api_endpoints`（基线既有失败，需要真实路由服务）；其余 4 项在模拟基线环境下通过。全量回归结论为 131/133 通过、1 项既有失败、1 项 BLOCKED，详见 §5.5。
- Excel 导入弹窗（`ImportExcelProjectModal`）与 Excel 模板下载的**浏览器实测**未做（本轮仅 API 层测试 + 数据工坊页面实测）。
- 主键/唯一键冲突“整批拒绝”的**浏览器实测**未做（仅测试与 API 层验证）。
- 行级问题徽标（“行问题 N”）的触发场景未实测到：跨字段问题归属单元格，不产生行级徽标。
- 多工程 / 多情景切换、`LOK_223` 工程的 UI 未实测。
- 前端无单元测试框架，仅 `tsc -b && vite build` + 浏览器实测。

**行为限制**

- 存在行级 `ERROR` 时不执行跨表/外键体检，需修复后复检。
- `WARNING` 留痕当前只写应用日志，持久化审计随 P3.3。
- 新增枚举/格式/唯一键规则与 `products` 重量体积 `> 0` 可能阻断历史数据保存（见 C1）。
- `timezone` 不校验 IANA 时区库；FTL 零载重仅 WARNING。
- 未纳入首期实体仍走遗留校验器（`E_LEGACY_RULE`）；`engine/sop/contracts.py`、`engine/des/contracts.py` 与 `CaseManifest` 未改为 registry 派生。
- P3.1 未新增任何表/列，schema 版本标记未落地（Q8-A）。
- 内置浏览器截图能力在本机不可用（环境限制）。
- 本机 `127.0.0.1:8989` 当前被 Docker Desktop 后端 / WSL relay 占用且不响应 HTTP，路由相关功能（本机调试与测试）会被 10s 读超时拖慢；未做任何处置（见 §5.5）。

**回滚风险（需用户决策）**

- 本切片建立在**未提交的工作树**之上：新增文件（`engine/schema_registry.py`、`engine/validation_service.py`、`tests/test_p31_input_validation.py` 等）为未跟踪文件，**git 无法还原其“改动前”状态**（部分文件如 `engine/excel_onboarding.py` 本身即未跟踪）。
- 无 DDL 变更，因此**无需数据回滚**；代码回滚需依赖实施前备份或先建立提交基线。是否现在提交或另存补丁，请指示。

---

## 8. 未决问题（不阻塞 P3.1 验收）

1. `products` 重量/体积/每托件数由 `>= 0` 收紧为 `> 0` 后，是否对历史工程库做一次性数据体检与修复（或提供迁移脚本）？
2. `timezone` 是否接入 IANA 校验？FTL 零载重是否由 WARNING 升级为 ERROR？
3. 是否为当前工作树建立提交基线（以便后续切片可回滚）？
