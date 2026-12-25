# P3 统一输入体验 —— 首轮交接包

> **口径提示（2026-12-25）**：本文第 13、67、136 行提到的 `/runs/fast-loop` 与 `trigger_fast_loop` 已在 NO-First Phase 1 下线（`runs.py` 仅保留 `/runs/monte-carlo`）；现行门禁入口清单与红线见 [`implementation-plan.md`](implementation-plan.md) 的 Phase 1 小节与 [`phase1-no-first-delivery.md`](phase1-no-first-delivery.md)。其余内容仍适用。

> 状态：**范围已确认**（2026-12-20 决策：Q1-A 六类实体、Q2-A S&OP 不纳入首期、Q6-A 落点 `engine/schema_registry.py`、Q8-A 零破坏迁移）。可进入 P3.1 实现；每个切片动代码前仍须按 §4.4 重新检查基线。
> 配套文档：`input-experience-spec.md`（规格）、`implementation-plan.md`（路线与验收）、`data-dictionary.md`（字段语义来源）、`engine-design.md`、`solution-design.md`、`roadmap.md`、`sop-18m-design.md`
> 修订：2026-12-20 依评审意见修订（运行门禁改为硬阻断、确立单一规范字段模型、阶段状态与范围、迁移策略、严重级别与冲突规则、工作树数字移入带日期快照）；同日补充决策 Q1/Q2/Q6/Q8 与两处职责澄清。

## 0. 一句话结论

P3 的“骨架”已经大量存在（在线表格编辑器、Excel 模板导入导出、入库校验、ETL 体检都已跑通），**真正缺口不在“从零开发”，而在四件事**：

1. **缺少单一规范字段模型**：Pydantic、ORM、CaseBundle、Excel 四处各自持有字段定义与校验规则，没有唯一的业务真相源，也没有冲突裁决规则。
2. **S&OP 增量表未接入表格/Excel**：`warehouse_capacities`、`production_shift_tiers`、`transport_capacity_pools`、`monthly_demand_plan` 能加载与求解，但进不了 16 表在线编辑器和 14-sheet Excel 主数据工作簿。
3. **运行门禁缺失**：`/runs/fast-loop`、`/runs/monte-carlo`、`/des/run`、`/sop/plan` 只做 `load_bundle_from_db`，不校验“数据是否已确认/是否有本地未回写编辑”，存在“脏草稿也能跑”的口子。
4. **AI 草稿契约完全未实现**：全仓无 `draft`/`llm` 输入通道，§6 属纯文档边界。

---

## 1. 现状调用链与涉及文件

### 1.1 输入侧分层总览

```
浏览器 UI (React)
   │  apiClient (fetch)
   ▼
FastAPI 路由 (web/api/routers/*)
   │  Depends(get_app_config) / get_db_session / get_job_manager
   ▼
引擎层 (engine/*)
   │  excel_onboarding / project_templates / scenario_loader / storage.repository / contracts
   ▼
持久化：output/project.sqlite（运行库） + cases/<pid>/（案例包 CSV/YAML，可选回写） + data/ 模板
```

### 1.2 三条主调用链

**链 A · 在线表格编辑（已实现，16 表）**
```
DataStudioPage.tsx
  → apiClient.getTablePreview / updateTable
  → GET  /projects/{pid}/scenarios/{sid}/tables/{tname}   # repository.get_scenario_table_schema + load_bundle_from_db
  → PUT  /projects/{pid}/scenarios/{sid}/tables/{tname}   # repository.update_scenario_table_in_db(dry_run, write_back_csv)
       └─ _coerce_table_rows(类型/必填) + audit_case_bundle(跨表外键) → SQLAlchemy ORM → project.sqlite
       └─ write_back_csv=true 时回写 cases/<pid>/base/<csv>
```

**链 B · Excel 主数据导入/导出（已实现，14-sheet 主数据工作簿）**
```
CreateProjectModal / ImportExcelProjectModal / DataStudioPage(导出)
  → apiClient.getMasterExcelTemplateUrl / importProjectExcel / getScenarioMasterExcelExportUrl
  → GET  /projects/excel-template          # excel_onboarding.build_master_excel_template
  → POST /projects/import-excel            # parse_and_validate_master_excel → dry_run 预览 / commit_excel_project → import_case_dir_to_db
  → GET  /projects/{pid}/scenarios/{sid}/export-master-excel   # export_bundle_to_master_excel
```

