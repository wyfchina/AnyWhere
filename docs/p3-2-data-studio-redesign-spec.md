# P3.2 / P3.3 模型输入工作台（数据工坊）重构需求与开发计划（v2）

> **口径提示（2026-12-25）**：本文的「保留全部 11 页」导航清单含已下线的「运营数字孪生」；现行一级导航为 6 页，见 [`no-first-architecture-v2.md`](no-first-architecture-v2.md)。其余内容仍适用，过期段落待统一修订。

> **适用仓库与基线**：`c:\AI\Anylo`（`main` 分支，基线提交 `b895efb`，已合并 P3.1 / P3.1.1 / P3.1.2 与 P3.2 前置加固改动）
> **文档定位**：产品需求规格 + 界面对应关系 + 开发 Agent 分切片执行蓝图
> **前置基线文档**：`docs/input-experience-spec.md`、`docs/implementation-plan.md`、`docs/p3-input-experience-handoff.md`、`docs/p3-input-information-architecture.md`、`docs/p3-alx-field-inventory.md`、`docs/p3-inventory-policy-spec.md`、`docs/p3-1-2-cross-store-dualwrite.md`、`docs/p32-damping-materials-granularity.md`、`GLOSSARY.md`
> **配套高保真交互原型**：`web/ui/p3-prototype/Anylo-P3-v3-aligned.html`（沿用 `web/ui/src/styles/tokens.css` 真实亮/暗色样式变量，仅作视觉与交互流转基线，开发 Agent 须按本文第 6 节拆分为 TypeScript + React 组件并接入真实后端 API，严禁照抄原型中的静态演示数据或绕过服务端校验）。

---

## v2 基线同步修订说明（2026-12-22，对照 `main@b895efb`）

相较 v1，仓库已完成 P3.2 前置加固（`f16faae`–`b895efb`）并收口回单一主线 `c:\AI\Anylo` (`main`)，本版规格同步修正以下 5 项设计状态变化：

1. **仓库基线收口**：目标仓库由原临时 fork `C:\AI\GPT\Anylo` 统一收口至 `c:\AI\Anylo`（`main`），开发 Agent 直接基于 `main` 开短周期功能分支开发。
2. **`production_shift_tiers` 已正式进入规范字段模型（`5ceac82` / `c0b26c4`）**：已从 `DEFERRED_ENTITIES` 移入 `engine/schema_registry.py`（复合主键 `(line_id, period_id)`，含 `DEFAULT` 默认行、季节标签 `season_code`、标定来源 `calibration_source` 与代表周数 `representative_weeks`），但**尚未建 SQLite ORM 表**。导航中升级为第 4 组「产线、加工与换型」第 4 子页签，Slice A/B 标为“规范已登记 · 待入库接入”，Slice C/D 按 Q8-A 新增表后开放按期间编辑与标定结果展示（不再放进 Slice E）。
3. **5 天工作制班次日历口径统一（`d264e47` / `fbc5679` / `b895efb`）**：L1/L2/ALX/网络层周名义产能已统一按 5 天工作制折算（Simio 产线绑定 `5DayWeek`，枢纽不跟随班次）。产线与班次抽屉中的产能试算与提示须按 5 天口径展示，避免与旧 7 天口径混淆。
4. **多级工艺耦合物料与无供给原料体检提示（`f16faae`）**：`enforce_material_lots` 默认开启，自产半成品缺库存/供给批会硬阻断开工，外购原料既无库存又无供应商边会触发 `kpi_publishable=False`。BOM/库存抽屉及全表体检需补齐对应前置警示。
5. **双层门禁职责划清（`f16faae`）**：区分**运行前输入硬门禁（P3.3：有 `ERROR`/未确认/`csv_sync_pending` 禁止启动）**与**运行后 KPI 发布门禁（编排器返回 `kpi_publishable=False`，如乒乓振荡或无供给原料，前端须显式阻断指标发布并展示 `kpi_gate_reason`）**。

---

## 0. 已确认产品决策（2026-12-21 冻结）

以下 3 项产品边界已由产品负责人确认，同时正式裁决 `docs/implementation-plan.md` §P3.2 中留待确认的“需求规则 vs 订单事件”语义边界：

