# Anylo 阶段 5 详细设计规格：L2 Simio 双向集成、进阶行业契约与 ALX Server 适配器（M5.1–M5.3）

> **归档声明（2026-12-25）**：本文是阶段 5 的历史设计记录，保留作参考，**不代表当前实现**。其中 M5.1 的 Simio Web API / CLI 与 `orchestrator.run_fast_loop` 引用已在 NO-First Phase 1 下线（`engine/contracts_ext/` 与 ALX 导入导出按拍板降级保留）。当前架构与路线以 [`no-first-architecture-v2.md`](no-first-architecture-v2.md) 为准；本文不逐行重写。

## 修订记录

| 版本 | 日期 | 作者 | 变更摘要 |
| :--- | :--- | :--- | :--- |
| **v0.1** | 2026-12-12 | Anylo Team | 固化阶段 5（M5.1–M5.3）工程规格：完成本机 Simio `21.298.57438.0` 双 MCP 与官方模板实测取证；确立基于 `ISA95SchemaProductBasedRoutings.spfx` 的标准 Simio 契约、统一映射核 + 三通道传输、`plan\|sim\|experiment` 三态运行口径、MCP 零覆盖安全门禁（M5.1），以及进阶行业契约 `contracts_ext`（M5.2）与 ALX Server OpenAPI 适配器（M5.3）边界。 |
| **v0.2** | 2026-12-12 | Anylo Team | **M5.1 与 M5.2 落地实现**：交付 L2 Simio ISA-95 映射核、双通道传输、FastAPI `/api/simio/*` 与 CLI；并落地 `engine/contracts_ext/`（循环载具/周转箱回流闭环、批次保质期 FEFO 与损耗引擎、厂内物理搬运折减引擎），补齐各模块 Pydantic 契约及守恒口径。 |
| **v0.3** | 2026-12-12 | Anylo Team | **Simio 真机参考模板搭建与端到端实测完成、M5.3 显式暂缓**：通过 Interactive MCP 在 `Anylo_ISA95_Reference.spfx` 完成属性/扩展列/`MoArrivals`/`Ship`/CSV+WebAPI 双连接器配置与 `run_model_plan` 真机闭环（20/20 工单、总量 `2992.0` 守恒、换型 `2.6667h` 工单与周产能精确一致）；M5.3 按本地桌面版许可路线显式暂缓，阶段 5 核心目标全部收官。 |

---

## 1. 目标、已核验基线与规划边界

阶段 5 在阶段 0–4 已验证底座（`ShopfloorAdapter`、`SimulationBackend`、L1 Python 车间引擎、SQLite 规范工程库与 FastAPI/React 工作台）之上，完成三块核心扩展：
1. **M5.1（L2 Simio 双向集成）**：对齐 `ShopfloorAdapter` 协议交付 `SimioShopfloorAdapter`（`level="L2_EXTERNAL"`），实现“标准 ISA-95/B2MML 映射核 + MCP 直连全自动闭环 + CSV/JSON/Web API 解耦兜底 + 标准数据驱动参考模板”，支持在 `orchestrator.run_fast_loop` 与 Web 工作台中与 L1 热切换及交叉校核。
2. **M5.2（进阶行业模型契约扩展）**：在 `engine/contracts_ext/` 落地循环载具/周转箱回流闭环与批次保质期（FEFO）约束及临期损耗统计，对接 L1/L2 厂内搬运修正。
3. **M5.3（ALX Server OpenAPI 适配器）**：依据 `software/extracted/openapi.json` 实现满足 `SimulationBackend` 协议的 `/open/*` 服务端异步/批跑客户端，面向具备官方授权 Server 实例的团队部署场景。

### 1.1 已核验环境与技术事实 vs 规划设计边界