**链 C · 建库/示例/派生/删除（已实现）**
```
  → POST /projects                         # project_templates.create_project_from_template
  → POST /projects/examples/{id}/load      # bootstrap.load_example_project
  → POST /projects/{pid}/scenarios/derive  # ScenarioOverlay + sync_case_to_db
  → DELETE /projects/{pid}                 # repository.delete_project_from_db (+可选删目录)
```

### 1.3 运行/求解链（本交接的重点检查对象）

```
trigger_fast_loop / trigger_monte_carlo (runs.py)
run_des_endpoint (des.py) / run_sop_plan (sop.py) / run_standalone_gfa (routing.py)
  → load_bundle_from_db(...)   ← 当前只加载，不校验“已确认/未回写/校验通过”
  → engine 求解器（validate_contracts=True 是求解内部契约检查，非输入确认门禁）
```

### 1.4 Schema 与校验现状（核心冲突点）

| 层 | 位置 | 现状职责 | 是否持有业务规则 |
|---|---|---|---|
| 运行时 8 表契约（Pydantic） | `engine/contracts.py` | 字段名用 `origin/dest`、`planned_qty/completed_qty` 等；`validate_canonical_dataset()` 校验 canonical CSV | **是**（必填/范围/单位） |
| 工程库 ORM（SQLAlchemy） | `engine/storage/models.py` | 27+ 数据表，字段名用 `origin_site_id/dest_site_id`、`planned_qty/actual_qty` 等；是表格编辑器的 schema 来源 | 部分（列类型/非空） |
| 案例包（DataFrame） | `engine/scenario_loader.py`（`CaseBundle` + `SUPPLY_EDGE_COLS` 等列常量） | `load_case_scenario` 读 `cases/` CSV/YAML | 部分（列存在性） |
| S&OP 增量契约 | `engine/sop/contracts.py` | 4 张增量表 `warehouse_capacities` / `production_shift_tiers` / `transport_capacity_pools` / `monthly_demand_plan` | **是** |
| DES 配置契约 | `engine/des/contracts.py` | 车间层仿真配置 | **是** |
| Excel 主数据工作簿 | `engine/excel_onboarding.py`（`MASTER_EXCEL_SHEETS`、`_COL_NOTES_ZH`） | 14-sheet 模板生成/解析/校验 | 部分（中文注释、必填提示） |

**两套校验器并存**：`engine/contracts.validate_canonical_dataset`（针对 canonical CSV）与 `engine/storage/repository._coerce_table_rows + audit_case_bundle`（针对 16 张场景表）。二者字段命名与校验口径尚未对齐，且互不引用。

### 1.5 涉及文件清单

**引擎/存储**
- `engine/contracts.py`、`engine/contracts_ext/`（运行时契约与校验）
- `engine/storage/models.py`、`engine/storage/repository.py`（ORM、schema、`audit_case_bundle`、`update_scenario_table_in_db`）
- `engine/scenario_loader.py`（CaseManifest/ScenarioOverlay/CaseBundle）
- `engine/excel_onboarding.py`（14-sheet 主数据工作簿生成/解析/校验/提交）
- `engine/project_templates.py`（模板建库）
- `engine/sop/contracts.py`、`engine/des/contracts.py`（S&OP / DES 契约）
- `engine/exporters/{alx_excel,alx_no_excel,alx_gfa_excel,alx_sqlite,_alx_common}.py`、`engine/parsers/{alx_results,alx_no_results}.py`（ALX 输出适配，非本轮输入主路径）

**API 层**
- `web/api/main.py`、`web/api/{deps,config,jobs,bootstrap}.py`
- `web/api/routers/projects.py`（建库/导入/示例/派生/表格预览与保存/Excel 模板与导出）
- `web/api/routers/studio.py`（ETL 体检/聚类/校准）
- `web/api/routers/{runs,des,sop,routing,governance,analytics,reports,twin,simio,jobs}.py`

**前端**
- `web/ui/src/api/client.ts`、`web/ui/src/api/types.ts`、`web/ui/src/store/workspaceStore.ts`
- `web/ui/src/pages/DataStudioPage.tsx`（在线编辑器：新增/复制/删除行、撤销/重做、Excel 粘贴、保存前体检、回写 CSV）
- `web/ui/src/components/{CreateProjectModal,ImportExcelProjectModal,ImportAlxModal,DeriveScenarioModal,ExampleLibraryModal,JobsDrawer,RunBasketDrawer}.tsx`

