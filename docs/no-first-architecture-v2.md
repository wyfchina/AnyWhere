# Anylo NO-First 架构重构与渐进演进设计方案（v2.0）

> **适用仓库与核查基线**：`c:\AI\Anylo`（当前工作分支 `feat/p3-2-data-studio-ab`，基线提交 `ad3f218`，已落地 P3.1/P3.1.1/P3.1.2 与 P3.2 Slice A–C3a）
> **文档状态**：规划设计（本轮仅新增本架构方案，未改动任何运行代码、未执行分支删除）
> **关联文档**：`docs/solution-design.md`、`docs/roadmap.md`、`docs/sop-18m-design.md`、`docs/p3-2-data-studio-redesign-spec.md`、`docs/p3-inventory-policy-spec.md`、`docs/p32-damping-materials-granularity.md`、`GLOSSARY.md`

---

## 0. 已冻结核心决策（2026-12-24）

以下 4 项架构决策已正式确认，作为后续 Phase 1–4 实施与验收的约束前提：

1. **支线代码处置**：Simio L2 适配全栈、运营数字孪生（Digital Twin）以及旧厂际快循环（fast-loop）在 Phase 1 **直接从主分支删除，仅依靠 Git 历史留存**，不设立 `legacy/` 归档目录。
   - **执行前提**：动手删除前，须先将当前 `feat/p3-2-data-studio-ab`（`ad3f218`）合入 `main`，并在合并提交上打历史标签 `archive/pre-no-first-v1`，确保随时可完整追溯旧代码。
2. **阶段先后顺序**：**先补齐完整 NO 多周期网络优化引擎能力（Phase 2），再建设 Headless Server 无头批跑与可编程底座（Phase 3）**。
3. **NO 引擎渐进式构建原则**：新建 `engine/no/` 模块，**从极简核心内核（NO-L0，纯 LP 最小流量守恒）起步，按独立可开关模块逐层累加至 NO-L3**，杜绝再次出现类似现有 `engine/sop/planner.py`（2,126 行单体函数）的高耦合代码结构。
4. **同源验真保留边界**：保留自研零商业授权的离散事件仿真引擎（`engine/des/`），将其定位收束为 **NO 候选方案的一键随机压力测试与安全库存验真翼**，不再单独打造重型独立仿真产品。

---

## 1. 产品重新定位与目标边界

### 1.1 新产品定位：Anylo NO+
将 Anylo 重构为：**「以多周期网络优化（NO）为主干、Headless 无头计算优先、内置同源随机仿真（DES）验真」的供应链网络与战术规划平台**。

- **主干职责（对标并超越 anyLogistix NO）**：回答战略与战术规划中最具付费意愿的决策——厂际分工、增减产线与班次、仓网开闭与扩建、委外/溢流仓配置、双源配额、关税与营运资金权衡、端到端全路径毛利还原。
- **验真翼职责（内置零授权 DES）**：同一套主数据无需重新建模，对 NO 选出的 2–3 套优胜方案一键执行多随机种子蒙特卡洛压力测试（需求抖动、断供、提前期波动），量化 OTIF 置信带与恢复时间（TTR）；换型敏感工厂可选调用轻量 L1 车间校核有效产能系数。
- **高层决策层（衔接 IBP / S&OP）**：在底层物理表之上提供商业假设台账（Business Assumptions）与年度预算（AOP）缺口瀑布视图，使输出直接对齐管理层决策语言（净利润、营运资金占用、交付风险下界），而非停留在运营成本明细。

### 1.2 明确放弃的边界与原因
- **不做企业级全流程 IBP 协作套件**：需求共识审批流、产品组合（PMR）生命周期治理属于组织流程与协同软件范畴，Anylo 作为“确定性计算与验真引擎”嵌入企业现有 S&OP/IBP 流程。
- **不做跨工具重型车间联调（Simio）与实时控制塔（Digital Twin）**：两者分别依赖昂贵第三方软件或实时执行数据流，与战略/战术网络优化的客户群、数据频率和维护成本严重错配，长期留在主仓库会持续分散研发资源。
- **不以服务业为近期目标**：当前数据本体面向实体货物流（站点、物料、库存、运力、BOM），保持制造业与多级分销聚焦。

### 1.3 AI 时代的必要性与独特性
- **必要性**：大模型（LLM）无法保证物料守恒、产能边界与全局最优，高代价供应链决策必须挂载确定性数学规划与仿真引擎；AI 越普及，企业越需要可编程、可审计的底层计算底座。
- **独特性**：
  1. **同源双引擎 + 硬门禁**：NO 优化、DES 随机压测与 L1 轻量校核共享唯一规范数据层，且内置不可绕过的输入硬门禁、中文 IIS 冲突诊断与 `kpi_publishable` 结果发布门禁；
  2. **Headless-First 开放集成**：提供无状态求解 API、批量情景扫描、CLI、Python SDK 与标准 MCP Server，既可嵌入企业 ERP/BI 定时批跑，也可作为内部 AI Agent 的确定性工具；
  3. **轻量化可解释输出**：通过端到端全路径还原与商业假设层，把“分段优化变量”翻译为管理层可读的毛利归因、缺口弥合与风险边界。

---

## 2. 现有资产全量盘点与“留 / 改 / 删 / 降级”清单

> 以下规模数据为基于 `c:\AI\Anylo`（`feat/p3-2-data-studio-ab` @ `ad3f218`）的源码静态统计：共 **83 个** `engine/` 文件、**19 个** `web/api/` 文件、**11 个**前端页面、**24 个**前端公共组件。

