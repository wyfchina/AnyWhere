# NO-L2 与 ALX 3.4.3 Pro 标杆对账（NO_US_Distribution_Network）

样本：`output/alx/no_benchmarks/inputs/NO_US_Distribution_Network.xlsx` 与 `output/alx/no_benchmarks/outputs/NO US Distribution Network.xlsx`（本地留存，不入 Git）。

## 一、口径映射与已解释项

| 项目 | NO 侧 | ALX 侧 | 说明 |
| --- | --- | --- | --- |
| 体积 | `products.unit_weight_kg` = 每件 m³ | Unit Conversions「Amount to」 | 使「按公斤费率」等价于「按体积费率」 |
| 托盘 | `units_per_pallet = 1 / 每件 m³` | m³ | NO 托盘口径 ≡ ALX m³ 口径 |
| 运输 | `PER_KG_WITH_MIN`，`rate_per_kg_cny = 每 m³ 每公里费率 × 距离` | `TransportationCostCalculatorVolumeDistance` | 单件成本 = 费率 × 距离 × 每件 m³ |
| 装卸 | `warehouse_capacities` 入/出库装卸单价（每托） | Processing Cost InShipmProc / OutShipmProc（每 m³） | 供应商与客户站点不登记仓库行，即无装卸费 |
| 库容 | 不登记 `inventory_policies`（无期末库存变量） | Product Storages 全 0 | 等价于禁止存储 |
| 期间 | `period_days=365, num_periods=1` | 单期 2023-01-01~2023-12-31 | Other Cost = 每日报价 × 365 天 |
| Supply Cost | 不建模 | 20,160,000.00 | NO 无制造资质边即无 `supply_edges`，作为已解释常数项，不影响选址 |
| Top-K | `solution_pool_size=10`，每轮 MIP Gap 收紧为 0 | ALX 解池 Iteration 1..10 | 解池每轮必须证明最优；沿用默认 0.005 会漏掉间隙内更优的备选网络 |

## 二、参考数据校验

- Path1（Supplier→Ports，`Straight=True`）球面距离与 ALX 实测最大绝对差：`2.728e-12 km`（地球半径取 6378.137 km）。
- DC_TO_CUSTOMER：ALX 实测 127 条弧，绕行系数（实测/球面）最小 1.0437、中位 1.1536、最大 1.7394；回填取中位 1.1536。
- PORT_TO_CUSTOMER：ALX 实测 33 条弧，绕行系数（实测/球面）最小 1.0557、中位 1.2023、最大 1.8591；回填取中位 1.2023。
- PORT_TO_DC：ALX 实测 19 条弧，绕行系数（实测/球面）最小 1.1083、中位 1.1411、最大 1.2330；回填取中位 1.1411。
- ALX 10 轮输出共出现 184 条弧；全弧集 1430 条。

## 三、模式 A：逐迭代复算（固定 ALX 弧集与开闭）

| 迭代 | 状态 | 求解器 | MIP Gap | 选址一致 | 合计差额（NO−ALX） | 流量不一致对数 | 流量最大差 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | OPTIMAL | GUROBI | 0.000e+00 | 是 | 0.000000 | 0 | 0.000000 |
| 2 | OPTIMAL | GUROBI | 0.000e+00 | 是 | -0.000000 | 0 | 0.000000 |
| 3 | OPTIMAL | GUROBI | 0.000e+00 | 是 | 0.000000 | 0 | 0.000000 |
| 4 | OPTIMAL | GUROBI | 0.000e+00 | 是 | 0.000000 | 0 | 0.000000 |
| 5 | OPTIMAL | GUROBI | 0.000e+00 | 是 | 0.000000 | 0 | 0.000000 |
| 6 | OPTIMAL | GUROBI | 0.000e+00 | 是 | -0.000000 | 0 | 0.000000 |
| 7 | OPTIMAL | GUROBI | 0.000e+00 | 是 | 0.000000 | 0 | 0.000000 |
| 8 | OPTIMAL | GUROBI | 0.000e+00 | 是 | 0.000000 | 0 | 0.000000 |
| 9 | OPTIMAL | GUROBI | 0.000e+00 | 是 | -0.000000 | 0 | 0.000000 |
| 10 | OPTIMAL | GUROBI | 0.000e+00 | 是 | 0.000000 | 0 | 0.000000 |

模式 A 第 1 轮成本逐项：