1. **全局导航结构（保留全部 11 页，4 组分流 + 数据工坊上移）**
   - `web/ui/src/components/AppShell.tsx` 不增删任何一级页面路由，按供应链建模与分析动线划分为 4 组（概览与数据 / 规划与仿真实验 / 多维结果分析 / 联调、孪生与治理）。
   - 将 `studio`（更名 **`模型数据与校准`**）从第 11 位上移至第 1 组，紧随 `总览与方案对比`。
   - 进入「模型数据与校准」三栏工作台时，支持自动或手动将全局一级侧栏收起为 `64px` 图标条，避免双层侧栏挤压网格宽度。
2. **需求输入双轨拆分与随机需求分批落地（裁决 `Demand` vs `demand_orders`）**
   - 在「产品与需求 → 客户订单与需求」中通过顶部子页签严格区分：
     - 子页签 ① **客户订单事件**（`demand_orders`）：含下单时间、承诺交期、客户与物料的确定性订单事件，**Slice B 即可在线编辑与规范校验**。
     - 子页签 ② **18月滚动需求预测**（`monthly_demand_plan`）：面向 S&OP 的月度汇总需求表，**Slice B 仅提供只读/规划状态提示，Slice E 接入数据库编辑**。
   - 类似 anyLogistix `Demand` 表的随机分布需求生成器（正态/泊松/周期分布）**不提前做无后端支撑的假表单**，明确留待二批后端引擎与 `engine/schema_registry.py` 支持后统一上线。
3. **高保真对齐原型作为验收视觉基线**
   - 以 `web/ui/p3-prototype/Anylo-P3-v3-aligned.html` 作为 Slice A+B（及 Slice C 矩阵/轻量地图与 Slice D 门禁弹窗形态）的视觉与交互基线；v2 增量项（如 `production_shift_tiers` 第 4 子页签、5 天工作制试算提示、多级物料与 `kpi_publishable` 提示）按本文规格在真实 React 组件中同步落地。

---

## 1. 与现有界面的对应关系（改造 vs 保留 vs 新增）

为避免另起平行入口导致界面割裂，本次重构坚持「保留既有页面职责边界 + 数据工坊原位三栏重构」：

| 现有组件 / 页面 | 现状问题（基于 `main@b895efb` 核查） | 处置方式 | 目标形态与对应关系 |
| :--- | :--- | :--- | :--- |
| **全局一级侧栏**<br>`web/ui/src/components/AppShell.tsx` | 11 项功能平铺无分区，`数据工坊与校准` 排在最末尾第 11 位，违背“先建数后仿真”的直觉 | **轻度改造**<br>（分组 + 上移，不删页） | 保留全部 11 个页面路由，按动线分为 4 组，将 `studio`（更名 **`模型数据与校准`**）上移至第 1 组，并增加 `64px` 折叠模式 |
| **全局顶部栏**<br>`web/ui/src/components/AppShell.tsx` | 已有工程选择、`新建`、`Excel 建库`、`同步`、`示例库`、`移出`、`对比篮`、币种与报告导出 | **保持不变** | 继续作为工程级入口；数据工坊内部不重复放置“新建工程”按钮 |
| **数据工坊顶部 4 子页签**<br>`web/ui/src/pages/DataStudioPage.tsx` | 顶部 4 页签含 `M3.1`/`M3.2`/`M3.3` 开发阶段代号 | **保留结构，去代号化** | 改名为 **`模型数据维护`** / **`全表健康体检`** / **`大规模聚类降维`** / **`历史基线校准`**；右侧在「目标情景」旁新增 **`导出多表 Excel`** 按钮（复用 `GET /api/projects/{pid}/scenarios/{sid}/export-master-excel`）；「历史基线校准」补充展示多代表月季节分层标定明细 |
| **子页签 1 · 主数据编辑区**<br>`web/ui/src/pages/DataStudioPage.tsx` | 顶部单个 `<select>` 下拉切 16 张表，无业务分组、无冻结列、无条件抽屉、外键仅 `<datalist>` 纯编码，未消费 `csv_sync_pending` 字段 | **核心原位重构**<br>（三栏工作台） | 拆除单下拉框，拆分为独立组件：**左栏 6 组业务对象树 + 中栏增强主网格/专属视图 + 右栏按需滑出条件详情抽屉 + 底部校验/同步/确认状态条** |
| **GIS 网络与服务区**<br>`web/ui/src/pages/NetworkGisPage.tsx` | 已具备 Leaflet 地图、4h–16h 服务圈、GFA 选址、GraphHopper 全网 OD 校准 | **保留定位、明确边界** | `GIS 网络与服务区` 专注**空间分析、服务圈与 GFA 选址**；数据工坊仅在「站点」「运输通道」内嵌轻量化定位/查线及单条/批量刷新真实路网（复用 `POST /api/routing/od-matrix`），不搬入 GFA 选址 |
| **派生场景弹窗**<br>`web/ui/src/components/DeriveScenarioModal.tsx` | 仅支持 3 个乘子快速派生新 YAML 场景，不支持编辑已有情景完整参数与风险事件 | **保留快捷入口 + 补完整表单** | 保留快捷派生弹窗；在数据工坊第 6 组「情景与扰动」新增结构化情景参数表单与风险事件表（Slice D），覆盖完整 `ScenarioOverlay` |
| **DES / S&OP / 快循环运行页**<br>`web/api/routers/{runs,des,sop}.py` 及对应前端页 | 运行入口只调用 `load_bundle_from_db`，未校验 `ERROR`/未确认/`csv_sync_pending`；结果页尚未统一渲染编排器新增的 `kpi_publishable=False` 与 `kpi_gate_reason` | **增量挂载双层门禁**<br>（Slice D / P3.3） | ① 运行前：后端硬阻断（409/422 + 定位报告），前端禁用运行并一键跳回出错单元格（**严禁“强制运行”开关**）；<br>② 运行后：若返回 `kpi_publishable=False`，顶部显式标红“KPI 不可发布”并展示 `kpi_gate_reason`（如乒乓振荡或无供给原料） |