**案例与数据**
- `cases/`（`case.yaml` + `base/*.csv` + `scenarios/*.yaml`）；`data/alx_export_template/`、`data/raw`、`data/canonical`
- `output/project.sqlite`（工程库，生成物）

**测试**
- `tests/test_contracts.py`、`tests/test_excel_onboarding.py`、`tests/test_project_templates.py`、`tests/test_m41_api.py`、`tests/test_blackbox_invariants.py`（含表格预览/保存与 locally_edited 不变量）、`tests/test_des_engine.py`、`tests/test_ai_governance.py`、`tests/test_engine_decoupling.py`、`tests/test_m23_orchestrator.py`

---

## 2. 规格差距表

对照 `input-experience-spec.md` §4–§9。级别：**P0**=必须有 / **P1**=建议有 / **P2**=可延期。

| 规格条目 | 现状 | 缺口 / 风险 | 拟复用 | 级别 |
|---|---|---|---|---|
| §4.1 单一规范契约 | 四处各自持有字段定义与业务规则（见 §1.4），命名不一致（`origin/dest` vs `*_site_id`、`planned_qty/actual_qty` vs `qty/ordered_qty`） | 无唯一业务真相源，也无冲突裁决规则；改一处漏一处 | 需新建**规范字段模型**（见 §2.1），其余降级为映射 | P0 |
| §4.2 字段元数据（中文名/单位/枚举/默认/主外键/是否可编辑/是否关键） | `get_scenario_table_schema` 只回 `{name,type,nullable}`；中文注释散在 `excel_onboarding._COL_NOTES_ZH` | 前端无法据此做下拉选择、默认值、单位、只读/必填提示 | 由规范字段模型统一派生 | P0 |
| §4.3 校验层次 + 稳定错误码 + 严重级别 | `_coerce_table_rows`（行内类型/必填）+ `audit_case_bundle`（跨表，返回字符串列表） | 错误无稳定 code、无结构化 `{table,row_id,field,severity,code,message,hint}`；阻断语义原为空白，**本次已定为三级语义**（§2.2），实现需落地 | 收敛为单一 `ValidationReport`（见 §2.2） | P0 |
| §4.4 原子性与冲突策略 | Excel 有 dry_run 预览；表格保存有“保存前体检”；重复 project_id 直接阻止；`update_table` 为整表“删旧插新” | 无逐行冲突预览；冲突交互口径原为空白，**本次已定为“首期整批拒绝”**（§2.3），实现需补预览与拒绝提示 | `update_scenario_table_in_db`（见 §2.3） | P0 |
| §4.5 四类输入通道 | UI 表格（有）、Excel 主数据（有）、API（有）、AI 草稿（无） | AI 草稿整条缺失 | — | P2 |
| §4.6 版本与追溯 | 表级 `locally_edited` 标记 + run 的 `source_dir/summary_json` | 无“确认版本”快照、无输入版本与运行的关联 | 需新增确认版本/审计表（见 §4.2） | P1 |
| §5.1 多入口 | 新建/模板/导入 Excel/示例/派生均已具备 | — | — | 已满足 |
| §5.2 预览后确认、不隐式覆盖 | 见 §4.4 行 | 同上 | — | P0 |
| §5.3 行/表引用选择与校验 | 保存时跨表外键校验；自由文本输入 | 无“引用下拉选择器/存在性即时提示” | `audit_case_bundle` | P1 |
| §5.4 错误定位到表/行/字段 | 保存后错误列表（`第 N 行 …`） | 未在表格内逐单元格标红定位 | 结构化 `ValidationReport` | P1 |
| §6 AI 草稿边界 | 全仓无 `draft/llm` 输入通道（`web/**` 检索 0 命中） | §6 全部未实现 | 本轮只交付接口边界 | P2 |
| §9 验收标准 | 见第 3、5 节映射 | 逐项映射到切片 | — | — |

**关键运行门禁缺口**：`runs.py` 的 `trigger_fast_loop/trigger_monte_carlo`、`des.py`、`sop.py`、`routing.py` 的运行入口只 `load_bundle_from_db`，**不检查** `locally_edited`、也不要求“已确认的数据版本”，违反 §4.1 与 §9“未经确认且未通过校验的数据不能运行”。写入动作本身有校验（`update_scenario_table_in_db` 会阻断非法写入），但“本地编辑未回写”不影响运行。

