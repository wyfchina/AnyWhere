# Anylo 阶段 3 企业级数据管道与校准引擎规格说明书（v0.2 Spec）

> **归档声明（2026-12-25）**：本文是阶段 3 的历史设计记录，保留作参考，**不代表当前实现**。其中引用的旧厂际快循环入口（`run_fast_loop`）已在 NO-First Phase 1 下线。当前架构与路线以 [`no-first-architecture-v2.md`](no-first-architecture-v2.md) 为准；本文不逐行重写。

> **当前版本**：`v0.2`（`2026-12-10`）
> **依据文档**：`docs/roadmap.md`（v1.0，阶段 3）、`docs/data-dictionary.md`（v0.4）、`docs/engine-design.md`（v0.2）及本机 Python 3.12 环境包清单。
> **状态声明**：本文档为阶段 3 的**正式工程规格说明书（Spec）与架构决策留痕（ADR）**。阶段 0 ~ 2 基线（含 21 项回归测试）为**已核验事实**；本文档定义的接口、模型与门禁为**待实施规划设计**，评审确认后按 `M3.1 → M3.2 → M3.3` 分批开发。

---

## 版本变更记录（Revision History）

| 版本 | 日期 | 变更摘要 | 留痕目的 |
| :--- | :--- | :--- | :--- |
| `v0.1` | `2026-12-10` | 阶段 3 初始方案设计：确立 `engine/etl/` 声明式清洗、`engine/etl/clustering.py` ABC×XYZ 产品聚类与加权地理聚类、`engine/calibration/` 历史年度基线校准与 `M3.1~M3.3` 分批规划 | 搭建阶段 3 与 `docs/roadmap.md` 对齐的初始工程蓝图 |
| `v0.2` | `2026-12-10` | 补充跨行业普适化 Spec 与架构决策留痕（`ADR-P3-01`~`ADR-P3-05`）：引入 `hard_partition_cols` + `pinned_ids`、`SourceSpec` glob 分片 + `JoinSpec` 装配 + `TransformHook`、两级 `(sku_id, raw_unit)` 换算、可插拔 `DemandClassifier`（`xyz_cv` + `adi_cv2`）、参数化 `Haversine`/外部距离矩阵、`bom_affinity_mode` 与 `cross_bom_mix_rate`、默认 `outlier_action="flag"` 及可配置 `CalibrationConfig` | 固化接口契约、参数默认值与 Out-of-Scope 边界，确保跨行业落地与后续返工重构目标明确 |

---

## 0. 架构决策留痕（ADR-P3-01 ~ ADR-P3-05）

为确保平台跨行业可迁移（离散制造、冷链/医药、备件 MRO、大客户电商/KA 履约、项目制大单）并在未来扩展或重构时保持目标明确，锁定以下 5 项设计决策：

