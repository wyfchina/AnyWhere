# Anylo 阶段 4 详细设计规格：本地 Web 分析工作台（M4.1–M4.4）

> **归档声明（2026-12-25）**：本文是阶段 4 的历史设计记录，保留作参考，**不代表当前实现**。其中引用的 `POST /api/runs/fast-loop` 契约已在 NO-First Phase 1 下线。当前架构与路线以 [`no-first-architecture-v2.md`](no-first-architecture-v2.md) 为准；本文不逐行重写。

## 修订记录

| 版本 | 日期 | 作者 | 变更摘要 |
| :--- | :--- | :--- | :--- |
| **v0.1** | 2026-12-11 | Anylo Team | 固化阶段 4（对标 SimAssist）工程规格：纳入 `RunSnapshot` 能力矩阵、厂际/厂内双切面与不定数量 `N` 方案自适应对比、Precision Light / Deep Slate 双主题设计系统、双模 GIS 底座、25–26 张真实 ALX 导出表映射、FastAPI 契约与前后端案例解耦边界（`ADR-P4-01`–`ADR-P4-06`）。 |
| **v0.2** | 2026-12-11 | Anylo Team | M4.1–M4.4 全部落地：补充 `POST /api/studio/calibrate-upload`、OpenStreetMap 免密钥+离线网格双模 GIS、四段式 `trace_id` 横向归因工作区、4 标签页数据工坊（衔接 M3.1–M3.3）以及前后端 Vite 分包与零案例硬编码扫描。 |

---

## 1. 目标与边界

阶段 4 交付可脱离命令行运行的工程分析与多方案对比 Web 工作台（`web/api/` + `web/ui/`），实现从“导入/同步案例 → 派生 `Base + Overlay` 变体 → 触发 L1 快循环 / 蒙特卡洛或导入/导出 anyLogistix 结果 → 不定数量、跨层域多方案对比与四段式 `trace_id` 归因下钻 → 导出 HTML/Excel 汇报产物”的完整闭环。

