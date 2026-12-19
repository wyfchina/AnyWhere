# Anylo 指标与风险分析审查交接

日期：2026-12-19
范围：静态代码走查、读取本地 ALX 导出与既有报告、以当前代码隔离重跑基准。未连接或启动 ALX/Simio 实例。

## 决策摘要

1. 用户反馈 T1–T4 已在对应 benchmark 输出目录验证通过。仓库现有裁判脚本与报告并未反映此结论：对现有 ALX 导出使用当前 `scripts/benchmark_des_vs_alx.py` 隔离重跑，T1–T4 仍判 FAIL。因此不能把“标注遗漏”视为已证实；需要取得用户认为通过的判定准则、数据/报告和场景配置，再统一标注并重现。当前报告 `output/reports/des_alx_benchmark_report.md` 时间为 2026-12-18 14:57，早于 DES 内核和 benchmark 脚本最后修改时间 2026-12-18 15:46/15:47，不是最新代码的验证结果。
2. OTIF 对比确有字段优先级错误：DES `orders_end_mean` 是按时订单数 / 总订单数；ALX `service_level_summary.mean` 汇总的是 ELT 产品服务水平，不能当作订单级 OTIF。ALX `orders_end_mean` 是订单服务水平在最后时点、跨订单的均值，是最接近的对比字段。它仍不一定等价于整个仿真的按时订单数 / 总订单数。需要按 ALX 原始 `Orders`/履约导出重算同定义分子分母，匹配订单 cohort、截止时间、数量满足规则与 horizon 截尾。修正字段选择及加跨引擎一致定义测试。
3. T8a 当前 FAIL 的真实来源是最差利润偏差 8.01% 超过 8%；TTR 均值/最坏值分别偏差 0.766/2 天，低于报告中的 3.5 天阈值。T8b 虽标 PASS，但脚本没有对其 ALX 与 DES 的 TTR 作比较；本地 ALX `shock` 记录 TTR 均值 107.4 天，而报告的 DES 20 次均值为 11.5 天。由于运行数与可能的 demand CV/口径不同，该对照目前不构成等价验证。更严重的是，两边不一致仍不阻止 PASS。

## 证据与核验结果

### T1–T4 与 OTIF

基准输入及 ALX 输出位于 `output/alx/benchmarks/bm_t1...bm_t4/`，场景输入位于 `cases/benchmarks/`。T1–T4 输出含 ALX Excel 结果。用当前 benchmark 函数隔离生成报告（拦截 `Path.write_text`，没有覆盖原报告）时，仍得到：

| 测试 | 当前裁判脚本结果 | 主要未通过项 |
|---|---|---|
| T1 | FAIL | 运输成本 -3.59%；总成本 -34.76%（报告提示 ALX 车队成本 $16,800） |
| T2 | FAIL | 采购费 -9.13%；生产成本 +3.40%；服务水平差 0.0333 超 0.03 门槛 |
| T3 | FAIL | ALX orders-end 服务水平 0.3846，对 DES 0.97；ALX 产品 mean 0.6095，报告旧值 0.61 |
| T4 | FAIL | 采购费 +4.84% 超 3% 门槛 |

“FAIL”是当前自动门禁的事实，不证明模型或案例未通过业务验收；自研 DES 的 costs 可能需依照经确认的计费口径解释。特别是 T1 的总成本差额主要含 ALX Fleet cost，应区分共同成本口径与 ALX 固定车队成本，而不是简单调整容差。

当前映射在 `scripts/benchmark_des_vs_alx.py:_extract_alx_value`：`otif` 先读 `.get("mean")`，错误地优先于 `.get("orders_end_mean")`。`engine/parsers/alx_results.py` 对 Service Level 文件分开计算产品 ELT (`mean`) 与订单最后时点 (`orders_end_mean`)；后者仍是末时点订单平均值。DES 在 `engine/des/kernel.py` 对满足自身履约判断的订单计数，并除以总订单数。

**结论：字段选择错误已经确认；“ALX orders_end_mean 等于 DES 严格 OTIF”尚未确认。** 先修正明确错误，再用逐订单履约记录重算完全同口径的 ALX OTIF；不可把 `mean` 改字段后自动宣称统计完全一致。

### 其他 KPI 口径风险

逐项审查优先级和处理建议：