| 决策编号 | 隐性假设与失效反例 | 已锁定规格方案 | 明确不做（Out of Scope）与重构触发条件 |
| :--- | :--- | :--- | :--- |
| **ADR-P3-01**<br>通用隔离与保底机制 | 原设计把聚类分层键写死为 `product_family` / `service_tier`。在**冷链**（常温/冷藏/冷冻混并致温层失真）、**危化品**、**轻重泡货混并**及**专属 KA 大客户**下直接失效 | 取消写死分层键，统一改为配置化 **`hard_partition_cols`**（任意分组隔离列列表）+ **`pinned_ids`**（强制独立保留、不参与合并的核心 SKU / KA 客户白名单） | 暂不做自动无监督发现隐性温层标签；要求源表显式携带需隔离的属性列 |
| **ADR-P3-02**<br>多源装配与两级单位换算 | 原设计假设 1 张 ERP 源表直接对应 1 张目标表且用全局单位换算。真实 SAP/WMS 常见**订单头+行表拆表**、按月分片文件，且箱/托换算通常按 **SKU 专属** | 1. 单位换算改为**两级查表**：优先命中 `(sku_id, raw_unit)` 专属换算表，未命中再回退全局单位表；<br>2. 在 `EtlMappingConfig` 增加 `glob` 多文件拼接、`JoinSpec` 声明式装配及 `TransformHook` Python 钩子 | 暂不内置完整 SQL 方言引擎或复杂多对多图映射；若后续需要连接实时 SAP RFC/CDC 流，触发迁移至专用数据连接器 |
| **ADR-P3-03**<br>可插拔需求分类与球面距离 | 仅用 `ABC × XYZ(CV)` 在**备件/长尾工业品**（大量 `CV > 1.5` 间歇需求）上失去区分度；跨国场景下固定 `111/95 km` 局部平面近似与 `55 km/h` 车速失真 | 1. 引入 `DemandClassifier` 协议，原生内置标准 **`xyz_cv`** 与间歇需求 **`adi_cv2`**（Syntetos-Boylan 四象限）双策略；<br>2. 距离统一改用 **Haversine 球面大圆距离**，`speed_kmh` 与 `circuity_factor` 全部参数化，并支持加载外部真实路网距离矩阵 | 暂不依赖在线 OSRM/地图 API 实时算路（受无网沙箱边界限制）；外部矩阵以离线 CSV/Parquet 注入 |
| **ADR-P3-04**<br>BOM 亲和度与混并监测 | 产品聚类只按销售特征合并，会把依赖完全不同关键原料的成品混为一谈，导致原料断供仿真误伤 | 当案例包含 BOM 时，提供 `bom_affinity_mode`（`none` / `signature` 纳入硬隔离特征 / `warn_only`），并在保真度报告增设 **`cross_bom_mix_rate`** 指标 | 暂不做基于图神经网络的多阶替代 BOM 图聚类；当前面向单层或展平 BOM 亲和度 |
| **ADR-P3-05**<br>极值保护与零静默丢失 | 全局 `Z-Score`/`IQR` 截断会把**双十一大促**或**工程项目大单**误杀为脏数据，严重低估峰值风险 | `cleaning_policies.outlier_action` **默认设为 `"flag"`**（仅标警、不自动改动或删除），支持按 `(sku_id, period_or_wave)` 分组检测并配置 `outlier_exempt_waves` 豁免大促波次 | 只有违反物理或外键常识的数据（负库存、非正订单量、孤儿外键、无法解析日期）才允许默认 `quarantine` |

---

## 1. 阶段 3 总体数据流与依赖红线

```mermaid
flowchart LR
  RAW["异构 ERP / WMS / MES 导出\n(单文件 / glob 分片 / SQLite)"] --> ASM["数据源加载与 Join 装配\n(SourceSpec + JoinSpec + pre_clean Hook)"]
  ASM --> CLN["两级换算 + 5 类脏数据检测与隔离\n(UnitConversion + Cleaners + post_clean Hook)"]
  CLN -->|"quarantine_*.csv + 体检报告"| AUD["数据质量审计\n(零静默丢弃)"]
  CLN -->|"规范全量表 / CaseBundle"| CLU["可配置分层聚类降维\n(ProductClusterConfig + CustomerClusterConfig)"]
  CLU -->|"代表族 CaseBundle +\n反解权重表 + 保真度报告"| DB[("project.sqlite /\ncases/<case_id>/")]
  HIST["历史运营真值基准\n(period_actuals + cost_actuals)"] --> CAL["误差分解与可配置参数校准\n(CalibrationEvaluator + CalibrationConfig)"]
  DB -->|"FastLoopResult / AlxScenarioMetrics"| CAL
  CAL -->|"校准签收单 +\ncalibrated_baseline.yaml"| DB
```

