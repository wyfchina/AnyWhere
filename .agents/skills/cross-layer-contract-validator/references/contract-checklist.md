# 跨层契约与建模核对清单

> 汇总自 `docs/data-dictionary.md` 与 `docs/pdf/Best-Practices-Supply-Chain-Design-and-Optimization-Projects.pdf`、`SimWell-Engineering-Scenario-Agility...pdf`。

---

## 一、四阶段数据准入流程（Data Checklist）

每类数据表在进入建模与管道前，须追踪四态：`Discussed（已对齐口径） → Received（已收数） → Verified（已格式/外键校验） → Validated（已基线逻辑核验）`。

---

## 二、运输建模 11 项强制核对点（防“算通但业务错误”）

1. **费率类型（Rate type）**：固定按车（per trip）、按距离（per km/mile）、按托盘（per pallet）、按重量（per kg/ton），还是复合公式。
2. **车型（Vehicle type）**：明确区分小型城配车、干线厢车、集装箱、铁路、快递等不同容量与费率。
3. **容量单位（Capacity unit）**：载重、体积、托盘、箱数必须与产品主数据一致。
4. **产品换算（Product conversion）**：`units → cases → pallets → kg / m3` 必须全覆盖，否则 FTL 车次会严重失真。
5. **最低收费（Minimum charge）**：小批量零担必须检查起运/最低收费，避免低估长尾成本。
6. **FTL 逻辑**：整车必发 vs 可选拼车；禁用把高频 LTL 误建为 FTL（曾导致真实项目基线运费偏差 18%、节降额虚高一倍）。
7. **LTL 逻辑**：是否允许非满载及阶梯费率。
8. **线路可达性（Lane availability）**：明确允许与禁止的起讫点对，防止生成现实不可达流向。
9. **承运商策略（Carrier policy）**：首选/受限承运商规则。
10. **路由规则（Routing rule）**：直发、Hub 中转、越库（Cross-dock）还是 Milk Run 串点。
11. **服务规则（Service rule）**：交期（Lead time）、配送频次与客户时间窗承诺。
12. **未开通新线路运价（New lanes）**：优化产生的新路径无历史报价时，必须按**分车型距离回归/ML 模型**或行业基准估价，严禁所有车型共用单一单价。

---

## 三、首轮模型“先软后硬”调试清单

在模型初次跑通或数据更新时，先将下列业务规则设为**软约束 + 目标惩罚项**：
- 客户需求满足（允许记录 `Unmet demand`）
- 最低/最高吞吐量容差
- 首选供货源偏好 / 目标服务半径

通过首轮诊断暴露的 10 类典型数据缺陷：缺失需求、重复需求、错误设施产能、缺失生产能力、缺失运输线路、错误单位换算、不合理最小吞吐、虚高最大产能、出入库流不平衡、客户被指派至不可达设施。确认数据干净后再逐项收紧为硬约束。

---

## 四、三层边界契约与解耦校验项

1. **车间工具无关性**：`plant_production_orders` 与 `shopfloor_execution_feedback` 中不得出现某单一车间软件（如 Plant Simulation / Simio）的私有对象路径或专有字段。
2. **标准空表头兜底**：生成对接 anyLogistix 的 Excel 导入文件时，必须包含实验所需全部 Sheet 与列头（即便空表），防止导入失败。
3. **三闭环守恒与溯源**：
   - `orders_trace.trace_id` 必须可一路追踪至 `shopfloor_wo_feedback`、`interplant_and_dc_flows` 与 `lastmile_schedule_and_constraints`；
   - 闭环一迭代中检查阻尼系数与相邻两轮总成本/产量变化率，防止振荡；
   - 闭环三检查 `cut_off_at` 与 `shopfloor_due_at` 时区一致及 `missed_cutoff_flag` 判定准确。