### 2.1 规范字段模型与裁决规则（本次修订新增，替代原“ORM 为权威”的表述）

**唯一业务真相源 = 规范字段模型（canonical field model）**，落点已确认为 `engine/schema_registry.py`（Q6-A，纯声明式、无第三方依赖），逐表逐字段声明：字段名、显示名、类型、单位、枚举、默认值策略、必填、主键/唯一、外键引用目标、可编辑性、格式/范围约束、稳定错误码。

**职责边界（澄清，避免“模型与校验器各有一套规则”的歧义）：**

- **规范字段模型 = 规则的唯一定义来源**。所有必填、枚举、单位、范围、主键/唯一、外键、跨表业务规则、严重级别归属，只在这里定义一次。
- **统一校验服务 = 规则的执行者**。它只读取规范字段模型并执行，不得自行维护第二份规则定义（不得在 `_coerce_table_rows`、`audit_case_bundle`、`validate_canonical_dataset` 或任何 Pydantic 校验器里另写一套必填/枚举/范围常量）。校验器中如需规则，必须引用 registry。
- 若执行层发现规则缺失或不可执行，**只能提出登记请求**（补进规范字段模型并走裁决流程），不得就地硬编码。

**其余结构一律降级为持久化或交换映射，不得另立运行时业务规则：**

| 结构 | 允许职责 | 禁止 |
|---|---|---|
| `engine/storage/models.py`（ORM） | 持久化映射（表名/列名/存储类型） | 不得新增必填/枚举/范围等业务规则 |
| `engine/contracts.py`、`engine/sop/contracts.py`、`engine/des/contracts.py`（Pydantic） | 导入/运行时的结构化校验载体，规则须由规范字段模型派生或引用 | 不得与规范字段模型各自独立定义同名业务规则；不得在 validator 内硬编码第二份必填/枚举/范围常量 |
| `engine/scenario_loader.py`（CaseBundle/列常量） | CSV/YAML 读取与列映射 | 不得定义业务约束 |
| `engine/excel_onboarding.py`（工作簿结构） | Excel 交换格式与列映射、中文注释 | 不得成为内部唯一真相源，不得定义独立必填口径 |
| `engine/exporters/*`（ALX 输出） | ALX 私有结构转换 | 不得回写为业务规则 |

**冲突裁决规则（按此顺序，冲突未裁决前不得实现）：**

1. **字段定义冲突**（同一业务字段在两处定义不同名/类型/单位）→ 以规范字段模型为准；其余登记为映射项，写入《字段映射表》。
2. **校验逻辑冲突**（必填/枚举/范围/跨表规则不一致）→ 业务规则只允许**定义**在规范字段模型中，统一校验服务只负责**执行**；映射层只做格式转换与命名映射。
3. **映射无法覆盖**（如 ALX 私有结构、遗留 CSV 列）→ 只能在适配器内做显式转换并在《字段映射表》记录来源与限制，不得反向固化为业务规则。
4. **规范字段模型与 `docs/data-dictionary.md` 冲突**→ 以 `data-dictionary.md` 的业务语义为准，修正规范字段模型；`data-dictionary.md` 是语义来源，规范字段模型是可执行载体，二者必须一致，不一致时以字典为准并登记差异。
5. 任何裁决结果需在 P3.1 交付物中列出《字段映射表》与《冲突清单》，由用户确认后方可继续。

### 2.2 校验严重级别与阻断语义（本次修订新增）

统一定义三级，任何级别都不得被“强制运行”绕过：

| 级别 | 覆盖问题 | 阻断保存（写库） | 阻断确认（生成确认版本） | 阻断运行 |
|---|---|---|---|---|
| `ERROR` | 类型/必填/枚举/单位/格式非法、主键重复、外键缺失、跨表业务规则违反、坐标与时间越界、跨层守恒不成立 | **是** | **是** | **是** |
| `WARNING` | 不违反契约但影响结果解释：采用默认值、精度截断、非关键字段为空、可能的口径歧义 | 否 | 否（须展示并记入确认记录） | 否（运行前展示并记入运行记录） |
| `INFO` | 仅提示（如已自动识别表头、已跳过空行） | 否 | 否 | 否 |

规则：

