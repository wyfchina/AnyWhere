# Anylo 阶段 6 详细设计规格：运营级数字孪生（快照滚动预测、异常预警与对策推演）

> **归档声明（2026-12-25）**：本文是阶段 6（运营级数字孪生）的历史设计记录，保留作参考，**不代表当前实现**。对应后端 `web/api/routers/twin.py`、脚本 `scripts/run_digital_twin.py` 与前端 `DigitalTwinPage.tsx` 已在 NO-First Phase 1 删除。当前架构与路线以 [`no-first-architecture-v2.md`](no-first-architecture-v2.md) 为准；本文不逐行重写。

## 修订记录

| 版本 | 日期 | 作者 | 变更摘要 |
| :--- | :--- | :--- | :--- |
| **v0.1** | 2026-12-12 | Anylo Team | 固化阶段 6（运营级数字孪生）工程规格：确立时点实态快照 4 表格式与不可变基线覆写机制、短周期 2–8 周滚动推演链路、5 类分级预警与跨期生命周期追踪（`NEW`/`PERSISTING`/`ESCALATED`/`RESOLVED`）、5 类标准化应急动作派生与“追加成本 vs 挽回收益”量化权衡矩阵，以及 FastAPI `/api/twin/*` 与 CLI 契约（`ADR-P6-01`–`ADR-P6-05`）。 |

---

## 1. 目标与职责边界

阶段 6 将 Anylo 从离线长周期规划（阶段 1.5–5）延伸至面向日常调度与应急决策的**短周期运营级数字孪生（Operational Digital Twin）**：
1. **运行快照同步与滚动预测**（`engine/twin/snapshot.py`）：按日/周注入现场实态快照（站点可用库存、在途运单 ETA、车间当前 WIP 与在制工单、锁定订单及短期滚动需求），以非侵入方式覆写仿真初态并调用快循环求解未来 2–8 周运营轨迹。
2. **可配置分级预警引擎**（`engine/twin/alerts.py`）：每次滚动推演后自动检测安全库存击穿、重点客户 OTIF 低于红线、产线负荷超限、月台排队超时及预计断供窗口，计算潜在财务影响并追踪预警在多期滚动中的新增、维持、升级与消除。
3. **应急对策派生与量化权衡**（`engine/twin/countermeasures.py`）：针对任意预警自动派生 ≥ 3 套标准化应急动作（加班增班、跨厂转产、加急运输、DC 间调拨、切换备用供应商），通过快循环引擎批量评估并输出“追加成本 vs 挽回缺货/利润”权衡矩阵，供责任人审视拍板。

**责权边界**：数字孪生引擎仅承担确定性初态覆写、快循环滚动求解、量化预警与多方案权衡计算，**不替代人的商业决策与责任承担**。

---

## 2. 核心架构决策（ADR）

### ADR-P6-01：快照与静态物理网络不可变解耦
- **背景**：若滚动推演直接修改静态主数据，会破坏基准案例（`cases/<case_id>/`）的长期规划口径并污染多方案谱系。
- **决策**：`apply_snapshot_to_bundle(base_bundle, snapshot)` 始终深拷贝构造仅用于本次滚动窗口的 `CaseBundle`（`horizon_start = snapshot.as_of`、`horizon_weeks = snapshot.horizon_weeks`），静态物理网络拓扑、BOM、产线速率与运输费率保持不变；初态库存、在途到货、在制占用、短期订单与活动风险事件仅作用于本次派生副本。

### ADR-P6-02：时点实态快照（Operational Snapshot）4 类标准输入
`OperationalSnapshot` 支持单文件 JSON / YAML 持久化与 API JSON 提交，包含 4 类实态明细及活动事件：
1. **站点实时库存（`inventory`）**：`(site_id, sku_id, on_hand_qty, reserved_qty)` → 以 `max(0, on_hand - reserved)` 覆写滚动初态库存；
2. **在途运单（`in_transit`）**：`(shipment_id, origin_site_id, dest_site_id, sku_id, qty, eta_at)` → 落入首周的在途自动折入初态可用供给，跨周到货记入分周计划到达台账；
3. **车间在制工单（`wip_orders`）**：`(wo_id, factory_id, sku_id, remaining_qty, completed_qty, expected_finish_at, line_id)` → 计算首周在制工时占用（影响产线 `line_load_df` 负荷评估）并兼容导出至 M5.1 Simio `WorkInProcess` 格式；
4. **锁定订单与短期预测（`rolling_orders`）** + **活动风险事件（`active_events`）**：若 `rolling_orders` 为空，则自动从基线需求表切片 `[as_of, as_of + horizon_weeks * 7d)`（若该窗口无订单则平移基线首周期需求并标注 `orders_source="shifted_baseline"`）。

### ADR-P6-03：5 类分级预警与跨期生命周期状态机
`evaluate_alerts(forecast, thresholds, previous_alerts)` 基于滚动预测结果逐一校验以下 5 类业务红线，并以 `fingerprint = "<alert_type>:<entity_id>:<sku_id>"` 关联上下期预警生命周期（`NEW` → `PERSISTING` / `ESCALATED` → `RESOLVED`）：