### 2.1 核心保留与重构升级清单

| 现有模块与代码位置 | 当前规模（约） | 处置方式 | 目标定位与调整要点 |
| :--- | :--- | :--- | :--- |
| **规范数据层与三栏数据工坊**<br>`engine/schema_registry.py`、`engine/validation_service.py`、`engine/storage/repository.py`、`engine/inventory_policy.py`、`web/ui/src/components/studio/` | ~8,400 行（P3.1/P3.2 Slice A–C3a 已落地） | **核心保留** | 唯一业务规则真相源、原子双写、库存策略继承与三栏工作台直接支撑 NO+ 平台 |
| **多求解器后端与中文 IIS**<br>`engine/sop/solver_backend.py`、`engine/sop/diagnostics.py`、`engine/sop/hooks.py`、`engine/sop/contracts.py`、`engine/sop/calibrator.py`、`engine/sop/rolling.py`、`engine/sop/variance.py` | ~3,400 行 | **重构复用** | `solver_backend.py`（Gurobi 原生 IIS + HiGHS/CBC/SCIP/GLOP）与 `diagnostics.py` 直接作为 `engine/no/` 求解底座；`planner.py`（2,126 行）按第 3 节拆解迁移 |
| **真实路网与独立 GFA 选址**<br>`engine/routing/gfa.py`、`providers.py`、`cities.py`、`web/ui/src/pages/NetworkGisPage.tsx` | ~2,900 行 | **保留并打通 NO** | GraphHopper + OSM + fail-closed 机制已验证，新增“GFA 候选点一键写入 NO 候选集（`Consider`）” |
| **自研零授权 DES 引擎**<br>`engine/des/`（9 文件）、`web/api/routers/des.py`、`web/ui/src/pages/DesWorkbenchPage.tsx` | ~5,800 行 | **保留为验真翼** | 收束定位为 NO 优胜方案的一键随机压力测试与安全库存验证，输出 OTIF 置信带与 TTR |
| **ETL 清洗与大规模聚类降维**<br>`engine/etl/`（6 文件）、`engine/excel_onboarding.py`、`engine/calibration/` | ~4,800 行 | **核心保留** | 支撑万级客户/SKU 接入 NO 前的清洗、ABC×XYZ/地理聚类降维与历史基线校准 |
| **轻量 L1 车间引擎与日历口径**<br>`engine/adapters/python_shopfloor.py`、`engine/adapters/_calendar.py`、`engine/adapters/protocols.py` | ~680 行 | **精简保留** | 供换型敏感工厂按需执行代表周产能校核，输出 5 天工作制有效产能系数至 `production_shift_tiers` |
| **分权式 AI 治理与前提证伪**<br>`engine/ai_governance/`（6 文件）、`web/api/routers/governance.py`、`web/ui/src/pages/GovernancePage.tsx` | ~2,500 行 | **保留并升级** | 承担 NO 方案审计、商业假设前提挑战与只读决策简报生成 |
| **ALX 导入导出桥接**<br>`engine/exporters/alx_*.py`、`engine/parsers/alx_*.py` | ~4,800 行 | **降级为可选插件** | 退出主流程默认入口，保留用于历史 ALX 案例迁移导入与 Phase 2 NO 标杆对账 |
| **末端 VRP 与场内扩展契约**<br>`engine/solvers/lastmile_vrp.py`、`engine/contracts_ext/` | ~1,650 行 | **降级为可选插件** | 从主线解耦，仅在客户需要城配路径或批次保质期扩展时按需加载 |

### 2.2 Phase 1 精确删除清单（先合入 `main` 并打标签 `archive/pre-no-first-v1`）

| 拟删除模块 | 精确文件 / 目录路径 | 当前规模（约） | 删除前必须完成的解耦迁移项 |
| :--- | :--- | :--- | :--- |
| **Simio L2 适配全栈** | `engine/adapters/simio_isa95_mapper.py`<br>`engine/adapters/simio_shopfloor.py`<br>`engine/adapters/simio_transports.py`<br>`web/api/routers/simio.py`<br>`web/ui/src/pages/SimioLabPage.tsx`<br>`data/simio_template/`<br>`tests/test_m51_simio_adapter.py` | ~3,300 行 + 模板 | ① 清理 `web/api/main.py` 中的 `simio.router` 注册与 `web/api/routers/simio.py` 对 `solve_interplant_fast` 的引用；<br>② 清理 `engine/adapters/__init__.py`、`web/ui/src/App.tsx`、`AppShell.tsx` 及 `workspaceStore.ts` 中 Simio 路由与导航项 |
| **运营数字孪生（控制塔）** | `engine/twin/`（4 文件：`__init__.py`、`alerts.py`、`countermeasures.py`、`snapshot.py`）<br>`web/api/routers/twin.py`<br>`web/ui/src/pages/DigitalTwinPage.tsx`<br>`tests/test_m6_digital_twin.py` | ~3,250 行 | **关键解耦点（已源码核实）**：`web/api/routers/sop.py`（第 33、50、516 行）与 `engine/sop/rolling.py`（第 17、22 行）当前直接导入 `engine.twin.OperationalSnapshot`。**删除 `engine/twin/` 前，必须先将最小滚动快照数据结构迁入 `engine/no/contracts.py`（或 `engine/sop/contracts.py`），并同步更新这两处导入**；同时移除 `web/api/main.py` 的 `twin.router` 注册及前端路由 |
| **旧厂际快循环与旧编排器** | `engine/solvers/interplant_fast.py`<br>`engine/orchestrator.py`<br>`web/ui/src/pages/ShopfloorTracePage.tsx`<br>`web/api/routers/runs.py` 中旧 fast-loop 端点（按实际调用核查清理） | ~2,150 行 | ① 先从 `engine/orchestrator.py` 抽取乒乓振荡检测、松弛告警与 `kpi_publishable` 判定逻辑迁入 `engine/no/postprocess/kpi_gate.py`；<br>② 从 `engine/solvers/interplant_fast.py` 保留产能调整阻尼与 5 天工作制产能核算规则至 `engine/no/modules/`；<br>③ 核查并迁移/下线仅依赖旧快循环的测试（如 `test_m23_orchestrator.py`、`test_m22_shopfloor_solvers.py` 中对应旧用例） |

