# P3.2 Slice C3-1 验收证据：库存策略落库与旧 s 迁移

本目录是 **C3-1（落库与迁移）** 的独立验收证据。C3 按用户拍板拆成「落库与迁移 → 引擎与成本 → 导出与界面」三次提交、分别验收；本轮**只做落库与迁移**，不改引擎行为、不改接口契约、不改前端，既有 16 张表**零 DDL**。

## 1. 环境与基线

| 项 | 值 |
| --- | --- |
| 仓库 / 分支 | `C:\AI\Anylo` / `feat/p3-2-data-studio-ab` |
| 基线提交 | `aa9e0a8`（C2 纯文档同步提交之后，工作区干净） |
| Python | `C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`，`PYTHONPATH=C:\AI\Anylo` |
| 单测案例 | `cases/benchmarks/bm_t1_single_chain`（1 情景、2 条库存策略行；亦为 ALX 对标基线案例） |
| 三向验证旧库 | 会话工作区 `p3c2_verify\project.sqlite`（33 张表、**无** 4 张新表；工程 `sandbox_24w`、3 情景、114 条库存策略行） |

## 2. 本轮变更

**新增 4 张独立表（Q8-A，不动既有 `inventory_policies` 7 列）**

| 表 | 作用 | 关键约束 |
| --- | --- | --- |
| `inventory_policy_templates` | 策略库模板（含版本，追加式） | 唯一 `(project_id, template_code, version)` |
| `inventory_policy_assignments` | 作用域默认值与情景运行级兜底 | 唯一 `(scenario_pk, scope, facility_id)`；`enabled` 默认 **False**；`facility_id` 空串表达「无站点」 |
| `inventory_policy_extensions` | 每行（站点×产品）扩展与来源标记 | 唯一 `(scenario_pk, facility_id, sku_id)` |
| `run_policy_snapshots` | 运行记录当时生效的解析快照与模板版本 | 唯一 `(run_id)` |

**迁移口径（差异方案 v4 ⑤）**：旧 `safety_stock_s` 归位为**再订货点**（来源 `migrated`，值仍留在既有 7 列、扩展行留空表示沿用）；**安全库存缺省 0** 并标记 `migrated_unconfirmed`；策略类型留空=继承情景运行级策略；独立批量留空=沿用推导值。迁移**幂等**、不覆盖已有扩展行、覆盖新增组合、**不静默删除**孤儿扩展行。

**规则唯一来源**：枚举与迁移标记常量定义在 `engine/schema_registry.py`（`INVENTORY_POLICY_TYPES` / `INVENTORY_REVIEW_MODES` / `INVENTORY_ASSIGNMENT_SCOPES` / `INVENTORY_VALUE_SOURCES` / 四个迁移标记常量），仓储层只引用。4 张配置表**刻意不登记为规范字段模型表**，以免改变 `tables-summary` 与对象树契约（单测与三向脚本均已断言）。

**接入点**：`sync_case_to_db` 同步后按情景补齐；应用启动（`web/api/main.py` lifespan）执行一次幂等迁移，失败只记 warning、不阻断启动。

## 3. 自动化验证（真实执行）

| 命令 | 结果 | 证据 |
| --- | --- | --- |
| `pytest tests/test_p3c3_policy_storage.py -q`（新增 11 项） | **11 项通过，退出码 0** | 见核心回归日志首段 |
| `pytest tests/test_p3c3_policy_storage.py tests/test_p3c2_csv_sync_state.py tests/test_p3c_shift_tiers.py tests/test_p32_data_studio_api.py tests/test_p31_input_validation.py tests/test_p32_damping_materials_granularity.py tests/test_engine_decoupling.py tests/test_m_s1_sop_18m.py tests/test_m_s2_sop_alx_calibration.py -q`（核心回归 9 文件） | **114 项通过，退出码 0**（C2 基线 8 文件 103 项 + 本轮新增 11 项） | `pytest-c3-1-core-2026-12-22.log` |
| `pytest tests/test_blackbox_invariants.py tests/test_excel_onboarding.py tests/test_m41_api.py tests/test_contracts.py tests/test_project_templates.py -q`（广域回归 5 文件） | **20 项通过，退出码 0** | `pytest-c3-1-wide-2026-12-22.log` |
| `ruff check engine/storage/models.py engine/storage/repository.py engine/schema_registry.py web/api/main.py tests/test_p3c3_policy_storage.py docs/evidence/p3c3/verify_old_db_three_way.py` | **All checks passed!** | `ruff-changed-files-2026-12-22.txt` |