- 只要存在任一 `ERROR`，保存、确认、运行**全部阻断**；不允许部分写入。
- `WARNING` 不阻断，但必须在保存/确认/运行前展示并留痕，且不得提供“忽略后当作通过”的语义。
- 稳定错误码格式建议 `P3-<层>-<类别>-<序号>`（层：解析/字段/主键/外键/跨表/单位/跨层；类别：缺失/非法/重复/越界/冲突）。
- 每个错误必须携带 `{table, row_id, field, severity, code, message, hint}`；`row_id` 用业务主键而非行号，避免排序/筛选后错行。

### 2.3 导入冲突交互（首期口径）

**首期只拒绝**：主键/唯一键冲突一律**整批拒绝**，预览中列出冲突行、冲突字段与既有值，用户修改后重新提交；**不提供覆盖/跳过/合并选项**，避免首期出现隐式覆盖与引用不一致。

覆盖/跳过/合并列为后续可选能力，需在首期稳定后单独评估并由产品确认，不在首期实现。

---

## 3. 首期范围与实施切片

### 3.0 首期范围表（**已确认 2026-12-20：Q1-A + Q2-A**）

| 实体 / 能力 | 首期是否纳入 | 依赖 | 备注 |
|---|---|---|---|
| 站点 `sites` | **纳入（已批准）** | 规范字段模型 | Q1-A 六类之一 |
| 产品 `products` | **纳入（已批准）** | 规范字段模型 | Q1-A 六类之一 |
| 客户订单 `demand_orders` | **纳入（已批准）** | 规范字段模型 | Q1-A 六类之一 |
| 运输车道 `transport_lanes` | **纳入（已批准）** | 规范字段模型 | Q1-A 六类之一 |
| 库存策略 `inventory_policies` | **纳入（已批准）** | 规范字段模型 | Q1-A 六类之一 |
| 情景参数（ScenarioOverlay：需求乘子/库存乘子/换型乘子/事件/CO₂） | **纳入（已批准）** | 规范字段模型 | Q1-A 六类之一 |
| BOM `bom` | **不纳入首期**（第二批） | 规范字段模型 | 制造侧；Q1-A 未选 |
| 供应商/供货关系 `supplier_catalog`、`supply_edges` | **不纳入首期**（第二批） | 规范字段模型 | 同上 |
| 产线与换型 `production_lines`、`changeover_matrix`、`manufacturing_edges` | **不纳入首期**（第二批） | 规范字段模型 | 同上 |
| 车队 `fleets`、寻源规则 `sourcing_rules`、费用 `facility_expenses`、风险事件 `events` | **不纳入首期**（第二批） | 规范字段模型 | 低频表 |
| S&OP 4 张增量表 | **不纳入首期**（Q2-A，第二批） | 需先新增 4 张 ORM 表 + 绑定 + Excel sheet | 首期不接入表格/Excel；求解侧现有 CSV/YAML 路径不变 |
| AI 草稿 | **不实现** | P3.1–P3.3 稳定后单独评估 | 本轮只交付接口边界 |
| 确认版本 / 运行门禁 | **纳入（硬性）** | 规范字段模型 + 统一校验 | 规格 §9 验收硬条件 |

**P3.1 覆盖范围与 Q1 决策联动（澄清）**：P3.1 的规范字段模型**首期只覆盖上表“纳入（已批准）”的六类实体与情景参数**；未纳入首期的实体**只登记映射或列为后续**，不要求一次性建完整个平台 schema。测试的完整性检查同样只针对已批准范围（见 §5.1）。

依赖顺序：规范字段模型（仅已批准范围）→ 统一校验服务（`ValidationReport`）→ 表格/Excel 接入 → 确认版本与运行门禁 → （可选）AI 草稿。

### 3.1 P3.0 · 现状审计与契约决策 —— **已完成（决策已定稿）**
- 已完成：现状调用链与文件清单（§1）、规格差距表（§2）。
- 已定稿：首期范围（Q1-A / Q2-A，见 §3.0）、规范字段模型落点（Q6-A：`engine/schema_registry.py`）、迁移策略（Q8-A：零破坏，见 §4.2）。《字段映射表》《冲突清单》作为 P3.1 交付物，仍需在实现中产出并经确认。

