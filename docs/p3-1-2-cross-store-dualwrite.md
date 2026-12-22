# P3.1.2 跨存储一致性修复（评审 P1 · 方案 B「可恢复双写」）

本文记录评审提出的跨存储一致性问题的修复方案、实现语义、失败注入测试与本次复跑观察结果。

- 修复对象：`engine/storage/repository.py` 的 `update_scenario_table_in_db` 保存链路
- 关联评审意见：CSV 回写早于数据库提交，提交失败时两边数据会不一致
- 方案：**B 可恢复双写**（数据库提交为唯一真相点，CSV 在提交后原子写盘，失败保留「待同步」标记）
- 未采用：A（仅把写盘移到提交后、不保留标记）、C（改变回写语义、只导出新文件）

## 1. 问题复核

| 风险 | 旧实现行为 | 后果 |
|---|---|---|
| 事务与写盘顺序 | 先 `out_df.to_csv(target_csv)`，之后才 `session.commit()` | 两步之间进程或数据库失败 → CSV 已是新内容、工程库事务回滚 |
| 写盘方式 | 直接对目标路径调用 `to_csv` | 写入中途进程被杀 / 磁盘满 / 文件被占用 → 原 CSV 被截断或写坏，比「两边不一致」更严重 |

现有测试覆盖了校验阻断、仅写库、成功回写后清标记，但**没有覆盖提交失败与写盘失败**。

## 2. 修复后的语义

唯一真相点 = **数据库提交**。CSV 是提交之后的派生结果，写不成功不允许回滚已提交数据，只允许进入可见、可重放的「待同步」状态。

1. **提交前只做只读门禁**：解析安全路径并调用 `_merge_unregistered_csv_columns`；未登记列无法按主键对齐时仍在提交前抛出，工程库与 CSV 均不变。
2. **数据变更与「库内已改、CSV 待同步」标记在同一事务提交**：标记不再在事务内提前删除。
3. **提交成功后才写 CSV**：`_atomic_write_csv` 先写同目录临时文件 `.{文件名}.{uuid}.tmp`，再 `os.replace` 原子替换目标；异常时清理临时文件并重新抛出，目标 CSV 不会被截断。
4. **写盘成功后清除标记**：`_clear_scenario_table_edit_marker` 用独立小事务清除；失败仅导致标记保守残留，不影响数据一致性。
5. **响应新增字段**：`csv_sync_pending`、`csv_sync_error`；阻断与 dry-run 返回值同样补齐，保持响应形状一致。

### 失败语义

| 场景 | 工程库 | 案例 CSV | 待同步标记 | 返回 |
|---|---|---|---|---|
| 校验阻断 / 未登记列无法对齐 | 未变 | 未变 | 未变 | 阻断（提交前抛出，库与 CSV 均不变） |
| 数据库提交失败 | 未变 | 未变 | 未变 | 异常向上抛出 |
| CSV 写盘失败 | 已保存 | 保持旧内容 | 保留 | `saved=True`、`written_csv_path=None`、`locally_edited=True`、`csv_sync_pending=True`、`csv_sync_error` + warning |
| 写盘成功但清除标记失败 | 已保存 | 新内容 | 残留（保守） | `saved=True`、`locally_edited=True`、`csv_sync_pending=False` + 可重新保存清标记的提示 |
| 正常回写 | 已保存 | 新内容 | 清除 | `saved=True`、`csv_sync_pending=False` |

### 恢复路径

当前没有专门的「重新同步 CSV」接口；写盘失败后**再次保存并勾选回写**即可重放，标记随之清除。

> **后续更新（Slice C2，2026-12-22）：本节已被取代。** C2 新增独立的库内重试入口
> `POST /api/projects/{pid}/scenarios/{sid}/tables/{table_name}/csv-resync`（不改动工程库业务数据，
> 从库内当前数据重写案例 CSV；无待同步差异返回 409，Q8-A 表与未知表返回 400），
> 并把「待同步」由标记升级为**持久化状态**（新表 `scenario_csv_sync_states`）。详见本文第 6 节。

## 3. 新增失败注入测试

位于 `tests/test_p31_input_validation.py`：

| 用例 | 注入方式 | 关键断言 |
|---|---|---|
| 成功回写 | 无 | CSV 落盘、标记清除、无 `.tmp` 残留 |
| 提交失败 | monkeypatch `sqlalchemy.orm.Session.commit` 抛错 | CSV 字节与工程库行内容均不变、无临时文件 |
| 写盘失败 | monkeypatch `os.replace` 抛 `OSError` | HTTP 200、库已保存、CSV 未变、标记保留、响应为待同步；随后再次保存并回写可恢复一致 |
| 写入中途崩溃 | monkeypatch `DataFrame.to_csv` 先写半截内容再抛错 | 原 CSV 完整未变、无临时文件 |