| 科目 | NO | ALX | 差额 | 一致 |
| --- | --- | --- | --- | --- |
| 运输成本 | 8,007,224.584306 | 8,007,224.584306 | 0.000000 | 是 |
| 入库装卸成本 | 364,003.200000 | 364,003.200000 | -0.000000 | 是 |
| 出库装卸成本 | 364,003.200000 | 364,003.200000 | -0.000000 | 是 |
| 站点开办费 | 3,000,000.000000 | 3,000,000.000000 | 0.000000 | 是 |
| 站点关闭费 | 0.000000 | 0.000000 | 0.000000 | 是 |
| 站点固定运营费 | 438,000.000000 | 438,000.000000 | 0.000000 | 是 |
| 合计（不含 Supply Cost） | 12,173,230.984306 | 12,173,230.984306 | 0.000000 | 是 |

## 四、模式 B：观测弧集优选

- 弧数：184；状态：OPTIMAL；求解器：GUROBI；MIP Gap：1.530e-16
- NO 选址：DC Austin, DC Lynchburg, DC Reno, Port of New Orleans
- ALX 第 1 轮选址：DC Austin, DC Lynchburg, DC Reno, Port of New Orleans
- 选址一致：是
- 送达客户总量：72,288 件

| 科目 | NO | ALX（第 1 轮） | 差额 | 一致 |
| --- | --- | --- | --- | --- |
| 运输成本 | 8,007,224.584306 | 8,007,224.584306 | 0.000000 | 是 |
| 入库装卸成本 | 364,003.200000 | 364,003.200000 | -0.000000 | 是 |
| 出库装卸成本 | 364,003.200000 | 364,003.200000 | -0.000000 | 是 |
| 站点开办费 | 3,000,000.000000 | 3,000,000.000000 | 0.000000 | 是 |
| 站点关闭费 | 0.000000 | 0.000000 | 0.000000 | 是 |
| 站点固定运营费 | 438,000.000000 | 438,000.000000 | 0.000000 | 是 |
| 合计（不含 Supply Cost） | 12,173,230.984306 | 12,173,230.984306 | 0.000000 | 是 |

资产数量约束：

| 约束 | 组 | 期间 | 开启数 | 下限 | 上限 | 满足 |
| --- | --- | --- | --- | --- | --- | --- |
| Asset Constraint 1 | Ports | P1 | 1 | 1 | 1 | 是 |
| Asset Constraint 2 | West | P1 | 1 | 1 | 1 | 是 |
| Asset Constraint 3 | South | P1 | 1 | 1 | 1 | 是 |
| Asset Constraint 4 | East | P1 | 1 | 1 | 1 | 是 |

距离来源（按实际流量体积加权）：

- ALX 实测距离：100.00%（83,923.2 m³，74 条在用弧）

## 五、模式 C：全弧集优选 + Top-K

- 弧数：1430；状态：OPTIMAL；求解器：GUROBI；MIP Gap：2.433e-14
- NO 选址：DC Austin, DC Lynchburg, DC Reno, Port of New Orleans
- ALX 第 1 轮选址：DC Austin, DC Lynchburg, DC Reno, Port of New Orleans
- 选址一致：是
- 送达客户总量：72,288 件

| 科目 | NO | ALX（第 1 轮） | 差额 | 一致 |
| --- | --- | --- | --- | --- |
| 运输成本 | 8,007,224.584306 | 8,007,224.584306 | 0.000000 | 是 |
| 入库装卸成本 | 364,003.200000 | 364,003.200000 | -0.000000 | 是 |
| 出库装卸成本 | 364,003.200000 | 364,003.200000 | -0.000000 | 是 |
| 站点开办费 | 3,000,000.000000 | 3,000,000.000000 | 0.000000 | 是 |
| 站点关闭费 | 0.000000 | 0.000000 | 0.000000 | 是 |
| 站点固定运营费 | 438,000.000000 | 438,000.000000 | 0.000000 | 是 |
| 合计（不含 Supply Cost） | 12,173,230.984306 | 12,173,230.984306 | 0.000000 | 是 |

资产数量约束：

| 约束 | 组 | 期间 | 开启数 | 下限 | 上限 | 满足 |
| --- | --- | --- | --- | --- | --- | --- |
| Asset Constraint 1 | Ports | P1 | 1 | 1 | 1 | 是 |
| Asset Constraint 2 | West | P1 | 1 | 1 | 1 | 是 |
| Asset Constraint 3 | South | P1 | 1 | 1 | 1 | 是 |
| Asset Constraint 4 | East | P1 | 1 | 1 | 1 | 是 |

距离来源（按实际流量体积加权）：

- ALX 实测距离：100.00%（83,923.2 m³，74 条在用弧）