| 预警编码（`alert_type`） | 监测数据源 | 核心判据 | 财务影响估算口径 |
| :--- | :--- | :--- | :--- |
| **`SAFETY_STOCK_BREACH`** | `projected_inventory_df` | `ss_coverage_ratio < warn_ratio / crit_ratio` | 缺口件数 × (`stockout_penalty` 或默认单位毛利) |
| **`CUSTOMER_OTIF_RISK`** | `lastmile_schedule_df` | 全局及分客户 OTIF < `otif_warn_floor`（重点客户按更严门槛） | 延误订单数 × 平均货值/违约损失占比 |
| **`LINE_OVERLOAD`** | `line_load_df` | `utilization_proxy >= warn/crit` 或 `effective_cap_ratio < floor` | 有效产能损失工时 × 产率 × 单件边际利润 |
| **`DOCK_QUEUE_OVERFLOW`** | `lastmile_schedule_df` | 分 DC 月台排队均值/峰值 `gate_wait_minutes >= warn/crit` | 超时等待总小时 × 车辆滞留小时费率 |
| **`SUPPLY_DISRUPTION_WINDOW`** | `rolling_bundle.events` + `stockout_orders_count` | 视界内存在 `FacilityStateChange(Closed)` 断供窗口或快循环发生断供缺货 | 断供受影响订单货值/缺货惩罚总额 |

### ADR-P6-04：标准化应急对策动作模板与动态拓扑派生
`derive_countermeasures_for_alert` 不写死任何具体工厂、DC、产线或供应商编码，而是依据预警实体与 `rolling_bundle` 主数据动态派生 ≥ 3 套候选动作，经 `apply_countermeasure_to_bundle` 非侵入变换并核算显式追加成本后，批量调用 `run_fast_loop` 评估净收益（`net_benefit_cny = recovered_value_cny - incremental_action_cost_cny - network_cost_delta_cny`）：
1. **`OVERTIME_SHIFT`**：上调目标工厂或全网产线 `daily_shift_hours`（封顶 22h），按新增工时核算加班工资增量；
2. **`CROSS_PLANT_TRANSFER`**：将目标 SKU 所属产品族授权给异地工厂兼容产线（扩展 `supported_families`），核算跨厂转产/模具准备费；
3. **`EXPEDITED_TRANSPORT`**：压缩干线/末端 `transit_hours`（×0.6）并后延发车截单窗，核算加急干线运费附加；
4. **`DC_REBALANCE`**：从盈余最充裕的 DC 调拨可用库存至缺口 DC，按运距与重量核算调拨运费；
5. **`BACKUP_SUPPLIER`**：绕开/解除受阻主供应商断供窗口并切换至备用供应商目录，核算备用寻源价差。

### ADR-P6-05：工程库落库与 FastAPI 服务扩展
- 单次滚动推演支持以 `backend="L1_TWIN"`（`scope="coupled"`）复用 [repository.py](file:///c:/AI/Anylo/engine/storage/repository.py) 写入 `project.sqlite`，并与既有看板的 KPI/时序/`trace_id` 查询接口保持完全兼容。
- 新增路由模块 `web/api/routers/twin.py`（挂载至 `/api/twin/*`）：提供 `POST /api/twin/rolling-forecast` 与 `POST /api/twin/countermeasures/evaluate`。

---

## 3. 模块落点与验收门禁

| 模块路径 | 核心职责 | 阶段 6 验收门禁对应 |
| :--- | :--- | :--- |
| `engine/twin/snapshot.py` | 快照 Schema、YAML/JSON 读写、初态覆写、单期/多期滚动推演 | **门禁 #1**：连续注入 4 期滚动周快照，稳定完成初态覆写与 4 周滚动推演。 |
| `engine/twin/alerts.py` | 5 类阈值校验、财务影响估算、跨期 `NEW/PERSISTING/ESCALATED/RESOLVED` 状态机 | **门禁 #1**：每期滚动推演后自动更新分级预警生命周期状态。 |
| `engine/twin/countermeasures.py` | 动态派生 ≥3 套应急动作、非侵入模拟与“追加成本 vs 挽回收益”权衡矩阵 | **门禁 #2**：断供或产能超负荷预警自动派生 ≥3 套对策并在快循环下 5 分钟内输出量化权衡表。 |
| `web/api/routers/twin.py`、`scripts/run_digital_twin.py` | FastAPI 接口与 CLI 批量滚动/对策工具 | API `TestClient` 端到端通过、CLI 烟雾测试通过，全仓零案例硬编码扫描及 `ruff`/`pytest` 全过。 |

---

## 4. Web UI 衔接验收记录（阶段 5 + 阶段 6 前端工作台）

- **后端扩展（`web/api/routers/simio.py`）**：补齐 `GET /api/simio/runs`（扫描交换批次与 `ChangeoverMatrix` 等 9 张表行数、输出就绪状态）与 `POST /api/simio/runs/run-mcp`（直连 Simio Desktop Interactive MCP，含 `AnyloContractVersion` Pre-flight 门禁、零自动覆盖保存 `.spfx` 与 L1/L2 对账）。
- **前端新增工作区（`web/ui/src/`）**：
  - `SimioLabPage.tsx`（导航 `Simio L2 联调`）：提供「通道 1：MCP 直连闭环」与「通道 2：Web API / 文件交换（9 张 ISA-95 标准表在线预览与 `Finalize` 落库）」双通道操作与 L1 vs L2 交叉对账看板。
  - `DigitalTwinPage.tsx`（导航 `运营数字孪生`）：提供零案例硬编码的动态快照编辑/演练构建、滚动推演 KPI、分级预警跨期生命周期（`NEW`/`PERSISTING`/`ESCALATED`/`RESOLVED`）追踪、库存覆盖与产线负荷视图及「应急对策量化权衡矩阵」。
- **实测状态**：前端 `tsc -b && vite build` 编译零报错；`ruff` 与 `pytest`（不含需本机实连外部引擎的 `alx_live`/`simio_live` 标记）全绿通过；本地 FastAPI + 浏览器端到端验收确认「运营数字孪生」与「Simio L2 联调」交互、图表渲染、深浅双主题切换均正常，Console 与 HTTP 4xx/5xx 均为 0。