### 3.2 P3.1 · 规范字段模型 + 统一校验服务（首期第一个实现切片）
- 触及（**实现现状**）：`engine/schema_registry.py`（新建，Q6-A）、`engine/validation_service.py`（新建，统一校验服务）、`engine/storage/repository.py`（`get_scenario_table_schema`、`_coerce_table_rows_with_report`、`audit_case_bundle_report`、`update_scenario_table_in_db`）、`engine/storage/__init__.py`（导出 `audit_case_bundle_report`）、`engine/excel_onboarding.py`（结构化 sheet/跨表报告与行号映射）、`engine/contracts.py`、`engine/scenario_loader.py`（情景参数契约改为 registry 派生）、`web/api/routers/projects.py`、`web/ui/src/api/types.ts`、`web/ui/src/api/client.ts`（`ApiError` 保留结构化 `detail`）、`web/ui/src/pages/DataStudioPage.tsx`、`tests/test_p31_input_validation.py`（新建）。
- 内容：① 规范字段模型（**仅已批准范围**）与《字段映射表》《冲突清单》；② 统一 `ValidationReport`（稳定错误码 + `{table,row_id,field,severity,code,message,hint}`，外加 0 基 `row_index`）；③ 按 §2.2 实现阻断语义；④ 前端据此渲染下拉选择与单元格定位；⑤ 校验器改为**只执行** registry 规则，不保留第二份规则定义。
- 不改写现有 CSV/YAML/Excel 数据；未纳入首期的实体不新增字段模型条目（仅登记映射/后续）。
- **实现状态**：P3.1 已实现（工作树未提交），交付说明见 `docs/p3-1-delivery.md`；本切片**未新增任何表/列**（Q8-A 零破坏），schema 版本标记与确认版本/审计表随 P3.3 落地。

### 3.3 P3.2 · 表格化主数据补齐（按已批准范围）

按[统一输入体验规格](input-experience-spec.md) §5 的交互 Q1–Q17 展开，编号独立于本交接包的范围决策。保留 §3.0 六类边界，情景向导及运行门禁见 §3.4；不引入 S&OP 四表、制造侧表或其余四类策略配置。

- **编辑与数据**：复核 `DataStudioPage.tsx`、表格 API、`engine/storage/repository.py`、`engine/excel_onboarding.py` 和规范字段模型。保留引用选择、单元格定位及冲突预览（§2.3 整批拒绝）。先说明跨表草稿如何隔离、恢复、校验及原子提交，涉及新表时执行 §4。
- **交互验收**：新增站点并就地关联产品，切换表格、对象、矩阵和地图后编辑仍在；制造无效引用后提交，验证各表均未写入，修正后一次提交并重载。另测复制取消、多车道展开和地图移动后的路径失效与撤销。
- **库存验收**：遵循[库存策略配置规格](p3-inventory-policy-spec.md) §3–4。交付前列出字段差异、工作台与 DES 生效路径、导出器映射、兼容方案和未决项；按 INV-01 至 INV-06 提供可复现证据。支持表格编辑不等于已支持混合策略执行或 ALX 等价导出。

### 3.4 P3.3 · 情景向导与运行门禁（硬阻断）
- 触及：`web/api/routers/{runs,des,sop,routing}.py`、`engine/storage/repository.py`、`DataStudioPage.tsx`、`RunBasketDrawer.tsx`。
- 内容：① 运行前门禁为**硬阻断**：存在任一 `ERROR`、或数据版本未确认、或存在本地未回写编辑时，运行入口一律拒绝启动，**不提供任何“仍要运行/强制运行”选项**；② 确认版本标记与运行记录引用输入版本；③ 情景参数向导统一入口。
- 明确排除：不得实现任何可绕过 `ERROR` 或未确认状态的开关；`WARNING` 只能展示与留痕，不得作为放行依据。

### 3.5 P3.4 · AI 草稿 —— 本轮不实现
- 只交付接口边界：AI 草稿=待审数据包，必须过 P3.1 统一校验，不可直接运行/写库；签收界面与写库路径留待后续。

---

## 4. 数据兼容 / 迁移与回滚方案

**总体判断**：本轮是**增量式改造**，不重写、不删除任何现有数据。主要风险来自规范字段模型收敛时的映射错误、迁移工具缺位导致的旧库无法升级，以及未提交工作树带来的基线漂移。

### 4.1 数据兼容矩阵