### 全局一级侧栏调整后分区（`AppShell.tsx`）

```text
[ 概览与数据 ]
  1. 总览与方案对比        (overview)
  2. 模型数据与校准        (studio)      ← 从第 11 位上移至此

[ 规划与仿真实验 ]
  3. 18月 S&OP 匹配        (sop)         [S&OP]
  4. 自主 DES 仿真         (des)         [DES]
  5. GIS 网络与服务区      (network)

[ 多维结果分析 ]
  6. 财务 P&L 与对账       (financials)
  7. 库存、运输与碳排      (operations)
  8. 车间瓶颈与四段归因    (shopfloor)

[ 联调、孪生与治理 ]
  9. Simio L2 联调         (simio)       [L2]
 10. 运营数字孪生          (twin)        [Twin]
 11. AI 诊断与门控         (governance)  [Gate]
```

---

## 2. 数据工坊「模型数据维护」三栏布局与双视角规格

```text
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ 子页签： [模型数据维护]  全表健康体检  大规模聚类降维  历史基线校准   情景:[Baseline ▼] [导出Excel] │
├──────────────────┬──────────────────────────────────────────────────┬──────────────────┤
│ 左侧业务对象树    │ 中间主工作区（自适应网格 / 专有矩阵 / 轻量地图）   │ 右侧条件详情抽屉  │
│ (210px, 可折叠)  │                                                  │ (360px, 默认收起) │
│                  │ 工具栏：[网格|矩阵|地图] [精简列|全部列] [业务|工程]│ ──────────────── │
│ ▸ 1. 网络与地理   │        [搜索/筛选] [+新增] [粘贴] [撤销/重做]      │ 当前选中行标题    │
│   · 站点与设施 7  │        [保存前体检] [保存入库]                     │ 能力/规则来源标识 │
│   · 运输与运价 6  │ ──────────────────────────────────────────────── │ ──────────────── │
│ ▸ 2. 产品与需求   │ ┌───┬──────────┬──────────┬──────────┬────────┐ │ [基础信息分组]    │
│   · 产品计量   2  │ │操作│ 通道编码* │ 起点站点* │ 终点站点* │ 运输方式│ │ [随类型联动字段]  │
│   · 客户订单  96  │ ├───┼──────────┼──────────┼──────────┼────────┤ │  (隐藏无关参数)   │
│ ▸ 3. 库存与寻源   │ │📋🗑│ LANE_01  │ 苏州工厂▼ │ 上海仓 ▼ │ FTL  ▼ │ │ ──────────────── │
│   · 库存策略  10  │ │   │(左冻结列) │          │          │[报错提示]│ │ [轻量试算卡]      │
│   · 供货路由   6  │ └───┴──────────┴──────────┴──────────┴────────┘ │ [跨表关联跳转]    │
│ ▸ 4. 供应与制造   │                                                  │                  │
│   (纯分销默认折起) │                                                  │                  │
│ ▸ 5. 成本与运力   │                                                  │                  │
│ ▸ 6. 情景与扰动   │                                                  │                  │
├──────────────────┴──────────────────────────────────────────────────┴──────────────────┤
│ 底部状态条：草稿改动 2 行 │ 同步状态：仅库内修改(待回写CSV) [重试回写] │ 校验：1 错误 2 警告 [查看] │
└────────────────────────────────────────────────────────────────────────────────────────┘
```