- **已核验运行环境**：Python 3.12（预装 `fastapi 0.135.2`、`uvicorn 0.42.0`、`python-multipart`、`openpyxl`、`sqlalchemy`、`ortools`）、Node `v26.14.0`、`npm 11.21.3`（无 `pnpm`）。
- **已核验多场景样本差异**：本地 [output/scenarios/runs/](file:///c:/AI/Anylo/output/scenarios/runs) 下 `base`（8 张表）、`shock`（25 张表，含 `Safety Stock Estimation`）、`mitigation`（26 张表，含 `Profit` 时序及 `统计 2`）导出表数量与粒度存在阶段性差异，架构按任意稀疏集合设计，禁止假设场景数量或导出表集合恒定。

---

## 2. 核心架构决策（ADR）

### ADR-P4-01：`RunSnapshot` + 能力矩阵（Capability Matrix）+ 稀疏并集/交集对比
- **背景**：同一场景可由不同引擎（`ALX_SIM`、`L1_FAST`、未来 `L2_SIMIO`）或不同阶段导出表跑出不同完整度的结果；同时用户会在厂际网络层与厂内车间层分别做任意数量 `N` 个方案比选。
- **决策**：
  1. 将 `Scenario`（方案配置）与 `RunSnapshot`（单次运行实绩）分离，每条 `RunSnapshot` 携带正交字段 `scope`（`interplant` / `shopfloor` / `lastmile` / `coupled`）、`backend`（引擎标识）、`native_currency` 与自动扫描出的 `capabilities: list[str]`。
  2. 对比引擎支持 `union`（并集，未导出项显式标为 `NOT_EXPORTED` 且值为 `null`，**严禁补 0**）与 `intersection`（交集，仅保留所有已选运行共有的指标）。

### ADR-P4-02：随方案数量自适应的双模式 UI 对比
- **深度精读模式（对比篮 `N <= 6`）**：列为方案、行为分组指标的精排比较表（首列冻结 + 相对 Benchmark `Δ / Δ%`），配合 P&L 瀑布/分组柱图、多系列时序折线与 Replication 置信带。
- **全景筛选与帕累托模式（`N > 6` 或用户手动切换）**：行列转置排行榜（支持排序、阈值滑块过滤、条件热力条、勾选 Top 方案入篮）+ 帕累托最优前沿散点图（厂际默认 `总成本 vs 服务水平`，厂内默认 `换型耗时 vs 完工产量`）+ Focus+Context 高亮折线图（仅高亮 Benchmark 与悬停/钉选方案，其余降噪为低透明度参考线）。
- **双切面组织**：无论对比篮还是专项分析，均支持按**厂际/末端**、**厂内车间**、**跨层耦合**三切面筛选。

### ADR-P4-03：设计系统与双主题（Precision Light / Deep Slate Dark）
- 默认采用高对比浅灰白工业主题 `Precision Light`（画布 `#F7F8FA`、卡片 `#FFFFFF`、细边框 `#E5E7EB`），支持一键切换 `Deep Slate Dark`（画布 `#0B0F17`、卡片 `#111827`、边框 `#1F2937`），并通过同一套 CSS Variables 同步驱动 ECharts 配色与 GIS 底图风格。
- 主强调色 `#2563EB`，状态语义唯一化（改善/按时 `#059669`、换型/提醒 `#D97706`、缺货/延误/断链 `#DC2626`）；全站数值、货币、百分比与追踪编码统一启用 `tabular-nums`。

### ADR-P4-04：双模 GIS 底图与 4h–16h 公路服务区
- 基于 `Leaflet` 实现双模底图切换：外网可达时加载极简无噪瓦片（Positron / Dark Matter），离线或瓦片超时自动降级至内置离线地理轮廓 + 经纬网格图层，确保工厂、DC、客户站点层级、流向弧线及 **4h / 8h / 12h / 16h 公路服务覆盖圈**（复用 `engine/etl/clustering.py` 或后端统一参数计算）在离线交付环境下完整可用。

### ADR-P4-05：单一计算真相源（Backend Single Source of Truth）
- 前端不单独维护指标汇总、Δ% 差值、帕累托前沿、货币换算或四段式归因聚合逻辑；全部由 `engine/reconcile.py`、`engine/parsers/alx_results.py` 与 `web/api/` 后端输出。

### ADR-P4-06：前后端与案例解耦边界（面向新应用与 Agent 扩展指南）
为了使后续新行业应用或 Agent 能快速复用本工作台而不必修改框架代码，明确如下解耦边界：

| 层次 | 100% 案例无关（Zero Hardcoding）部分 | 显式数据驱动/注册表扩展点 |
| :--- | :--- | :--- |
| **`web/api/` 路由与业务层** | 严禁出现具体案例编码（如工厂、产线、SKU、客户前缀或固定案例名）；通过扫描 `cases/*/case.yaml` 与读取 `project.sqlite` 发现全部实体与枚举。 | 若新增外部数据目录来源，仅需在 `web/api/bootstrap.py` 扩展路径发现或通过 API `POST /api/projects/sync` 注册。 |
| **`engine/parsers/alx_results.py`** | 通过 ALX 工作簿元信息（`Statistics list` / `Chart name`）与统一列结构识别表格，不绑定文件名顺序或实体 ID。 | 中英文自定义表头别名映射（如 `Milk Runs.xlsx`、`装运表.xlsx` 的中文列名）集中维护在解析器顶部别名映射表，新增导出表时只需在该注册表追加映射与 `capabilities` 标签。 |
| **`engine/reconcile.py`** | 通过统一指标注册表与能力交并集逻辑比较任意 `N` 个运行快照，汇率统一读取 `manifest.cny_per_usd`（或调用显式传参）。 | 新增评价指标或新帕累托坐标轴时，只需在指标注册表中声明 `key`、`group`、`scope`、`currency_unit` 与 `better_direction`。 |
| **`web/ui/` 前端组件** | 站点类型渲染、产线列表、产品族筛选、Root Cause 标签均动态消费 API 返回的枚举，不写死任何选项或坐标中心（GIS 视口根据站点经纬度包围盒自动 `fitBounds`）。 | 离线 GIS 矢量底图边界（如扩展到欧洲/北美案例）可通过替换静态 GeoJSON 资产完成，无需改动地图组件逻辑。 |

**新案例 / 新行业一键接入步骤（Agent 操作清单）**：
1. 在 `cases/<new_case>/` 放置标准 `case.yaml` + `base/*.csv` + `scenarios/*.yaml`（可借助 M3.1 ETL 生成）；
2. 调用 `POST /api/projects/sync`（或重启服务触发自动扫描）导入 `project.sqlite`；
3. 打开工作台即可直接渲染 GIS、场景树、快循环与车间/厂际多维对比，无需改动一行 `web/` 或 `engine/` 代码。

---

## 3. ALX 实跑导出表扩展解析规范

针对 `output/scenarios/runs/{base,shock,mitigation}` 实查结果，在保留现有 `AlxScenarioMetrics` 字段向后兼容的前提下扩展如下能力标签（`capabilities`）与解析口径：

| 能力标签（`capability`） | 来源 ALX 表（`Statistics list` / 中文兼容名） | 归属切面 | 提取字段与摘要口径 |
| :--- | :--- | :--- | :--- |
| `pnl` | `Profit and Loss Statement` | `interplant` | 收入、成本分项、净利润、`total_cost`、`pnl_balanced` |
| `inventory` | `Available Inventory` | `interplant` | `inventory_summary`（`mean`/`min`）及按天聚合总可用库存时序 `available_inventory` |
| `safety_stock` | `Safety Stock in Product Units` | `interplant` | `safety_stock_summary`（站点-SKU-周期安全库存推荐均值、最大值、样本数） |
| `service_level` | `ELT Service Level` / `Service Level by Orders` / `Service Level by Products` | `interplant` | `service_level_summary` + `elt_service_level` / `target_service_level` 时序 |
| `lead_time` | `Mean Lead Time` / `Max Lead Time` | `interplant` | `lead_time_summary`（天均值/峰值）+ `Best-Mean-Worst` 多 Replication 置信带 |
| `fulfillment` | `Fulfillment Received (Products On-time)` / `Fulfillment (Late Products)` / `Demand Received (Dropped Products)` | `interplant` | `fulfillment_summary` + `Best-Mean-Worst` 置信带 |
| `orders` | `Orders`（`Custom Table`） | `interplant` | `orders_summary`（总单数、满足单数、未满足单数、期望交期均值） |
| `shipments` | `Shipments Table` / `装运表` / `Milk Runs`（含 `统计 2` 中文列名） | `lastmile` | `shipments_summary`（去重发运数、发运总量、Milk Run 路线数、总里程 km、平均装运时长） |
| `bullwhip` | `Bullwhip Effect` | `interplant` | `bullwhip_summary` + `bullwhip_mean` 时序与置信带 |
| `events_recovery` | `Events Table` / `Recovery Time` | `risk` | `events_triggered_count`、`recovery_summary`（平均/最大恢复天数） |
| `replication_financials` | `Profit` / `Revenue` / `Total Cost`（`History by Replication` / `Best-Mean-Worst`） | `interplant` | `replication_bands`（P10/P50/P90 近似由 Best/Mean/Worst 承载） |
| `shopfloor_lines` | `Production Line Busy Time` / `Idle Time` / `Utilization` / `Production amounts` | `shopfloor` | 按产线汇总 `busy_hours`、`idle_hours`、`utilization`、`orders`、`completed_qty` |
| `shopfloor_changeovers` | `Changeover Time` / `Changeover Cost` | `shopfloor` | `changeover_total_hours`/`cost` + 产线聚合 + `changeover_matrix_stats`（`from_sku → to_sku`） |
| `shopfloor_schedule` | `Production Orders Table` / `Production Orders Schedule Table` | `shopfloor` | 工单完成数、在制数、积压排队单数/小时、时间单调性校验 |
| `carbon` | `Total CO2`（及快循环路由核算） | `lastmile` | `co2_total` |
| `trace_attribution` | 快循环四段式 `orders_trace` | `coupled` | `ON_TIME` / `SHOPFLOOR_*` / `DC_STOCKOUT` / `MISSED_CUTOFF` / `LASTMILE_LATE` 因果链 |

---

## 4. FastAPI 后端 API 契约（`web/api/`）

统一前缀 `/api`，所有聚合统计由 `engine/` 直接产出：

1. **工程与场景管理（`projects.py`）**
   - `GET /api/projects`：列出已入库工程、基础规模统计与关联运行数。
   - `POST /api/projects/sync`：扫描工作区 `cases/` 与 `output/scenarios/runs/` 并幂等同步至 `project.sqlite`。
   - `GET /api/projects/{project_id}/scenarios`：返回场景树（含 `parent_scenario_id`、overlay 摘要及每个场景下挂载的 `RunSnapshot` 列表）。
   - `POST /api/projects/{project_id}/scenarios/derive`：接收参数补丁（需求乘子、库存倍率、换型倍率、事件定义），写入 `scenarios/<id>.yaml` 并同步入库。
   - `GET /api/projects/{project_id}/scenarios/{scenario_id}/tables/{table_name}`：分页预览标准输入数据表。
2. **运行与多维对比（`runs.py`）**
   - `GET /api/runs`：按 `project_id` / `scope` / `backend` 筛选运行快照，返回各自 `capabilities` 覆盖清单。
   - `GET /api/runs/{run_id}`：返回单次运行完整摘要。
   - `POST /api/runs/compare`：入参 `run_ids`（任意长度）、`benchmark_run_id`、`mode`（`union` / `intersection`）、`scope`（`all` / `interplant` / `shopfloor` / `lastmile` / `coupled`）、`currency`（`CNY` / `USD`）；调用 `engine/reconcile.py::compare_run_snapshots`。
   - `POST /api/runs/fast-loop` & `POST /api/runs/monte-carlo`：提交异步任务至本地任务队列，立即返回 `job_id`。
   - `GET /api/projects/{project_id}/scenarios/{scenario_id}/export-alx`：支持 `?fmt=xlsx|sqlite` 下载兼容 ALX 3.4.3 的场景文件。
   - `POST /api/projects/{project_id}/scenarios/{scenario_id}/import-alx-results`：上传多个 `.xlsx` 或 `.zip` 压缩包，后端调用 `parse_alx_results_dir` 解析并存入 `project.sqlite`。
3. **跨层专项分析（`analytics.py`）**
   - `GET /api/analytics/gis`：返回站点经纬度层级、运输弧线及按 `service_area_hours=[4,8,12,16]` 计算的多档公路服务覆盖圈半径与覆盖率。
   - `GET /api/analytics/timeseries`：跨运行叠加对比时序曲线与 Replication 置信带（`available_inventory`、`elt_service_level`、`bullwhip_mean`、`mean_lead_time` 等）。
   - `GET /api/analytics/shopfloor`：多方案厂内产线负荷构成（Busy/Changeover/Idle/Utilization）、工单排队积压与顺序换型矩阵热力数据。
   - `GET /api/analytics/operations`：FTL/LTL 装载率分布、DC 月台等待时间统计与分模式/分产品族 CO₂ 拆解。
   - `GET /api/analytics/traces` & `GET /api/analytics/traces/{run_id}/{trace_id}`：按根因标签分页检索订单追踪台账，并展开四段式因果链节点细节。
   - `GET /api/analytics/reconcile-engines`：针对同一场景对比 `L1_FAST` 与 `ALX_SIM` 偏差（调用 `reconcile_fast_vs_alx`）。
4. **数据工坊与交付物（`studio.py` / `reports.py` / `jobs.py`）**
   - `POST /api/studio/etl-check`、`POST /api/studio/cluster-preview`、`POST /api/studio/calibrate`、`POST /api/studio/calibrate-upload`：分别衔接阶段 3 M3.1–M3.3（支持目录路径或浏览器上传真值 CSV/JSON）。
   - `POST /api/reports/export`：生成自包含浅/深主题友好的多方案对比 HTML 汇报简报（支持浏览器打印 PDF）或 Excel 多 Sheet 核对包。
   - `GET /api/jobs` & `GET /api/jobs/{job_id}`：轮询异步任务进度与产物。

---

## 5. 分批实施与验收门禁（M4.1–M4.4）

| 批次 | 范围 | 核心验收门禁 |
| :--- | :--- | :--- |
| **M4.1** | 阶段 4 Spec + 扩展 ALX 解析器 + 通用对比引擎 + SQLite 异步任务表 + FastAPI 后端 + `tests/test_m41_api.py` | 1. 真实 `base`/`shock`/`mitigation` 解析准确输出差异化 `capabilities`；<br>2. `compare_run_snapshots` 通过并集/交集、不补 0、USD/CNY、`N=10` 帕累托测试；<br>3. FastAPI 全接口 `TestClient` 与零硬编码检查、全仓 `ruff` + `pytest` 通过。 |
| **M4.2** | `web/ui/` 工程搭建、Precision Light / Deep Slate 双主题 Design Tokens、App Shell、任务抽屉、总览与多维自适应对比中心、财务 P&L 与双引擎对账视图 | 构建通过；实际启动本地服务并用内置浏览器检查浅/深主题排版、`base/shock/mitigation` 真实对比与 P&L 图表。 |
| **M4.3** | 双模 GIS（4h–16h 服务圈 + 弧线）、运营与碳排看板、厂内车间负荷/换型热力、四段式 `trace_id` 横向因果下钻 | 内置浏览器验证地图服务圈、快循环触发后四段式 `trace_id` 因果链下钻与零控制台报错。 |
| **M4.4** | 数据工坊（衔接 M3.1–M3.3）、HTML/Excel 交付物下载、FastAPI 静态托管 `web/ui/dist`、全链路回归验收 | 单条 `uvicorn` 命令启动后浏览器完整走通阶段 4 门禁，全仓 `ruff` + `pytest` 全过。 |