> 说明：执行删除时同步核对 `web/ui/src/pages/OperationsCarbonPage.tsx`，其图表与指标页签并入精简后的「决策总览」与「NO 工作台」，不保留独立一级菜单。

---

## 3. 渐进式 NO 引擎架构（`engine/no/`：从极简内核开始逐层累加）

### 3.1 现有 `sop/planner.py` 的结构性痛点
当前 `engine/sop/planner.py` 为 **2,126 行单体实现**，变量声明、约束构建、目标函数、跨桶映射、结果提取与财务台账混杂在同一个长流程中。任何新 NO 能力（如设施开闭、多级流、关税、自定义约束）若继续直接往里追加，都会放大回归风险与调试难度。

### 3.2 极简可插拔内核设计
重构目标：**内核只负责编译调度，不写入任何具体业务数学公式**；每个业务能力作为一个独立模块按需注册。

```text
engine/no/
├── __init__.py
├── ir.py                      # 不可变中间表示 NoModelInput / NoPeriod / NoNode / NoArc（与 CSV/SQLite/Excel 解耦）
├── contracts.py               # 统一运行配置 NoRunConfig、结果包 NoPlanResult、迁入的 OperationalSnapshot
├── module_base.py             # NoModelModule 协议（name / requires_mip / register_variables / register_constraints / register_objective / extract）
├── kernel.py                  # 极简编排器（目标 < 400 行）：IR 编译 → 模块注册 → 求解 → IIS → 提取 → 后处理
├── compiler.py                # 将 CaseBundle / 无状态 JSON 规范映射为 NoModelInput（含稀疏合法边剪枝）
├── tightener.py               # 自动紧界 Big-M 推导与变量界收缩工具（服务 NO-L2 / L3）
├── modules/
│   ├── flow_balance.py        # [L0] 任意多级有向网络流与节点物料守恒
│   ├── demand_fulfillment.py  # [L0] 需求交付、未满足惩罚与服务下限
│   ├── inventory_carry.py     # [L0] 期初/期末库存结转与持货成本
│   ├── bom_production.py      # [L1] BOM 耗用、多级半成品与制造资质边
│   ├── shift_capacity.py      # [L1] 产线×期间班次阶梯、5 天工作制与有效产能系数、加班/委外
│   ├── warehouse_capacity.py  # [L1] 库容峰值、出入库吞吐与溢流外租仓
│   ├── transport_pools.py     # [L1] 长协/现货运力池与满载折算
│   ├── rolling_stability.py   # [L1] 锁定期工单、防抖动与产能调整阻尼
│   ├── facility_open_close.py # [L2] Include/Consider/Exclude 三态、分期开闭/扩建 0-1 变量与 CapEx/固定费
│   ├── assets_constraints.py  # [L2] 资产数量上限/下限与区域组合规则
│   ├── custom_constraints.py  # [L3] 表驱动/JSON 声明式约束（MOQ、单源、份额、碳排/营运资金上限）
│   ├── tariffs_and_finance.py # [L3] 跨区关税（从价+固定）与 WACC 营运资金成本
│   └── piecewise_pricing.py   # [L3] 分段阶梯费率/折扣与帕累托前沿扫描
└── postprocess/
    ├── path_reconstructor.py  # 端到端全路径拼接还原器（供应商→工厂→仓网→客户全链路成本/毛利）
    ├── kpi_gate.py            # kpi_publishable 发布门禁（未收敛/Gap 超限/松弛触发/无供给原料/振荡）
    └── financial_gap.py       # 商业假设影响与 AOP 年度预算缺口瀑布计算
```

**内核执行管线（`kernel.py`）**：
```text
NoModelInput (ir.py)
  → 稀疏化与紧界计算 (compiler.py / tightener.py)
  → 按启用层级顺序遍历 modules[]：
      1. register_variables(ctx)
      2. register_constraints(ctx)     # 同时向 ConstraintMeta 注册中文业务说明
      3. register_objective(ctx)
  → 调用统一 solver_backend.py（Gurobi / HiGHS / CBC / SCIP / GLOP）
  → 若 INFEASIBLE → 自动触发原生或弹性删减 IIS（diagnostics.py）并转中文报告
  → 若 OPTIMAL / FEASIBLE / TIME_LIMIT → 各模块 extract(ctx) 输出标准明细 DataFrame
  → 执行 postprocess 管线（全路径还原 → kpi_publishable 门禁 → AOP 缺口核算）
  → 返回不可变 NoPlanResult
```

### 3.3 四层渐进能力栈（NO-L0 → NO-L3）