### 双视角切换规则（严格落实「前台通俗直觉、后台契约完整」）
- **默认「业务视角」**：
  - 左侧对象树只展示中文业务名 + 行数 + 能力状态点 + 未保存/待回写点，不直出 `transport_lanes`、`supply_edges` 等裸英文表名。
  - 表头主行展示 **中文业务名 + 单位 + 必填 `*` + 主键标识**（如 `载重上限 (kg) *`），英文规范字段名收进悬浮 tooltip。
  - 外键列非聚焦态展示 `站点名称 (编码)`（如 `华东分拨仓 (DC_EAST)`），而非裸编码。
  - 校验报错优先展示中文业务原因与修正指引（三段式：触发条件 → 阻断动作 → 修正建议），将错误码 `[E_CONDITIONAL]`、`row_id`、字段路径收起在「查看技术细节」折叠块。
- **切换「工程视角」**：
  - 表头双行同时显示规范英文列名（`capacity_weight_kg`）与中文名；左侧树附带底层表名；抽屉与错误面板直出规范字段名、错误码、规则来源及 ALX 映射字段名。

---

## 3. 6 组业务对象导航与各表交互需求

### 3.1 能力分级徽标（必须如实展示，不得混淆）
- **🟢 规范校验覆盖**：已纳入 `engine/schema_registry.py` 且已接通工程库读写，具备完整单元格级错误码定位与阻断（首期 5 表 + `scenario_overlay`）。
- **🔵 规范已登记 · 待入库接入**：已在 `engine/schema_registry.py` 登记规范字段与规则，但尚未建 SQLite ORM 表（当前仅 `production_shift_tiers`）；Slice A/B 只读展示或标注接入排期，Slice C/D 按 Q8-A 新增独立表后升级为 🟢。
- **⚪ 兼容编辑**：沿用既有 `repository.py` 兼容校验与在线读写，列为二批迁入规范字段模型（11 张表）。
- **虚线 / 规划扩展**：其余 3 张 S&OP 增量表（`warehouse_capacities`、`transport_capacity_pools`、`monthly_demand_plan`）尚未登记规范字段且未入库，仅作只读预览/排期提示，不建假表单。

### 3.2 6 组 13 项业务导航清单