| 数据对象 | 现状读写路径 | 本轮影响 |
|---|---|---|
| 16 张场景表（工程库） | `project.sqlite` + 可选 CSV 回写 | 仅新增字段元数据与结构化错误，不改数据 |
| 4 张 S&OP 增量表 | CSV/YAML 加载、求解 | **首期不接入表格/Excel（Q2-A）**；求解侧现有路径不变 |
| 8 张 canonical CSV | `data/canonical` / `cases/*/base` | 不动 |
| 14-sheet 主数据工作簿 | 模板/导入/导出 | 扩展 sheet，不删旧 sheet |
| ALX 74-sheet 输出 | `engine/exporters/alx_excel.py` | 不动（输出侧，非输入主路径） |
| `output/project.sqlite` | 生成物 | 见 §4.2 |

### 4.2 工程库迁移（**已确认 Q8-A：零破坏路线**）

**关键约束**：`Base.metadata.create_all` **只会创建不存在的表，不会为已存在的表新增列**。

**已确认方案（Q8-A）**：首期所有新增需求（确认版本、审计、字段元数据）**只新增表，不修改任何现有表的列**。

- 建表方式：沿用 `init_project_db` 的 `Base.metadata.create_all`（`engine/storage/repository.py:250`）创建新表；**必须显式列出实际 DDL 范围**（表名、列、主键、外键、索引）并在交付物中记录。
- 版本策略：新增 schema 版本标识（`PRAGMA user_version` 或 `schema_meta` 表）；启动时校验版本，**不匹配则拒绝启动并提示升级命令**，不得静默改库。
- 升级前自动备份 `project.sqlite` 为带时间戳副本；升级失败用备份恢复，或从 `cases/` 通过 `sync_case_to_db` / `import_case_dir_to_db` 重建。
- **首期不引入 Alembic**。若后续确实需要向现有表加列，再单独评估迁移工具（环境已装 alembic 1.18.4 / SQLAlchemy 2.0.48，但 `pyproject.toml` 未声明这两个依赖——补齐依赖声明作为独立小任务，不阻塞 P3.1）。
- 事实依据：S&OP 4 表若后续纳入也属新增表；现有 `scenario_table_edits` 已是独立的表级编辑标记表，确认版本/审计可扩展新表而非改主表。

**验证要求（必须在旧库副本上执行并记录命令与结果）**：

1. 复制一份现有 `project.sqlite` 作为旧库样本（保留原始文件不动）。
2. 在副本上执行升级 → 校验表结构与既有数据行数/关键值不变。
3. 在副本上执行回滚（降级到旧版本）→ 校验可回到升级前结构且数据一致。
4. 在副本上执行“删库 → 从 `cases/` 重建” → 校验重建结果与升级后结果一致。
5. 三向验证全部通过后，才允许对用户实际工程库执行升级。

### 4.3 回滚
- 以 **git 逐切片提交**为边界，单切片回滚即 `git revert <slice-commit>`（不改历史）。
- CSV 只在用户勾选“同时回写案例 CSV”时才写；默认只写工程库，CSV 源文件保持不动。
- 规范字段模型收敛若导致映射错误：回退对应提交即可，数据无损（首期为零破坏 DDL，见 §4.2）。

### 4.4 实施前基线检查（本次修订：不再固化易过期数字）

**要求**：每个切片动代码前，必须**重新检查并确认基线**，不得依赖本文档中的任何历史工作树统计：

1. `git status --short`、`git diff --stat`、`git log --oneline -5` 确认当前分支、未提交改动与最近提交。
2. 明确区分“已提交基线能力”与“未提交变更”，测试基线以已提交状态为准。
3. 若存在大量未提交改动，先固定基线提交（或明确记录差异），否则回滚边界与测试基线均不确定。

当前工作树的历史快照见文末**附录 A（带日期的审计快照，仅供追溯，不作为实施依据）**。

---

## 5. 测试计划

### 5.1 离线单元 / 契约（默认必跑）
- 复用：`pytest tests/test_contracts.py tests/test_excel_onboarding.py tests/test_project_templates.py tests/test_m41_api.py tests/test_blackbox_invariants.py tests/test_engine_decoupling.py`
- 新增（**完整性检查范围仅限 §3.0 已批准的六类实体与情景参数**；未纳入首期的实体只做映射登记一致性检查，不要求字段模型完整）：
  - 规范字段模型完整性（已批准范围内）：每表每字段都有显示名/类型/单位/枚举/必填/主外键/可编辑性；与 `data-dictionary.md` 一致性检查。
  - 规则单一来源：断言校验器不维护第二份规则定义（同一规则在 registry 之外的定义应被检测为违规）。
  - 《字段映射表》双向可逆：同一逻辑数据经表格录入与 Excel 导入后规范化结果一致。
  - `ValidationReport`：稳定错误码、`{table,row_id,field,severity,code,message,hint}` 完整性。
  - 阻断语义（§2.2）：任一 `ERROR` 存在时保存/确认/运行全部阻断；`WARNING` 不阻断但必须留痕。
  - 运行门禁：未确认版本、存在未回写编辑、存在 `ERROR` 三种情况均拒绝运行；**断言不存在任何强制运行路径**。
  - 冲突行为（§2.3）：主键冲突整批拒绝，无部分写入。

