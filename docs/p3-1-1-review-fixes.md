# P3.1.1 收尾记录 · 独立验收两项修复

- 日期：2026-12-21
- 仓库 / 分支：`C:\AI\GPT\Anylo` · `codex/continued-development`
- 触发：P3.1 独立验收结论「主体功能通过，发现两项新的实质性问题，建议修复后正式关闭 P3.1」，要求作为 **P3.1.1 收尾任务**完成并补充回归测试与交付记录
- 范围：仅两项修复 + 回归测试 + 文档；验收方明确**无需再跑耗时的 GraphHopper 全量集成测试**
- 状态：**已实现、已局部回归、待复核**（两项修复通过后即可关闭 P3.1，进入 P3.2）

---

## 1. P1-01 · CSV 回写可能造成订单波次错配

### 1.1 现象（验收方实测）

用 `sandbox_24w` 真实订单数据在内存中模拟「原 CSV 缺主键 + 调整订单顺序」，得到：

| 订单 | 正确波次 | 实际回写结果 |
|---|---|---|
| TRC-12-0166 | W12_EAST_SURGE | NORMAL |
| TRC-01-0001 | NORMAL | W12_EAST_SURGE |

两个订单的需求波次被交换，且程序不报错。

### 1.2 根因

`engine/storage/repository.py::_merge_unregistered_csv_columns()` 在「现有 CSV 缺主键列、但新旧行数相同」时退化为**按行位置**把未登记列直接赋值（`out[col] = existing[col].tolist()`）。行序一旦变化，未登记列（如 `demand_wave`）就会落到其他订单上，且不会报错。

### 1.3 修复

`engine/storage/repository.py`（仅该函数，无 DDL、无迁移，符合 Q8-A）：

- **删除按行位置匹配的分支**：任何情况下都不允许位置对齐；
- 现有 CSV 缺主键列、或提交数据缺主键列 → 阻断；
- 现有 CSV 或提交数据存在**空主键**、**重复主键** → 阻断；
- 未纳入规范字段模型的表（无 `key_fields`）存在未登记列 → 一律阻断（不再按位置匹配），提示先登记该列或移除未登记列；
- 阻断方式仍为 `ValueError` → API 400；异常发生在 `session.commit()` **之前**，因此工程库回滚、磁盘 CSV 不被改写；
- 已登记主键的表仍按 `key_fields` 对齐，新增行未登记列留空，列顺序保持原 CSV 顺序（原有行为不变）。

### 1.4 影响面（只读扫描结论）

存在未登记列的表只有两类：

- `demand_orders.demand_wave`：10 个案例包（`benchmarks/bm_t1_single_chain`、`bm_t2_multi_route_failover`、`bm_t3_changeover_bottleneck`、`bm_t4_bom_shortage`、`bm_t5a_lost_sales`、`bm_t5b_ftl_consolidation`、`bm_t7_lmo_vrp`、`bm_t8_risk_analysis`、`examples/sandbox_24w`、`LOK_223`），均为已纳入规范字段模型的表 → 按主键对齐，不受影响；
- 遗留表 `benchmarks/bm_t7_lmo_vrp/base/fleets.csv` 的 `fleet_id`（`fleets` 未纳入首期、无主键）→ **本轮起回写该表会被 400 阻断**，需先在规范字段模型登记该列或移除未登记列。

### 1.5 回归测试（`tests/test_p31_input_validation.py`）

| 用例 | 覆盖要求 |
|---|---|
| `test_csv_write_back_aligns_by_key_when_existing_rows_are_reordered` | 等行数 + 乱序：按主键对齐，需求波次不得串行 |
| `test_csv_write_back_blocked_when_primary_key_column_missing` | 验收方实测场景（等行数 + 乱序 + 缺主键列）→ 400，且 CSV 与工程库均不变 |
| `test_csv_write_back_blocked_when_existing_primary_key_blank` | 空主键 → 400，且 CSV 与工程库均不变 |
| `test_merge_unregistered_columns_guards` | 提交侧空主键 / 重复主键阻断；遗留表无主键阻断；无未登记列时行为不变 |

---

## 2. P1-02 · 统一校验通过但情景加载失败

### 2.1 现象（验收方实测）

| 输入 | 统一校验 | 实际加载 |
|---|---|---|
| 需求乘子 `{"W1": null}` | 通过 | 失败 |
| 事件列表 `null` | 通过 | 失败 |
| 换型时间乘子 `""` | 通过 | 失败 |

### 2.2 根因

`engine/validation_service.py::validate_scenario_overlay()` 的口径缺口：

- `number_map` / `object_list` 字段显式 `null` 时直接 `continue`；
- 逐键/逐项校验时用 `_is_empty()` 跳过空值（`None`、空字符串、`NaN`）；
- 非 Mapping 的列表元素被当成空记录继续校验；

而 `engine/scenario_loader.py::ScenarioOverlay`（约束、枚举、默认值全部派生自规范字段模型）会拒绝显式 `null`、空字符串数值/日期、非对象列表元素等 → 出现「统一校验通过、运行时加载失败」。

### 2.3 修复

`engine/validation_service.py` 新增 `_overlay_field_rule()`、`_loader_error_code()`、`_loader_contract_issues()`，并在 `validate_scenario_overlay()` 末尾调用：