> 留证说明：本环境 pytest 不向管道输出末行汇总行，两份 pytest 日志末尾按进度点补记「共 N 项、失败/错误/跳过标记 0 个、进程退出码 0」。
> 本轮**无前端改动**，因此**未执行** `npm run build`（不记 PASS）。

新增单测覆盖：升级只新增独立表且既有 16 表不变、迁移来源标记与旧值保留、幂等与保留用户录入、覆盖新增组合与保留孤儿行、三张表的唯一约束、分配行默认关闭、模板多版本可读、运行快照写入/覆盖/缺失、枚举唯一来源与「配置表不进规范字段模型」、迁移前后 `load_bundle_from_db` 的 16 张表逐表一致、启动迁移与 `tables-summary` 契约不变。

## 4. 旧库三向验证（真实旧库副本，零破坏）

脚本 `verify_old_db_three_way.py`，日志 `old-db-three-way-2026-12-22.log`，进程退出码 **0**。

脚本只操作**副本**：旧库复制到临时目录；把案例目录复制到临时目录并把副本库 `case_dir` 改指向副本；结束时校验**传入案例目录逐文件 sha256 未变**。

| 方向 | 结论 | 关键证据 |
| --- | --- | --- |
| ① 升级 | PASS | 旧库 33 张表、无新表 → 首次访问按需建 4 张新表，列与预期一致；**既有 16 张表建表 SQL / 列集合 / 行数全部不变**；`inventory_policies` **逐行内容摘要未变**；迁移补齐全库 114 行（本情景 38 行），来源标记为继承 / migrated / migrated_unconfirmed / derived；再次执行 `created=0`（幂等）；`tables-summary` 不含 4 张配置表；默认值与策略库为空（旧案例行为不变） |
| ② 删表降级 | PASS | DROP 4 张新表后既有 16 表不变、既有表预览仍 200 且有数据；下次访问按需重建**空表**（自愈）；**删表会丢失策略配置行**（回滚需先备份）；重新执行迁移后扩展行恢复（`created=114`） |
| ③ 重建 | PASS | 用户录入写入成功（(R,Q)=(20,25)、安全库存 15、来源 `user_entered`）；唯一约束拒绝重复（情景, 站点, 产品）扩展行；运行快照可写入与读取、缺失返回 `None`；新建应用实例（模拟重启 / 交接）后用户录入仍在且迁移未覆盖它；全程既有 16 表零变化 |

## 5. 契约与兼容性

* **零 DDL**：既有 16 张表建表 SQL、列集合、行数与 `inventory_policies` 逐行内容在升级 / 删表 / 重建全程不变。
* **接口契约不变**：`tables-summary` 与表预览响应结构未变（4 张配置表不登记为规范字段模型表，因此不进入汇总条目）。
* **引擎输入不变**：迁移前后 `load_bundle_from_db` 的 16 张表逐表一致（单测断言）；本轮引擎未读取新表。
* **既有行为不变**：默认值默认关闭、策略类型留空=继承、安全库存 0 → 旧案例补货与成本行为不变。

## 6. 已知限制与遗留

* 本轮**只落库与迁移**：引擎尚未读取这些表（属 C3-2），配置表暂无写入接口与界面（属 C3-3）。
* `run_policy_snapshots` 尚未在运行链路写入（属 C3-2）。
* 孤儿扩展行（对应基础行已被删除）会被保留并在后续接口中标注，**不自动清理**。
* 删表会丢失策略配置行；重建空表后需重新执行迁移（重启服务或显式调用 `migrate_inventory_policy_extensions`），回滚前需先备份。
* 启动迁移失败只记 warning、不阻断启动（缺口由后续接口如实暴露）。
* 全量测试与 GraphHopper 集成未跑。

## 7. 文件清单

* `verify_old_db_three_way.py` — 旧库三向验证脚本（已执行，退出码 0）
* `old-db-three-way-2026-12-22.log` — 三向验证日志
* `pytest-c3-1-core-2026-12-22.log` / `pytest-c3-1-wide-2026-12-22.log` — 核心 / 广域回归日志
* `ruff-changed-files-2026-12-22.txt` — ruff 结果
* `README.md` — 本说明
