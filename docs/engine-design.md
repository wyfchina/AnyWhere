# Anylo 引擎与集成架构设计（v0.2）

> **依据**：`docs/solution-design.md`（v0.1）、`docs/data-dictionary.md`（v0.4）、`software/extracted/openapi.json`（Server `3.4.6`）、`data/alx_export_template/带产线切换的太阳能板生产.xlsx`（桌面版 `3.4.3` 实测往返模板）。
> **状态声明**：已完成基线契约校验与 `anyLogistix 3.4.3` 导入/实跑/结果回流链路；本版正式落地**引擎代码（`engine/`）与声明式案例包（`cases/`）物理隔离**的松耦合架构。

---

## 1. 核心设计红线：平台与案例彻底解耦

1. **`engine/` 零案例硬编码**：引擎包内任何模块禁止出现具体工厂、仓库、客户、产线或物料业务编码（如特定城市、站点 ID、SKU ID、固定周数等），并通过自动化测试硬性拦截。
2. **声明式案例包 + 非侵入场景补丁（对标 SimPlan `Basic + Config = Scenario`）**：任何行业网络均放在 `cases/<case_id>/`（`case.yaml` + `base/*.csv` + `scenarios/*.yaml`），派生冲击或缓解方案时只写增量补丁，不复制底表、不改引擎代码。
3. **跨引擎与求解后端可插拔**：车间执行层通过 `ShopfloorAdapter` 协议隔离（L0 ALX 回流 / L1 Python 代理 / L2 外部专业软件）；网络层通过 `SimulationBackend` 协议隔离（ALX 文件交换 / 未来 Server OpenAPI / 内层 OR-Tools 快循环）。

```mermaid
flowchart TB
  subgraph CASES["声明式案例包 (cases/<case_id>/)"]
    MANIFEST["case.yaml + base/*.csv\n（主数据/BOM/换型/费率/费用）"]
    OVERLAY["scenarios/*.yaml\n（需求脉冲/Events/库存与换型补丁）"]
  end

  subgraph ENGINE["通用平台引擎 (engine/ - 零案例硬编码)"]
    LOADER["scenario_loader.py\nload_case_scenario() -> CaseBundle"]
    CONTRACT["contracts.py\nPydantic 强校验与守恒检查"]
    EXPORTER["exporters/alx_excel.py\n74-Sheet ALX 3.4.3 导出 + OOXML 兼容补丁"]
    PARSER["parsers/alx_results.py\n基于统计元数据自动解析 ALX 导出表"]
    RECON["reconcile.py\n跨场景 KPI 对比与有效产能回流"]
    ADAPTER["adapters/protocols.py\nShopfloorAdapter & SimulationBackend 协议"]
  end

  MANIFEST --> LOADER
  OVERLAY --> LOADER
  LOADER --> CONTRACT
  LOADER --> EXPORTER --> ALX["anyLogistix 3.4.3 / Server\n(NO / SIM / Risk / LMO)"]
  ALX --> PARSER --> RECON --> OUT["output/ 多场景对比报告 & JSON"]
  PARSER -.->|"shopfloor_capacity_feedback"| LOADER
  ADAPTER -.-> LOADER
```

---

## 2. 目录结构与模块职责

```text
Anylo/
├── cases/
│   └── sandbox_24w/                  # 示例案例包（20供应商×2厂×3DC×5客户×6成品+10原料×24周）
│       ├── case.yaml                 # 案例元数据（时间轴、周期、货币汇率、模板路径）
│       ├── base/                     # 11 份基础表（sites/products/bom/supplier_catalog/...）
│       └── scenarios/                # baseline.yaml / shock_disruption.yaml / mitigation_buffer.yaml
├── engine/
│   ├── __init__.py
│   ├── contracts.py                  # [已实现] 8 张规范化表 Pydantic 校验 + BOM/供应商覆盖与守恒检查
│   ├── scenario_loader.py            # [阶段 1.5] CaseManifest / ScenarioOverlay / CaseBundle 合并加载
│   ├── exporters/
│   │   ├── __init__.py
│   │   └── alx_excel.py              # [阶段 1.5] 通用 ALX 3.4.3 74-Sheet 导出 + OOXML 兼容补丁
│   ├── parsers/
│   │   ├── __init__.py
│   │   └── alx_results.py            # [阶段 1.5] 基于元数据自动解析 ALX 实跑导出并反算产能折减
│   ├── adapters/
│   │   ├── __init__.py
│   │   └── protocols.py              # [阶段 1.5] ShopfloorAdapter 与 SimulationBackend 抽象协议
│   ├── reconcile.py                  # [阶段 1.5] 跨场景 KPI 对比矩阵与 Markdown/JSON 输出
│   └── ai_governance/                # [阶段 3 预留] 分权 AI 诊断/合规/证伪工作台
├── scripts/
│   ├── generate_sandbox_data.py      # 示例案例数据生成入口（调用通用 exporter）
│   ├── build_alx_scenario.py         # 通用 CLI：任意 case + scenario -> ALX 3.4.3 .xlsx
│   ├── parse_and_compare.py          # 通用 CLI：解析多个 ALX 实跑目录 -> 对比报告
│   └── validate_contracts.py         # 通用契约校验 CLI
└── tests/
    ├── test_contracts.py             # 数据契约、74-Sheet 对齐与 OOXML 兼容性测试
    └── test_engine_decoupling.py     # 零硬编码静态守护、异构案例导出、实跑结果解析对比测试
```

---

## 3. 核心接口契约