| 层级 | 解决的业务问题 | 启用模块 | 变量 / 约束类型 | 最少输入表 | 独立验收标准 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **NO-L0**<br>最小核心流 | 任意多级有向网络上“谁发给谁、留多少库存、总变动成本最低” | `flow_balance`<br>`demand_fulfillment`<br>`inventory_carry` | 纯线性规划（LP），秒级求解 | 4 张基础表：`sites`、`products`、`transport_lanes`、`demand_orders`（可选 `inventory_policies`） | 3 节点 × 2 周期 Excel 手算基准误差 < 1e-6；支持厂际直发、总仓→分仓→客户任意跳数与越库 |
| **NO-L1**<br>制造与产能弹性 | 复现并完整取代现有 `sop/planner.py`：班次、加班、委外、BOM、库容峰值、运力池、滚动锁定期 | NO-L0 + `bom_production`、`shift_capacity`、`warehouse_capacity`、`transport_pools`、`rolling_stability` | LP 或轻度 MIP（按需启用整数班次） | NO-L0 + 制造/BOM/班次/库容/运力表 | 与现有 `test_m_s1_sop_18m.py`、`test_p32_damping_materials_granularity.py` 结果口径一致，切换后无回归 |
| **NO-L2**<br>战略选址与分期开闭 | 对齐 anyLogistix NO 核心：哪些候选厂/仓该开、何时开/关/扩建、资产组合数量约束 | NO-L1 + `facility_open_close`、`assets_constraints` | 混合整数规划（MIP：0-1 开闭与扩建变量 + CapEx/折旧/固定运营费） | NO-L1 + 站点三态（`Include/Consider/Exclude`）、固定费/CapEx 与资产组约束表 | GFA 候选点一键导入 `Consider` 并完成开闭择优；跨期开闭无违背先开后用逻辑；对标 ALX NO 标杆场景 |
| **NO-L3**<br>商业规则与财务贸易 | 复杂合同约束（MOQ、单客单源、份额上下限、碳排/资金上限）、关税、分段运价折扣与帕累托前沿 | NO-L2 + `custom_constraints`、`tariffs_and_finance`、`piecewise_pricing` | MIP（表驱动声明式规则 + `tightener.py` 自动紧界 Big-M） | NO-L2 + 约束规则表、关税表、阶梯费率表 | 无需改 Python 代码即可增减 MOQ/单源/份额/碳排约束；`tightener` 自动推导的 Big-M 与手工紧界结果一致且显著收敛加速 |

### 3.4 与现有 `engine/sop/planner.py` 的平滑迁移策略
- **不直接暴力删写 `planner.py`**：Phase 2 期间保持 `engine/sop/planner.py` 作为对照基准；每完成一层（L0 → L1），用同一套输入并行比对 `engine/no/` 与 `planner.py` 的目标函数、产量、库存、发运量与约束占用。
- **L1 等价验证通过后再切换路由**：当 NO-L1 通过全部既有 S&OP 回归测试及 3 节点手算基准后，将 `/api/sop/*` 底层调用统一切换至 `engine/no/kernel.py`，随后再停用旧单体 `planner.py`。
- **后处理独立价值**：即使在 NO-L0/L1 阶段，也可先行挂载 `path_reconstructor.py`（端到端全路径拼接）和 `kpi_gate.py`，让业务人员立即获得比传统分段流量表更清晰的客户/产品全链路毛利视图。

---

## 4. Headless-First 无头引擎与批跑架构（Phase 3）

对标并超越 anyLogistix Server，在 Phase 2 完整 NO 引擎稳定后启动建设，面向自动化 ERP 调度、多参数批跑与 AI Agent 工具调用：

### 4.1 版本化 OpenAPI（`/api/v1/headless/*`）
1. **无状态单次求解（Stateless Solve）**：
   - `POST /api/v1/headless/no/solve`：调用方直接提交规范 JSON/ZIP 数据包 + 启用层级（`L0`–`L3`）+ 求解参数，无需事先在 UI 建工程。同步（小模型）或异步（返回 `job_id`）输出最优解、端到端全路径、中文 IIS 报告、KPI 摘要与 `run_manifest.json`。
   - `POST /api/v1/headless/validate`：仅执行 `schema_registry.py` + `validation_service.py` 规范校验，返回单元格级 `ValidationReport`。
2. **有状态工程批跑与参数扫描（Batch / Sweep）**：
   - `POST /api/v1/headless/batches`：给定工程基准情景与参数矩阵（如需求增速 × 关税 × 候选仓开关），并发展开全部变体，输出横向对比汇总表与帕累托推荐集。
   - 支持 **`Idempotency-Key` 幂等键**、API Token 鉴权与完成回调 **Webhook**。

### 4.2 任务调度升级（替换现有 2 线程 `ThreadPoolExecutor`）
现有 `web/api/jobs.py` 使用进程内 `ThreadPoolExecutor(max_workers=2)`，无法真正终止卡死的求解器进程，也缺乏资源隔离。Phase 3 升级为：
- **持久化任务队列 + 子进程隔离 Worker**（单机版使用 SQLite 状态机 + 独立 Worker 子进程 / `ProcessPoolExecutor`，多机部署可平滑替换队列后端）；
- 支持**真实任务取消**（终止底层求解器子进程）、单任务超时限制、线程与内存配额；
- 每次任务强制生成不可变 **`run_manifest.json`**（记录输入 SHA-256、Git 版本、求解器类型与版本、MIP Gap、实际耗时、随机种子、`kpi_publishable` 与 `kpi_gate_reason`），保障历史结果可审计复现。