| 分组 | 菜单项（业务名） | 底层表名 | 目标徽标 | 左冻结列 | 专属视图（按需开启） | 右侧条件抽屉与业务提示重点 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **1. 网络与地理** | 站点与设施 | `sites` | 🟢 规范 | 站点编码、站点名称 | 轻量地图定位（点选联动筛选） | 角色/坐标/IANA 时区/装卸月台数；`open_hours_json` 改为**分作业类型起止时间可视化编辑器**；枢纽节点明确提示“不受产线 5 天班次日历约束”；底部展示关联通道/库存/订单数量并一键带筛选跳转 |
| | 运输通道与运价 | `transport_lanes` | 🟢 规范 | 通道编码、起点、终点 | 起点×终点矩阵（同向多车次角标展开）+ 轻量路线图 | **随 `rate_type` 动态显隐费率字段**（`PER_KG_WITH_MIN` / `FIXED_PER_TRIP` / `DISTANCE_AND_FIXED` 等）；选 `FTL` 时高亮三项容量上限为强必填；内置「单票运费试算」与「GraphHopper 刷新真实路网」按钮（越界/不可达 fail-closed 标红） |
| **2. 产品与需求** | 产品与包装计量 | `products` | 🟢 规范 | 物料编码、物料名称 | 仅网格 | 基础属性 + 每托盘毛重/体积实时换算预览 |
| | 客户订单与需求 | `demand_orders` | 🟢 规范 | 订单追溯号、客户 | 顶部子页签：<br>① **客户订单事件**（可编辑）<br>② **18月滚动预测**（`monthly_demand_plan` 只读/规划） | 交期跨字段校核（`期望交期 >= 下单时间`）；清晰标注与 ALX 周期分布规则的区别（二批规划） |
| **3. 库存与寻源** | 库存补货策略 | `inventory_policies` | 🟢 规范 | 设施站点、物料编码 | **站点 × 产品二维矩阵** + 明细网格 | Slice B：`(s, S)` 校验、持货/缺货成本说明，以及**无供给信息物料前置预警**（自产半成品缺库存/供给批将硬阻断开工；外购原料无库存且无供应商边将触发 `kpi_publishable=False`）；<br>Slice C（按 `docs/p3-inventory-policy-spec.md`）：策略库模板、三级继承来源、`(s,S)/(R,Q)/DOS` 动态切换 + 单次检查点补货试算图 |
| | 供货与分拨路由 | `distribution_edges` | ⚪ 兼容 | 起点、终点、物料 | 起点×终点矩阵 + 明细网格 | 主/备角色、优先级、分流比例；折叠保留旧表 `sourcing_rules`（标“旧格式兼容”） |
| **4. 供应与制造**<br>*(纯分销工程默认折叠)* | BOM 物料清单 | `bom` | ⚪ 兼容 | 成品编码 | 成品主表 + 展开组件明细 | 按成品聚合展示组件用量，防自循环提示；**显式标识多级工艺中的自产半成品**并提示“L1/L2 默认强制校验半成品库存/供给批” |
| | 供应能力与报价 | `supply_edges` | ⚪ 兼容 | 供应商、工厂、原料 | 明细网格 | 独家/主/备角色、月配额、份额上下限、MOQ；折叠保留旧表 `supplier_catalog` |
| | 产线、加工与换型 | `production_lines`<br>`manufacturing_edges`<br>`changeover_matrix`<br>`production_shift_tiers` | ⚪ 兼容（前3）<br>🔵 规范已登记（第4） | 产线编码 / 起点SKU / `(产线, 期间)` | 顶部**四子页签**：<br>① 产线资源 ② 制造资质边 ③ **SKU×SKU 换型矩阵** ④ **产线班次阶梯与有效产能**（`production_shift_tiers`） | ① 产线抽屉按 **5 天工作制（`5DayWeek`）** 展示周名义产能换算（`日班工时 × 5`）；<br>③ 换型矩阵支持点击格子修改分钟数与费用；<br>④ 班次阶梯按「产线 → 默认行（`DEFAULT`）+ 期间实测行（`2027-01` 等）」展示，带季节徽标（旺季/新品季/淡季/平季）、系数来源（实测/加权融合/缺省）与代表周数（Slice A/B 先展示只读/规划状态，Slice C/D 按 Q8-A 新表开放编辑） |
| **5. 成本与运力** | 场地费用与库容 | `facility_expenses` | ⚪ 兼容 | 设施站点、费用类型 | 明细网格 | `warehouse_capacities` 标明规划扩展 |
| | 车队与运力池 | `fleets` | ⚪ 兼容 | 设施站点、车型 | 明细网格 | `transport_capacity_pools` 标明规划扩展 |
| **6. 情景与扰动** | 情景参数配置 | `scenario_overlay` | 🟢 规范<br>*(目标；Slice D 接通前显示 🔵)* | — | 结构化表单（基准 vs 当前情景对比） | 分期需求乘子、库存缩放规则列表、换型时间乘子、路径碳排系数、情景费用 |
| | 风险与断供事件 | `events` | ⚪ 兼容 | 事件编码、事件名称 | 明细网格 + 简易时间轴条 | 随 `occurrence_type`（`Date`/`Delay`/`Random`）动态显隐时间窗、延迟天数或发生概率 |

> 「目标徽标」列描述 Slice C/D 全部接通后的状态；**当前实现按接口如实显示**（2026-12-22 确认）。例：`scenario_overlay`（情景参数配置）在 Slice D 接通前显示 🔵 规范已登记 · 待入库接入。

---

## 4. 增强主网格与交互验收细则

