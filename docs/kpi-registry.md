# Anylo KPI 注册表

版本：`v1.0`

用途：统一 Anylo 与 AnyLogistix 3.4.3 的 KPI 定义、取数来源和比较规则。未满足本表定义的结果不得标记为严格 `PASS` 或 `FAIL`。

## 使用规则

1. 每个 KPI 必须先确认统计对象、分子、分母、单位、时间窗口和作用域。
2. ALX 字段名相同，不代表统计口径相同；必须按本表的公式重算或证明字段等价。
3. 缺失值、未恢复事件和 horizon 右删失不得静默转换为 0。
4. 多 replication 指标必须使用实验声明的 replication 总数作为分母。
5. 只有状态为“可自动比较”的指标才能进入自动门禁；其余指标只能输出诊断结果。

## 状态定义

- **已对齐**：已有案例证明公式、范围和单位一致。
- **条件可比**：定义已确定，但必须满足指定前置条件。
- **不可直接比较**：双方字段存在明确统计对象或经济含义差异。
- **证据不足**：需要新增字段、案例或 ALX 导出才能判定。
- **禁止替代**：该字段不能作为另一个 KPI 的代理指标。

## 注册表

| ID | KPI | 规范公式 | ALX 来源 | Anylo 来源 | 单位 | 窗口/聚合 | 缺失处理 | 建议容忍度 | 自动比较 | 状态 |
|---|---|---|---|---|---|---|---|---|---|---|
| PROD-001 | 生产订单数 | `count(distinct order_id)` | `Production orders （所有数据）.xlsx` | 生产订单结果明细 | orders | 单次实验；按订单去重 | 缺失订单 ID 记为数据错误 | 0 | 允许 | 已对齐 |
| PROD-002 | 总产量 | `sum(produced_quantity)` | `Production orders schedule （所有数据）.xlsx` | 生产结果明细 | quantity | 单次实验；按产品/订单汇总 | 缺失数量不得按 0 处理 | 0 | 允许 | 已对齐 |
| PROD-003 | 完成订单数 | `count(order where completion_status = complete)` | 生产订单明细 | 生产订单结果明细 | orders | 单次实验 | 未完成与缺失状态分开 | 0 | 允许 | 已对齐 |
| PROD-004 | 总加工时间 | `sum(completion_time - start_time)` | 生产订单明细/排程明细 | 生产订单结果明细 | hours | 单次实验；按订单汇总 | 缺少起止时间记为无效记录 | 0.01 h | 条件可比 | 条件可比 |
| SVC-001 | 订单 OTIF | `on_time_orders / total_orders` | 订单明细；末端场景使用客户订单导出 | 订单结果明细 | ratio | 单次实验；订单级 | 未交付、缺承诺时间不得算按时 | 0.0001 | 允许（有订单明细时） | 条件可比 |
| SVC-002 | ALX 产品服务水平 | 使用 ALX 明确定义的产品/ELT 服务水平 | `Service Level （所有数据）.xlsx` 的 `mean` | 对应产品服务水平结果 | ratio | 按 ALX 产品服务水平聚合 | 缺失产品记录需报告 | 0.0001 | 允许作为独立 KPI | 已对齐 |
| SVC-003 | 服务水平字段作为 OTIF 代理 | 禁止用 `service_level_summary.mean` 替代订单 OTIF | `service_level_summary.mean` | 不适用 | ratio | 不适用 | 不适用 | 不适用 | 禁止 | 禁止替代 |
| FIN-001 | Revenue | `sum(realized_sales_value)` | P&L `Revenue` | Anylo revenue 结果字段 | currency | 固定 horizon；全网络 | 缺失收入记为数据错误 | 0.01 currency | 条件可比 | 条件可比 |
| FIN-002 | Profit | `Revenue - comparable_costs` | P&L `Profit` | Anylo profit 结果字段 | currency | 固定 horizon；全网络 | 不得用缺失成本补 0 | 0.01 currency | 条件可比 | 条件可比 |
| FIN-003 | 总成本 | 共同成本组件之和；不得直接把所有 P&L 非 Revenue/Profit 行视为共同成本 | P&L 成本行 | Anylo 成本组件 | currency | 固定 horizon；全网络 | 未映射项目单列 | 0.01 currency | 禁止直接比较 | 证据不足 |
| FIN-004 | 共同成本 | `sum(mapped_cost_components)` | P&L 中已映射的成本行 | 同名且同公式的成本组件 | currency | 固定 horizon | 未映射成本不得并入 | 0.01 currency | 允许（映射完整时） | 条件可比 |
| FIN-005 | 成本残差 | `ALX_total - mapped_common_costs - ALX_only_costs` | P&L | Anylo 成本对账结果 | currency | 固定 horizon | 缺字段时标记无法解释 | 0.01 currency | 允许诊断，不作门禁 | 证据不足 |
| INV-001 | 平均网络库存 | `integral(inventory(t) dt) / horizon` | ALX 库存时间序列/对象产品结果 | Anylo 库存时间序列 | quantity | 固定 horizon；时间加权 | 缺失时间点不得静默插值 | 0.01 quantity | 允许（观察网格一致时） | 条件可比 |
| INV-002 | 期末库存 | `inventory(t = horizon_end)` | ALX 库存结果 | Anylo horizon 末库存 | quantity | horizon 右端点 | 无 horizon 末点记为缺失 | 0.01 quantity | 允许 | 条件可比 |
| INV-003 | Inventory Spend | 按双方确认的采购/补货现金支出公式 | ALX `Inventory Spend` | Anylo 采购/库存支出字段 | currency | 固定 horizon | 不同经济含义不得合并 | 0.01 currency | 禁止直接比较 | 不可直接比较 |
| TRAN-001 | 运输成本 | `sum(distance_cost + fixed_trip_cost + surcharge)` | ALX 运输/成本明细 | Anylo lane/route 成本明细 | currency | 固定 horizon；按运输任务汇总 | 缺距离或费率不得补 0 | 0.01 currency | 允许（费率和距离一致时） | 条件可比 |
| TRAN-002 | 运输距离 | `sum(route_segment_distance)` | ALX 路径/运输结果 | Anylo 路径结果 | km | 固定 horizon；按实际路线汇总 | 缺路线记为未计算 | 0.01 km | 允许（真实路径时） | 证据不足 |
| TRAN-003 | 运输成本率 | `transport_cost / transported_quantity` | 运输成本和运输量 | Anylo 运输成本和运输量 | currency / quantity | 固定 horizon；同一货量口径 | 分母为 0 时为 N/A，不是 0 | 0.01% | 条件可比 | 证据不足 |
| RISK-001 | 风险触发率 | `replications_with_trigger / declared_replications` | `Events and Recovery （所有数据）.xlsx` | Anylo replication 事件结果 | ratio | 全部 replication | 分母必须是声明的总 replication 数 | 二项比例置信区间 | 条件可比 | 条件可比 |
| RISK-002 | 事件数 | `count(event rows)` | Events and Recovery | Anylo 事件明细 | events | 全部 replication | 事件 ID 缺失需审计 | 0 | 允许诊断 | 已对齐 |
| RISK-003 | TTR | 恢复确认日 - 失败日，按双方确认的日桶规则计数 | Events and Recovery | Anylo 事件结果 | days | 按事件及 replication | 未恢复为右删失，不得记 0 | 0 days | 允许（规则一致时） | 已对齐 |
| RISK-004 | 未恢复率 | `unrecovered_replications / declared_replications` | Events and Recovery | Anylo replication 结果 | ratio | horizon 结束时 | 未恢复单独编码 | 二项比例置信区间 | 条件可比 | 条件可比 |
| RISK-005 | P10/P50/P90 TTR | 对已定义样本计算分位数 | Events and Recovery | Anylo TTR 样本 | days | 同一 replication 集合 | 样本不足时报告 N/A | 报告 bootstrap CI | 条件可比 | 证据不足 |