### 4.3 三大原生可编程入口
- **CLI（`anylo`）**：`anylo validate`、`anylo solve no --level L2`、`anylo batch sweep.yaml`、`anylo stress-test des`，便于接入 CI、Airflow、Windows 任务计划进行月度自动滚动批跑。
- **Python SDK（`anylo-client`）**：封装类型安全的提交、轮询、取消、拉取全路径 DataFrame 方法，服务咨询顾问与企业运筹团队。
- **标准 MCP Server**：暴露 `validate_network`、`run_no_scenario`、`diagnose_infeasibility`、`stress_test_des` 四个只读/计算型工具，供外部 AI Agent 把 Anylo 当作确定性供应链计算引擎安全调用。

---

## 5. 同源验真、高管假设层与精简 6 页 UI

### 5.1 GFA → NO → DES 同源闭环
1. **GFA（GraphHopper 真实路网）**：输出重心候选站点坐标与覆盖分析 → 一键写入 NO 站点表的 `Consider` 候选集；
2. **NO（L0–L3）**：输出网络开闭、多周期产-仓-运最优流量与端到端全路径毛利 → 挑选 2–3 套候选方案；
3. **内置 DES（零额外建模）**：直接复用同一规范数据与 NO 方案配置，一键运行多 Replication 蒙特卡洛压力测试（需求抖动、供应商断供、提前期波动），展示真实 OTIF P10/P50/P90 置信带与恢复时间（TTR）；
4. **可选 L1 瓶颈周校核**：对换型敏感工厂，可选调用 `python_shopfloor.py` 按 5 天工作制校核代表周有效产能系数并写回 `production_shift_tiers`。

### 5.2 商业假设台账与 AOP 缺口视图（高层界面）
- 在底层规范主数据表之上增加轻量的 **商业假设台账**（区域需求增减、原料价格波动、新厂/新仓投产延期、关税税率、库存资金成本 WACC），与 `ScenarioOverlay` 映射；
- 支持录入年度预算目标 **AOP（收入 / 毛利 / 营运资金 / OTIF）**，自动生成“基准滚动计划 vs AOP 目标”**缺口瀑布图**与 **3 套备选弥合方案权衡卡**，并列呈现利润变化、库存现金占用、交付风险下界与行动建议。

### 5.3 双层门禁与分权式 AI 治理
- **运行前输入硬门禁（P3.3）**：UI 与 Headless API 统一执行——任一 `ERROR`、存在 `csv_sync_pending` 或情景版本未确认，一律返回 `422` / `409` 并附定位报告，**严禁提供任何“强制运行”开关**。
- **运行后发布门禁**：由 `engine/no/postprocess/kpi_gate.py` 统一判定；出现未收敛、Gap 超阈值、松弛约束触发、无供给原料或振荡时，显式置 `kpi_publishable=False` 并在界面醒目提示 `kpi_gate_reason`，防止误导高管决策。
- **分权式 AI 质询**：仅承担规则合规核对、异常归因解释、前提假设反事实证伪与汇报简报起草，严禁直接修改确定性输入表或覆盖求解结果。

### 5.4 前端一级菜单精简映射（11 页 → 6 页）

| 新一级菜单（6 页） | 合并 / 继承的现有页面 | 核心职责与用户群 |
| :--- | :--- | :--- |
| **1. 决策总览与方案对比** | 合并 `OverviewPage` + `FinancialsPage`（吸收 `OperationsCarbonPage` 核心汇总页签） | 商业假设对比、AOP 缺口瀑布、多方案利润/资金/OTIF 风险权衡、端到端全路径毛利（高管 & 总监） |
| **2. 模型数据与体检** | 沿用 `DataStudioPage` + `components/studio/*` | 三栏主数据维护、6 组 NO 实体导航、ETL 质量体检、大规模聚类降维、历史基线校准（计划员 & 顾问） |
| **3. 路网与绿地选址（GFA）** | 沿用 `NetworkGisPage` | GraphHopper 真实路网、服务圈、GFA 选址及“候选站点一键入 NO”（网络规划师） |
| **4. 网络优化与 S&OP（NO）** | 升级 `SopWorkbenchPage` | L0–L3 层级开关、设施开闭、产-仓-运热力图、声明式约束配置、多求解器/中文 IIS 诊断与全路径下钻（核心主舞台） |
| **5. 风险仿真压测（DES）** | 沿用 `DesWorkbenchPage` | 对 NO 优胜方案一键执行随机断供/波动多 Replication 压测与安全库存验证（计划员 & 风控） |
| **6. 批跑自动化与治理** | 升级 `GovernancePage` | Headless 批跑任务队列、参数扫描矩阵、API Token/Webhook 管理、`run_manifest` 审计与 AI 前提证伪（管理员 & 顾问） |

*下线移除页面：`SimioLabPage`、`DigitalTwinPage`、`ShopfloorTracePage`（`OperationsCarbonPage` 改为嵌入式结果页签）。*

---

## 6. 分阶段落地路线图与验收门禁

严格按照已确认的 **Phase 1 → Phase 2 → Phase 3 → Phase 4** 顺序推进：