### 5.2 UI / 前端（每切片）
- `web/ui` 下 `npm run build` 必须 0 error。
- 可复现浏览器步骤：建库 → 表编辑（增删/撤销/重做/Excel 粘贴）→ 保存前体检 → 保存入库 → 校验错误单元格定位 → 冲突整批拒绝提示 → 确认版本 → 运行门禁阻断提示（无强制运行入口）。
- 证据：截图/录屏 + API 响应体（保存/体检/门禁）。

### 5.3 迁移验证（若涉及 DDL）
- 按 §4.2 在旧库副本上执行升级/回滚/重建三向验证，记录命令、输出与数据一致性结论。

### 5.4 ALX live 联调（显式 opt-in，隔离 marker）
- 仅在用户提供授权 anyLogistix 实例时执行；不通过商业许可环境，相关验收标 **BLOCKED**，不伪报通过。
- 覆盖：主数据 → ALX NO/GFA 导出 → 运行 → 结果回传的对账链路。

---

## 6. 未决问题清单

| # | 问题 | 决策 / 默认值 | 状态 |
|---|---|---|---|
| Q1 | 首期实体范围 | **Q1-A：六类**（站点/产品/客户订单/运输车道/库存策略/情景参数）；制造侧与低频表列第二批 | **已确认 2026-12-20** |
| Q2 | S&OP 4 张增量表是否纳入首期 | **Q2-A：不纳入首期**（第二批；需先新增 ORM 表与 Excel sheet） | **已确认 2026-12-20** |
| Q3 | 主键冲突交互 | **首期只拒绝**（整批拒绝，无覆盖/跳过/合并） | 默认已定，可推翻 |
| Q4 | 运行门禁口径 | **硬阻断**：存在 `ERROR`、未确认版本或未回写编辑一律拒绝运行，**不提供任何强制运行选项** | 已按评审定稿 |
| Q5 | 字段权威 | **规范字段模型为唯一业务真相源**；ORM/Pydantic/CaseBundle/Excel 均为映射，不得另立业务规则（§2.1） | 已按评审定稿 |
| Q6 | 规范字段模型的代码落点 | **Q6-A：新增 `engine/schema_registry.py`**（纯声明式、无第三方依赖） | **已确认 2026-12-20** |
| Q7 | AI 草稿是否首期实现 | **否**，仅交接口边界 | 默认已定 |
| Q8 | 迁移工具与版本策略 | **Q8-A：零破坏**（只新增表 + schema 版本标记 + 启动校验；首期不引入 Alembic；补依赖声明为独立小任务） | **已确认 2026-12-20** |
| Q9 | 身份/审计边界 | 首期单用户，留 `edited_by/edited_at` 字段；不伪造身份审计 | 默认已定 |

---

## 7. 后续实现交付约定

逐切片提交：变更清单（文件 + 函数 + 行为）、测试命令与实测结果、UI 验证证据（截图/录屏）、迁移/回滚证据（适用时）、已知限制。验收按 `input-experience-spec.md` §9 与 `implementation-plan.md` 的 P3 条件逐项核对，未验证项一律标 `BLOCKED`/`未验证`，不标 PASS。

---

## 附录 A · 审计快照（2026-12-20，仅供追溯，不作为实施依据）

以下信息会随工作树变化而失效，**实施前必须按 §4.4 重新检查**：

- 审计时点：`2026-12-20`，分支 `codex/continued-development`。
- 当时未提交改动约 126 项，含 `cases/sandbox_24w → cases/examples/sandbox_24w` 搬迁、删除 `CLAUDE.md` 与 `software/`、`engine/` 与 `web/` 多处修改、`.gitignore` 改动。
- 该快照不构成实施基线，也不作为回滚依据；如需引用，请以重新执行的 `git status` / `git diff` 结果为准。
