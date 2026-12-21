# P3.2 前置加固：迭代闭环阻尼、多级工艺耦合物料约束、产线级与多代表周标定

对应评审提出的 "1 个逻辑冲突 + 3 个落地风险" 中已拍板的 ②③④。①（班次不生效）根因已查清，

"禁止 L2 完工时间进入末端 OTIF" 的门禁与 "工作耗时→班次日历" 映射**尚未实现**，见第五节。

## 结论



* ② 迭代闭环：已加产能调整惩罚 + 振荡检测 + KPI 门禁。惩罚显著削弱振荡幅度，但**未在极端场景下完全消除**；

  残余振荡由门禁兜住（不发布 KPI），不宣称 "已收敛"。

* ③ 多级工艺耦合：`enforce_material_lots` 默认打开，自产半成品缺料硬阻断，L1/L2 口径已对齐。

* ④ 粒度与标定：产能约束与反馈消费已下沉到 "产线 × 周"；标定改为多代表月代表周 + 需求加权融合。

  **日粒度反馈未做**（需契约变更与 Q8-A 规范字段登记）。

## 一、② 迭代闭环

求解器（`engine/solvers/interplant_fast.py`）：



* 决策变量下沉到 "产线 × SKU"，用等式约束绑回工厂 × SKU 聚合变量，加工成本计入产线变量。

* 产能约束改为**产线 × 周**（原为工厂 × 周汇总，产线级瓶颈会丢失）。

* 新增**产能调整惩罚**：传入上一轮产线级排产 `prev_line_plan` 时，对每条产线每周相对上一轮的负荷变动

  按产能小时计价（线性化为正 / 负偏差变量），成本明细新增 `capacity_adjust_penalty_cny`。

编排器（`engine/orchestrator.py`）：



* **振荡检测**：同一 (工厂，周，产线) 最近两轮变化量都超过容差且符号相反即判乒乓；

  至少需要三轮历史，变化量低于容差不算振荡。

* **KPI 门禁**：未收敛或检测到振荡时 `kpi_publishable=False` 并给出 `kpi_gate_reason`；

  蒙特卡洛只统计可发布重复试验，Markdown 报告输出门禁提示。

实测证据（`cases/examples/sandbox_24w` 的 `baseline` 场景，探针脚本与日志未进仓库）：



| 场景                        | 结果                                                                 |
| ------------------------- | ------------------------------------------------------------------ |
| 基线（默认参数）                  | 2 轮收敛；成本、OTIF、错截单率与改动前**完全一致**（无回归）；产线 × 周约束占用 79 条、超限 0 条         |
| 极端压力（班次小时 ×0.08），惩罚 = 0   | 5 轮未收敛，最大摆幅 0.865，判振荡，KPI 不可发布                                     |
| 极端压力（班次小时 ×0.08），惩罚 = 180 | 5 轮未收敛，最大摆幅 0.4836（较惩罚 = 0 降低约 44%），末轮惩罚成本 7,893.16 元，判振荡，KPI 不可发布 |

## 二、③ 多级工艺耦合

`engine/adapters/simio_isa95_mapper.py`：



* `enforce_material_lots` 默认改为 `True`。

* 自产半成品判定：BOM 成品侧 ∪ 制造能力边 ∪ 当前工单 SKU 与 BOM 组件的交集；半成品 `InfiniteAvailability` 恒为 `False`。

* 新增 `semi_supply_lots` 显式供给批入口；被当前工单实际消耗的自产半成品若**既无初始库存也未声明供给批**，

  直接抛 `SimioContractError`（禁止下游凭空开工）；`allow_unstocked_semi_finished=True` 可降级为 warning。

* 无初始库存的外购原料记入 `material_warnings`（当前不硬阻断，见第五节）。

`engine/adapters/python_shopfloor.py`（L1 对齐）：



* 自产半成品在该厂无初始库存时同样判 `MATERIAL_SHORT`，与 L2 口径一致。

现有 sandbox 案例是单级 BOM（组件全部为原料、无组件同时被制造），该门禁不影响既有案例。

## 三、④ 粒度与标定

已做：



* 反馈粒度：产能约束与反馈消费从 "工厂 × 周" 下沉到 "产线 × 周"。

* 标定（`engine/sop/calibrator.py`）：从 "峰值月 + 单代表周 + 单系数" 改为

  **按季度取需求峰值月、再按品种结构差异补足**的多个代表月；各月分别标定代表周，

  再按需求加权融合写回单一 `calibrated_effective_cap_ratio`（钳制区间不变）。

  显式指定 `target_month_id` 时退化为单代表月，保持既有行为。