1. **列冻结与列布局**：默认左冻结「操作列 + 主键列 + 业务名称列」（`position: sticky`）；工具栏提供「精简核心列（默认 7–9 列）」与「全部字段」一键切换，不截断丢列。
2. **可搜索外键下拉选择器（`ReferenceCombobox`）**：凡 `FieldRule.references` 非空的列，替换原生 `<datalist>`，支持按中文名或编码模糊搜索，选项展示 `业务名 · 编码 [角色]`，选中后写回规范编码。
3. **连续录入与 Excel 协同**：中小表（≤ 500 行）取消“必须先点开启在线编辑重载”的割裂步骤，默认直接可编辑；大表（> 500 行）默认分页浏览并支持按需切入编辑。保留多步撤销/重做、复制/删行、Tab/CSV 粘贴弹窗与单元格直接 `Ctrl+V` 粘贴。
4. **三级校验跳转与 P3.1.2 双写反馈**：
   - 单元格状态：红框（`ERROR`）、黄框（`WARNING`）、蓝框（草稿已改未保存）。
   - 底部「校验问题面板」按 `ERROR / WARNING / INFO` 分组，点击任一问题**自动切换表、滚动至对应行并高亮聚焦目标单元格**。
   - 前端完整对接 `PUT .../tables/{table_name}` 返回的 `csv_sync_pending` 与 `csv_sync_error`（见 `docs/p3-1-2-cross-store-dualwrite.md`）：出现 `csv_sync_pending=true` 时，底部状态条常驻黄色提示“工程库已保存，CSV 待同步”并提供「重试回写 CSV」按钮，成功写盘后清除标记。

---

## 5. 最小后端增量接口规格（严格遵守 Q8-A 零破坏原则）

85% 以上直接复用现有接口，Slice A–D 仅需以下增量（Slice A+B **零 DDL**）：

### 5.1 Slice A 新增：`GET /api/projects/{project_id}/scenarios/{scenario_id}/tables-summary`
一次返回 16 张库表汇总、已登记但待入库表状态（如 `production_shift_tiers`）与工程拓扑特征，避免前端串行请求 16 次表预览：
```json
{
  "project_id": "east_china_mfg",
  "scenario_id": "baseline",
  "topology": {
    "has_factories": true,
    "has_production_lines": true,
    "is_pure_distribution": false,
    "workdays_per_week": 5
  },
  "tables": [
    {
      "table_name": "transport_lanes",
      "row_count": 6,
      "in_registry": true,
      "db_editable": true,
      "locally_edited": false,
      "csv_sync_pending": false,
      "csv_file": "transport_lanes.csv"
    },
    {
      "table_name": "production_shift_tiers",
      "row_count": 0,
      "in_registry": true,
      "db_editable": false,
      "locally_edited": false,
      "csv_sync_pending": false,
      "csv_file": null
    }
  ]
}
```

> `csv_file` 返回案例 `base/` 目录下的**文件名**（不含目录前缀，2026-12-22 确认）；界面在工程视角展示时补 `base/` 前缀，业务视角仅在悬浮提示中给出完整相对路径。`csv_sync_pending` 当前不落库、汇总恒为 `false`，「待回写」依据 `locally_edited` 派生（是否持久化见 Slice C 决策）。

### 5.2 Slice B 扩展：`GET /api/projects/{project_id}/scenarios/{scenario_id}/tables/{table_name}`
**保留**原有 `reference_options: Record<string, string[]>` 向后兼容，**增量追加** `reference_items`：
```json
{
  "reference_options": {
    "origin_site_id": ["F_SZ", "DC_SH"]
  },
  "reference_items": {
    "origin_site_id": [
      { "value": "F_SZ", "label": "苏州主厂", "badge": "FACTORY" },
      { "value": "DC_SH", "label": "上海华东仓", "badge": "DC" }
    ]
  }
}
```
> 名称与角色来源：`sites` 取 `(site_id, site_name, site_type)`；`products` 取 `(sku_id, sku_name, product_family)`。

### 5.3 Slice B 同步前端类型：`PUT /api/projects/{project_id}/scenarios/{scenario_id}/tables/{table_name}`
后端 P3.1.2 已返回 `csv_sync_pending`、`csv_sync_error`，仅需在 `web/ui/src/api/types.ts` 补齐类型并在底部状态条接入重试回写交互（无需改后端表结构）。