### 3.1 `scenario_loader.py`（案例与场景补丁加载）
- `CaseManifest`：声明 `case_id`、`horizon_start`、`horizon_weeks`、`timezone`、`currency`、`alx_export_currency`、`cny_per_usd`、`alx_template_path`（默认指向只读 `data/alx_export_template/带产线切换的太阳能板生产.xlsx`）。
- `ScenarioOverlay`：通过轻量 YAML 声明对基础数据的非侵入式修改，支持：
  - `period_demand_multipliers: dict[str, float]`（按周期编码如 `W12` 调整 `Periods.Demand Coefficient`）；
  - `inventory_multipliers: list[InventoryScaleRule]`（按节点类型/ID/物料范围缩放 `safety_stock_s`、`target_max_S`、`initial_on_hand`）；
  - `changeover_time_multiplier: float`（统一缩放换型耗时，用于模拟 SMED/排程优化）；
  - `facility_expenses: list[FacilityExpenseSpec]`（追加或覆盖场地、库存持有与固定运营成本）；
  - `events: list[EventSpec]`（注入 `FacilityStateChange` 停机与自动恢复、`DemandCoefficient` 脉冲、`PathStateChange` 线路中断）；
  - `path_co2_per_unit: dict[str, float]`（按车型配置单位距离 CO₂ 排放系数）。
- `load_case_scenario(case_dir: Path, scenario_name: str = "baseline") -> CaseBundle`：自动加载并合并 `base/` 与补丁；若未显式提供 `sourcing_rules.csv`，依据 `supplier_catalog.csv` 与节点类型地理最近原则自动生成默认寻源规则。

### 3.2 `exporters/alx_excel.py`（通用 ALX 3.4.3 工作簿导出）
- `export_case_to_alx_excel(bundle: CaseBundle, out_path: Path, template_path: Path | None = None) -> Path`：
  - **动态全表映射**：根据 `bundle` 动态填充站点、物料、BOM、周期、产线、换型、库存、寻源、车型/路径/发运、需求、`Facility Expenses` 与 `Events`（当 `bundle.events` 非空时自动切换为已核验的 13 列 `SIM_Risk_Analysis` 格式）。
  - **动态结果看板**：按案例实际产线替换 `Production lines` 过滤器，并从模板最大 `Chart ID + 1` 起顺延追加 `Service Level` 与 `Available Inventory` 结果页，确保导出后可直接观察下游服务水平与库存曲线。
  - **OOXML 兼容后处理（`_patch_ooxml_for_alx`）**：注入 `xl/sharedStrings.xml`、注册 `[Content_Types].xml`、规范 `xl/_rels/workbook.xml.rels` 相对路径、保持 `Apache POI` 应用标识及 `M/d/yy HH:mm:ss` 日期格式。

### 3.3 `parsers/alx_results.py` 与 `reconcile.py`（结果自动回流与对比）
- `parse_alx_results_dir(results_dir: Path, scenario_id: str) -> AlxScenarioMetrics`：
  - 自动跳过 `export-file-type=SCENARIO` 场景输入文件，依据导出表格前 5 行元数据（`Statistics list` / `Chart name`）分派解析，不绑定固定文件名；
  - 提取 `Profit and Loss Statement`（含跨表收支利润守恒检验）、`Production Orders Table`（完工/在制、分厂分产线负荷、排队等待、时间单调性检查）、`Changeover Time` / `Changeover Cost` 以及可选的 `Service Level` / `Available Inventory` / `Total CO2`。
- `build_capacity_feedback_from_alx(metrics: AlxScenarioMetrics, production_lines_df: pd.DataFrame, run_id: str, horizon_weeks: int) -> pd.DataFrame`：
  - 基于 ALX 实跑产线排队与换型损耗，按周期回算 `effective_cap_ratio`，输出符合 `ShopfloorCapacityFeedbackRecord` 契约的回流表。
- `compare_scenarios(metrics_list: list[AlxScenarioMetrics]) -> dict` 与 `render_comparison_markdown(comparison: dict) -> str`：以首个场景为基线计算全量 KPI 差异（`delta` / `delta_pct`）并生成对比报告。

### 3.4 `adapters/protocols.py`（双侧可插拔抽象协议）
- `ShopfloorAdapter`：定义 `level` 与 `run_schedule(orders_df, shopfloor_params) -> tuple[DataFrame, DataFrame]`，统一封装 L0（ALX 原生表解析）、L1（Python 离散事件/排产代理）与未来 L2（Simio / Plant Simulation / MES 回放）。
- `SimulationBackend`：定义 `backend_name`、`prepare_scenario(bundle, work_dir)` 与 `collect_results(results_dir, scenario_id) -> AlxScenarioMetrics`，将当前 `anyLogistix` 文件/库交换与后续 Server OpenAPI、OR-Tools 内层快循环收拢在同一抽象后。

---

## 4. 跨层迭代收敛与 AI 治理边界

1. **闭环一收敛判据（NO ↔ 车间）**：采用阻尼更新 `cap_ratio_next = alpha * observed_effective_ratio + (1 - alpha) * cap_ratio_prev`（默认 `alpha = 0.6`），相邻两轮成本与产量分布变动均小于 `1%` 或达到最大轮次时停止。
2. **跨层守恒与四段归因**：通过 `trace_id` 串联全链，验证总量守恒、单调时间戳链与四段耗时闭合（车间 / 厂际 / DC 月台 / 末端）。
3. **AI 分权与计算归属（阶段 3 预留）**：所有成本、产能、服务水平与路径数值必须由确定性引擎算出；`ai_governance/` 拆分为独立上下文的四模块，规则合规与前提证伪仅拥有**强制质询权**，不拥有商业决策硬否决权。