未做（日粒度）：



* `shopfloor_capacity_feedback` 主键为 (run\_id, factory\_id, period\_id, line\_or\_family\_id)，不能直接加日行；

  `plant_production_orders` 与工单反馈表都没有 line\_id。

* 按用户要求，新增字段需先登记为规范字段（走 Q8-A 迁移），因此日粒度需先定契约再实现。

## 四、验证



| 项目                                                                                                                                   | 结果              |
| ------------------------------------------------------------------------------------------------------------------------------------ | --------------- |
| 新增 `tests/test_p32_damping_materials_granularity.py`                                                                                 | 7 项全部通过         |
| 既有回归：`test_m51_simio_adapter`、`test_m23_orchestrator`、`test_m_s2_sop_alx_calibration`、`test_m_s1_sop_18m`、`test_blackbox_invariants` | 21 项全部通过        |
| ruff（5 个改动文件）                                                                                                                        | 全部通过            |
| 全量测试、GraphHopper 全量集成                                                                                                                | **未跑**（不宣称全量通过） |

## 五、待拍板



1. 日粒度反馈的落地方式（契约变更 + Q8-A 规范字段登记）。

2. 无初始库存的外购原料在 `enforce_material_lots=True` 下是否也硬阻断（当前仅 warning）。

3. 多代表周系数保持 "单字段加权混合"（当前实现）还是登记按季节 / 期间的新字段。

4. ① 班次：模型侧加 WorkSchedule（推荐）还是只在回传层做映射；L2 完工时间门禁行为

   （建议回退网络计划时间 + 标记 OTIF 不可发布）。

5. 本轮改动是否提交。工作树中另有**既有未提交改动**（`docs/implementation-plan.md`、

   `docs/input-experience-spec.md`、`docs/p3-input-experience-handoff.md`、`GLOSSARY.md`、

   `docs/p3-*.md`、`web/ui/p3-prototype/`），不属于本轮，提交时必须排除。

## 六、用户拍板后的追加

**① 周粒度 vs 日粒度（评估结论）**

- 现状证据：网络层 360 张工单的最早可开工时间只落在周一/周三/周五三个点；产线日班次 16 小时，
  周名义产能按 `16 × 7 = 112` 小时计算。若工厂实为 5 天工作制，真实周产能只有 80 小时，
  **当前口径高估约 40%**——这正是班次日历不生效的业务后果。
- 结论：**网络层保持周粒度**（决策节奏是周；日粒度会把模型放大 7 倍，而网络层并不按天决策），
  但周反馈必须由 Simio 的日级结果**按真实班次日历折算**，并在现有"产线×周"反馈行上增加
  "周内峰值日占用"标量供网络层做缓冲。日级明细只作诊断证据，不进求解。

**② 原料供给分流（已实现）**

- 无供给信息（既无初始库存、也无供应商供货渠道）的原料：**不硬阻断工单**，但本轮 `kpi_publishable=False` 并给出原因。
- "预计到货"目前以"存在供应商边（含 lead_time_hours）"作为代理；真正的在途/预计到货时间字段尚不存在，需走 Q8-A 登记。
- 现有 sandbox 案例 10 个原料全部有库存且各有 4 条供应商边，该门禁不影响既有结果。

**③ 按季节/期间登记新字段（本轮未做）**

需新增按期间的产线有效产能系数字段并登记为规范字段（`engine/schema_registry.py` 目前把
`production_shift_tiers` 列为未纳入首期的增量表），同时改造 S&OP 读取（`engine/sop/planner.py`
有 4 处按产线单值使用）。建议作为 P3.2 表格输入统一接入的首项。

**④ 模型侧加 Work Schedule（mapper 侧已就绪，模板侧待做）**

- mapper 现支持 `work_schedule_name`（写入 Resources 的 WorkSchedule 列）与 `workdays_per_week`
  （周名义产能折算），默认值保持既有行为不变。
- 模板侧仍需在 Simio 中给 `Resources` 表增加"容量型"列、把产线实例设为 `WorkSchedule` 并绑定
  `5DayWeek`，且需确认该班次元素在 Anylo 模型中真实存在。此步需打开
  `data/simio_template/Anylo_ISA95_Reference.spfx` 后执行。

**⑤ 提交**

本轮改动已提交到 `codex/continued-development`，**未 push**；既有未提交文档与原型改动未纳入。