### 5.4 Slice C/D（Q8-A 新增表）：`production_shift_tiers` 入库 + 情景参数 + P3.3 双层门禁
- **产线班次阶梯入库（Q8-A 新表）**：新增 `production_shift_tiers` 独立 ORM 表，接通 `GET/PUT .../tables/production_shift_tiers`，复合主键 `(line_id, period_id)`，复用 `engine/schema_registry.py::PRODUCTION_SHIFT_TIERS` 与 `validate_table`。
- **情景参数读写**：新增 `GET / PUT /api/projects/{project_id}/scenarios/{scenario_id}/overlay`（复用 `validate_scenario_overlay`）。
- **输入确认版本与运行前硬门禁（P3.3）**：按 Q8-A 新增独立表 `scenario_confirmations`；在 `/api/runs/fast-loop`、`/api/runs/monte-carlo`、`/api/des/run`、`/api/sop/plan` 入口执行硬阻断门禁（任一 `ERROR`、存在 `csv_sync_pending` 或版本未确认均返回 `409` / `422` + 定位报告，**不提供任何绕过参数**）。
- **运行后 KPI 发布门禁透出**：`/api/runs/*` 与结果查询接口完整透出 `kpi_publishable`、`kpi_gate_reason` 与 `capacity_adjust_penalty_cny`，前端在总览与实验页显式展示不可发布状态，防止振荡或无供给原料结果误导决策。

---

## 6. 分切片开发计划与组件拆分

### 6.1 切片排期（对齐 `docs/implementation-plan.md` P3.2 / P3.3）

| 切片 | 对应主计划阶段 | 核心交付物 | 依赖 | 是否含 DDL |
| :--- | :--- | :--- | :--- | :--- |
| **Slice A (M1)** | P3.2 壳层 | `AppShell.tsx` 4 组分区上移与侧栏折叠；`GET .../tables-summary`（含 `workdays_per_week` 与 `db_editable`）；`DataStudioPage.tsx` 拆出三栏壳层 + 6 组对象导航树 + 子页签去代号化 + 导出多表 Excel | `main@b895efb` 基线 | **否** |
| **Slice B (M2)** | P3.2 核心录入 | 冻结列、精简/全列切换、业务/工程双视角、`reference_items` Combobox、首期 5 表右侧条件抽屉（含 `transport_lanes` 动态费率与试算、`sites` 可视化营业时间与跨表跳转、`inventory_policies` 无供给物料提示）、产线 5 天工作制产能提示与 `production_shift_tiers` 第 4 子页签只读入口、底部可跳转报错面板与 `csv_sync_pending` 重试 | Slice A | **否** |
| **Slice C (M3)** | P3.2 专有视图与班次入库 | `inventory_policies` 二维矩阵 + 策略库/三级继承 + 单次补货试算（需先按 `docs/p3-inventory-policy-spec.md` §3 提交引擎与持久化差异方案）；`transport_lanes` 起点×终点矩阵 + 轻量路线图 & GraphHopper 刷新状态；按 Q8-A 新增 `production_shift_tiers` 库表并开放按期间编辑与多代表月标定结果联动展示 | Slice B | 仅新增独立表（Q8-A） |
| **Slice D (M4)** | P3.2 跨表事务 + P3.3 双层门禁 | 第 6 组 `ScenarioOverlay` 结构化编辑与对比；跨表草稿暂存与原子提交；`scenario_confirmations` 确认版本 + 全运行入口硬阻断门禁 + 运行后 `kpi_publishable=False` 显式警示条 | Slice B | 仅新增确认/草稿表（Q8-A） |
| **Slice E (M5)** | 第二批规范扩展 | 将剩余 `DEFERRED_ENTITIES` 14 表（制造/图边/剩余 3 张 S&OP 增量表）逐步迁入 `engine/schema_registry.py`，补齐 BOM 主子表与换型矩阵专属编辑体验 | 可与 C/D 并行 | 仅剩余 S&OP 3 表入库新表 |

### 6.2 前端组件拆分要求（消除 `DataStudioPage.tsx` 单文件膨胀）

在 `web/ui/src/components/studio/` 下按单一职责拆分，严禁继续把 1000+ 行逻辑堆进 `DataStudioPage.tsx`：
- `StudioObjectTree.tsx` — 左侧 6 组业务导航树（行数、4 级能力点、未保存/待回写徽标、纯分销自动折叠）
- `StudioDataGrid.tsx` — 增强主网格（冻结列、精简/全列切换、业务/工程双视角表头、单元格三态提示、快捷粘贴）
- `ReferenceCombobox.tsx` — 可搜索外键组合选择器（按名称/编码检索，展示角色标签）
- `StudioInspectorDrawer.tsx` — 右侧条件详情抽屉壳层，按表分发至 `SiteInspector` / `LaneInspector` / `InventoryInspector` / `ProductInspector` / `OrderInspector` / `LineShiftInspector` / `GenericRowInspector`
- `StudioValidationBar.tsx` — 底部状态条 + 可展开错误跳转面板 + `csv_sync_pending` 重试动作
- `InventoryMatrixView.tsx` & `LaneMatrixMapView.tsx` — Slice C 专有视图组件