- 在规范字段模型规则执行完毕后，用**派生自同一 registry 的 Pydantic 契约**（`ScenarioOverlay.model_validate`）复核一次，把加载器拒绝的输入登记为 `ERROR`；
- 规则**定义**仍只在规范字段模型；Pydantic 模型只是映射载体，本步骤**不新增业务规则、不维护第二份规则定义**（与 §2.1「字段模型是规则定义来源、校验器只执行」的裁决一致）；
- **延迟导入** `ScenarioOverlay`：`engine.scenario_loader` → `engine.contracts` → `engine.validation_service` 存在循环依赖，必须在函数内导入；
- Pydantic 错误类型映射到已登记的稳定错误码：`missing` / `string_too_short` → `E_REQUIRED`；`greater_than*` / `less_than*` / `multiple_of` → `E_RANGE`；`enum` / `literal_error` → `E_ENUM`；其余 → `E_TYPE`；
- 按 registry 口径定位 `(table, row_id, field)`：`object_list` 元素 → 子项规则表 + `字段[下标]`（`row_index` 为元素下标）；`number_map` 值 → `情景 字段[键]`；
- 与规范字段模型已产出的 `ERROR` 按 `(table, row_id, field)` 去重，不重复计数；
- 口径目标：**统一校验不阻断 ⇔ `ScenarioOverlay` 可加载**。

### 2.4 回归测试

| 用例 | 覆盖要求 |
|---|---|
| `test_scenario_overlay_validation_rejects_loader_incompatible_empty_values` | 验收方三例必须阻断，且加载器同样拒绝 |
| `test_scenario_overlay_validation_matches_loader_contract` | 31 组输入的一致性矩阵，**双向**断言 `blocking == not loader_ok`；并断言同一 `(table,row_id,field)` 不重复计数 |

---

## 3. 验证

### 3.1 局部回归（按验收方要求，不重跑 GraphHopper 全量）

```powershell
& "C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe" -u -m pytest `
  "C:\AI\GPT\Anylo\tests\test_p31_input_validation.py" `
  "C:\AI\GPT\Anylo\tests\test_excel_onboarding.py" `
  "C:\AI\GPT\Anylo\tests\test_blackbox_invariants.py" `
  "C:\AI\GPT\Anylo\tests\test_engine_decoupling.py" `
  "C:\AI\GPT\Anylo\tests\test_project_templates.py" `
  "C:\AI\GPT\Anylo\tests\test_contracts.py" `
  -o addopts="" -v -p no:cacheprovider --no-header --durations=10
```

- 结果：**48 passed, 15 warnings in 46.10s**。
- 分文件项数：`test_p31_input_validation` 28（22 → 28，净增 6）、`test_excel_onboarding` 1、`test_blackbox_invariants` 6、`test_engine_decoupling` 4、`test_project_templates` 1、`test_contracts` 8。
- 证据：`docs/evidence/p31/pytest-p311-regression-2026-12-21.log`。

### 3.2 反向验证（证明新增用例确实能捕获缺陷）

把两个源文件临时还原为修复前版本（`git checkout -- engine/storage/repository.py engine/validation_service.py`），仅运行 6 项新增用例：

- 结果：**5 failed, 1 passed, 22 deselected in 14.72s**。
- 唯一在修复前后都通过的是 `test_csv_write_back_aligns_by_key_when_existing_rows_are_reordered`——它锁定的是「必须按主键对齐」这一既有正确行为，用于防止将来再次退化为位置匹配。
- 随后从备份恢复修复版本，并复跑 §3.1 的 48 项：**48 passed**。
- 证据：`docs/evidence/p31/pytest-p311-prefix-sensitivity-2026-12-21.log`。

### 3.3 未做的验证（如实记录，不得视为 PASS）

- **未重跑全量**（含 GraphHopper 路由、纯分销管线、Simio MCP）。全量收集项数由 136 变为 **142**（本轮新增 6 项），但本轮**不写**「单次全量 142/142」；沿用 P3.1 的组合口径（全量复跑 + 局部补跑）。
- 未做浏览器实测：本轮为后端行为修复，前端未改动，UI 证据沿用 `docs/evidence/p31/` 第三轮结果。

---

## 4. 口径与后续

- 遗留表回写阻断：`benchmarks/bm_t7_lmo_vrp/base/fleets.csv` 含未登记列 `fleet_id`，回写该表会被 400 阻断（需先登记或移除该列）。
- `demand_wave` 是否在 P3.2 正式登记为规范字段（含 ORM 列与迁移验证）仍未定。
- 回写被阻断时的 400 提示是否需要前端专门文案（当前直接展示后端 `detail`）仍未定。
- 两项修复经复核通过后，即可正式关闭 P3.1，进入 **P3.2 表格输入与 Excel 统一接入**。

---

## 5. 变更文件

| 文件 | 变更 |
|---|---|
| `engine/storage/repository.py` | `_merge_unregistered_csv_columns()`：删除按行位置匹配；补齐缺主键列 / 空主键 / 重复主键 / 遗留表无主键的阻断 |
| `engine/validation_service.py` | 新增 `_overlay_field_rule()`、`_loader_error_code()`、`_loader_contract_issues()`；`validate_scenario_overlay()` 末尾追加加载契约一致性复核 |
| `tests/test_p31_input_validation.py` | 新增 6 项回归用例（22 → 28） |
| `docs/p3-1-1-review-fixes.md` | 本文 |
| `docs/p3-1-delivery.md`、`docs/implementation-plan.md` | 状态、记录与已知限制同步 |
| `docs/evidence/p31/pytest-p311-regression-2026-12-21.log`、`docs/evidence/p31/pytest-p311-prefix-sensitivity-2026-12-21.log` | 本轮验证证据 |
