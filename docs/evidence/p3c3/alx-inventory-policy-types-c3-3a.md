# ALX 3.4.3 `Inventory` 表策略类型实测盘点（C3-3a）

> 目的：为「ALX 导出取值口径」与「无等价映射即阻断」提供**本地实测证据**，不依赖文档推测。
> 扫描时间：2026-12-23；脚本：会话 scratch `c3_3_alx_inventory_scan.py`；原始输出：`alx-inventory-scan-c3-3a-2026-12-23.log`。

## 1. 扫描范围与方法

- 范围：仓库内全部 xlsx —— `data/alx_export_template/**/*.xlsx` + `output/alx/**/*.xlsx`，共 **152 个文件**。
- 方法：`openpyxl` 只读打开，读取 `Inventory` 表第 1 行表头，定位 `Policy Type` 列与 `Col 1`–`Col 6` 动态列，
  逐数据行统计「策略类型 × 动态列名称位」组合及出现文件数。

## 2. 观察到的策略类型（全部）

| Policy Type | 动态列（名称位） | 出现文件数 | 本轮导出是否使用 |
| --- | --- | --- | --- |
| `InventoryPolicyMinMax` | `Max`、`Min` | 5（各 1） | 否（统一用带安全库存的变体，行结构不变） |
| `InventoryPolicyMinMaxSafetyStock` | `Max`、`Min`、`Safety stock` | 多个（合计 20+ 文件） | **是**（(s,S) 组合） |
| `InventoryPolicyNoReplenishment` | 无 | **1** | 否（样本仅 1 个文件，等价性未核对） |
| `InventoryPolicyOnDemand` | 无 | 13 | **是**（未配置组合，沿用旧行为） |

**结论：本地模板与案例工作簿中不存在 (R,Q) 或 DOS 的等价策略类型。**

## 3. `Inventory` 表头（20 列，顺序实测）

`ID、Facility、Product、Policy Type、Col 1、Col 2、Col 3、Col 4、Col 5、Col 6、Initial Stock, units、
Periodic Check、Period、First Periodic Check、Policy Basis、Stock Calculation Window、Time Unit、
Minimum Split Ratio、Time Period、Inclusion Type`

其中 (s,S) 行的动态列固定为 `Col 1="Max"` / `Col 2=目标上限`、`Col 3="Min"` / `Col 4=再订货点`、
`Col 5="Safety stock"` / `Col 6=安全库存`。

## 4. 由证据直接得出的导出约束

1. **(s,S) 可如实表达** → 写 `InventoryPolicyMinMaxSafetyStock`，Min=再订货点、Max=目标上限、Safety stock=用户填的安全库存。
2. **(R,Q) / DOS 无等价映射** → **阻断导出并列出受影响组合**（fail-closed），绝不近似成 MinMax。
3. **显式周期检查**（`Periodic Check` / `Period` / `First Periodic Check` 语义未在 ALX 3.4.3 实跑核对）→ **阻断**，
   不静默写成连续检查。
4. **未配置组合**仍写 `InventoryPolicyOnDemand`（沿用旧行为）；Anylo 侧是「不补货」，**等价性未核对**，
   在来源标注中如实写明，本轮不改。

## 5. 未核对项（如实记录，不宣称已对齐）

- `InventoryPolicyNoReplenishment` 与 Anylo「不补货」是否等价：样本仅 1 个文件，**未核对**。
- ALX 对「Min 与 Safety stock 的大小关系」是否有约束：**未核对**（导出按原值写，若安全库存 > 再订货点会在来源标注中提示）。
- ALX 盘点相关列（`Periodic Check` / `Period` / `First Periodic Check`）语义：**未实跑核对**（因此显式周期检查阻断）。
- 保底参数（`min_stock_floor`）与独立批量（`order_qty`）在 ALX 侧**无等价映射**：只标注、不导出、不静默填 0。

## 6. 复现

```powershell
$env:PYTHONPATH='C:\AI\Anylo'
& python <scratch>\c3_3_alx_inventory_scan.py C:\AI\Anylo
```