---

## 7. 开工基线核查、开发红线与验收清单

### 7.1 当前代码库审计基线（`main@b895efb`）
- **已完成并入 `main`**：
  - `engine/schema_registry.py` 已登记首期 5 表 + `scenario_overlay` + **`production_shift_tiers`**（共 15 个规范字段）；
  - `engine/storage/repository.py` 已落地 P3.1.2 原子双写与 `csv_sync_pending` 标记；
  - `engine/adapters/_calendar.py`、`engine/solvers/interplant_fast.py`、`engine/orchestrator.py`、`engine/sop/calibrator.py` 已落地 5 天工作制统一、产线级产能调整惩罚、乒乓振荡检测与 `kpi_publishable` 门禁、多级工艺自产半成品硬阻断、多代表月季节分层标定；
  - `data/simio_template/Anylo_ISA95_Reference.spfx` 已更新。
- **当前明确缺口（本轮开发目标）**：
  - ① 前端 `web/ui/src/api/types.ts` 与 `DataStudioPage.tsx` 尚未消费 `csv_sync_pending` / `csv_sync_error`；
  - ② `projects.py` 尚未提供 `tables-summary` 与 `reference_items`；
  - ③ `production_shift_tiers` 已在 `schema_registry.py` 登记但尚未建 SQLite ORM 表（安排在 Slice C 按 Q8-A 新增）；
  - ④ `web/api/routers/{runs,des,sop}.py` 尚未接入 P3.3 运行前硬门禁，前端结果页尚未统一消费 `kpi_publishable` / `kpi_gate_reason`。
- 动代码前仍须按 `docs/p3-input-experience-handoff.md` §4.4 复核 `git status` 与基线测试。

### 7.2 必守开发红线
1. **规则唯一定义来源**：所有新增字段校验（如 `open_hours_json` 结构规则、条件必填口径）一律定义在 `engine/schema_registry.py`，前端只做辅助联动，服务端统一校验服务是最终裁决者。
2. **禁止静默退化与隐式覆盖**：主键冲突保持整批拒绝；GraphHopper 不可达或越界时显式标红状态，绝不静默用直线距离冒充真实路网；批量应用库存策略绝不静默覆盖已有独立配置；运行前门禁严禁“强制运行”开关；运行后 `kpi_publishable=False` 严禁静默当作可发布 KPI 展示。
3. **零硬编码守卫**：严禁在 `engine/` 引入任何案例专属编码，持续保持 `tests/test_engine_decoupling.py` 全绿。
4. **逐切片独立验收**：每个切片提交须附：① 变更文件清单；② API/Schema 兼容性说明；③ 真实执行的命令与测试结果（`pytest` + `ruff` + `npm run build`）；④ 关键界面交互验证证据（截图或 E2E 记录）；⑤ 已知限制与未完成项。

### 7.3 Slice A + B 首轮验收门槛（最小闭环）
- **导航直觉性**：新打开工程后 1 次点击从第 1 组进入「模型数据与校准」；纯分销工程下「供应与制造」默认折叠，制造工程下自动展开。
- **双视角一致性**：默认业务视角无裸英文表名/列名与 `M3.1` 阶段代号；切到工程视角可查看全部底层规范列名与错误码。
- **高频录入与联动**：`transport_lanes` 前 3 列冻结横向滚动正常；起点/终点可按中文站点名搜索选中；右侧抽屉随 `rate_type` 实时联动并试算单票运费；将 FTL 载重改为 `0` 后，底部报错面板点击可滚至该行并高亮出错格，保存被 422 阻断且不写库。
- **最新设计基线对齐**：产线抽屉按 5 天工作制展示周名义产能换算；第 4 组「产线、加工与换型」呈现第 4 子页签「产线班次阶梯与有效产能」并如实标明“规范已登记 · 待入库接入”；库存/BOM 抽屉明确展示多级工艺半成品与无供给原料门禁提示。
- **跨存储回写恢复**：`csv_sync_pending=true` 时，底部状态条明确提示并支持一键重试回写恢复一致。
- **兼容性不退化**：既有 16 张表（含未纳入首期的 11 张表）读写、保存、Excel 粘贴与多表 Excel 导出全部正常，既有 P3.1 / P3.1.1 / P3.1.2 与 `test_p32_damping_materials_granularity.py` 自动化测试全部保持通过。