Top-K 解池（实际 10 套，严格单调劣化：是）：

| iteration | 目标值 | 选址 |
| --- | --- | --- |
| 1 | 12,173,230.984306 | DC Austin, DC Lynchburg, DC Reno, Port of New Orleans |
| 2 | 12,231,969.045649 | DC Austin, DC Las Vegas, DC Lynchburg, Port of New Orleans |
| 3 | 12,246,110.634834 | DC Austin, DC Lynchburg, DC Reno, Port of Savannah |
| 4 | 12,286,210.218457 | DC Austin, DC Las Vegas, DC Lynchburg, Port of Savannah |
| 5 | 12,312,998.965137 | DC Lufkin, DC Lynchburg, DC Reno, Port of New Orleans |
| 6 | 12,317,404.949701 | DC Austin, DC Lynchburg, DC Reno, Port of Charleston |
| 7 | 12,317,885.505117 | DC Austin, DC Lynchburg, DC Reno, Port of New York |
| 8 | 12,325,552.244410 | DC Austin, DC Lynchburg, DC Reno, Port Norfolk |
| 9 | 12,339,612.138833 | DC Lufkin, DC Lynchburg, DC Reno, Port of Savannah |
| 10 | 12,348,054.690010 | DC Austin, DC Lynchburg, DC Reno, Port of Houston |

- NO 解池与 ALX 10 轮选址集合的交集：9 套；NO 解池内不同选址组合数：10。

解池交叉验证（把 ALX 10 轮与 NO 解池的选址集合逐一固定到全弧集模型上求最优，解池末位目标值 12,348,054.690010）：

| 选址集合 | 固定后最优目标值 | 状态 | 在解池中的序号 | 目标值一致 | 优于解池末位 |
| --- | --- | --- | --- | --- | --- |
| ALX 第 1 轮（DC Austin, DC Lynchburg, DC Reno, Port of New Orleans） | 12,173,230.984306 | OPTIMAL | 1 | 是 | 是 |
| ALX 第 2 轮（DC Austin, DC Las Vegas, DC Lynchburg, Port of New Orleans） | 12,231,969.045649 | OPTIMAL | 2 | 是 | 是 |
| ALX 第 3 轮（DC Austin, DC Lynchburg, DC Reno, Port of Savannah） | 12,246,110.634834 | OPTIMAL | 3 | 是 | 是 |
| ALX 第 4 轮（DC Austin, DC Las Vegas, DC Lynchburg, Port of Savannah） | 12,286,210.218457 | OPTIMAL | 4 | 是 | 是 |
| ALX 第 5 轮（DC Lufkin, DC Lynchburg, DC Reno, Port of New Orleans） | 12,312,998.965137 | OPTIMAL | 5 | 是 | 是 |
| ALX 第 6 轮（DC Austin, DC Lynchburg, DC Reno, Port of Charleston） | 12,317,404.949701 | OPTIMAL | 6 | 是 | 是 |
| ALX 第 7 轮（DC Austin, DC Lynchburg, DC Reno, Port of New York） | 12,317,885.505117 | OPTIMAL | 7 | 是 | 是 |
| ALX 第 8 轮（DC Lufkin, DC Lynchburg, DC Reno, Port of Savannah） | 12,339,612.138833 | OPTIMAL | 9 | 是 | 是 |
| ALX 第 9 轮（DC Austin, DC Lynchburg, DC Reno, Port of Houston） | 12,348,054.690010 | OPTIMAL | 10 | 是 | 否 |
| ALX 第 10 轮（DC Las Vegas, DC Lufkin, DC Lynchburg, Port of New Orleans） | 12,350,030.553957 | OPTIMAL | — | 否 | 否 |
| NO 解池第 8 套（DC Austin, DC Lynchburg, DC Reno, Port Norfolk） | 12,325,552.244410 | OPTIMAL | 8 | 是 | 是 |

- 漏掉的更优网络：0 套；解池内目标值与固定求解不一致：0 套。

## 六、结论

- 模式 A（10 轮逐迭代复算）成本、选址与流量全部一致。
- 模式 B（观测弧集优选）选址与成本均等于 ALX 第 1 轮。
- 模式 C（全弧集 + Top-K）最优解与 ALX 第 1 轮一致；解池交叉验证漏掉更优网络 0 套、解池内目标值不一致 0 套。
- 模式 C 使用回填距离，属敏感性检验：回填弧的距离为「球面 × 绕行系数」，与 ALX 道路里程存在系统性偏差，差异按距离来源与体积占比量化。