| KPI | 风险 | 建议 |
|---|---|---|
| Total Cost / P&L | DES `total_cost` 可能从 `total_cost` 或 P&L 聚合；ALX P&L 有 Fleet、Other Cost、库存持有等组件。跨案例/实验费用组件并非天然一致。 | 显式定义同口径成本桥接表；分别报告共同可比项、ALX-only 固定费、未解释残差。检查 P&L 恒等式 `revenue - total_cost = profit` 和组件求和。 |
| Inventory Spend | DES 净 BOM 消耗采购，与 ALX 基于补货策略的库存采购现金支出不同；报告已指出两种机制有别。 | 同时输出采购支出和消耗成本，明确 cash-vs-accrual/采购触发时点，不将两者以同一阈值裁判。 |
| Facility / Fleet / Other Cost | DES `running_peak` 或按存续期成本基础可能与 ALX 月度/整期固定成本、Fleet 固定开销不一致。T1 明确有 $16,800 Fleet。 | 对照源表逐项目计费和 horizon 归一化；增加成本分类账。 |
| Transportation | 自研按车道、重量/体积、费率与拼车规则；ALX 有 `VolumeDistance` 等自身费率粒度。历史 T6 提到 `PER_KG_WITH_MIN` 差异。 | 统一单位、费率函数、最低收费、FTL/LTL 分摊和实际路径距离，分项比较而非只看总费用。 |
| Network inventory mean | DES 时间积分统计 `total_network_mean`，ALX parser 从 Available Inventory 序列估算。若时间点频率不同，样本均值不等于时间加权均值。 | 对齐 observation grid 与时间加权方法；显式库存 horizon 边界及持有位置。 |
| Risk profit best/worst / percentiles | DES、ALX replications 数可能不同；`best/worst` 对样本量极敏感，不能作为有相同抽样精度的单点硬门禁。P10/P90 插值、尾部方向及成对 seed 也要固定。 | 匹配 replication 数和需求/中断分布；使用配对 seed、置信区间/分位数误差与预设容忍度；报告 n、seed、分布、尾部 CI。 |
| Risk trigger rate | 当前 parser 从 Events Table 中的 replication 标签推导触发 replication 集；重复事件需要按复制去重。若事件导出省略零事件复制，分母需取实验 replication 数而不是出现于数据的复制数。 | 用 ALX 配置的总 replication 数作分母，核验 0-event replication 也纳入；跨事件按 replication 去重。 |
| TTR | parser 的 ALX ttr 在每 replication、product 上取末值再取最大；DES 风险分析另有 operational TTR 与双阈值日服务水平 TTR。观察窗口尾部未恢复、缺失产品行或产品全集不同会改变结果。 | 固定失败阈值、恢复阈值、订单/产品服务率、恢复确认连续天数、缺事件复制记 0 还是删失；只对齐同一 TTR 定义。未恢复应标右删失/超过 horizon，不能默认为普通完整时长。 |
| T8b 门禁 | 代码比较触发率、收入、成本、利润，没有比较 TTR；对不匹配的 10 vs 20 replications 只检查正 TTR。 | 禁止不等价运行集互报 PASS；按相同运行设置成对重跑，比较 TTR 分布和删失。 |

以上部分结论是结合 parser 实现与历史输出提出的**待验证风险**，不是已经逐表实证的全部错误。

### T8 风险仿真代码走查

主要实现：`engine/des/experiments.py` 风险复制与聚合、`engine/des/kernel.py` 单次事件及订单统计、`engine/parsers/alx_results.py` ALX 风险解析、`scripts/benchmark_des_vs_alx.py:evaluate_t8_risk_benchmark` 门禁。

**实现中值得保留的机制**：使用 base/shock 配对 seed 计算损失；分别记录触发复制与 TTR；检查 conservation audit 与 P&L；解析事件及恢复导出。

**已确认的缺陷/验证盲点**：

1. T8b 两边 n 不等且没有对 TTR 数值作门禁，却可以显示 PASS。修复为只有实验定义、n、触发率和 seed/输入分布合规时才比较；输出每项检查，任何关键指标缺失则 status=`INCOMPLETE`，不准 PASS。
2. parser `all_rep_names = risk_all_reps | risk_triggered_reps`。若 Events Table 含复制编号而风险指标未覆盖全部复制会有零填充；若两个导出都漏了零事件复制，则 trigger rate 分母低估。与实验元数据的 n_replications 交叉核验并校验唯一复制集合。
3. DES `alx_ttr_days` 在同一天跌破失败阈值、达到恢复阈值的 `if/elif` 可能留下失败状态到下一个 observation day。需要定义日桶顺序，增加边界单测。连续失败事件的跨期累计以及多个不相交中断的聚合口径也需写成规格。
4. 恢复 TTR 必须区分完整恢复与 horizon 截尾。检查 parser 是否把无 TTR 产品默认为 0（现有实现确实对缺失复制取 `rep_ttr=0.0`）；这会把“未恢复/未知”误作“瞬时恢复”，建议采用状态枚举、NA/删失上界，不使用 0 代替缺失。
5. `t8a_fail` 的逐项阈值代码会把最差利润超标判 FAIL；历史 8.01% > 8% 因此 T8a FAIL 合理，不是 TTR 门槛造成。用户反馈 T1–T4 经验证 PASS 同样需要注明是业务验收还是共同口径自动门禁，不能只漏写标签。
6. Monte Carlo 质量检查除物料守恒、P&L 勾稽外，应加 seed 可复现、事件触发率置信区间、场景配对、日序列恢复单测、边界/horizon 截尾、基准无扰动、统计区间覆盖测试；建议至少 10,000 个小型 synthetic/property tests 不现实，可选性质测试加人工可算的定值用例。