| 阶段 | 核心目标 | 关键交付物 | 独立验收门槛 |
| :--- | :--- | :--- | :--- |
| **Phase 1**<br>瘦身收口与运行前硬门禁 | 删除支线包袱、收口 6 页 UI、落地 P3.3 硬门禁 | ① 合入 `feat/p3-2-data-studio-ab` 至 `main` 并打标签 `archive/pre-no-first-v1`；<br>② 迁移 `OperationalSnapshot` 与 `kpi_gate` 后，按 §2.2 删除 Simio / Twin / 旧 fast-loop 全栈；<br>③ 一级菜单由 11 页收口为 6 页；<br>④ 落地 `scenario_confirmations` 表（Q8-A）与运行前零 `ERROR` 硬阻断 | 仓库内零残余 Simio/Twin 导入；`pytest` 保留用例、`ruff`、`npm run build` 全绿；脏草稿或未确认版本无法启动任何求解/仿真（返回 409/422）；`test_engine_decoupling.py` 通过 |
| **Phase 2**<br>渐进式 NO 引擎（L0→L3） | 用模块化 `engine/no/` 逐步替代 `sop/planner.py` 并补齐完整 NO 能力 | ① **L0**：`ir.py`/`kernel.py`/`module_base.py` + 最小流量守恒纯 LP；<br>② **L1**：生产/班次/库容/运力池/滚动稳定性（对齐原 S&OP）；<br>③ **L2**：三态选址、分期开闭 CapEx、资产数量约束、GFA 一键衔接；<br>④ **L3**：表驱动声明式约束 + `tightener.py` 自动紧界 Big-M + 关税/WACC/分段费率；<br>⑤ 独立后处理 `path_reconstructor.py`（端到端全路径） | L0 通过 3 节点 × 2 周期 Excel 手算守恒基线（误差 < 1e-6）；L1 与原 `sop/planner.py` 同输入回归口径一致后切换默认路由；L2 通过至少 1 个 ALX NO 标杆场景对账（含开闭与资产约束）；L3 声明式 MOQ/单源/碳排约束免改代码生效，且 `kernel.py` < 400 行 |
| **Phase 3**<br>Headless Server 与可编程底座 | 构建轻量自动化批跑服务（对标并超越 ALX Server） | ① `/api/v1/headless/*`（无状态求解、校验、参数矩阵批跑、幂等键、Token、Webhook）；<br>② 子进程隔离 Worker 池（真实取消、超时、配额）与 `run_manifest.json` 审计清单；<br>③ `anylo` CLI、`anylo-client` Python SDK、标准 MCP Server | 外部脚本可无状态提交并拿到完整全路径与中文 IIS；24 组情景扫描可并发批跑并中途安全取消目标子进程；同一 `run_manifest.json` 复跑结果一致 |
| **Phase 4**<br>高管假设层与全链路闭环 | 补齐商业决策语言与 GFA→NO→DES 零建模闭环 | ① 商业假设台账与 AOP 缺口瀑布图 + 3 方案权衡卡；<br>② GFA 候选点 → NO 优化 → DES 一键压测（OTIF 置信带/TTR）→ AI 分权质询端到端贯通 | 业务用户无需手改底层 CSV/YAML 即可完成“改假设 → 对比 AOP 缺口 → 一键压测候选方案 → 输出带风险下界与门禁状态的决策简报” |

---

## 7. 全局开发红线（贯穿 Phase 1–4）

1. **单一规则真相源**：所有新增实体（如候选站点三态、资产约束、关税、阶梯费率、声明式规则）字段与校验一律先登记在 `engine/schema_registry.py`，由 `engine/validation_service.py` 统一执行，前端与无状态接口不得另写第二套校验规则。
2. **零破坏持久化迁移（Q8-A）**：涉及 SQLite 持久化扩展一律通过新增独立表实现，不直接修改既有表列；每次建表变更须在旧库副本完成升级/回滚/重建验证。
3. **零案例硬编码**：严禁在 `engine/` 任何模块引入案例专属站点、物料或工厂编码，持续保持 `tests/test_engine_decoupling.py` 通过。
4. **禁止静默退化**：GraphHopper 不可达或越界时显式 fail-closed；运行前门禁严禁“强制运行”旁路；运行后 `kpi_publishable=False` 严禁静默当作可发布结果输出。
5. **文档与实现严格同步**：每一阶段提交须附带变更文件清单、API/Schema 兼容性说明、实际执行的测试命令与结果（区分已实测与未验证范围）。

---

## 8. 基于 6 组 ALX 3.4.3 Pro 实跑样本的 NO 输入/输出口径与对账基准（实测核验）

> **样本存放位置（本地留存，不入 Git）**：输入提取自本机 `anyLogistix 3.4.3` 安装包 `BOOT-INF/classes/examples/pro/` 至 `output/alx/no_benchmarks/inputs/`；实跑输出同步自原导出目录至 `output/alx/no_benchmarks/outputs/`（未修改 `data/alx_export_template/no/` 只读底板）。以下全部数字与表头均经脚本只读解析核实。

### 8.1 样本清单与实测基准汇总（Iter 1，均确认与 Pro 版输入同源）