- **零新增包约束**：全部逻辑严格使用已核验的 `numpy`、`scipy`、`pandas`、`pydantic`、`pyyaml`、`openpyxl`、`sqlalchemy`（不依赖 `scikit-learn`）。
- **零案例硬编码**：`engine/etl/` 与 `engine/calibration/` 内严禁出现任何案例站点、产线或物料 ID，持续受 [test_engine_decoupling.py](file:///c:/AI/Anylo/tests/test_engine_decoupling.py) 静态扫描约束。

---

## 2. 声明式脏数据 ETL 引擎规格（`engine/etl/`）

### 2.1 配置数据模型精确 Spec（`engine/etl/config.py`）

#### A. `SourceSpec`（单表与分片读取）
| 字段 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `source_id` | `str` | 必填 | 数据源逻辑标识（供 `JoinSpec` 与映射引用） |
| `target_table` | `str \| None` | `None` | 若直通写入某规范表则为目标表名（如 `demand_orders`）；若仅作为 Join 维表/行表则为 `None` |
| `path` | `str` | 必填 | 文件路径或 `glob` 通配符（如 `raw/orders_*.csv`） |
| `format` | `Literal["csv", "xlsx", "sqlite"]` | `"csv"` | 源格式（`xlsx` 读取 `sheet_name`，`sqlite` 读取 `sql_table`） |
| `sheet_name` | `str \| int` | `0` | Excel 工作表名或索引 |
| `sql_table` | `str \| None` | `None` | SQLite 源表名 |
| `encoding` | `str` | `"utf-8"` | CSV 编码（支持 `utf-8-sig`/`gb18030`） |

#### B. `JoinSpec`（声明式多表装配）
| 字段 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `target_table` | `str` | 必填 | 装配产物写入的目标规范表（如 `demand_orders`） |
| `left_source_id` | `str` | 必填 | 左表 `source_id` |
| `right_source_id` | `str` | 必填 | 右表 `source_id` |
| `left_on` | `list[str]` | 必填 | 左表关联键列表 |
| `right_on` | `list[str]` | 必填 | 右表关联键列表 |
| `how` | `Literal["inner", "left"]` | `"left"` | 连接方式；未命中时由下游外键检查进入隔离 |
| `suffixes` | `tuple[str, str]` | `("", "_r")` | 同名列后缀 |

#### C. `UnitConversionSpec`（两级单位换算）与 `CurrencyRateSpec`
- **`UnitConversionSpec`**：
  - `sku_col: str | None = "sku_id"`（用于查询 SKU 专属换算）；
  - `unit_col: str | None = None`（明细行计量单位列名；为空时视作已是目标单位）；
  - `qty_cols: list[str] = ["order_qty"]`（需按换算系数缩放的数量列）；
  - `target_unit: Literal["pcs", "kg", "m3", "pallet"] = "pcs"`；
  - `sku_unit_factors: dict[str, dict[str, float]] = {}`（一级精确匹配：`sku_id -> {raw_unit: factor_to_target}`）；
  - `global_unit_factors: dict[str, float] = {"pcs": 1.0}`（二级全局回退：`raw_unit -> factor_to_target`）；
  - `unknown_unit_action: Literal["quarantine", "flag"] = "quarantine"`。
- **`CurrencyRateSpec`**：
  - `target_currency: str = "CNY"`；
  - `currency_col: str | None = None`；
  - `amount_cols: list[str] = []`；
  - `rates_to_target: dict[str, float] = {"CNY": 1.0, "USD": 7.2, "EUR": 7.8}`。

#### D. `CleaningPolicySpec`（脏数据清洗策略）
| 字段 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `orphan_action` | `Literal["quarantine", "flag"]` | `"quarantine"` | 外键孤儿（未知客户/SKU/站点）处理策略 |
| `geo_missing_action` | `Literal["lookup_then_quarantine", "lookup_then_flag"]` | `"lookup_then_quarantine"` | 坐标缺失/越界先查城市词典，仍失败时的动作 |
| `negative_stock_action` | `Literal["clamp_zero", "quarantine", "flag"]` | `"clamp_zero"` | 负初始库存/安全库存处理动作 |
| `non_positive_qty_action` | `Literal["quarantine", "flag"]` | `"quarantine"` | 订单量 `<= 0` 的物理非法行处理动作 |
| `due_before_create_action` | `Literal["clamp_due", "quarantine", "flag"]` | `"clamp_due"` | `customer_due_at < order_created_at` 处理动作 |
| `default_lead_time_hours` | `float` | `48.0` | 当启用 `clamp_due` 时的默认交期跨度（小时） |
| `outlier_method` | `Literal["none", "modified_zscore", "iqr"]` | `"modified_zscore"` | 订单量极值检测算法 |
| `outlier_threshold` | `float` | `4.5` | 修正 Z-Score 阈值（或 IQR 倍数 `3.0`） |
| `outlier_group_cols` | `list[str]` | `["sku_id"]` | 分组统计维度（如 `["sku_id", "demand_wave"]`） |
| `outlier_exempt_waves` | `list[str]` | `[]` | 豁免极值检测的业务波次标签（如 `["PROMO_1111"]`） |
| `outlier_action` | `Literal["flag", "cap", "quarantine"]` | `"flag"` | **默认仅标记复核，不自动改数或丢弃大单** |

#### E. `EtlMappingConfig`（顶层配置）
包含：`case_manifest: CaseManifest`、`sources: list[SourceSpec]`、`joins: list[JoinSpec] = []`、`column_mappings: dict[str, dict[str, str]] = {}`、`defaults: dict[str, dict[str, Any]] = {}`、`unit_conversions: dict[str, UnitConversionSpec] = {}`、`currency_conversions: dict[str, CurrencyRateSpec] = {}`、`geo_lookup_path: str | None = None`、`cleaning: CleaningPolicySpec = CleaningPolicySpec()`。

### 2.2 可插拔 `TransformHook` 协议与 `EtlRunResult`
- **钩子签名**：`TransformHook = Callable[[dict[str, pd.DataFrame], EtlMappingConfig], dict[str, pd.DataFrame]]`
- **主入口**（`engine/etl/pipeline.py`）：
  ```python
  def run_etl_pipeline(
      config: EtlMappingConfig | Path,
      scenario_name: str = "baseline",
      pre_clean_hooks: list[TransformHook] | None = None,
      post_clean_hooks: list[TransformHook] | None = None,
      out_case_dir: Path | None = None,
      report_dir: Path | None = None,
      project_db: Path | None = None,
  ) -> EtlRunResult
  ```
- **`EtlRunResult`**：包含 `bundle: CaseBundle`、`tables: dict[str, pd.DataFrame]`、`quarantined: dict[str, pd.DataFrame]`、`audit: EtlAuditReport`、`report_paths: dict[str, Path]`。
- **`quarantine/<table_name>.csv` 强制审计列**：`_source_row_index`、`_issue_code`（如 `ORPHAN_SKU`、`ORPHAN_SITE`、`INVALID_GEO`、`NON_POSITIVE_QTY`、`NEGATIVE_STOCK`、`BAD_DATE`、`UNKNOWN_UNIT`、`BOM_CYCLE`）、`_issue_detail`。

---

## 3. 大规模 SKU 与客户聚类降维引擎规格（`engine/etl/clustering.py`）

### 3.1 产品聚类配置与可插拔需求分类器

#### A. `DemandClassifier` 协议与双策略实现
```python
class DemandClassifier(Protocol):
    name: str
    def classify(
        self,
        demand_orders: pd.DataFrame,
        products: pd.DataFrame,
        horizon_weeks: int,
    ) -> pd.DataFrame:  # 必含列: sku_id, demand_class, cv, adi
        ...
```
1. **`xyz_cv`（标准稳定度分类，默认）**：按周统计需求量 $D_{i,t}$，计算 $CV_i = \sigma_i / \max(\mu_i, 10^{-9})$：
   - $CV_i \le x\_max$（默认 `0.5`）→ `"X"`；$x\_max < CV_i \le y\_max$（默认 `1.0`）→ `"Y"`；否则 → `"Z"`。
2. **`adi_cv2`（Syntetos-Boylan 间歇需求分类，适配备件/MRO/工程品）**：
   - 计算平均需求间隔 $\text{ADI}_i = \frac{\text{总周数}}{\text{非零需求周数}}$ 与非零期平方变异系数 $CV_i^2$：
   - $\text{ADI} < 1.32 \land CV^2 < 0.49 \rightarrow \text{"SMOOTH"}$
   - $\text{ADI} \ge 1.32 \land CV^2 < 0.49 \rightarrow \text{"INTERMITTENT"}$
   - $\text{ADI} < 1.32 \land CV^2 \ge 0.49 \rightarrow \text{"ERRATIC"}$
   - $\text{ADI} \ge 1.32 \land CV^2 \ge 0.49 \rightarrow \text{"LUMPY"}$

#### B. `ProductClusterConfig`（全参数化、零写死属性列）
| 字段 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `hard_partition_cols` | `list[str]` | `["product_family"]` | **硬隔离维度列表**（冷链可设为 `["product_family", "temp_zone"]`；禁止跨组混并） |
| `pinned_sku_ids` | `list[str]` | `[]` | 强制保留独立、不参与聚合的重点 SKU 白名单 |
| `abc_thresholds` | `tuple[float, float]` | `(0.80, 0.95)` | ABC 累计货值/销量占比切分阈值 |
| `demand_classifier` | `Literal["xyz_cv", "adi_cv2"]` | `"xyz_cv"` | 内置分类器策略选择（也可直接传入自定义 `DemandClassifier` 实例） |
| `xyz_thresholds` | `tuple[float, float]` | `(0.5, 1.0)` | XYZ 判定边界 |
| `adi_thresholds` | `tuple[float, float]` | `(1.32, 0.49)` | Syntetos-Boylan `ADI` 与 `CV²` 判定边界 |
| `bom_affinity_mode` | `Literal["none", "signature", "warn_only"]` | `"warn_only"` | `signature` 将核心 BOM 组件集合哈希作为隐式硬隔离键；`warn_only` 仅统计混并率 |
| `target_clusters` | `int` | `30` | 目标代表产品族数（RAW_MAT 默认独立保留，不与成品混并） |
| `seed` | `int` | `42` | 固定种子 K-Means++ |

### 3.2 客户聚类配置（`CustomerClusterConfig`）
| 字段 | 类型 | 默认值 | 说明 |
| :--- | :--- | :--- | :--- |
| `hard_partition_cols` | `list[str]` | `[]` | 硬隔离列列表（如 `["region", "service_tier"]` 或 `["channel"]`） |
| `pinned_customer_ids` | `list[str]` | `[]` | 强制保留独立节点的 KA 大客户白名单 |
| `geo_mode` | `Literal["weighted_kmeans", "grid"]` | `"weighted_kmeans"` | 加权 K-Means 或固定经纬度空间网格聚类 |
| `target_clusters` | `int` | `50` | `weighted_kmeans` 模式的目标代表客户数 |
| `grid_step_deg` | `float` | `0.25` | `grid` 模式下的经纬度步长（约 25–30 km） |
| `distance_metric` | `Literal["haversine", "matrix"]` | `"haversine"` | 球面大圆距离或外部真实路网距离矩阵 |
| `external_distance_matrix_path` | `str \| None` | `None` | 外部距离矩阵 CSV（列：`origin_site_id, dest_site_id, distance_km`） |
| `speed_kmh` | `float` | `55.0` | 服务圈时间换算公路均速 |
| `circuity_factor` | `float` | `1.25` | 球面直线到公路里程折算系数（仅 `haversine` 生效） |
| `service_area_hours` | `list[float]` | `[4.0, 8.0, 12.0, 16.0]` | 对标 `SimPlan` 4h/8h/12h/16h 服务圈校验档位 |
| `seed` | `int` | `42` | 固定随机种子 |

### 3.3 向量化性能与保真度核验（`FidelityReport`）
- **性能设计**：对 5 万–20 万 SKU 先按 `(hard_partition_cols, ABC, demand_class)` 聚合统计再对稀疏/数值特征做分桶向量化 `numpy` K-Means，单批限制每次最多 20 次 Lloyd 迭代（$O(N \cdot k)$），确保数秒至一分钟内完成。
- **主入口与产物**：
  - `cluster_case_bundle(bundle, product_cfg=None, customer_cfg=None, custom_classifier=None) -> ClusteringResult`
  - 返回：`clustered_bundle: CaseBundle`、`sku_cluster_map: pd.DataFrame`、`customer_cluster_map: pd.DataFrame`、`fidelity: FidelityReport`。
- **`FidelityReport` 5 项指标**（默认 `max_rel_error_pct <= 2.0`）：
  1. `total_demand_qty_error_pct`（总量守恒误差，目标接近 `0.0%`）；
  2. `total_demand_value_error_pct`（总货值误差）；
  3. `weighted_ton_km_error_pct`（基于 `haversine` × `circuity_factor` 或外部距离矩阵，按客户归属就近 DC 计算需求加权吨公里误差）；
  4. `service_area_max_diff_pct`（`[4h, 8h, 12h, 16h]` 各服务圈需求占比与原始基线最大绝对百分点差）；
  5. `cross_bom_mix_rate`（非 `RAW_MAT` 代表族中出现多个不同 BOM 组件签名成员的占比，`bom_affinity_mode == "signature"` 时恒为 `0.0`）。

---

## 4. 历史真实年度基线校准规格（`engine/calibration/`）

### 4.1 历史真值标准输入（`HistoricalBaseline`）
- `period_actuals: pd.DataFrame`：必填 `period_id`，可选 `site_id`（默认 `"ALL"`）、`sku_family`（默认 `"ALL"`），以及任意组合真值列：`actual_shipped_qty`、`actual_produced_qty`、`actual_avg_inventory`、`actual_otif`、`actual_changeover_hours`。
- `cost_actuals: dict[str, float]`：可选 `production_cost`、`transportation_cost`、`changeover_cost`、`inventory_holding_cost`、`total_cost`（按 `currency` 与汇率统一对齐）。

### 4.2 误差评估协议与诊断（`engine/calibration/evaluator.py`）
- 同时兼容评估 `FastLoopResult`（M2.3）与 `AlxScenarioMetrics`（M2.1）：
  - 提取分周期/汇总对齐指标，计算各观测项的 `WAPE`、`MAPE`、`Bias = (sim - actual) / max(|actual|, 1e-6)`。
  - 输出结构化 `CalibrationEvaluation`（`overall_loss`、分项误差明细表 `metric_errors`、诊断结论 `diagnoses`）。

### 4.3 可配置参数空间自动校准（`engine/calibration/calibrator.py`）
不再写死固定范围，通过 `CalibrationParamSpec` 与 `CalibrationConfig` 声明待搜参数：

| 模型 / 类 | 核心字段 | 默认配置 |
| :--- | :--- | :--- |
| **`CalibrationParamSpec`** | `name: str`、`min_val: float`、`max_val: float`、`grid_points: int`、`target: Literal["lead_time", "changeover_time", "inventory", "transport_cost"]` | 内置 4 维模板，边界 `[0.5, 2.0]`（`transport_cost` `[0.6, 1.8]`），支持用户增删或锁死某几维 |
| **`CalibrationConfig`** | `params: list[CalibrationParamSpec]`、`weights: dict[str, float]`、`max_rounds: int = 2`、`max_evals: int = 36`、`info_delay_weeks: int = 1` | 控制预算上限；首轮执行单维灵敏度扫描，次轮坐标精调 |

- **主入口**：
  ```python
  def calibrate_baseline(
      bundle: CaseBundle,
      historical: HistoricalBaseline,
      config: CalibrationConfig | None = None,
  ) -> CalibrationResult
  ```
- **产物输出**：
  1. `calibrated_overlay: dict[str, Any]`（导出为 `calibrated_baseline.yaml`，直接兼容 `ScenarioOverlay` 加载）；
  2. `calibration_signoff.md` & `calibration_signoff.json`（《基线校准签收单》：含校准前 vs 校准后 `WAPE`/`Bias` 对比表、各维参数灵敏度曲线、推荐乘子值及未拟合残差说明）。

---

## 5. CLI 工具链与 `project.sqlite` 衔接

| 脚本 | 关键参数 | 输出产物 |
| :--- | :--- | :--- |
| `scripts/run_etl.py` | `--config <etl.yaml>`、`--scenario baseline`、`--out-case <dir>`、`--report-dir <dir>`、`--project-db <sqlite>` | 规范案例目录 + `project.sqlite` + 体检报告（`.md/.json`）+ `quarantine/*.csv` |
| `scripts/run_clustering.py` | `--case <dir>`、`--product-cfg <yaml>`、`--customer-cfg <yaml>`、`--target-skus 30`、`--target-customers 50`、`--geo-mode weighted_kmeans`、`--out-case <dir>` | 降维 `CaseBundle` + `sku_cluster_map.csv` + `customer_cluster_map.csv` + `fidelity_report.{md,json}` |
| `scripts/run_calibration.py` | `--case <dir>`、`--scenario baseline`、`--actuals-dir <dir>`、`--calib-cfg <yaml>`、`--out-dir <dir>`、`--apply-yaml <path>` | `calibration_signoff.{md,json}` + `calibrated_baseline.yaml` |

---

## 6. 分批开发里程碑与可量化验收门禁

| 批次 | 开发范围 | 核心验收测试用例与门禁指标 |
| :--- | :--- | :--- |
| **M3.1 声明式脏数据 ETL** | `engine/etl/{__init__.py,config.py,cleaners.py,report.py,pipeline.py}` + `scripts/run_etl.py` + `tests/test_m31_etl.py` | 1. **ERP 拆表与两级换算**：订单头+行表 `JoinSpec` 装配、`glob` 多文件拼接，验证同一单位在不同 SKU 下按专属系数优先换算、全局单位兜底；<br>2. **5 类脏数据与零静默丢失**：注入孤儿外键、缺失/越界坐标、负库存、非正单量、逆序交期与极值大单，验证默认 `outlier_action="flag"` 不丢弃或截断大促高单量，所有问题行准确记录 `_source_row_index` 与原因码；<br>3. 清洗产物可直接经 `load_case_scenario` 与 `sync_case_to_db` 无报错加载。 |
| **M3.2 大规模普适聚类降维** | `engine/etl/clustering.py` + `scripts/run_clustering.py` + `tests/test_m32_clustering.py` | 1. **50,000+ SKU × 1,000+ 客户压测**：全流程（含 M3.1 清洗）端到端在可控时间内完成（目标 `< 120s`），`total_demand_qty_error_pct < 0.01%`，`total_demand_value_error_pct < 2.0%`，`weighted_ton_km_error_pct < 2.0%`，`service_area_max_diff_pct < 2.0%`；<br>2. **普适性边界验证**：验证冷链 `hard_partition_cols=["product_family", "temp_zone"]` 零跨温层混并、`pinned_ids` 独立保留、`adi_cv2` 间歇需求分类正确识别 `LUMPY`/`INTERMITTENT`、`bom_affinity_mode="signature"` 下 `cross_bom_mix_rate == 0.0`；<br>3. 降维后 `CaseBundle` 直接跑通 M2.3 `run_fast_loop` 并通过跨层契约校验。 |
| **M3.3 历史年度基线校准** | `engine/calibration/{__init__.py,evaluator.py,calibrator.py}` + `scripts/run_calibration.py` + `tests/test_m33_calibration.py` | 1. **注入偏移反演测试**：基于沙盘或异构案例构造人为偏移后的真值基准（例如真实换型耗时 `×1.6`、真实提前期 `×1.4`），验证 `calibrate_baseline` 能识别偏移方向并将综合 `WAPE` 相对未校准基线显著压降；<br>2. **多引擎兼容与签收单**：验证同时支持对 `FastLoopResult` 与 `output/scenarios/runs/base` 实跑 `AlxScenarioMetrics` 执行校准评价，并生成可被 `load_case_scenario` 直接加载的 `calibrated_baseline.yaml`；<br>3. 全量 `pytest` 与 `ruff check`（含 `test_engine_has_zero_case_hardcoding`）通过。 |