## 当前基准状态

### P0.1

生产订单数、总产量、完成订单数、总加工时间和订单 OTIF 已在生产基准中对齐：`6 / 1200 / 6 / 48 h / 1.0`。该结论使用生产订单与排程导出，不依赖末端客户订单导出。

### P0.2

ALX 使用 30 个 replication，触发 replication 为 `24/30`，TTR 分布为 `0 / 5 / 9 / 14 天`。Anylo 修复后 TTR 分布一致；当前触发率差异必须在相同 seed、需求序列、事件注入、replication 数和 horizon 下复核后才能判定。

## 自动比较门禁

自动比较前必须通过以下检查：

- `scenario_id`、模型版本、ALX 版本和输入版本一致；
- replication 数、seed、需求序列和事件注入一致；
- 时间窗口、时区、horizon 左右边界一致；
- 订单、产品、节点、运输任务的主键可对齐；
- 单位和币种一致；
- 缺失值、右删失和零分母已显式编码；
- KPI 的来源字段已经映射到本表，未映射项目不得进入 PASS/FAIL；
- 对比例指标同时报告分子、分母和比例，不只报告最终百分比。

## 变更记录

### v1.0

- 建立生产、服务、财务、库存、运输和风险六组 KPI。
- 明确 `service_level_summary.mean` 不得替代订单 OTIF。
- 固定 P0.2 风险触发率分母和 TTR 右删失规则。
- 将总成本、Inventory Spend 和运输成本标记为条件可比或不可直接比较，避免误报。