**T8当前结论**：自研 30 次 T8a 的内部守恒 PASS 说明账面数量守恒，不等于风险分布校准；T8a ALX 30 次对比平均利润和均值 TTR 接近，尾部最差利润未过门槛。T8b 报告的平均利润吻合，但 TTR 对照存在 107.4 vs 11.5 天且未进门禁，不能据 PASS 断言恢复行为已校准。

## 治理智能分析建议

“治理以规则判断为主”不等于方向错误。`engine/ai_governance/agents.py` 明确为互相隔离的确定性规则代理，能够做到可重复、易解释、可审计；在经营决策中这是数据与决策约束，不应为了“像 AI”而替换成不可验证的 LLM 判定。

建议分层演进：

1. **规则层作为权威控制面**：硬门禁、越权阻止、合规、签核、数据质量仍用版本化规则和可追踪证据。
2. **分析层提升情报质量**：对失败的 KPI/约束自动建立根因证据链；横向连接合同字段、事件、scenario diff、run seed、ALX 原始表和日志；用统计检验/因果实验区分相关与因果，并给出证据、置信度、反例与替代解释。
3. **LLM 仅作只读助手**：检索文档、解释根因、提出可试验的反事实方案；返回结构化 JSON 与证据引用，不得更改仿真数字、自动批准或写回 ERP/ALX。
4. **评测先行**：构造已标注事故库；衡量根因 Top-k、引用正确率、漏报率、置信校准、建议可复现率；规则输出和 AI 建议并列，人工确认并记录反馈。
5. **审批隔离**：现有隔离代理可保留为一票否决/复核组件；建立规则版本、证据快照、模型版本、输入哈希和人类签署的治理审计表。

建议目标不是“更多自主代理”，而是“规则可证明、统计可校验、AI 能解释且不越权”。

## 真实路径计算的具体方案

项目已有 `engine/routing/providers.py` 的 GraphHopper、OSRM、Haversine provider、矩阵、OD 缓存及 fallback 抽象；API/GFA 也已调用这些服务。但它目前**没有贯通两类运营求解**：`engine/orchestrator.py` 调用 `solve_lastmile_vrp_and_gates` 时未传 `routing_service`，所以走近似绕行；`engine/solvers/interplant_fast.py` 的干线单价直接读案例 `transport_lanes.distance_km`，并不会动态查询路网。VRP 虽支持注入 routing service，但 standalone fallback 仍是经验折线路径。故实现重点是把现有 provider 接到网络/订单求解路径，并以生产模式 fail-closed，而不是再做一套地图 API。

1. **输入补齐**：站点与客户必须有经核验 WGS84 纬经度、地址/地理编码来源、精度与更新时间；不得把缺坐标时返回的 0,0 用于求解。
2. **Provider 选择**：首选自托管 GraphHopper（OSM PBF、适配车型 profiles、合法许可与定期更新）。先验证当前 OSS 部署的功能边界：当前适配器特意兼容 GraphHopper OSS 缺少 `/matrix` 的情况，会逐 OD 调 `/route`，因此全对全耗时按 OD 对数量增长。规模较大时，先按实际允许的运输 lanes/候选客户关系稀疏化，缓存和并行限流；若仍无法满足 SLA，再评估有矩阵能力的 GraphHopper 方案或自托管 OSRM Table/其他矩阵后端，保持 Anylo provider 契约不变。OSRM 公共 demo 只用于小规模开发，不作生产容量/SLA 承诺。
3. **请求并行 OD matrix**：把候选起终点按区域切块请求矩阵 API，取路网距离米数与行驶秒数，保留 provider/profile/map snapshot/request timestamp/distance/duration/route status，必要时对优化选出的路线调用 route API 并保存 geometry。GraphHopper 现有 `/matrix` 失败会退化为逐对 `/route`；应暴露 mode（单对、有限候选矩阵、全矩阵），限制并发与超时，并在 UI/报告中展示实际 provider、缓存命中和耗时，防止误以为走了一次原生矩阵。
4. **成本与可行性耦合**：按车辆 profile、载重、容量、班次、路桥费/燃料/司机、拥堵与时窗修正构造距离和时间；不可达边设禁止/极大成本并给明示诊断，不可静默直线 fallback。真实道路距离不能自动代替承运人价格，费率仍需 lane/carrier quote 或版本化车型成本模型。
5. **稳定缓存**：SQLite/数据库 OD cache key 至少包含 provider、profile、origin/dest 坐标精度或 geohash、OSM 数据版本、routing options、地图匹配和时间修正版本；记录 TTL 与可审计缓存命中。
6. **供应链两级求解**：先用 GFA/NO 生成粗略候选 lane，再对候选 OD 做真实路网重估和约束裁剪，迭代优化。厂际：`solve_interplant_fast` 保留已有已开通 lane/承运商、费率结构和硬约束，用真实公里替换/校核 lane 距离，并重算每车/吨/公里费用；不要仅因为地图可达就让优化器开出未签约线路。末端：在 `run_fast_loop` 创建共享 `CachedRoutingService` 并注入 `solve_lastmile_vrp_and_gates`，CVRPTW 的距离和时间成本使用真实矩阵。S&OP calibrator、独立脚本与线上任务统一传递同一配置，避免默认路径又退回估算。
7. **验收测试**：建立含山区/江河绕行、跨江桥、禁行车型、不可达点的代表性 OD；与商业地图/人工核验路线抽样对比，校验距离、时间、geocode 命中率、不可达处理、缓存和 fallback 率；输出真实路网覆盖率及 provider 数据版本。生产运行若实际 provider=`haversine` 或 fallback 占比非零，应明确失败/阻断，不得静默生成可发布 KPI。测试需从 `run_fast_loop` 入口验证真实 provider 贯穿到末端结果，而不只直接测试注入 routing service 的 VRP 函数。

