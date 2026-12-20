# OTIF 断言修复与验证（2026-12-21）

> 范围：只修一处测试断言键名，**未改动任何产品代码**。本文记录现象、根因、决策、变更、验证命令与实测结果、证据与口径。

## 1. 现象

2026-12-21 全量复跑（136 项）中，`tests/test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines` 失败：

```
tests/test_pure_distribution_pipelines.py:70
    assert des_data["service_level_summary"]["otif"] >= 0.90
E   KeyError: 'otif'
```

## 2. 根因

`/api/des/run` 把 DES 结果原样透传（`web/api/routers/des.py` 的 `service_level_summary` 字段），键由 `engine/des/runner.py` 生成。实测返回的键集为：

```
['mean', 'orders_end_mean', 'orders_p10', 'orders_p90', 'p10', 'p90']
```

**没有 `otif`**。订单级 OTIF 在该契约中的键名是 `orders_end_mean`；`otif` 只是另外两个端点使用的别名：

| 端点 / 结构 | OTIF 键 | 来源 |
|---|---|---|
| `/api/des/run` → `service_level_summary` | `orders_end_mean` | `engine/des/runner.py` |
| `/api/des/optimize` → `best_summary` | `otif` | `engine/des/optimizer.py` |
| `/api/des/variation` → `points[]` | `otif` / `otif_p10` / `otif_p90` | `engine/des/experiments.py` |

测试把两种命名混用：第 70 行用 `otif`（与实现不符），第 96 行 `best_summary["otif"]`（与实现一致）。

既有契约旁证（均指向 `orders_end_mean`）：

- 前端 `web/ui/src/pages/DesWorkbenchPage.tsx` 读取 `service_level_summary['orders_end_mean' | 'orders_p10' | 'orders_p90']`。
- 治理 `engine/ai_governance/isolation.py` 读取 `orders_end_mean`（回退到 `mean`）。
- `docs/kpi-registry.md`（SVC-003）与 `docs/p1-kpi-review.md` 明确：不得用 `service_level_summary.mean` 替代订单 OTIF。

结论：**测试断言键名错误，非产品缺陷**。

## 3. 决策（方案 A）

只修测试，对齐既有契约；**不**在 run 摘要里新增 `otif` 别名（方案 B 会让同一 payload 出现两个同义键，与前端 / 治理 / 文档口径不一致，并进入持久化的 run 快照）。

## 4. 变更清单

| 文件 | 变更 | 行为影响 |
|---|---|---|
| `tests/test_pure_distribution_pipelines.py` | 第 70 行断言键名 `otif` → `orders_end_mean`，并加 2 行注释说明契约键与别名来源 | 仅测试断言；产品代码、API 契约、数据库均无变化 |

```python
# 订单级 OTIF 在 /api/des/run 的契约键为 orders_end_mean（engine/des/runner.py）；
# otif 只是 /api/des/optimize 的 best_summary 与 variation 点位使用的别名
assert des_data["service_level_summary"]["orders_end_mean"] >= 0.90
```

## 5. 验证命令与实测结果

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -m pytest "C:\AI\GPT\Anylo\tests\test_pure_distribution_pipelines.py" -v -p no:cacheprovider --no-header -W ignore::DeprecationWarning
```

| 轮次 | 环境 | 结果 |
|---|---|---|
| 修复前（工作区副本，仅改键名做可行性验证） | 真实 GraphHopper + CBC | `1 passed in 259.48s` |
| **修复后（仓库内正式复跑，权威）** | 真实 GraphHopper + CBC | **`1 passed, 2 warnings in 120.32s`** |

实测业务值：`service_level_summary = {'mean': 1.0, 'p10': 1.0, 'p90': 1.0, 'orders_end_mean': 1.0, 'orders_p10': 1.0, 'orders_p90': 1.0}`，`orders_end_mean = 1.0 ≥ 0.90`，原断言的业务意图成立。

该测试覆盖的 5 条管线在修复后**全部跑通**（此前一直卡在第 70 行，后面从未真正执行过）：

1. DES 单次 / 参数变化 / 寻优 / 风险预设与随机风险分析 / 场景对比
2. S&OP 18 月四策略 + IIS 诊断 + 代表周标定 + ALX NO/GFA 导出
3. 快循环 + 末端 VRP + 跨层契约校验
4. 真实路网 OD 矩阵 + GFA 选址与 K 扫描
5. AI 治理审查 + Studio + Analytics + HTML 报告 + 数字孪生滚动预测

## 6. 证据

- `docs/evidence/p31/pytest-pure-distribution-2026-12-21.log`：修复后仓库内正式复跑输出。
- `docs/evidence/p31/pytest-full-2026-12-21.log`：修复前的全量复跑日志（含原 `KeyError: 'otif'` 堆栈）。
- `docs/evidence/p31/pytest-two-failures-2026-12-21.log`：修复前该项的单独复现。

## 7. 口径与影响

- **未重跑全量**。因此不把结论写成"全量 136/136"，当前整体状态按组合口径记录：
  - 全量复跑（2026-12-21 05:23，MCP 未启动）：136 项收集、134 通过、2 失败；
  - Simio MCP 启动后局部补跑：`tests/test_m51_simio_adapter.py` **6 passed**（见 `docs/p3-1-delivery.md` §5.5.1.1）；
  - 本次修复后局部补跑：`tests/test_pure_distribution_pipelines.py` **1 passed**（本文）。
  - 两次局部补跑覆盖了全量中仅有的 2 个失败项，**无剩余未通过项**；但"单次全量运行 136/136"这一说法尚未取得证据。
- 与 P3.1 规则修订（products `> 0`、timezone IANA、FTL 零载重 ERROR、`demand_wave` 回写保护）无耦合：本次未触碰 `engine/`、`web/`、`pyproject.toml`。
- 无 DDL、无数据变更，无需回滚；回滚只需还原该行断言。

## 8. 后续建议（未执行，待确认）

1. 是否追加"run 摘要键集"守护测试（原方案 C），防止将来改名再次静默破坏。
2. 是否在 MCP 与 GraphHopper 均可用时重跑一次全量，取得单次运行 136/136 的完整证据（约 70 分钟，其中路由与 GFA 约 66 分钟）。