| 案例短名 | 输入工作簿（非空核心表） | 输出工作簿（表数 / 迭代数） | 规模特征（实测） | Iter 1 目标函数与核心科目（USD） | 对应 Anylo 验收层 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **`master_planning`** | `NO_Master_Planning.xlsx`（32 表 / 30 非空） | `NO Master Planning.xlsx`（14 表 / 3 迭代） | 1 厂 + 9 DC（含 3 `Consider`）+ 100 客户 + 12 月；`Assets Constraints: DCs ∈ [1, 2]` | Objective `443,256.03`（Revenue `1,112,220` / Prod `-405,020` / Other `-255,500` / Trans `-7,991.40` / Carrying `-452.57`） | **NO-L1 / L2**（预生产 + 选址开闭 + 资产上限） |
| **`global_no`** | `NO_Global_Network_Optimization.xlsx`（36 表 / 35 非空） | `NO Global Network Optimization.xlsx`（14 表 / 5 迭代） | 2 厂 + 25 DC + 153 客户 + 15 SKU + 1 周期；85 条 `Tariffs` | Objective `28,946,861.20`（Revenue `173,661,280` / Supply `-75,760,880` / Prod `-47,887,320` / Trans `-10,276,346.56` / **Tariffs `-7,572,299.80`** / **Customer Tariffs `-2,611,672.44`** / Other `-605,900`） | **NO-L2 / L3**（跨国开闭 + 关税双科目核算） |
| **`dc_size`** | `NO_DC_Size_Selection.xlsx`（含 `Step Functions` 57 行、`Custom Constraints` 16 行、`Objective Members` 17 行） | `NO DC Size Selection.xlsx`（14 表 / 1 迭代） | 1 DC + 100 客户 + 12 月；3 档仓容（600k / 900k / 1.2M 件） | Objective `33,822,444.05`（Revenue `250,876,080` / Supply `-215,036,640` / Trans `-902,995.95` / Carrying `-42,000` / **Maintenance `-72,000`** / **Investment `-1,000,000`**） | **NO-L2 / L3**（离散仓容分档 + 自定义目标项） |
| **`cts_auto`** | `NO_Customers_Profitability_CTS.xlsx`（28 非空表） | `NO Customer Profitability in Automotive Components Distribution.xlsx`（**10 张 CTS 表** / 1 迭代） | 1 供应商 + 3 DC + 24 客户 + 5 SKU + 1 周期 | 逐路径拆分 `leg I / leg II / leg III / total`（运输、持货、出入库、Other、关税、初始费、供给费、收益与利润） | **`path_reconstructor.py`**（全路径客户毛利对标） |
| **`us_dist`** | `NO_US_Distribution_Network.xlsx`（29 表 / 27 非空） | `NO US Distribution Network.xlsx`（14 表 / 10 迭代） | 1 供应商 + 19 DC + 70 客户 + 5 SKU；4 条 `Assets Constraints`（`Ports/West/South/East = 1..1`） | Objective `17,965,969.02`（Revenue `50,299,200` / Supply `-20,160,000` / Trans `-8,007,224.58` / **Initial `-3,000,000`** / Other `-438,000` / In+Out Proc `-728,006.40`） | **NO-L2**（GFA→NO 选址、分区资产约束、一次性开办费） |
| **`shared_resource`** | `NO_Shared_Resource_Optimization_with_Custom_Constraints.xlsx`（33 表 / 32 非空） | `NO Shared Resource Optimization.xlsx`（14 表 / 1 迭代） | 1 供应商 + 3 DC + 1 客户 + 3 SKU + 14 期；94 条 `Product Flows` + 123 条 `Custom Constraints` | Objective `59,970,439.33`（Revenue `63,137,550` / Carrying `-2,123,582.60` / Trans `-1,028,928.07` / Other `-14,600`） | **NO-L3**（多方式共享运力与声明式表达式） |

> 核验说明：6 份输出均与提取的 Pro 版输入匹配（如 `master_planning` 的 9 DC / 3 `Consider` / 12 月 / 3 迭代、`us_dist` 的 4 组区域约束与每座 DC `$1,000,000` 开办费、`global_no` 的 15 SKU 与关税费率逐项吻合）。

### 8.2 ALX 标准输出表与 Anylo `engine/no/` 输出契约映射

#### A. ALX NO 标准 14 张输出表
| ALX 输出表名（`Custom Table N`） | 实测核心列 | 对应 Anylo `engine/no/` 输出 |
| :--- | :--- | :--- |
| `Product Flows Table` (1) | `Period / From / To / Arrival Period / Product / Flow / Distance / Vehicle Type / Travel Time, day / Out·In Processing / Transportation / Tariff / Penalty / CO2 / Supply Cost` | `flow_balance` + `tariffs_and_finance` 提取明细（补齐到达期在途与碳排） |
| `Site State Table` (2) | `Period / Site / Initial State / New State / Initial Cost / Closing Cost` | `facility_open_close` 状态切换事件表 |
| `Other Costs Table` (3) | `Period / Site / Other Cost, per day / Other Cost, per period` | `facility_open_close` 按期固定运营费台账 |
| `Operating Sites Table` (4) | `Period / Site / Status / Initial Cost / Closing Cost / Other Cost, per period / Total Cost` | 设施生命周期汇总表（按站点×期间） |
| `Storage by Product Table` (5) | `Period / Facility / Product / In Flow / Initial Storage / Storage / Out Flow / Carrying Cost / Storage Min·Max / Understock·Overstock Penalty` | `inventory_carry` + `warehouse_capacity` 台账 |
| `Production Cost Table` (6) / `Production Flows Table` (7) | `BOM / End Product / Amount / Production Cost / Min·Max Throughput / Penalty`；`Consumed / Produced` | `bom_production` + `shift_capacity` 产线与耗料明细 |
| `Shared Flow Constraints Table` (8) / `Shared Storages Constraints Table` (9) | `Flow(volume) / Flow Min·Max / Over·Under Cost`；`Storage / Min·Max / Penalty` | `transport_pools` 与 `warehouse_capacity` 聚合约束占用 |
| `Demand Fulfillment Table` (10) | `Customer / Product / Demand Min·Max / Satisfied / Percentage / Revenue / Under·Over Cost / Penalty` | `demand_fulfillment` 履约与罚金表 |
| `Vehicle Flows Table` (11) | `Source / Destination / Vehicle Type / Vehicle Trips / Cost / CO2 / Min Load / Actual Load` | `transport_pools` / 车次折算表（可选启用） |
| `Named Expressions Table` (12) / `Objective Members Table` (13) | `Expression Name / Value`；`Objective Member / Value` | `custom_constraints` 观测值 + 目标项明细分解 |
| `Overall Stats Table` (14) | 全部带符号成本/收入科目（含独立 `Tariffs` 与 `Customer Tariffs`）及 `Objective` | 方案级 P&L 汇总（与 `kpi_gate.py` 联动） |