| 类别 | 状态 | 实测/核验内容 |
| :--- | :--- | :--- |
| **Simio 软件与许可** | 已核验 | 本机安装 `Simio 21.298.57438.0`（`C:\Program Files\Simio LLC\Simio\`），包含 `SimioDocsMcp.exe`、Desktop Interactive MCP（`http://localhost:51310/`，128 个工具）、`SimioReplicationRunner.exe`、`SimioImporterConsole.exe`，具备 RPS / Enterprise 调度表（`Data`/`Output`/`Sequence`）、13 类 Importer 与 8 类 Exporter。 |
| **Simio 导出器边界** | 已核验 | 内置 13 类 Data Importer 包含 `Excel`、`CSV`、`JSON`、`Web API`、`Database` 等；内置 8 类 Data Exporter 包含 `CSV`、`JSON`、`Database`、`Web API`、`XML`、`AVEVA MES`、`Amazon S3`、`Azure Blob`，**不存在 `Excel Data Exporter`**。双向文件解耦必须采用 `CSV` 或 `JSON`。 |
| **Simio 官方 ISA-95 模板** | 已核验 | 实查安装目录 `ProjectTemplates/` 下两份 XML Schema：`ISA95SchemaProductBasedRoutings.spfx` 含 9 张表（含 `WorkInProcess` 与只写输出表 `ManufacturingOrdersOutput`），`ISA95SchemaOrderBasedRoutings.spfx` 含 7 张表（无 `WorkInProcess` 与 `ManufacturingOrdersOutput`，且部分输出列回写 `Routings`）。 |
| **Simio 原生 Logs** | 已核验 | Interactive MCP `get_log_types` 实测支持 15 类原生日志，涵盖 `ResourceUsage`、`ResourceState`、`ResourceCapacity`、`Constraint`、`MaterialUsage`、`TransporterUsage` 等，且 `query_log` 支持 `offset`/`limit` 分页及 `usePlanningLogs`（RPS 排程 vs 仿真日志）切换。 |
| **ALX Server OpenAPI** | 已核验 | [software/extracted/openapi.json](file:///c:/AI/Anylo/software/extracted/openapi.json) 共含 412 个路径，其中 `/open/*` 暴露工程管理（`/open/project/*`）、场景复制、Excel/DB 导入（`/open/import/import-excel`）、实验运行/状态/导出（`/open/experiments/run`、`/open/experiments/status`、`/open/experiments/export-page`）及许可管理（`/open/user/license/pick|drop`）。 |
| **阶段 5 新模块实现** | 规划→执行 | M5.1（映射核、传输层、L2 适配器、`/api/simio/*` 路由、CLI 与单测）在本设计固化后启动开发；M5.2 与 M5.3 按顺序跟进并通过各自测试门禁验收。 |

---

## 2. 核心架构决策（ADR）

### ADR-P5-01：标准 Simio 数据表契约采用 `ISA95SchemaProductBasedRoutings.spfx` 体系
- **决策**：直接选用 Simio 官方 `ISA95SchemaProductBasedRoutings.spfx` 的 **9 张核心表**（`Resources`、`RoutingDestinations`、`Materials`、`MaterialLots`、`ManufacturingOrders`、`Routings`、`BillOfMaterials`、`WorkInProcess`、`ManufacturingOrdersOutput`）+ `ChangeoverMatrix` + 原生 15 类 Logs 作为 Anylo L2 标准表契约。
- **扩展约束**：在 `ManufacturingOrders` 附加跨层溯源扩展列 `TraceId`、`RunId`、`FactoryId`；在 `Resources` 附加 `FactoryId`、`SupportedFamilies`、`DailyShiftHours`、`RateUnitsPerHour`。
- **兼容预留**：支持 `routing_mode="product" | "order"` 参数；默认为 `"product"`（适配批量/重复制造，静态工艺与动态工单隔离，且支持期初 WIP 注入）；若未来遇到按单定制工艺（ETO）工程，可将 `routing_mode` 切换为 `"order"`，仅调整 `Routings` 展开与结果抽取来源，向上契约保持不变。

### ADR-P5-02：统一映射核 + 三通道可插拔传输层（MCP / File / Web API）
- **决策**：将“语义映射与守恒校验”与“物理传输协议”彻底分离：
  1. **唯一映射核**（[simio_isa95_mapper.py](file:///c:/AI/Anylo/engine/adapters/simio_isa95_mapper.py)）：负责 `CaseBundle + plant_production_orders ↔ ISA-95 9 张表 + ChangeoverMatrix + Logs` 的双向映射、`RunId`/`TraceId`/数量守恒校验，以及输出标准化 `(wo_feedback_df, capacity_feedback_df)`。
  2. **通道 1 — MCP 直连（`SimioMcpTransport`）**：基于 Simio Desktop Interactive MCP（默认 `http://localhost:51310/`，JSON-RPC 2.0 over Streamable HTTP/SSE），用于本机高频率“厂际 ↔ 车间 ↔ 末端”自动迭代闭环及 Web 看板 L1/L2 一键交叉校核。
  3. **通道 2A — 离线文件包（`SimioFileTransport`）**：生成版本化 `<exchange_root>/<run_id>/` 目录（`in/*.csv|json` + `manifest.json` + `out/`），对接 Simio `CSV/JSON Data Importer & Exporter`，用于离线交付、跨人员协作与无 MCP 环境兜底。
  4. **通道 2B — Web API 拉推（`SimioWebApiTransport` + FastAPI `/api/simio/*`）**：通过 Anylo FastAPI 暴露分页 `GET /api/simio/runs/{run_id}/tables/{table_name}?offset=&limit=` 与回传 `POST /api/simio/runs/{run_id}/outputs/{artifact_name}`，直接适配 Simio `Web API Importer/Exporter` 的 URL Token（`${run_id}`）与偏移分页协议，支持计划端与车间工作站跨机分离部署。

### ADR-P5-03：三态运行口径 `mode="plan" | "sim" | "experiment"`
- **决策**：`SimioMcpTransport` 与包元数据统一显式支持三种运行口径：
  - `mode="plan"`：面向确定性 APS/RPS 有限产能排程与快速对比；调用 `run_model_plan`（配合 `DisableRandomness=true`），提取规划输出表（兼容 `*_Plan` 列后缀）与 `query_log(..., usePlanningLogs=true)`。
  - `mode="sim"`：面向含设备故障与随机波动的单次高保真仿真；调用 `fast_forward_model`（`DisableRandomness=false`），提取标准输出列与 `query_log(..., usePlanningLogs=false)`。
  - `mode="experiment"`：面向多 Replication 统计实验；调用 `run_experiment` + 轮询 `get_experiment_run_status` + `get_experiment_results` / `get_scenario_response_statistics` 汇总均值与分位统计。

### ADR-P5-04：MCP 自动化安全门禁与零覆盖边界
- **决策**：MCP 直连必须遵守两道不可绕过的安全红线：
  1. **Pre-flight 契约门禁**：写表前先执行 `initialize` → `get_active_model` → `get_properties`，校验 `AnyloContractVersion`（及可选 `expected_model_name`）。若当前 Simio 窗口打开的是任意其他工程或未声明契约版本，立即抛出 `SimioSafetyGateError` 终止，**严禁向无关模型写入或清空任何数据表**。
  2. **内存运行态隔离（零磁盘覆盖）**：数据写入仅作用于 Simio 内存工作区（`set_table_data` / `set_matrix_data`），MCP 传输层**绝不调用任何保存或覆盖 `.spfx` 工程文件的操作**；模型结构修改与快照留存仍由用户在 Simio 桌面端手动保存。

### ADR-P5-05（M5.2 规划）：进阶行业契约扩展（`engine/contracts_ext/`）
- **决策**：保持阶段 1.5 基础 4 张跨层契约表的稳定性，所有高阶物理约束以**可选扩展模块**形式挂载于 `engine/contracts_ext/`，通过案例清单开关或扩展 CSV 自动发现启用：
  1. **循环载具/周转箱回流（Returnable Containers）**：定义容器类型主数据、空箱池安全水位、满箱随货发出、空箱回收提前期及缺箱阻断规则；验证“空箱回收延迟 → 工厂缺箱限产/限发 → 下游缺货”传导。
  2. **批次与保质期（Batch & FEFO）**：定义生产批次号、生产日期/到期日、最小剩余保质期门槛（Min Remaining Shelf-Life）；在库存扣减与发运分配中强制执行先到期先出（FEFO），显式统计临期降级与过期损耗成本。
  3. **厂内物理搬运折减**：从 L2 Simio `TransporterUsage` / `ResourceState`（堵塞/搬运等待）提取实际搬运延迟与有效节拍修正系数，反馈至厂际与月台计划。

### ADR-P5-06（M5.3 规划）：ALX Server OpenAPI 适配器（`engine/adapters/alx_server.py`）
- **决策**：基于已验证的 [software/extracted/openapi.json](file:///c:/AI/Anylo/software/extracted/openapi.json) 实现满足 `SimulationBackend` 协议（并扩展远端提交/状态轮询方法）的 REST 客户端：
  - **认证与许可**：支持 Bearer Token / Basic 认证，并按需调用 `/open/user/license/pick` 与 `/open/user/license/drop` 显式申请/归还 Team License 席位。
  - **执行流**：`/open/project/list` & `/open/project/open-by-name` → `/open/import/import-excel`（上传 `alx_excel.py` 产物）& 轮询 `/open/import/import-status` → `/open/experiments/run` & 轮询 `/open/experiments/status` → `/open/experiments/export-page` 拉回结果交由 `engine/parsers/alx_results.py` 解析。
  - **默认隔离**：未配置合规受许可 Server URL 时默认禁用，所有联调测试以 `@pytest.mark.alx_live` 隔离。

---

## 3. 标准 Simio ISA-95 数据表契约映射规范（M5.1）

### 3.1 输入表与矩阵映射（Anylo `CaseBundle` + `plant_production_orders` → Simio）

| Simio 标准表 / 矩阵 | 主外键与核心列 | Anylo 数据源映射规则 |
| :--- | :--- | :--- |
| **`Resources`** | `ResourceName`（PK）、`ObjectType`、`WorkSchedule`、`Capacity`、`CostRate`、`ChangeoverMatrix` + 扩展 `FactoryId`、`SupportedFamilies`、`DailyShiftHours`、`RateUnitsPerHour` | 来自 `bundle.production_lines`；默认 `ObjectType="SchedServer"`、`Capacity=1`、`ChangeoverMatrix="ChangeoverMatrix"`。 |
| **`RoutingDestinations`** | `ResourceName`（FK → `Resources`）、`Node` | 为每条产线生成目标节点 `Input@<ResourceName>`。 |
| **`Materials`** | `MaterialName`（PK）、`MaterialClass`、`InfiniteAvailability`、`MaterialCost`、`MaterialColor` | 来自 `bundle.products`；`MaterialClass` 标记成品或原材料（参考 `bom.csv` 组件关系）；对未设初始库存策略的纯原料默认 `InfiniteAvailability=True`，成品为 `False`。 |
| **`MaterialLots`** | `MaterialName`（FK）、`LotId`、`Quantity` + `FactoryId` | 来自 `bundle.inventory_policies` 中 `site_type=="FACTORY"` 的 `initial_on_hand` 记录。 |
| **`ManufacturingOrders`** | `Enabled`、`OrderId`（PK）、`MaterialName`（FK）、`ReleaseDate`、`DueDate`、`OrderStatus`、`Priority`、`Quantity` + **`TraceId`**、**`RunId`**、**`FactoryId`** | 1:1 映射 `plant_production_orders`；`ReleaseDate=earliest_start_at`、`DueDate=shopfloor_due_at`、`OrderStatus="New"`。 |
| **`Routings`** | `product` 模式：`RoutingKey`（PK）、`Sequence`、`MaterialName`、`RouteNumber`、`SetupTime`、`ProcessTime`、`FactoryId`、`ResourceName`<br>`order` 模式：追加 `OrderId`、`OperationNumber` | 依据 `products.product_family` 匹配工厂可用产线，按 `60.0 / rate_units_per_hour` 计算单件 `ProcessTime`（分钟）。 |
| **`BillOfMaterials`** | `RoutingKey`（FK → `Routings`）、`ComponentMaterial`、`RequiredQuantity`、`RequiredLotId`、`MaterialUse` | 将 `bundle.bom` 关联至对应成品的各 `RoutingKey`，`MaterialUse="Consume"`。 |
| **`WorkInProcess`** | `OrderId`（FK）、`CurrentRouteNumber`、`CurrentResource`、`FractionOfSetupCompleted`、`CompletedQuantity`、`AccruedCost` | 从 `shopfloor_params.get("wip_snapshot")` 注入；常规空窗仿真输出标准 6 列空表。 |
| **`ChangeoverMatrix`** | 行列均为 SKU 集合 | 来自 `bundle.changeover_matrix`，对角线恒为 `0.0`，未配置项默认为 `0.0` 分钟。 |

### 3.2 输出表、原生日志与跨层反馈映射（Simio → Anylo `2A / 2B`）

| Simio 输出表 / 原生 Log | 提取关键字段 | 回写 Anylo 契约表与校验规则 |
| :--- | :--- | :--- |
| **`ManufacturingOrdersOutput`**（及 `ManufacturingOrders` 回写状态） | `OrderId` / `OrderId_Plan`、`ScheduledResource` / `*_Plan`、`ScheduledStartTime` / `*_Plan`、`ScheduledEndTime` / `*_Plan`、`ScheduledQuantity` / `*_Plan`、`RunId` | 1. 强校验 `RunId`（若存在）与当前 `package.run_id` 一致；<br>2. 强校验输出覆盖全部输入 `wo_id`；<br>3. 计算 `actual_start_at`、`actual_finish_at`、`completed_qty`、`queue_wait_minutes`、`delay_minutes`，全部写入 `shopfloor_wo_feedback`（`adapter_level="L2_EXTERNAL"`）。 |
| **`ResourceUsage` / `ResourceState`** | `ResourceName`、`OrderId`/`EntityName`、`UsageType`/`StateName`、`StartTime`、`EndTime`/`DurationMinutes` | 按工单提取换型时长 `changeover_minutes`（含 Setup/Changeover 状态），按产线+周期汇总 `changeover_loss_hours` 与故障停机 `downtime_loss_hours`。 |
| **`ResourceCapacity`** | `ResourceName`、`PeriodId`（或时间窗）、`NominalHours`/`ScheduledCapacityHours` | 优先取日志名义可用工时，缺省时由 `daily_shift_hours * 7` 补齐，生成 `shopfloor_capacity_feedback`（严格保证 `changeover + downtime < nominal_cap_hours`、`effective_cap_ratio in [0.05, 1.0]`）。 |
| **`Constraint` / `MaterialUsage` / `TransporterUsage`** | `OrderId`、`ConstraintType`/`Reason`、`WaitMinutes`/`DelayMinutes`、`WaitingMaterial` | 按优先级 **`BREAKDOWN` → `MATERIAL_SHORT` → `WIP_BLOCK` → `CHANGEOVER` → `NONE`** 自动推导 `delay_reason_code`，确保与阶段 4 四段式 `trace_id` 归因树直接兼容。 |

---

## 4. 标准数据驱动 Simio 车间参考模板规范

基于 `C:\Program Files\Simio LLC\Simio\ProjectTemplates\ISA95SchemaProductBasedRoutings.spfx` 衍生标准模板（建议团队在 Simio Desktop 另存为 `data/simio_template/Anylo_ISA95_Reference.spfx`），需满足以下最小可校验清单：

1. **模型属性安全标记**：在 Model Definitions → Properties 新增 String Property `AnyloContractVersion`，默认值设为 `"1.0"`（供 `SimioMcpTransport` Pre-flight 门禁校验）。
2. **标准扩展列**：
   - `ManufacturingOrders` 增加 `TraceId`（String）、`RunId`（String）、`FactoryId`（String），并在 `ManufacturingOrdersOutput` 透传 `RunId`（可选，若带入则在解析端执行强匹配校验）。
   - `Resources` 增加 `FactoryId`（String）、`SupportedFamilies`（String）、`DailyShiftHours`（Real）、`RateUnitsPerHour`（Real）。
3. **自动创建与运行逻辑**：使用模板原生 `SchedSource` / `SchedServer` / `SchedSink` 及 `ObjectType` 自动建表实例能力（Auto-Create Instances），将 `WorkSchedule`、`ChangeoverMatrix`、`RoutingDestinations`、`BillOfMaterials` 全部绑定至数据表行，实现“不改模型图形即可靠数据表驱动不同工厂规模”。
4. **双连接器预绑**：
   - **CSV 连接器组**：全部 8 张输入表与 `ChangeoverMatrix` 绑定 `CSV Data Importer`（相对/配置目录 `in/`）；`ManufacturingOrdersOutput` 及 6 张 Logs 绑定 `CSV Data Exporter`（目录 `out/`）。
   - **Web API 连接器组**：配置统一 Token `apiBaseUrl` 与 `runId`，`Web API Data Importer` 分页参数设为 `limit` + `offset` 指向 `GET ${apiBaseUrl}/api/simio/runs/${runId}/tables/${table}?offset={offset}&limit={limit}`；`Web API Data Exporter` 以 `POST` 指向 `${apiBaseUrl}/api/simio/runs/${runId}/outputs/${table}`。

---

## 5. 分批实施与验收门禁（M5.1–M5.3）

| 批次 | 核心模块 | 验收门禁 |
| :--- | :--- | :--- |
| **M5.1（当前批次）** | - [engine/adapters/simio_isa95_mapper.py](file:///c:/AI/Anylo/engine/adapters/simio_isa95_mapper.py)<br>- [engine/adapters/simio_transports.py](file:///c:/AI/Anylo/engine/adapters/simio_transports.py)<br>- [engine/adapters/simio_shopfloor.py](file:///c:/AI/Anylo/engine/adapters/simio_shopfloor.py)<br>- `engine/storage/repository.py::save_shopfloor_run_to_db`<br>- [web/api/routers/simio.py](file:///c:/AI/Anylo/web/api/routers/simio.py)<br>- [scripts/run_simio_exchange.py](file:///c:/AI/Anylo/scripts/run_simio_exchange.py)<br>- [tests/test_m51_simio_adapter.py](file:///c:/AI/Anylo/tests/test_m51_simio_adapter.py) | 1. 零案例硬编码扫描（`test_engine_decoupling.py`）与全量 `ruff` 通过；<br>2. `build_isa95_package` + `parse_isa95_outputs` 在 `sandbox_24w` 与异构案例下通过 `validate_canonical_dataset` 6/6；<br>3. `SimioMcpTransport`（Mock）验证安全门禁零污染阻断、`plan\|sim\|experiment` 三模式与分页日志，且绝无保存 `.spfx` 调用；<br>4. `SimioFileTransport` + `orchestrator.run_fast_loop` 跑通 L2 热插拔收敛与 L1/L2 对账；<br>5. FastAPI `/api/simio/*` 走通分页拉取、结果回传与 `project.sqlite` 落库。 |
| **M5.2** | - [engine/contracts_ext/containers.py](file:///c:/AI/Anylo/engine/contracts_ext/containers.py)（周转箱/托盘回流）<br>- [engine/contracts_ext/batch_fefo.py](file:///c:/AI/Anylo/engine/contracts_ext/batch_fefo.py)（批次与保质期）<br>- [engine/contracts_ext/intralogistics.py](file:///c:/AI/Anylo/engine/contracts_ext/intralogistics.py)（厂内搬运折减）<br>- [scripts/run_contracts_ext.py](file:///c:/AI/Anylo/scripts/run_contracts_ext.py)<br>- [tests/test_m52_contracts_ext.py](file:///c:/AI/Anylo/tests/test_m52_contracts_ext.py) | 1. 复现“空箱回流延迟导致下游发运推迟或阻断”且严格满足箱数守恒（`initial + bought - attrition == ending_empty + ending_in_transit`）；<br>2. 复现“严格 FEFO 出库优先于 FIFO、最小剩余保质期门槛拒收、临期折价与过期报废”且质量守恒误差 `< 1e-4`；<br>3. 从 Simio `TransporterUsage` 日志提取拥堵工时并安全叠加折减至 `shopfloor_capacity_feedback`。 |
| **M5.3（显式暂缓）** | - `engine/adapters/alx_server.py`（`/open/*` OpenAPI 客户端）<br>- `tests/test_m53_alx_server.py`（Mock 单元 + `@pytest.mark.alx_live`） | **当前路线显式暂缓**：用户侧采用本地受许可 `anyLogistix 3.4.3 Professional Desktop` + `Simio 21 Desktop`，不引入 Server 版；保留 `software/extracted/openapi.json` 规范接口清单一览以备未来部署官方 Server 时启用。 |