## 4. 本次复跑观察结果

以下均为**本次复跑观察到的结果**，命令输出保存在 `docs/evidence/p31/`，不作为长期基线。

| 项目 | 观察结果 | 证据 |
|---|---|---|
| P3.1 模块测试（含 4 项新增注入） | 全部通过 | `pytest-p312-dualwrite-module-2026-12-21.log` |
| 新增 4 项在 **HEAD 旧实现**上复跑 | 4 项全部失败（其中崩溃注入命中旧实现的 CSV 直写行） | `pytest-p312-dualwrite-old-impl-2026-12-21.log` |
| 保存链路调用方回归（黑盒不变量、工程模板、路由/GFA、DES 持久化） | 全部通过 | `pytest-p312-callers-2026-12-21.log` |
| 路由/GFA 模块其余用例 | k-sweep、末端 VRP 通过；**API 端点用例未完成** | `pytest-p312-routing-rest-2026-12-21.log`、`pytest-p312-routing-api-incomplete-2026-12-21.log` |
| ruff（改动文件） | 无告警 | `ruff-p312-changed-files-2026-12-21.txt` |

旧实现对照的做法：用 `git archive HEAD` 只读导出旧仓库快照到临时目录，覆盖放入新版本测试文件后复跑；**未修改仓库**。该对照说明新增测试确实能抓住评审指出的原问题，而不是「只会通过」。

## 5. 未验证与未决项

- 未执行全量测试；本次仅覆盖 P3.1 模块与保存链路调用方。
- 未执行 GraphHopper 全量集成测试（评审明确不要求）。
- `tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints` **未验证**：单独补跑超过 10 分钟未结束（期间机器上有其他测试进程占用 CPU），本次不标 PASS；该用例不经过本次改动的保存链路。
- `csv_sync_pending` / `csv_sync_error` 尚未确认是否在 UI 专门展示；当前仍可通过 `locally_edited` 与预览接口体现。
  - **已由 Slice C2 落地（2026-12-22）**：状态条、工具栏与对象树均专门展示（红色「回写失败」区别于黄色「待回写」），并新增失败次数与最近尝试时间。
- 是否新增独立的「重新同步 CSV」入口，尚未拍板。
  - **已由 Slice C2 落地（2026-12-22）**：新增 `csv-resync` 库内重试入口（见第 6 节）。
- 本轮修复**尚未提交、未 push**。

## 6. 后续更新：Slice C2 状态落库与库内重试回写（2026-12-22）

本节记录 P3.2 Slice C2 对本文语义的扩展；第 2 节的失败语义表仍然成立（唯一真相点 = 数据库提交、写盘失败不回滚已提交数据）。

1. **「待同步」由标记升级为持久化状态**：新增独立库表 `scenario_csv_sync_states`（7 列，唯一约束 `(scenario_pk, table_name)`；**有行即待同步**，成功回写后整行删除）。既有 16 张表零 DDL，未对 `scenario_table_edits` 做 ALTER。
   - `locally_edited`（用户主动选择不回写）语义不变；新状态只表达「尝试回写但失败」。
   - 状态落库为独立小事务，落库失败只追加 warning，不影响已提交的库内数据。
2. **汇总与预览如实返回**：条目新增 `csv_sync_error` / `csv_sync_attempts` / `csv_sync_last_attempt_at`，`csv_sync_pending` 由「恒 false」改为按持久化状态返回；Q8-A 表与未入库实体恒为 `False / None / 0 / None`。阻断（422）与 dry-run 也按持久化状态如实返回，且不写状态、不动 CSV。
3. **新增库内重试入口**：`POST .../tables/{table_name}/csv-resync`（响应 `saved=false`，不改动工程库业务数据）：
   - 仅在存在「库内已改」标记或待同步状态时允许，否则 **409**（避免覆盖案例目录中的手工改动）；
   - Q8-A 独立表与未知表 **400**；写盘失败返回 200 + `csv_sync_pending=true` 并递增失败次数。
4. **前端重试分流**：有本地草稿改动 → 仍走「保存并回写 CSV」（避免库内旧数据覆盖草稿）；无草稿改动（含刷新后 / 他人交接）→ 走库内重试接口。
5. **验收证据**：`docs/evidence/p3c2/`（核心回归 103 项、广域回归 20 项、ruff、构建、旧库三向、UI 49 PASS / 0 FAIL）；实现登记见 `docs/implementation-plan.md` 的「P3.2 Slice C2」段。
6. **仍然成立的限制**：删表会丢失待同步状态行（系统按需自愈重建空表），回滚前需先备份；`csv-resync` 不是通用的「库 → CSV 推送」入口。