#### B. ALX Cost-to-Serve 10 张输出表（直接指导 `path_reconstructor.py` 契约）
实测 `cts_auto` 导出包含 5 张 CTS 专属表（`Cost to Serve Table`、`Cost to Serve Light Table`、`Cost to Serve by Product Table`、`Cost to Serve by Destination Table`、`Aggregated Values Table`）与 5 张明细支撑表（`Product Flows`、`Storage by Product`、`Production Flows`、`Production Cost`、`Demand Fulfillment`）。
- **对 Anylo 的设计输入**：`engine/no/postprocess/path_reconstructor.py` 应默认产出 **4 张标准视图**（对标并超越 CTS）：
  1. **全路径明细表**（不限 `leg I / II / III` 三段固定上限，支持任意跳数 `hops` JSON + 分段距离/运输/持货/装卸/固定费/关税/供给费/营收/利润）；
  2. **精简毛利表**（`Source → Destination × Product`，单件/总服务成本、营收与毛利）；
  3. **按产品盈利汇总表**；
  4. **按客户/目的地盈利汇总表**（直接支撑第 1 页「决策总览」客户盈利排行）。

### 8.3 四大核心建模口径实测核实结论（作为 NO-L2 / L3 硬规格）

1. **选址开闭、状态切换与费用归集口径**
   - `Initially Open = True` 且 `Inclusion Type = Consider`（如 `master_planning` 的 3 座候选仓）允许求解器在首期关闭，`Site State Table` 记为 `Open → Closed`（`Closing Cost` 仅发生一次）；
   - `Initially Open = False` 且 `Inclusion Type = Consider`（如 `us_dist` 的候选仓与港口）允许开启，`Site State Table` 记为 `Closed → Open`，**`Initial Cost` 仅在开启当期计提一次**（如 Iteration 1 新开 `DC Austin`、`DC Lynchburg`、`DC Reno` 各 `$1,000,000`，港口 `$0`，合计 `-$3,000,000`）；
   - 按日/按期固定运营费（`Facility Expenses.otherCost`）只要站点当期 `Status = Open` 即持续计入 `Other Costs Table` 与 `Operating Sites Table`，关仓当期停止发生。
2. **关税双科目与计税基数（已在 `global_no` 逐行验算确认）**
   - **设施间调拨关税（`Tariffs`）**：`Ad Valorem` 按 **`Products.Cost`（单位成本）** 计税。实测验证（`Port Guayaquil → DC Buenos Aires`）：`Small appliances`（成本 `150`）× `20%` = `30.0/件`；`Large home appliances`（成本 `650`）× `20%` = `130.0/件`；`Gardening equipment`（成本 `640`）× `18%` = `115.2/件`。
   - **面向客户出口/进口关税（`Customer Tariffs`）**：`Ad Valorem` 按 **`Products.Selling Price`（销售单价）** 计税。实测验证（`Port Guayaquil → 客户`）：`Furniture`（售价 `1,150`）发往哥伦比亚（`15%`）为 `172.5/件`，发往巴拉圭（`18%`）为 `207.0/件`。
   - **Anylo 建模规范**：`engine/no/modules/tariffs_and_finance.py` 必须同时支持 `COMPOUND`（`ad_valorem × tax_base + fixed_per_unit`），默认按“设施间用单位成本、对客户用售价”区分，并允许在关税表显式覆盖 `tax_base`（`COST / PRICE`），输出时分开列示 `Tariffs` 与 `Customer Tariffs`。
3. **离散仓容分档（不照搬 ALX `Step Functions` 手工拼装）**
   - ALX 在 `dc_size` 中为表达 3 档仓容（`600k / 900k / 1.2M` 件对应维护费与投资额）被迫编写了 57 行 `Step Functions` + 16 条 `Custom Constraints` + 自定义 `Objective Members`（`Maintenance Cost` 与 `Investment Cost`）。
   - **Anylo 简化超越方案**：在 NO-L2 新增一等公民表 **`facility_capacity_tiers`**（站点、档位名、容量上限、一次性投资 CapEx、按期维护固定费），由 `facility_open_close.py` 自动编译为互斥 0-1 档位变量，无需用户手写阶跃表达式；`custom_constraints.py` 仅承接真正的非标准业务规则（MOQ、单源、份额、碳排/营运资金上限、多方式共享运力上限）。
4. **多迭代候选方案对比（`Iterations`）**
   - `master_planning`（3 迭代）、`global_no`（5 迭代）、`us_dist`（10 迭代）均使用 **Pool Solutions（Top-K 次优候选解池）** 给规划师展示“最优解与次优替代网络”的成本权衡（如 `us_dist` Iteration 1 开 3 座 `$1M` 仓、Iteration 2 改用 `$1.25M` 仓但运费降 `$179k`）。
   - **Anylo NO-L2/L3 增强项**：在 `kernel.py` 中对 MIP 求解可选开启 `solution_pool_size`（Gurobi 原生 Solution Pool / 开源 No-Good Cut 循环迭代 Top-K），直接向「决策总览」输出 3–5 套最优/次优备选网络，无缝衔接 DES 压测比较。