**两个现存实现注意点**：`CachedRoutingService` 在 GraphHopper/OSRM 不可用或路由请求失败时会自动落回 Haversine；应新增 `require_real_road` 开关，生产默认开启，离线 sandbox 明确标注 approximate。`GraphHopperProvider._map_profile` 把 `van` 映射到 `car`；`truck` profile 出错时还可能尝试 `car`。这对车型限高/限重/禁行有误路由风险。应定义 `van`/`truck` 对应的真实自定义 profile，严禁 truck 请求静默以 car 成功返回；在产品设计允许时，再将车辆高度、重量、长度和危险品属性映射至路由 profile/options。另需核对现有 `truck` custom model 是否正确表达道路实际限制，不能把人为限速近似当成完整的货车禁行规则。

## 建议的开发顺序与验收

1. **P0 基准诚实性**：修复 OTIF 字段优先级；从原始订单导出实现共同定义；明确 T1–T4 的业务通过 vs 自动门禁，并为每个门禁补充可复现判据。不要仅修改报告文字。
2. **P0 T8 门禁**：补齐 replication 元数据和 seed；修复零事件复制分母、TTR 缺失/截尾状态；T8b 增加严格可比的 TTR 分布检查。n/分布不一致显示 `INCOMPLETE`。
3. **P1 KPI 注册表**：每个 KPI 保存 formula、numerator/denominator、unit、time aggregation、scope、currency、source fields、tolerance、owner；生成跨引擎口径桥接及组件残差。
4. **P1 自动化测试**：为 ELT/订单服务水平、费用桥接、库存积分、零事件复制、重复事件、双阈值恢复、尾部删失加定值测试。
5. **P2 路径真实化**：按上节增强既有 provider，先为 sandbox 和 benchmark 建立含 route geometry 的金标准路径。
6. **P2 治理分析**：先建标注数据集和评测，再加入只读检索/解释层，不扩展自动审批权限。

完成定义：测试与基准输出必须含代码 commit、配置/seed、输入文件 hash、ALX 版本、replication 数和门禁版本；相同配置可复现；无缺数据/不同定义可误报 PASS；原始 ALX 和 DES 明细可回溯。

## 附录：可复查位置

- `scripts/benchmark_des_vs_alx.py`：T1–T5 和 T6–T8 聚合门禁；`otif` 当前 ALX 优先取 ELT `mean`。
- `engine/parsers/alx_results.py`：分别汇总 ELT、订单服务水平、风险复制及 TTR。
- `engine/des/kernel.py`：按订单计算准时标记、按日服务水平计算恢复 TTR。
- `engine/des/experiments.py`：配对 base/shock Monte Carlo、TTR 与触发率。
- `engine/routing/providers.py`：已有现实 provider、matrix、缓存和 fallback。
- `output/reports/des_alx_benchmark_report.md`：报告早于当前源码修改。
- `output/alx/benchmarks/bm_t1_single_chain/` 至 `bm_t4_bom_shortage/`：ALX 实验导入包和原始导出。
- `output/alx/benchmarks/bm_t8_risk_analysis/` 与 `output/alx/sandbox_24w/outputs/sim/shock/`：T8a、T8b 对照数据。
