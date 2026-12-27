# Review Findings Implementation Plan

基于 `docs/review-findings-handoff.md`。执行约束：遵守 `GEMINI.md` 与项目技能；保留当前工作树中的既有变更；每阶段记录证据、命令和未决事项；不修改只读参考资料和原始数据。

## 阶段与验收



| 阶段   | 范围与交付                                                 | 验收条件                                                                                                   | 状态                                                                                                    |
| ---- | ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------ | ----------------------------------------------------------------------------------------------------- |
| P0.1 | 修正 ALX OTIF 字段选择；补充订单级字段优先级回归测试；核验 T1–T4 业务验收与自动门禁的差异 | 产品级 `mean` 不参与订单 OTIF；测试覆盖缺字段与字段冲突；严格同定义仍需逐订单履约数据佐证                                                    | 部分完成                                                                                                  |
| P0.2 | 修复 T8 风险评估完整性：复制数 / 输入配置校验、TTR 缺失和截尾语义、关键比较缺项不得 PASS  | T8a/T8b 的门禁和报告逐项展示 n、定义、TTR；不完整返回 `INCOMPLETE`；边界测试覆盖                                                  | 完成（当前 P0.2 用例）                                                                                        |
| P1   | 建立 KPI 口径清单 / 注册表并逐项核对成本、库存、运输、服务水平与风险统计              | 每项有分子分母、时间窗、单位、来源、缺失策略及针对性测试；未对齐项不得自动比较                                                                | 待开始                                                                                                   |
| P2.1 | 厂际干线与末端配送接入真实道路距离 / 时间，以自托管 GraphHopper 为首选           | provider/profile/map snapshot 可追溯；坐标校验、缓存、超时、不可达处理；生产模式路由失败 fail-closed；两类求解均使用真实路网                    | 完成（已验证沪苏覆盖范围；扩大地域前不得用于全国生产）                                                                           |
| P2.2 | 治理能力按规则控制面、证据分析层、只读解释层分层演进                            | 确定性规则仍为审批 / 合规权威；归因带证据和不确定性；LLM 不改数、不自动审批；先有可评测事故集                                                     | 完成（确定性只读分析与合成事故集；真实事故评测扩展待业务标注）                                                                       |
| P3   | 建立统一输入 schema 驱动的建模体验：表格化维护为主、Excel 导入导出兼容、AI 仅生成待审草稿 | 多入口映射到同一 canonical schema 和同一校验器；错误定位到表 / 行 / 字段；未经确认且未通过校验的数据不能运行（**硬阻断，不提供任何强制运行选项**）；AI 不可绕过校验或直接运行 | **范围已确认**（2026-12-20：Q1-A 六类实体、Q2-A S\&OP 不纳入首期、Q6-A `engine/schema_registry.py`、Q8-A 零破坏迁移）；**P3.1 独立验收主体通过，P3.1.1 两项返修已完成并局部回归（2026-12-21），待复核** |

### P3 交接与执行约定



* **主规格**：`docs/input-experience-spec.md`。本阶段以该规格作为开发和验收依据；如实现中发现其与现有代码 / 已确认业务契约冲突，开发 Agent 先提交差异与建议，不静默改变产品边界。

* **开发 Agent 必读文件**：`GEMINI.md`、本文件、`docs/input-experience-spec.md`、`docs/data-dictionary.md`、`docs/engine-design.md`、`docs/solution-design.md`、`docs/roadmap.md`。涉及 18 个月 S\&OP 入口时再读 `docs/sop-18m-design.md`。

* **首轮交接**：先交现状调用链和文件清单、规格差距表、分片计划、数据兼容 / 迁移及回滚方案、测试计划与未决问题；确认范围后再实现。具体字段见专项规格第 8 节。

* **交接清单**：首轮必交 —— 现状调用链与涉及文件、规格差距表、实施切片、数据兼容 / 迁移与回滚方案、测试计划、未决问题；实现后逐切片交变更清单、测试命令与实测结果、UI 验证证据、已知限制。

* **实现交付**：逐切片列变更文件、API/schema 兼容性、真实执行的测试命令与结果、UI 可复现步骤 / 截图（适用时）、已知限制和未完成项。ALX live 测试须隔离且不得作为默认离线测试依赖。

* **复核责任**：开发 Agent 提交实现及证据后，由我按专项规格第 9 节逐项独立复核，包括代码 / 契约走查、测试结果、UI 主流程和旧案例 / Excel 兼容性；未验证或被阻塞的验收项不得记 PASS，P3 未全部满足前不标记完成。

* **默认产品决策**：首期优先完成站点、产品、订单、运输车道、库存策略和场景参数的表格化维护；Excel 保留；AI 接入不是 P3 首期前置条件，只允许待审草稿且必须经过同一确定性校验。冲突行默认预览后拒绝隐式覆盖。需变更这些默认值时由产品方明确确认。

* **运行门禁（2026-12-20 依评审定稿，2026-12-24 依 Phase 1 复核修订口径，硬性）**：存在任一 `ERROR`、CSV 回写待同步（`csv_sync_pending`）、输入版本未确认、或确认后数据已修改（`DATA_CHANGED`）时，运行入口一律拒绝启动，**不提供任何 “仍要运行 / 强制运行” 选项**；`WARNING` 只能展示与留痕，不得作为放行依据。**本地未回写编辑（仅库内修改、尚未回写 CSV）不阻断运行**（2026-12-24 产品方拍板维持现状）。判定优先级为 `VALIDATION_ERROR` 422 > `CSV_SYNC_PENDING` 409 > `NOT_CONFIRMED` 409 > `DATA_CHANGED` 409 > `OK` 200。实现中若出现可绕过 `ERROR` 或未确认状态的开关，视为验收失败。

* **数据契约权威（2026-12-20 依评审定稿，落点已确认 Q6-A）**：以**规范字段模型**为唯一业务真相源，落点 `engine/schema_registry.py`；ORM、Pydantic、CaseBundle、Excel 工作簿一律降级为持久化 / 交换映射，**不得另立运行时业务规则**。**职责边界**：字段模型是规则的唯一定义来源，统一校验服务只**执行**这些规则，不得维护第二份规则定义；执行层发现规则缺失只能提出登记请求，不得就地硬编码。字段定义、校验逻辑、映射冲突按 `docs/p3-input-experience-handoff.md` §2.1 的裁决规则处理，冲突未裁决前不得实现。

* **校验严重级别与冲突交互（2026-12-20 依评审定稿）**：`ERROR` 阻断保存 / 确认 / 运行；`WARNING` 不阻断但必须展示留痕；`INFO` 仅提示。首期主键 / 唯一键冲突**整批拒绝**，不提供覆盖 / 跳过 / 合并。详见 handoff §2.2、§2.3。

* **首期范围（2026-12-20 确认，Q1-A + Q2-A）**：首期只覆盖**站点、产品、客户订单、运输车道、库存策略、情景参数**六类；制造侧（bom、supply\_edges、production\_lines、changeover\_matrix、manufacturing\_edges）、低频表（fleets、sourcing\_rules、facility\_expenses、events）与 **S\&OP 4 张增量表均不纳入首期**（第二批）。**P3.1 的字段模型与测试完整性检查同样只覆盖已批准范围**，未纳入实体只登记映射或列为后续，不要求一次建完整个平台 schema。

* **迁移策略（2026-12-20 确认，Q8-A）**：零破坏 —— 新增需求只新增表、不改现有表列；沿用 `create_all` 建新表并显式列出 DDL 范围；新增 schema 版本标记（`PRAGMA user_version` 或 `schema_meta`），启动时版本不匹配拒绝启动；首期不引入 Alembic；须在旧库副本完成升级 / 回滚 / 重建三向验证。`pyproject.toml` 未声明 `sqlalchemy`/`alembic`，补依赖声明作为独立小任务。

### P3 路线（实施切片，范围已确认）



| 切片   | 内容                                                                                                                                      | 状态      |
| ---- | --------------------------------------------------------------------------------------------------------------------------------------- | ------- |
| P3.0 | 现状审计与契约决策：调用链、文件清单、差距表、范围与落点与迁移决策均已定稿                                                                                                   | **已完成** |
| P3.1 | 规范字段模型（`engine/schema_registry.py`，**仅已批准六类 + 情景参数**）+ 统一校验服务（`ValidationReport`：稳定错误码 + 表 / 行 / 字段 /severity）+ 阻断语义；校验器只执行 registry 规则 | **已实现、独立验收主体通过**（2026-12-21）；**P3.1.1 两项返修已完成、待复核**（见 `docs/p3-1-1-review-fixes.md`） |
| P3.2 | 数据工坊：表格与对象联动、跨表草稿与原子提交、矩阵与地图编辑、库存策略配置与执行验证（情景向导归 P3.3） | 交互 Q1–Q17 已确认，待实现与验收 |
| P3.3 | 情景向导与运行门禁：**硬阻断**，无强制运行选项                                                                                                               | **运行门禁已实现、待独立复核**（2026-12-24，NO-First Phase 1）；情景向导未纳入本轮     |
| P3.4 | AI 草稿：只交接口边界，本轮不实现                                                                                                                      | 延期      |

> 现状调用链与涉及文件、规格差距表、首期范围表、数据兼容 / 迁移与回滚方案、测试计划、未决问题 Q1–Q9 的完整交接包见 
>
> `docs/p3-input-experience-handoff.md`
>
> 。P3.1 已实现并交付（`docs/p3-1-delivery.md`），独立验收主体通过；**P3.1.1 两项返修已完成并局部回归（`docs/p3-1-1-review-fixes.md`），待复核**；复核通过后关闭 P3.1、进入 P3.2。每个切片动代码前仍须按 handoff §4.4 重新检查基线。

### P3.2 开发与验收安排

设计基线：[统一输入体验规格](input-experience-spec.md) §5、[ALX 工作簿表与字段盘点](p3-alx-field-inventory.md)、[P3 输入体验信息架构建议](p3-input-information-architecture.md)、[库存策略配置规格](p3-inventory-policy-spec.md) 和 [交接包](p3-input-experience-handoff.md) §3.3。ALX 全量盘点是分类和映射参考，不扩大已批准的六类首期范围；开发前须单独解决 Demand 需求生成规则与 demand_orders 订单事件的产品语义和映射。以下为建议拆分，不代表已交付；P3.1.1 复核门槛不变。

1. **编辑基础**：统一草稿、校验、跨表原子提交及回滚；验证错误行保留、主键冲突整批拒绝和确认版本隔离。
2. **联动操作**：表格、对象详情、就地创建、选择性复制、矩阵和 GIS 共用草稿；验证双向同步、撤销及路由不可用状态。
3. **库存策略**：策略库与三级继承、动态面板及单次试算；在 DES 中验证同一次运行混用多种策略和独立 Q，按 ALX 3.4.3 逐策略核对 Excel 映射与结果。界面、引擎、迁移和 ALX 对照分开验收。
4. **字段驱动的信息架构与原型**：ALX 工作表/字段盘点和业务分类见 `docs/p3-alx-field-inventory.md`、`docs/p3-input-information-architecture.md`；离线可交互原型 v2 为 `web/ui/p3-prototype/Anylo-P3-v2.html`，源文件为 `studio-v2.jsx` / `studio-v2.css`。已验证静态构建成功，因本机浏览器进程启动失败（`CreateProcessWithLogonW failed: 3`）尚未完成浏览器交互与响应式验收。该原型是设计讨论材料，不是生产实现或 P3.2 完成证明。

**Slice A + B 执行基线（2026-12-22）**：按 [P3.2 数据工坊重构规格 v2](p3-2-data-studio-redesign-spec.md) 在分支 `feat/p3-2-data-studio-ab`（基于 `main@3675fd6`）实现 Slice A（导航壳层 + 6 组业务对象树 + 只读汇总接口）与 Slice B（增强主网格、外键搜索下拉、条件抽屉、校验跳转与双写重试），全程零 DDL；验收证据见 `docs/evidence/p32/README.md`。Slice C（库存策略继承、专有矩阵/地图、`production_shift_tiers` Q8-A 入库）与 Slice D（情景向导与双层运行门禁）在 A+B 验收通过后启动。

## 证据记录

### P3 字段驱动输入体验重审（2026-12-21）

* **Excel 证据盘点**：只读解析 10 份 ALX 模板与 15 份 ALX 案例输入，共整理 91 种工作表与字段并集。工作表分类按业务任务组织；字段映射及证据限制见 `docs/p3-alx-field-inventory.md`。
* **产品设计结论**：ALX Demand 是带发生时机、周期、分布及适用期间等字段的需求规则；Anylo demand_orders 是带创建/承诺时间的订单事件。两者不可视为等价数据。原型 v2 将两类入口分开，未连接引擎；是否将需求规则加入首期规范实体仍受已确认的六类范围约束，需要单独决定后更新规格。
* **原型与验收状态**：新增字段驱动信息架构和离线原型 v2，静态构建成功。浏览器验证受本机进程启动故障阻塞，不记录为 PASS。未修改产品运行时代码，未提交或 push。

### P3 首轮交接（2026-12-20）



* **只读审计完成**：未修改任何产品运行时代码与数据。产出 `docs/p3-input-experience-handoff.md`（现状调用链与文件清单、规格差距表、首期范围表、切片 P3.0–P3.4、数据兼容 / 迁移与回滚、测试计划、未决问题 Q1–Q9）。

* **核心结论**：P3 骨架已大量存在（16 表在线编辑器、14-sheet 主数据 Excel 导入导出、`audit_case_bundle`/`_coerce_table_rows` 校验、ETL 体检均已实现）。真正缺口集中在四件事：缺少单一规范字段模型（四处各自持有字段定义与业务规则）、S\&OP 4 张增量表未接入表格 / Excel、运行门禁缺失（`runs/des/sop/routing` 只 `load_bundle_from_db` 不校验已确认 / 未回写）、AI 草稿契约完全未实现。

* **依评审修订（2026-12-20）**：① 删除原 “仍要运行” 逃生舱，改为硬阻断；② 废止 “ORM 为编辑 / 运行权威” 的表述，确立规范字段模型为唯一业务真相源并给出冲突裁决规则；③ 阶段状态与首期范围改为显式范围表；④ 补齐迁移策略（`create_all` 不会为已有表加列，须显式 DDL 范围 + 迁移工具 / 版本策略 + 旧库副本升级 / 回滚 / 重建三向验证）；⑤ 固化严重级别阻断语义与 “首期冲突只拒绝”；⑥ 工作树统计移入带日期审计快照，实施前必须重新检查基线。

* **范围与口径确认（2026-12-20）**：Q1-A 六类实体、Q2-A S\&OP 不纳入首期、Q6-A 落点 `engine/schema_registry.py`、Q8-A 零破坏迁移；并补充两处职责澄清（字段模型 = 规则唯一定义来源、校验器只执行不另存规则；P3.1 覆盖范围与 Q1 决策联动、测试完整性检查仅限已批准范围）。

* **下一步**：复核 P3.1.1 两项返修（对照 `docs/p3-1-1-review-fixes.md` 与 `docs/evidence/p31/pytest-p311-*.log`），通过后正式关闭 P3.1、进入 P3.2。

### P3.1 规则修订与基线（2026-12-21）

* **规则调整**：`sites.timezone` 接入 IANA 校验（规范字段模型声明 `validator="iana_timezone"`，统一校验服务执行，稳定错误码 `E_TIMEZONE`，`ERROR`）；FTL 零载重条件规则由 `WARNING` 升级为 `ERROR`（阻断保存 / 确认 / 运行）。规则声明与执行器的一致性在导入期校验；新增依赖 `tzdata`（`pyproject.toml`）。

* **一次性数据体检**：`scripts/p31_data_health_scan.py`（只读，规则口径取自规范字段模型）扫描 10 个案例包与工程库 3 个场景，**0 行违规**，因此无需数据修复；报告 `docs/evidence/p31/data-health-2026-12-21.json`。

* **回写保护（评审 P1 · `demand_wave`）**：按用户确认的方案 A，`engine/storage/repository.py` 在回写 `base/*.csv` 时按主键保留规范字段模型未登记的列（如 `demand_wave`），新增行留空；无法安全对齐（缺主键且行数不一致，或主键重复）时显式阻止回写（API 400），不静默删列。无 DDL、无迁移（符合 Q8-A）；回归测试 2 项。

* **提交基线**：`14fa3e1`（2026-12-20 22:06，`chore: establish working-tree baseline`）为 P3.1 基线；2026-12-21 规则修订、回写保护、体检脚本与证据已随本轮提交纳入仓库（提交主题 `feat(p3.1): tighten product/timezone/FTL rules, preserve unregistered CSV columns`，哈希以 `git log` 为准）。

* **评审发现处理**：① 阶段状态统一为“已实现、待独立验收”（本文与交付说明，含 P3 行与 P3.1 切片行）；② `demand_wave` 已按方案 A 落地（见上）；③ 删除过时的外键候选数量证据，改用最终代码重采（`docs/evidence/p31/ui-evidence-run3.json`）；④ 全量回归结论改为“本次复跑观察到的结果”，并保存复跑日志。

* **UI 证据重采**：第三轮 `ui-evidence-run3.json` 9/9 PASS（FTL 零载重 ERROR 阻断、`timezone` IANA 报错定位、候选数量按现实现 ≤500）。

* **最终全量回归（2026-12-21，最终工作树，真实 GraphHopper）**：收集 **136** 项，**134 通过、2 失败**；`tests/test_routing_and_gfa.py` 5 项**全部通过**（含此前因环境阻塞未完成的 `test_routing_and_gfa_api_endpoints`，耗时约 2870s）。2 项失败为 `test_m51_simio_adapter.py::test_simio_live_mcp_readonly_safety_gate`（本机 Simio MCP `localhost:51310` 无监听）与 `test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines`（`service_level_summary["otif"]` 触发 `KeyError`），**不**标记为"基线既有失败"（改动前基线日志未保存）；两项后续处置见下方两条。详见 `docs/p3-1-delivery.md` §5.5.1 与 `docs/evidence/p31/pytest-full-2026-12-21.log`。

* **MCP 启动后的局部补跑（2026-12-21）**：用户启动 Simio MCP 后单独补跑 `tests/test_m51_simio_adapter.py`，**6 passed in 5.92s**（安全门禁项 `1 passed in 2.70s`），该项失败已消除。证据 `docs/evidence/p31/pytest-simio-mcp-open-2026-12-21.log`，口径见 `docs/p3-1-delivery.md` §5.5.1.1。

* **OTIF 断言修复（2026-12-21，方案 A）**：`test_pure_distribution_pipelines.py::test_pure_distribution_network_all_pipelines` 的 `KeyError: 'otif'` 经排查为**测试断言键名错误**（`/api/des/run` 的 `service_level_summary` 订单级 OTIF 键为 `orders_end_mean`，`otif` 仅为 optimize / variation 的别名）。只改测试第 70 行、不动 API，仓库内复跑 **1 passed in 120.32s**，5 条管线首次全部跑通。详见 `docs/p3-1-otif-assertion-fix.md` 与 `docs/p3-1-delivery.md` §5.5.1.2。

* **回归状态（组合口径）**：全量复跑 136 项 / 134 通过 / 2 失败；2 项已分别由 MCP 启动后 Simio 局部补跑（6 passed）与 OTIF 断言修复后局部补跑（1 passed）消除，**无剩余未通过项**；**未重跑全量**，不写"单次全量 136/136"。

### P3.1.1 独立验收返修（2026-12-21）

* **独立验收结论**：主体功能通过（六类实体规范字段模型、统一校验服务、产品约束、IANA 时区、FTL 零载重阻断、主键冲突整批拒绝、Excel 导入兼容性、OTIF 断言修复、提交 `7007d80` 与工作树干净均通过；独立复跑 33 项全通过），但发现两项新的实质性问题，要求作为 **P3.1.1 收尾任务**修复并补充回归测试与交付记录，**无需再跑耗时的 GraphHopper 全量集成测试**。验收方同时指出：组合回归结论**不等同于重新全量通过**。

* **P1-01 · CSV 回写可能造成订单波次错配（已修复）**：原实现（`engine/storage/repository.py::_merge_unregistered_csv_columns`）在「现有 CSV 缺主键但行数相同」时退化为**按行位置**匹配未登记列，验收方用 `sandbox_24w` 真实数据实测 TRC-12-0166 / TRC-01-0001 的需求波次互换且不报错。修复：**删除位置匹配分支**；现有 CSV 或提交数据缺主键列、存在空主键或重复主键时阻断；未纳入规范字段模型的表存在未登记列一律阻断；阻断时 CSV 与工程库均不改动（异常发生在 `session.commit()` 之前）。无 DDL、无迁移（Q8-A）。新增 4 项回归用例（含等行数 + 乱序 + 缺主键）。

* **P1-02 · 统一校验通过但情景加载失败（已修复）**：需求乘子 `{"W1": null}`、事件列表 `null`、换型时间乘子 `""` 三例均"统一校验通过、实际加载失败"。修复：`validate_scenario_overlay()` 在规范字段模型规则之后追加**加载契约一致性复核**（`_loader_contract_issues`，用派生自同一 registry 的 `ScenarioOverlay` 复核，Pydantic 错误类型映射到 `E_REQUIRED` / `E_RANGE` / `E_ENUM` / `E_TYPE`，按 `(table,row_id,field)` 去重），保证**统一校验不阻断 ⇔ 情景可加载**；规则定义仍只在规范字段模型，不维护第二份定义。新增 2 项回归用例（含 31 组输入的双向一致性矩阵）。

* **验证**：局部回归 **48 passed in 46.10s**（`test_p31_input_validation` 28 + `test_excel_onboarding` 1 + `test_blackbox_invariants` 6 + `test_engine_decoupling` 4 + `test_project_templates` 1 + `test_contracts` 8）；反向验证（临时还原修复前代码后只跑 6 项新增用例）**5 failed / 1 passed**，证明新增用例确实能捕获缺陷。证据：`docs/evidence/p31/pytest-p311-regression-2026-12-21.log`、`docs/evidence/p31/pytest-p311-prefix-sensitivity-2026-12-21.log`。

* **口径**：本轮**未重跑全量**（验收方明确无需）；全量收集项数由 136 变为 **142**（新增 6 项），不写"单次全量 142/142"。两项修复的浏览器实测未做（后端行为修复，前端未改动）。

* **新增未决项**：遗留表 `benchmarks/bm_t7_lmo_vrp/base/fleets.csv` 含未登记列 `fleet_id`，回写该表现会被 400 阻断——需决定登记为规范字段（走 Q8-A 迁移流程）还是从案例 CSV 移除。

* 详细记录见 `docs/p3-1-1-review-fixes.md`；交付说明同步见 `docs/p3-1-delivery.md` §0.5、§5.2、§5.6、§7、§8。

### P0.1 初步核验



* **场景边界修正（2026-12-20）**：`bm_t1_single_chain` 是单链生产 / 库存基准，不是最后一公里配送案例。该案例的主要 ALX 证据应为 `Production orders schedule （所有数据）.xlsx`、`Production orders （所有数据）.xlsx` 和 `Service Level （所有数据）.xlsx`；`Orders （所有数据）.xlsx` 只在末端客户订单 / 路线场景中要求。当前 P0.1 已按生产订单粒度重核：ALX 6 个生产订单、1,200 件、全部完成、总加工 48 小时；Anylo 同为 6 个生产订单、1,200 件、总加工 48 小时，服务水平 / OTIF 均为 1.0。此前把客户 `Orders` 作为本案例必需输出是比较场景误套，已纠正。

* **已核实**：`scripts/benchmark_des_vs_alx.py::_extract_alx_value` 的 `otif` 原先优先读取 ALX `service_level_summary.mean`；解析器把该字段定义为产品 ELT 均值，订单末时点均值单独写入 `orders_end_mean`。`otif_orders` 也曾回退到产品级 `mean`，两类订单指标均已改为只接受 `orders_end_mean`，缺失时不使用其他服务率替代。

* **已核实**：DES benchmark 订单服务字段为 `orders_end_mean`。它与 ALX 同名字段较接近，但不是严格证明的 “按时订单数 / 总订单数”。严格可比仍须由逐订单履约记录按共同 cohort、due time、数量满足规则及 horizon 截尾重算。

* **分歧保留**：用户称 T1–T4 已通过业务验证；当前自动裁判对历史 ALX 导出仍判 FAIL。业务验收与自动口径门禁须分别记录，不通过改标签消除差异。

* **本轮验证**：`python -m pytest tests/test_des_benchmarks.py -q`（Python 3.12）通过；另有 openpyxl 样式与依赖弃用 warning，不影响测试结果。覆盖 benchmark builder、T1/T5a 裁判、T7/T8 分支及新增冲突字段断言。T1 当前生产 / 库存场景已用生产订单计划复核；严格客户订单 OTIF 仅适用于末端配送场景，不作为本 T1 用例的必需证据。

* **T1 快速实证与补充修复（2026-12-19）**：案例 `cases/benchmarks/bm_t1_single_chain/base/customer_demand_orders.csv` 有 12 笔、合计 1,200 件；现存 ALX `Orders （所有数据）.xlsx` 仅导出 2 笔、合计 200 件，且两笔均标记 `Satisfied`、按 `Created + Expected Lead Time` 均未逾期。解析结果仍为 `orders_end_mean=1.0`，若不检查样本量会让订单服务比较显示 PASS。已在 `evaluate_benchmark_case` 增加订单数差异门禁：DES/ALX 订单总数不一致时 OTIF 状态为 `INCOMPLETE`；回归测试验证匹配样本量的原 PASS 分支仍通过、样本量不匹配分支为 INCOMPLETE。真实 T1 快速复判得到 DES n=12、ALX n=2、OTIF INCOMPLETE（用 Python 3.12 单例执行）。这修复的是 “样本不完整仍参与裁判” 的代码缺陷；ALX 导出为何只有 2 笔仍待查，不能据此断言业务模型错误或 T1 业务验收失败。

### P0.2 初步实现与验证



* **已核实并修改**：T8a/T8b 不再允许缺失指标默认成 `0.0` 后得出 PASS；ALX 复制数须与 DES 复制数一致，TTR 关键统计缺失或触发复制缺 TTR 观测时状态为 `INCOMPLETE`。

* **已核实并修改**：T8b 现在把双阈值 TTR 均值和最大值纳入逐项比较。当前历史 ALX 运行 10 次、DES 运行 20 次，测试验证其状态为 `INCOMPLETE`，不是 PASS。

* **已核实并修改**：ALX `Recovery Time` 表中的数值开始日、缺失结束日现在标为右删失。当前 T8b 的 10/10 复制被标记删失；其 TTR 均值 107.4 天不是可直接参与门禁的完整恢复时长。

* **当前复跑**：`evaluate_t8_risk_benchmark(Path('.').resolve(), n_replications=30)` 得到 T8a `FAIL`、T8b `INCOMPLETE`。T8a 最差利润偏差 `+8.01%` 超过 8% 门槛；TTR 均值偏差 `+0.766` 天、最大值 `-2.000` 天均在 3.5 天阈值内。T8b DES TTR 均值 11.5 天与 ALX 107.4 天因 ALX 全部右删失且样本数 10 vs 20，不作数值校准结论。

* **边界**：`ttr_complete` 目前基于恢复表的开始 / 结束日判断；风险实验完整配置指纹（seed、horizon、需求 / 交期分布、事件规则、恢复阈值）尚未与 ALX 输入 / 元数据核验，复制总数仍是从可见结果复制集合推断而非配置声明值。

* **P0.2 实测回传（2026-12-20）**：`P0.2_RISK_validation/alx_output/Events and Recovery （所有数据）.xlsx` 含 30 个 replication，ALX 触发 `24/30=80.0%`，FG\_A 恢复时间均值 `7.467` 天、P90 `14` 天、最大 `14` 天；Anylo 同场景为 `23/30=76.7%`、TTR 均值 `6.533` 天、P90 `12` 天、最大 `12` 天。由于随机复制未逐 seed 对齐，本轮确认输出完整且量级接近，但不把差异直接归因于代码错误。

* **P0.2 TTR 修正（2026-12-20）**：按 ALX `Total Time to Recover` 的日桶语义，恢复观测日计入 TTR。修正前 Anylo 的非零 TTR 为 `4/8/12` 天，ALX 为 `5/9/14` 天；修正后 Anylo 为 `5/9/14` 天，事件总数仍为 32、守恒与 P\&L 勾稽仍通过。已增加 `test_t8_daily_ttr_uses_alx_inclusive_recovery_day` 回归测试。触发率的 `23/30` vs `24/30` 属随机样本差异，不判为实现错误。

* **本轮验证**：`python -m pytest tests/test_des_benchmarks.py -q`（Python 3.12）通过；有 openpyxl 默认样式及依赖弃用 warning。

### 待核验事项



* T8：确认复制数元数据、零事件复制分母、TTR 缺失 / 右删失以及 T8b 比较是否阻止不完整结果 PASS。

* 其他 KPI：成本组件与 ALX-only 固定费、采购支出与消耗成本、库存时间加权、运输费率 / 单位、风险分位数与触发率定义。

* 路由：干线及末端求解接线、车型 profile 降级、Haversine fallback 是否会静默进入生产路径。

### P2.1 阶段 1 完成记录



* 代码走查、调用链图、现状差距与已有测试覆盖见 `docs/p2.1-routing-phase1-audit.md`。

* 核心发现：独立路由 API /provider 已存在，但 orchestrator 主闭环未将其注入干线或末端求解；干线读取 lane 静态距离 / 时长，末端默认走平面近似距离。GraphHopper/OSRM 不可用或请求异常时存在 Haversine 静默回退，GraphHopper 还可能 truck→car 降级。

* 未修改产品运行时代码，未启动路由容器；待用户确认阶段 2+ 实施方向。

### P2.1 阶段 2 完成记录



* 固定路线样例、坐标、车型、单位、ALX 证据和缺口见 `docs/p2.1-routing-baseline.md`。

* 末端可复用 ALX mitigation 实际路线汇总：DC\_SH→CUST\_SH\_02→CUST\_SH\_01→DC\_SH，37.203 km、1.539444 h。

* 厂际 PLT\_SZ→DC\_SH 可用坐标和车道参数（105 km、3.5 h），但尚无独立 ALX 路径输出；已标记为待补，禁止把输入参数当作 ALX 路径真值。

* CRS、路线偏好和车型 profile 等比较口径仍待冻结。未运行 GraphHopper、未修改代码；实现前应先确认这些基准条件与厂际 ALX 证据获取方式。

### P2.1 阶段 3 部署



* **部署状态**：Docker Desktop Linux engine 正常；Compose 配置解析通过。`israelhikingmap/graphhopper:9.1` 镜像拉取成功，但镜像启动日志实际报告 GraphHopper `9.0|2024-06-12`，tag 与运行时版本存在差异，需在后续固定真实镜像 digest / 版本。

* **地图范围**：从 Geofabrik 下载江苏与上海区域 OSM PBF（81,140,793 与 26,354,307 bytes），使用临时 Debian 容器中的 `osmium-tool 1.15.0` 合并成 `region-latest.osm.pbf`（107,316,398 bytes）。地图下载日期：2026-12-19。数据源：[Jiangsu](https://download.geofabrik.de/asia/china/jiangsu.html)、[Shanghai](https://download.geofabrik.de/asia/china/shanghai.html)。此局部图满足当前苏州 / 上海固定 OD，不代表全国覆盖；PBF 和 graph-cache 已加入 `.gitignore`。

* **配置修正**：GraphHopper 9.0 要求 `graphhopper.import.osm.ignored_highways`；truck custom model 必须置于 JSON 文件并通过 `custom_model_files` 引用，不能使用原配置的 YAML inline model；本地自定义文件不可命名为内置 `truck.json`，现改为 `truck_custom.json`。car profile 引用内置 `car.json` 并建立 CH；truck 不建 CH。

* **运行结果**：容器 `anylo-graphhopper` 当前为 `healthy`；`GET /health` 返回 `OK`。建图约 115 万节点、153 万边，冷启动含 car CH 首建约 8 分钟。

* **固定路线试算**：`PLT_SZ→DC_SH` truck 为 92.612 km / 1.1982 h。末端闭环 `DC_SH→CUST_SH_02→CUST_SH_01→DC_SH`：car 为 46.075 km / 0.7677 h，truck 为 46.224 km / 0.6213 h。ALX 末端汇总为 37.203 km / 1.539444 h；里程差异约 23.8%，仅作待解释观察，未判定通过 / 失败。ALX 时长可能包含非道路行驶时间，在口径拆分前不可直接与 GraphHopper 纯行驶时长判定一致性。厂际 105 km / 3.5 h 仍是 ALX 场景输入，不是独立路径真值。

* **接线约束**：truck 因无 CH profile，请求必须带 `ch.disable=true`；当前 Anylo provider 是否可发此参数尚未在阶段 3 修改或验证。阶段 4 需确认实际映射、GraphHopper 请求参数、超时 / 不可达及 fail-closed 行为，不能静默降级；也需验证 `max_weight < 10` 对 OSM 未标注限重道路的语义。

* **范围说明**：本阶段只部署并调用 GraphHopper API；未修改 Anylo 求解运行时逻辑，因此还不能声称厂际干线 / 末端求解已改用真实道路路径。

* **阶段 3 结束时待办（阶段 4 已推进）**：当时尚需审查 Anylo provider 接线、truck 的 `ch.disable=true`、profile 映射、坐标校验、生产 fail-closed，并完成固定输入对照；上述接线及固定 OD 的 Anylo → GraphHopper 对照现已有阶段 4 实测记录。扩大地图范围及冻结 ALX 路线权重 / 行驶时间口径仍是后续决策项。

### P2.1 阶段 4：接入干线与末端求解主链

**目标**：让 Anylo 厂际干线和末端配送的实际求解都使用可追溯的 GraphHopper 道路路由结果；路由不可用、OD 不可达或输入无效时，不得在生产求解中静默改用 Haversine / 直线近似。此阶段先完成产品接线和 Anylo→GraphHopper 固定输入验证；不将其表述为 ALX 路径一致性验收，也不以 ALX 场景输入参数充当实际路径真值。

**实施步骤**：



1. **冻结接线契约**：核对 provider 的请求 / 响应字段及 orchestrator 主入口；定义生产严格路由与显式近似 / 离线模式的边界。求解结果需能追溯实际 provider、实际 profile、地图 / 图数据版本或快照标识、路由选项、距离 / 时长、缓存命中及失败状态。确认 GraphHopper 当前运行版本实际为 9.0（镜像 tag 为 9.1），记录 truck 未建 CH 的限制，truck 请求需带 `ch.disable=true`。

2. **车型与输入校验**：明确 van、truck 到 GraphHopper profile/custom model 的映射；truck 不得在 profile 不存在或请求失败时静默改用 car。核验自定义 truck model 对限重 / 限高 / 禁行等语义的边界，不把限速模型误称为完整货车道路限制。校验经纬度范围、缺失 / 占位坐标（尤其 `0,0`）、坐标顺序及单位；无效坐标在路由请求前明确拒绝。

3. **接通末端主链**：在统一运行入口创建 / 复用配置化的 `CachedRoutingService`，注入 `solve_lastmile_vrp_and_gates`；保证 VRP 距离和时长矩阵来自所选真实 provider。超时、不可达、provider 异常在生产严格模式返回明确失败 / 不可行诊断，不退回经验绕行或 Haversine。近似模式必须显式配置且在结果中标注。

4. **接通厂际干线主链**：为干线求解增加受控路由依赖；仅对案例中已授权 / 已开通的 lane 查询或校核真实道路距离和时间，保留原承运商 / 费率及 lane 约束，禁止因地图可达而自动引入未签约线路。明确道路距离如何进入运输成本、到货时效与结果溯源；没有坐标或道路路径时，严格模式阻止该 lane 参与求解并给出原因。

5. **缓存、超时与错误策略**：验证缓存键区分 provider、profile、起终点、地图快照和 routing options，防止换图 / 换车型 / 换选项仍命中旧值；为矩阵及逐 OD route 回退设定有界请求数、并发与超时。GraphHopper 矩阵不可用而转逐 OD route 的行为必须显式可观测，且不得在 route 请求失败后隐藏转为近似结果。

6. **从主入口验证与固定样例对照**：增加 orchestrator 级测试，证明末端主链和干线主链实际调用所配置 provider，并覆盖 profile 映射、`ch.disable=true`、坐标无效、超时、不可达、缓存隔离及生产 fail-closed。以阶段 2 固定 OD / 闭环输入直接请求本地 GraphHopper，再经 Anylo 主入口运行相同输入，核对路线距离、时长、所用 profile/provider 和错误行为；不把单独 provider/VRP 单元测试当作主链已接通的证据。

**交付物**：实现变更及针对性测试；更新路由审查 / 基准记录，保存固定输入、GraphHopper 原始响应或必要摘要、Anylo 输出、配置和地图快照标识、运行命令与测试结果；未决的 truck 道路限制语义、地图覆盖范围及 ALX 时间 / 费用口径单列为风险，不以猜测补齐。

**验收门槛**：



* 从真实 orchestrator / 求解入口证明干线与末端均使用真实路由服务，而非仅证明 provider 可单独调用。

* truck 请求不静默降级为 car，且按当前 GraphHopper 配置正确携带 `ch.disable=true`；结果记录实际执行的 profile。

* 生产严格模式下，无效坐标、超时、不可达、provider / 矩阵失败均明确失败或阻断，不返回伪装成真实路线的近似值；显式近似模式可用且有清楚标记。

* 缓存对 provider、车型 /profile、地图快照和选项变化隔离；路线距离 / 时长及来源可追溯。

* 固定样例在同一输入与配置下可复现，Anylo 输出与 GraphHopper 直接结果一致到约定数值精度；测试覆盖两条求解主链和主要失败分支。

* 阶段结论只说明 Anylo 路由接线与 GraphHopper 对照结果；ALX 路径准确性 / 成本口径验收需独立基准和明确比较定义，不因本阶段通过而自动宣称通过。

**阶段 4 实施与验收状态**：



* **已修改**：`CachedRoutingService` 增加严格真实路由模式；严格模式锁定 GraphHopper，服务不可用、请求异常、不可达或显式选择 OSRM/Haversine 时抛出错误，不再回落近似路径。增加 WGS84 数值 / 范围及 `(0,0)` 占位坐标校验。缓存主键现纳入可配置 `cache_namespace`，避免不同地图快照命名空间复用同一缓存。

* **已修改**：GraphHopper truck 请求只使用 `truck` profile 并携带 `ch.disable=true`；不再在 profile 不存在时重试 car。`van` 明确映射到当前已部署配置中的 `car`，路由结果增加 `actual_profile`。严格生产模式拒绝 OSRM 的 `driving` 路径被误作 truck/van 车型路由。

* **已修改**：`run_fast_loop` 可注入同一个路由服务与 backend 到干线、末端求解；干线成本及交期使用 GraphHopper 返回的距离 / 时长，流量落账也使用同一路由时长；末端 VRP 矩阵使用注入 provider。API 快循环和 Monte Carlo 入口现创建严格路由服务，路由来源 /profile/ 地图快照命名空间及运行内缓存命中 / 未命中数写入运行 summary，并随运行结果保存。`ANYLO_ROUTING_CACHE_NAMESPACE` 可覆盖地图快照命名空间；默认值已对应当前沪苏 PBF 下载日期及 GraphHopper 9.0 导入版本。

* **已验证**：Python 3.12 下 `tests/test_routing_and_gfa.py::test_routing_providers_graphhopper_osrm_and_sqlite_cache` 与 `::test_lastmile_vrp_with_routing_service` 通过，覆盖 truck 参数 /profile、van→car 实际 profile、命名空间缓存隔离、严格模式失败关闭 / 占位坐标拒绝 / 超时传播，以及从 `run_fast_loop` 注入到干线和末端的调用。

* **相关回归**：`tests/test_m22_shopfloor_solvers.py`、`tests/test_m23_orchestrator.py` 与 `tests/test_m51_simio_adapter.py -m 'not simio_live'` 通过；未过滤的 `simio_live` safety-gate 测试因本机 Simio MCP 返回 HTTP 502 失败，与路由改动无关。

* **现场固定路线实测（2026-12-19）**：当前 Docker 容器 `anylo-graphhopper` healthy；`/health=OK`，`/info` 报 GraphHopper `9.0`（镜像 tag `9.1`）、profiles `car/truck`、`import_date=2026-12-19T13:25:49Z`。固定干线 `PLT_SZ→DC_SH`：GraphHopper 直接请求与 Anylo `CachedRoutingService` 均为 `92.612 km / 1.1982 h`，实际 profile `truck`。以相同坐标替换到隔离的微型 fixture 后，从 `run_fast_loop` 实际入口得到已选 lane metadata `92.612 km / 1.1982 h`、provider `graphhopper`、profile `truck`；run `P21_GH_LIVE_MAINLINE` 收敛且 `validation_passed=true`。固定末端闭环 `DC_SH→CUST_SH_02→CUST_SH_01→DC_SH`：Anylo `van` 请求逐段实际使用 `car`，分段为 `14.090 km / 0.2179 h`、`22.992 km / 0.3850 h`、`8.993 km / 0.1648 h`，总计 `46.075 km / 0.7677 h`；与 GraphHopper 直接 `car` 结果逐段一致。再以容量足够的隔离两订单 fixture 调用真实 `solve_lastmile_vrp_and_gates`，输出同序双站路线，里程 `46.08 km`（solver 输出按约 `0.01 km` 精度取整），与直接结果差 `0.005 km`。该验证夹具没有修改正式业务案例。

* **失败关闭实测**：用本地地图外的北京坐标到上海 DC 请求 truck 路径，GraphHopper 返回 HTTP 400，严格服务向上传播异常，没有返回 Haversine 距离。provider mock 回归另覆盖 profile 错误和 read timeout 传播。

* **矩阵回退及溯源补强**：GraphHopper `/matrix` 只有在明确返回 404/405/501（端点不支持）时才转逐 OD `/route`；超时、传输错误、其他 HTTP 错误和无效矩阵直接失败，不再被吞掉。逐 OD 回退默认最多 4,096 个 OD，超限前拒绝。`MatrixResult` 与运行路由 metadata 记录回退类型、原因、实际 route 请求数及路由选项版本；测试覆盖 404 可观测回退、500 不回退、超限拒绝。

* **部署身份**：Compose 镜像固定为 `israelhikingmap/graphhopper@sha256:2a0a2a373f1762123b01fb0f9db65526cf4ce96a3816f3609e9a8b607c336792`；当前容器健康，配置镜像和实际 image ID 与该 digest 一致。该镜像运行时仍报告 GraphHopper 9.0，因此后续升级必须显式更换 digest 和地图缓存快照，不以 `9.1` tag 推断运行版本。

* **最终验证（2026-12-19）**：Python 3.12 `tests/test_routing_and_gfa.py` 全部通过；`tests/test_m22_shopfloor_solvers.py tests/test_m23_orchestrator.py` 全部通过；`ruff check engine/routing/providers.py tests/test_routing_and_gfa.py`、`docker compose -f infra/graphhopper/docker-compose.yml config --quiet` 通过；容器 health 为 healthy。首次完整路由测试因新断言发现 MatrixResult 汇总丢失回退 metadata，已修复并重跑全套通过。pytest 仅有项目现存依赖 / 弃用 warning。

* **完成范围与不承诺项**：P2.1 的代码接线、严格失败关闭、缓存隔离、错误 / 矩阵回退可观测性和已固定输入的实路网对照在沪苏地图范围完成。当前 PBF 仅覆盖江苏、上海及周边；超出覆盖范围会失败关闭，因此不能支撑全国干线生产。扩展全国 / 其他省份时须按区域部署或合并相应 PBF、单独建图并更新 snapshot namespace，再执行该区域的 OD 验收。van→car 只是当前明确映射，truck custom model 不是法规级限高 / 限重 / 禁行模型。ALX 独立路线精度与成本 / 时长口径仍不在本阶段结论内。

**状态**：P2.1 已在明确的沪苏地图适用范围内完成，阶段 4 干线 / 末端接线、固定路线 live 对照、失败关闭、缓存隔离和矩阵回退诊断均有实现或验证证据。全国地图覆盖、法规级货车限制模型以及 Anylo 对 ALX 的独立路径精度 / 成本口径对标不属于已完成项；部署范围扩大前必须补地图快照并按目标区域复验。不得据此宣称 ALX 路径准确性通过。

### 后续验证任务：拆分快速逻辑测试与 GraphHopper 集成测试（待闭环）

**背景与目标**：完整重跑 `tests/test_routing_and_gfa.py` 曾耗时过长并中止，不能记为通过。ALX 约 1 分钟的 24 周仿真与 pytest 全套不是等量任务：测试文件同时覆盖 provider/cache、GFA、真实案例 K 扫描、末端求解、编排注入和 API；其中真实路由请求会引入外部服务耗时。后续要分别给出离线逻辑回归与 live GraphHopper 验收结果，禁止用其中一类的通过代替另一类。

**建议拆分**：



1. **快速逻辑 / 契约层（默认可离线）**：所有 GraphHopper HTTP 调用均用 mock/fake provider，不依赖 Docker、网络或完整 24 周案例。覆盖路由请求 / 响应解析、profile 映射、truck 的 `ch.disable=true`、坐标校验、缓存键隔离、矩阵 404/405/501 的显式逐 OD 回退、其他错误 / 超时失败关闭、回退 OD 上限、GFA 与 VRP 的矩阵计算、编排器 provider 注入及 API 响应契约。GFA 算法测试使用小型确定性 fixture；sandbox 24 周案例只留少数必要的回归，不在每个边界测试中反复跑完整案例。

2. **GraphHopper live 集成层（显式 opt-in）**：新增专用 pytest marker（建议 `graphhopper_live`），只保留少量真实服务检查：健康 / 版本 / 配置快照读取；固定短 OD 与长 OD 的 route；固定小型 OD 矩阵；一条 truck profile 检查；一组地图外或不可达 OD 的失败关闭检查；可选的 sandbox 30 站点吸附 + 51 车道覆盖验收作为单独慢任务。设置显式服务 URL、请求超时、并发上限、测试总时限和逐项耗时输出；报告 GraphHopper 版本、地图快照 namespace、请求数、缓存命中 / 未命中及失败数。默认 CI / 普通回归不得自动触发 live suite。

3. **分层命令与计时**：快速层应能单独一条命令运行并在常规开发周期内完成；live 层用单独命令运行，按短 OD、矩阵、全案例覆盖三档执行。每档报告收集 / 建 fixture、GraphHopper 请求、求解和断言的耗时，避免把进程启动、完整案例重复运行与单次路由延迟混为一谈。首次执行先做 `--collect-only` / 测试清单核对，再运行快速层；live 层先跑少量固定 OD，确认耗时有界后才扩大到 30 站点 / 51 车道。

4. **闭环验收**：同一提交分别记录快速层与 live 层命令、总耗时、测试数、GraphHopper 请求数、结果状态及服务 / 地图版本。需证明快速层无需 GraphHopper 也能通过；live 层不可用时明确标记跳过 / 环境阻塞，不得伪报通过。出现耗时回归时能定位到具体测试和阶段，而非只报告整套 pytest 长时间运行。

**当前证据与未完成项**：`tests/test_routing_and_gfa.py` 现有 5 个测试函数混合 provider/cache、GFA、sandbox K 扫描、VRP / 编排和 API 行为；历史记录中部分真实路由检查使用 GraphHopper，且曾有 30 站点吸附 + 51 车道并发实测约 39–45 秒，但尚未完成逐测试的耗时剖析，也未证实完整 pytest 中具体发出多少 live 请求。此任务目前是测试结构与可观测性规划，尚未修改测试代码或宣称拆分已完成。

### 24 周示例案例重复数据核查（输入侧）



* **核对对象**：`cases/examples/sandbox_24w/base/customer_demand_orders.csv` 与生成器 `scripts/generate_sandbox_data.py::_simulate_sandbox_records`。

* **已核实**：输入 CSV 共 360 行、360 个唯一 `trace_id`、0 个重复 `trace_id` 分组、0 条完全重复业务行；覆盖 5 个固定客户和 6 个成品 SKU。因此订单主记录没有被重复复制。

* **重复观感的设计来源**：生成器按 24 周 × 每周 3 个下单波次 × 5 个客户生成 `24 × 3 × 5 = 360` 笔订单。客户、SKU、工厂 / DC / 车道和业务规则在周期间重复使用，订单数量、时间戳和部分 SKU 由固定随机种子生成；固定 seed 使每次重建都得到同一套可复现实例。baseline、shock、mitigation 三个情景共同复用这份基础订单输入，只改变冲击、库存或换型参数，这是控制变量式情景对比；把多个情景输出放在一起看时，需求记录会重复出现，但不是单个订单表内部重复。重复的实体 / 情景模式属于示例设计，不等于重复订单行。案例声明的 “360 笔订单” 与实际记录数一致。

* **边界**：以上结论只针对声明式案例的客户订单输入表。尚未据此检查 ALX 导出工作簿、仿真结果表、跨表 join 或各测试重复执行后生成的输出；若用户所指的是某个具体输出工作簿 / 表，请按其路径和业务主键另做重复键审计。不得仅凭行内容相似删除案例记录或把重复实体维度判为数据错误。

**GIS 地图轨迹显示问题（截图复核与修复）**：



* **根因已确认**：`真实路径轨迹` 与 `运输弧线` 原为独立图层开关；`showArcs=false` 时轨迹接口即使返回道路几何也不会渲染。截图表现与该前端状态一致。

* **伴随风险已修正**：真实轨迹请求此前可静默回退到近似路由，前端在缺少 `route_coords` 时还会画起终点直线，容易把非道路几何误认为真实轨迹。真实模式现强制严格道路路由，逐通道返回 `available/unavailable` 状态和错误摘要，缺少有效几何时不画直线；启用轨迹时自动打开运输弧线并将视口适配到有效轨迹。服务区矩阵不可用时地图仍可显示，但显式标记服务区使用近似计算。

* **验证**：Python 3.12 `pytest tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints -q` 通过；`npm run build` 通过（存在 Vite 对大 chunk 的常规提示）；`ruff check web/api/routers/analytics.py tests/test_routing_and_gfa.py` 通过。

* **阶段判断**：这是 GIS 展示 / 可观测性缺陷的修复，不单独构成 P2.1 验收；P2.1 最终范围和未承诺项见上方 “完成范围与不承诺项”。

### P2.2 分层治理与证据评测



* **规则控制面保留**：合规红线、必答质询、人工签批和 SQLite 留痕继续由确定性规则 / API 执行；P2.2 未授予模型或解释器任何放行、改数或外部写回权限。

* **证据分析层补齐**：异常结果包含 `evidence_refs` 字段路径及观测值，定位到异常角色隔离切片；每条结论标明 `signal_assessment`，因果状态固定为 `NOT_ESTABLISHED`，并给出不确定性说明。四角色切片的 SHA-256 仍作为审查包审计数据。

* **只读解释层补齐**：治理页展示规则命中字段 / 值及 “根因未证实” 说明。审查包记录 `governance_engine_version=deterministic-rules-v1` 和 `explanation_mode=READ_ONLY_RULE_EXPLANATION`。当前没有接入 LLM；这确保现阶段不会有生成模型越权，但不应描述为已交付 LLM 分析能力。

* **事故评测基线**：`cases/governance/incident-eval-v1.json` 提供 7 个已标注合成样例；执行 `python -m scripts.evaluate_governance_incidents` 可重现 Top-1、Top-3、证据字段覆盖与因果越界计数。评估代码在 `engine/ai_governance/evaluation.py`，回归在 `tests/test_governance_evaluation.py`。

* **验收及边界**：Python 3.12 `pytest tests/test_governance_evaluation.py tests/test_ai_governance.py -q` 为 7 passed；评测命令的 Top-1、Top-3、证据字段覆盖均为 1.0，因果越界数为 0；相关 `ruff check` 与 `web/ui` 下 `npm run build` 通过（有现存 Vite 大 chunk 提示）。此小型合成集指标只用于防回归，不代表生产准确率、置信校准或因果推断能力。扩大事故集前需由业务专家标注脱敏真实事故，并纳入误报、漏报、多重异常、反例和跨案例样本；统计 / 因果分析和 LLM 只读解释需单独评审后再建设。

* 详细实现边界、评测指标及后续责任项见 `docs/p2.2-governance-validation.md`。

### P3.2 Slice A + B 实现与首轮验收（2026-12-22）

* **范围与基线**：分支 `feat/p3-2-data-studio-ab`（基于 `main@3675fd6`），按规格 v2 实现 Slice A（导航壳层 4 组分区、6 组 13 项业务对象树、只读汇总接口）与 Slice B（增强主网格、外键搜索下拉、条件抽屉、校验跳转、双写重试），**全程零 DDL**；只读目录 `docs/pdf/`、`data/raw/`、`data/alx_export_template/` 未改动。

* **后端**：`engine/topology.py::describe_topology`（`is_pure_distribution` / `workdays_per_week`）、新增只读 `GET /api/projects/{pid}/scenarios/{sid}/tables-summary`（21 条）、表预览响应增量追加 `reference_items`（`{value,label,badge}`，保留 `reference_options` 不变）；新增 `tests/test_p32_data_studio_api.py`（15 项）。

* **前端**：`web/ui/src/components/studio/` 拆出 10 个模块（8 个组件 + 2 个工具模块），`DataStudioPage.tsx` 由 1520 行降至 651 行；AppShell 保留 11 个一级页面、按 4 组分区、`studio` 更名「模型数据与校准」并上移至第 1 组、支持 64px 侧栏折叠。

* **自动化验证**：`pytest` 9 个文件 84 项（退出码 0）、`ruff check` 改动文件 `All checks passed!`、`npm run build`（`tsc -b && vite build`）通过；日志 `docs/evidence/p32/pytest-p32-ab-2026-12-22.log`、`docs/evidence/p32/ruff-changed-files-2026-12-22.txt`。

* **UI 逐项证据**：Playwright + Edge headless 三轮采集，最终 **30 PASS / 0 FAIL / 1 INFO**（`consoleErrors=1` 为门槛 ③ 故意触发的 422）。过程中修复两处真实偏差：① 业务视角编辑工具条直接显示 CSV 文件名（改为悬浮提示，工程视角仍显示完整路径）；② 冻结列偏移常量 `OP_WIDTH=56` 与操作列实际宽度 64px 不一致，横向滚动时第 1 个冻结列压住操作列 8px（修正为 64，探针复测 sticky 表头位置恒定）。证据与可复现步骤见 `docs/evidence/p32/README.md`。

* **未验证 / 模拟项（不记 PASS）**：纯分销折叠、多级工艺自产半成品缺料硬阻断、无供给原料 `kpi_publishable=False` 为接口桩 + 草稿改动模拟；`csv_sync_pending` 字段本身未触发（不落库、汇总恒 `false`，「待回写」依据 `locally_edited` 派生）；全量测试与 GraphHopper 集成未跑。

* **Slice C 前决策（2026-12-22 已确认）**：① 「待回写 / 回写失败」状态**落库**（Q8-A 新增存储，Slice C 实施）；② 接受汇总接口 `csv_file` 返回裸文件名，规格样例已改为「返回 `base/` 目录下的文件名」；③ 接受对象树按接口如实显示 🔵，规格表该列已改为「目标徽标」；④ 库存策略差异方案 `docs/p3-inventory-policy-diff-plan.md`（v4）Q1–Q5 全部确认：运行级兜底存进情景、新增默认值默认关闭、独立批量优先并向上取整到最小生产批量、DOS 零需求不补货并标注依据缺失；旧 s 拆为「再订货点 + 安全库存」（安全库存缺省 0）、取消导出中 0.35 × s 的推导、**不保留兼容开关**（ALX 对标基线需重建）、**安全库存计入库存持有成本**（口径 A：基数取「实际库存与安全库存取大」，不重复计算，成本明细单列「其中：安全库存占用」）。

* **Slice C 启动条件已满足（2026-12-22）**：安全库存持有成本按**口径 A** 计提（基数取「实际库存与安全库存取大」，不重复计算，成本明细单列「其中：安全库存占用」）；产线班次阶梯新表（`production_shift_tiers`）**同意按零破坏方案推进**（Q8-A 新表入库，含旧库升级 / 回滚 / 重建三向验证）。Slice C 范围：库存策略继承（含「待回写 / 回写失败」状态落库）、专有矩阵 / 地图、`production_shift_tiers` 入库。

### P3.2 Slice C1：产线班次阶梯 Q8-A 入库与在线编辑（2026-12-22）

* **Slice C 执行顺序与提交约定（用户拍板）**：Slice C 按 **C1 → C4（先小后大）** 推进；**C3（库存策略继承）拆成「落库与迁移 → 引擎与成本 → 导出与界面」三次提交、分别验收**；C3 的 ALX 对标基线重建要求**口径一致**（同案例、其余参数一致，仅安全库存一项按新口径，新旧两版并排留证）。

* **C1 范围**：`production_shift_tiers` 按 Q8-A 新增独立库表并开放在线编辑（后端读写与校验 + 前端第 4 子页签由只读 🔵 升为可编辑 🟢）；**既有 16 张表零 DDL**。

* **后端**：`engine/schema_registry.py`（`line_id` 外键声明、`subcontract_allowed` 改 `dtype="bool"`、新增 `max_shifts >= base_shifts` 跨字段规则、9 个有默认值字段补 `required=False`）、`engine/validation_service.py`（bool 分支 + `coerce_rows(apply_defaults=False)`，既有 16 张表不传）、`engine/storage/models.py`（`ProductionShiftTierRow`）、`engine/storage/repository.py`（`load_production_shift_tiers` / `update_production_shift_tiers_in_db`：整表原子替换、阻断不写库、不写 CSV 与 `scenario_table_edits`）、`web/api/routers/projects.py`（`_Q8A_TABLES`、汇总 / 预览 / PUT 的 Q8-A 分支，`write_back_csv=true` 返回 400）。

* **前端**：`studioNav.ts`（核心列 / 冻结列）、`studioUtils.ts` + `StudioDataGrid.tsx`（布尔字段「是/否」下拉与读态展示）、`StudioTableInspectors.tsx`（`Field` 布尔下拉、产线抽屉改为「已入库 · 可按期间编辑」并新增跳转、新增 `ShiftTierInspector`）、`StudioInspectorDrawer.tsx`（注册抽屉）、`StudioWorkspace.tsx`（无 CSV 映射时隐藏回写复选框、回写重试门控、切换表复位回写勾选、独立库表提示）。

* **自动化验证**：C1 两文件 36 项通过；核心回归 7 文件 92 项、广域回归 5 文件 20 项均通过（退出码 0）；`ruff check` 7 个后端改动文件 `All checks passed!`；`npm run build`（`tsc -b && vite build`）通过。

* **旧库三向验证**：基于真实旧库副本完成**升级 / 删表降级 / 重建**三向验证，既有 16 张表的建表 SQL、列集合、行数全程不变；删表会丢失该表数据（系统按需自愈重建空表），回滚前需先备份。

* **UI 逐项证据**：两轮 Playwright + Edge headless 采集。第 1 轮 29 PASS / 1 FAIL（FAIL 为脚本断言过宽，误把对象树图例的 🔵 文案当成残留只读面板，已修正断言）；第 2 轮 **30 PASS / 0 FAIL / 2 INFO**，`consoleErrors=2` 为故意触发的两次 422，`pageErrors=0`。证据与可复现步骤见 `docs/evidence/p3c/README.md`。

* **本轮对已登记规则的改动**：`line_id` 增加外键声明；`subcontract_allowed` 改为 bool；新增 `max_shifts >= base_shifts` 跨字段规则；9 个已声明默认值的字段由必填改为可空（与 S&OP 契约 `ProductionShiftTierRecord` 及既有表约定对齐）。

* **已知限制**：保存成功后网格仍显示提交前草稿（服务端回填的默认值需刷新可见，属既有保存流程行为，本轮未改）；派生场景不继承班次阶梯行；该表未接入 CaseBundle / Excel 模板 / 案例 CSV / S&OP 包与 ALX 导出；不在 `APPROVED_TABLE_NAMES`；全量测试与 GraphHopper 集成未跑。

* **下一步（待启动）**：C2（「待回写 / 回写失败」状态落库）、C3（库存策略继承，三次提交分别验收，含 ALX 对标基线口径一致重建）、C4（专有矩阵 / 地图）。

### P3.2 Slice C2：CSV 回写失败待同步状态落库 + 库内重试回写（2026-12-22）

* **C2 范围**：把「CSV 回写失败待同步」由界面派生改为**持久化状态**（Q8-A 新增独立表），汇总 / 预览如实返回，并新增可交接的**库内重试回写**入口；**既有 16 张表零 DDL**。

* **后端**：`engine/storage/models.py`（`ScenarioCsvSyncStateRow` / `scenario_csv_sync_states`，7 列，唯一约束 `(scenario_pk, table_name)`，有行即待同步、成功回写后整行删除）；`engine/storage/repository.py`（`get_csv_sync_states` / `_persisted_csv_sync_fields` / `_record_csv_sync_failure` / `_clear_csv_sync_state` / `CsvResyncNotNeededError` / `resync_scenario_table_csv`，复用 `_resolve_safe_base_csv_path` / `_merge_unregistered_csv_columns` / `_atomic_write_csv`；`update_scenario_table_in_db` 的阻断、dry-run 与成功路径按持久化状态返回并记录 / 清除状态）；`web/api/routers/projects.py`（汇总 / 预览新增 4 个同步字段；新增 `POST .../tables/{table_name}/csv-resync`：400 Q8-A / 未知表、404 KeyError、409 无待同步差异、200 写盘成功或仍失败）。

* **前端**：`api/types.ts`（`TableSummaryItem` / `TablePreviewResponse` 新增同步字段 + `ResyncTableResponse`）、`api/client.ts`（`resyncTableCsv`）、`studio/StudioWorkspace.tsx`（`localSync` 快路径 + 持久化派生、`resyncMutation`、`handleRetryCsvSync` 分流、工具栏「CSV 回写失败 · 待同步」徽标）、`studio/StudioValidationBar.tsx`（失败次数 / 最近尝试时间 / 草稿分流按钮文案）、`studio/StudioObjectTree.tsx`（红色「回写失败」与黄色「待回写」区分）。

* **契约变更（显式披露）**：汇总 / 预览条目新增 `csv_sync_error` / `csv_sync_attempts` / `csv_sync_last_attempt_at`，`csv_sync_pending` 由恒 `false` 改为按持久化状态如实返回；`tests/test_p32_data_studio_api.py::test_tables_summary_field_contract_and_registry_flags` 的「key 集合严格相等 + 恒 false」断言已按 C2 更新。`docs/p3-1-2-cross-store-dualwrite.md` 中「是否新增独立重新同步入口」的旧未决项本次落地为 `csv-resync`。

* **自动化验证**：新增 `tests/test_p3c2_csv_sync_state.py`（11 项）；核心回归 8 文件 **103 项**、广域回归 5 文件 **20 项** 均通过（退出码 0）；`ruff check` 6 个文件 `All checks passed!`；`npm run build`（`tsc -b && vite build`）通过（2273 modules transformed）。日志见 `docs/evidence/p3c2/`。

* **旧库三向验证**：基于真实旧库副本（31 张表、无新表）完成**升级 / 删表降级 / 重建**三向验证；既有 16 张表建表 SQL、列集合、行数全程不变；脚本只操作副本，结束时校验传入案例目录逐文件哈希未变。删表会丢失状态行（系统按需自愈重建空表），回滚前需先备份。

* **UI 逐项证据**：Playwright + Edge headless，隔离库 + **真实文件系统只读故障注入**（`[WinError 5] 拒绝访问`，非接口桩）。第 1 轮 **49 PASS / 0 FAIL / 1 INFO**，`consoleErrors=1` 为门槛 C2-8 故意触发的 422，`pageErrors=0`。9 个门槛覆盖：干净态、写盘失败落库与如实返回、刷新后仍在（交接）与按钮分流、库内重试成功、黄色「待回写」与红色「回写失败」区分、草稿路径分流、失败次数递增、阻断 422 不写状态 / 不动 CSV / 不写库、重试接口 409 / 400 保护。证据与可复现步骤见 `docs/evidence/p3c2/README.md`。

* **已知限制**：`csv-resync` 仅在存在「库内已改」标记或待同步状态时允许（否则 409），不是通用「库 → CSV 推送」入口；状态落库为独立小事务，落库失败只追加 warning；保存成功后网格仍显示提交前草稿（既有行为，本轮未改）；全量测试与 GraphHopper 集成未跑；UI 证据在隔离库采集，未在真实工程库复验。

* **待拍板（可回退）**：① 状态存储采用「Q8-A 新增独立表」而非「复用 `scenario_table_edits` 加列」；② 保留独立库内重试入口 `csv-resync`；③ 是否单独修「保存成功后草稿不回填服务端值」——本轮未做。

* **下一步（待启动）**：C3（库存策略继承，拆「落库与迁移 → 引擎与成本 → 导出与界面」三次提交分别验收，含 ALX 对标基线口径一致重建）、C4（专有矩阵 / 地图）。

### P3.2 Slice C3-1：库存策略落库与旧 s 迁移（2026-12-22）

* **C3 拆分与本轮范围**：C3 按用户拍板拆成「落库与迁移 → 引擎与成本 → 导出与界面」三次提交、分别验收；本轮**只做落库与迁移**（新增 4 张独立表 + 幂等迁移 + 读取 / 运行快照存取），**不改引擎行为、不改接口契约、不改前端**；**既有 16 张表零 DDL**。

* **新增库表（Q8-A 独立表，不动既有 `inventory_policies` 7 列）**：`inventory_policy_templates`（策略库模板，按「工程 + 模板编码 + 版本」唯一，修改只能追加版本）；`inventory_policy_assignments`（作用域默认值与情景运行级兜底：`run_fallback` / `global_default` / `site_default`，`enabled` **默认关闭**，`facility_id` 用空串表达「无站点」以保证 SQLite 唯一约束生效）；`inventory_policy_extensions`（每行「站点 × 产品」扩展与来源标记：`policy_type` 空=继承、`reorder_point` 空=沿用基础行旧 `safety_stock_s`、`safety_stock` 迁移缺省 0、`order_qty` 空=推导值，各带 `*_source`）；`run_policy_snapshots`（运行记录当时生效的解析快照与模板版本，保证历史运行可复现解释）。

* **迁移口径（差异方案 v4 ⑤）**：旧 `safety_stock_s` 归位为**再订货点**（来源 `migrated`，值仍留在既有 7 列、扩展行留空表示沿用）；**安全库存缺省 0** 并标记 `migrated_unconfirmed`；策略类型留空表示继承情景运行级策略；独立批量留空表示沿用推导值。迁移**幂等**、不覆盖已有扩展行（用户录入保留）、覆盖新增组合、**不静默删除**无基础行的孤儿扩展行。

* **规则唯一来源**：策略类型 / 检查方式 / 作用域 / 来源标记枚举与迁移标记常量集中定义在 `engine/schema_registry.py`（`INVENTORY_POLICY_TYPES` / `INVENTORY_REVIEW_MODES` / `INVENTORY_ASSIGNMENT_SCOPES` / `INVENTORY_VALUE_SOURCES` 及四个迁移标记常量），仓储层只引用不另建副本；4 张配置表**刻意不登记为规范字段模型表**，以免改变 `tables-summary` 与对象树契约（单测与三向脚本均已断言）。

* **接入点**：`sync_case_to_db` 同步后按情景补齐；应用启动（`web/api/main.py` lifespan）执行一次幂等迁移，失败只记 warning、不阻断启动。

* **自动化验证**：新增 `tests/test_p3c3_policy_storage.py`（11 项）；核心回归 9 文件 **114 项**、广域回归 5 文件 **20 项** 均通过（退出码 0）；`ruff check` 6 个文件 `All checks passed!`；本轮无前端改动，**未执行 `npm run build`**（不记 PASS）。日志见 `docs/evidence/p3c3/`。

* **旧库三向验证**：基于真实旧库副本（33 张表、无 4 张新表）完成**升级 / 删表降级 / 重建**三向验证：既有 16 张表建表 SQL、列集合、行数全程不变，`inventory_policies` 逐行内容摘要不变；`tables-summary` 契约不含新表；删表会丢失策略配置行（系统按需自愈重建空表），重建后需重新执行迁移（重启服务或显式调用 `migrate_inventory_policy_extensions`），回滚前需先备份；脚本只操作副本，结束时校验传入案例目录逐文件哈希未变。

* **已知限制**：本轮只落库与迁移，**引擎尚未读取这些表**（旧案例行为不变，扩展行对 DES 无影响）；`run_policy_snapshots` 尚未在运行链路写入（属 C3-2）；配置表暂无写入接口与界面（属 C3-3）；孤儿扩展行会被保留并在后续接口中标注，不自动清理；启动迁移失败只记 warning；全量测试与 GraphHopper 集成未跑。

* **下一步（待启动）**：C3-2 引擎与成本（继承解析顺序、独立批量优先并向上取整最小生产批量、DOS 零需求不补货并标注「缺少需求依据」、安全库存按**口径 A** 计入持有成本并在成本明细单列「其中：安全库存占用」、运行快照写入）、C3-3 导出与界面（ALX 导出取消 0.35 × s、来源标注、ALX 对标基线按同案例 `bm_t1_single_chain` 重建并新旧并排留证）。

### P3.2 Slice C3-2：引擎与成本（2026-12-22）

* **本轮范围**：C3 第二次提交，只做**引擎与成本**（继承解析、按组合生效、独立批量、DOS 零需求、安全库存持有成本、运行快照写入）；不改 ALX 导出、不改前端界面、**不改表结构**。

* **新增 / 改动**：`engine/inventory_policy.py`（继承解析纯计算模块：级别常量、`RunLevelDefaults`、`PairPolicy`、`PolicyPlan`、`PolicyResolver`、`build_policy_plan`）、`engine/des/policy_binding.py`（解析结果 → 内核按组合扁平数组的唯一适配层）为新增；`engine/des/policies.py`、`engine/des/contracts.py`、`engine/des/kernel.py`、`engine/des/runner.py`、`engine/storage/repository.py`、`web/api/routers/des.py` 为改动。

* **口径落地**：① 继承优先级为「独立配置 > 站点默认 > 全局默认 > 情景运行级兜底 > 运行请求全局设置 > 既有 16 表基础行」，**按字段**回退并逐字段记录取值级别与来源标记，运行请求全局设置永不覆盖独立项；② 新增默认值**默认关闭**，无基础行组合在无显式默认时仍不主动补货，显式启用的全局 / 站点默认才激活无基础行组合，**情景运行级兜底不激活**；③ 独立批量仅 (R,Q) 适用，用户填了就用它并**向上取整到最小生产批量**，推导值路径逐位不变；④ DOS 零需求**不补货**并标注「缺少需求依据，未触发」，不再隐式回退 (s,S)；⑤ 安全库存按**口径 A** 计提（基数取「实际库存与安全库存取大」，成本明细单列「其中：安全库存占用」，拆分之和等于总额、不重复计算）；⑥ 检查方式按组合生效，显式周期检查的组合屏蔽事件驱动的即时评审；⑦ 目标上限低于再订货点按 `max` 修正并留痕（`policy_clamped_pairs`）；⑧ 运行快照随 `save_des_run_to_db` 写入 `run_policy_snapshots`，可经 `GET /des/runs/{run_id}/policy-snapshot` 回读。

* **自动化验证**：新增 `tests/test_p3c3_policy_engine.py`（16 项）；核心回归 10 文件 **130 项**、DES 回归 3 文件 **26 项**、广域回归 5 文件 **20 项** 全部通过（失败 0 / 错误 0 / 跳过 0，退出码 0）；`ruff check` 本轮改动文件 `All checks passed!`；本轮无前端改动，**未执行 `npm run build`**（不记 PASS）。日志见 `docs/evidence/p3c3/`（说明见 `README-c3-2.md`）。

* **旧案例结果不变对照（真实执行）**：以 `git worktree` 稀疏检出基线 `f51e9f0` 与当前工作树跑同一组配置并逐叶节点比较——`ss` 连续、`rq` 连续、`ss` 7 天周期三组**逐位一致（0 处差异）**；`dos` 连续组存在 23 处差异，经诊断为**已确认的 Q4 行为变更**而非回归：该案例 `PLT_01/RM_01` 日均需求为 0（编译期日均需求只按成品沿首选路径传递，**不含 BOM 消耗**），旧口径隐式回退 (s,S) 继续补料，新口径不补货并标注，导致原料断供（该组 OTIF 1.0 → 0.5、利润约 9.17 万 → 约 3.36 万）。

* **待拍板（业务口径，需用户决定）**：含 BOM 的案例上 DOS 对工厂原料组合实际不可用。方向：① 维持现状（忠实 Q4）；② 把 BOM 消耗计入日均需求以补齐「需求依据」；③ 允许真实下游拉动触发时按**显式保底参数**补货（v4 提到的方向，本期未实现）。

* **已知限制**：`inventory_policy_extensions` 未补 `order_up_to_S` / `dos_target_days` / `dos_rop_days` 列（保持存储冻结），独立内联 (s,S) 的 S 目前无法表达；`/des/optimize`、`/des/variation`、`/des/risk-analysis`、`/des/compare-scenarios` 本轮未接入按组合计划；`safety_stock_mean` KPI 仍取再订货点均值（守红线，新增字段另计）；三种补货规则的最小同源样例目前只在引擎层（案例目录与 ALX 工作簿版本属 C3-3）；全量测试与 GraphHopper 集成未跑。

* **下一步（待启动）**：C3-3 导出与界面（ALX 仿真导出取消 0.35 × s、Min = 再订货点、Safety stock = 用户填的安全库存、来源标注、按同案例 `bm_t1_single_chain` 重建 ALX 对标基线并新旧并排留证、策略配置表写入接口与界面）。

### P3.2 Slice C3-2b：需求依据补齐（BOM 消耗）+ 显式最低库存保底（2026-12-22）

* **触发与用户拍板**：C3-2 交付后暴露一个业务问题——含 BOM 的案例上 DOS 对工厂原料组合实际不可用（编译期日均需求只沿首选供货路径按**成品**传递，**不含 BOM 消耗**，工厂原料组合日均需求恒为 0，旧口径靠隐式回退 (s,S) 掩盖）。用户拍板「**② 为主、③ 补充**」：② 把 BOM 消耗（含多级）折算进工厂原料 / 半成品组合的日均需求，使 DOS 具备真实需求依据；③ 新增显式最低库存保底参数（零需求组合按保底补货，与「缺少需求依据」标注区分）。本轮是 C3-3 之前插入的一个补丁提交，版本数临时 +1；不改 ALX 导出、不改前端界面。

* **② 需求依据补齐**：`engine/des/compiler.py` 在订单传播之后先快照 `propagated = list(avg_daily)`，再**只在 FACTORY 站点**上从订单驱动的原始需求出发递归展开 BOM（`_BOM_EXPLODE_MAX_DEPTH = 16`，按路径 `seen: frozenset[int]` 做环保护），组件需求累加到同站点组件组合并继续展开其自身 BOM；**不跨站点**传递组件需求；快照避免把上一步折算出的组件需求当作独立需求重复展开。

* **③ 显式最低库存保底**：
  * 存储：新增独立表 `inventory_policy_floors`（Q8-A 新增表、不动既有 16 张表；列 `id / scenario_pk / facility_id / sku_id / min_stock_floor / source / notes / created_at / updated_at`，唯一约束 `(scenario_pk, facility_id, sku_id)`）；**不做迁移回填、不隐式生成**，保底只能由用户显式录入（`source` 默认 `user_entered`）；该表**不登记**为规范字段模型表，`tables-summary` 与对象树契约不变。
  * 解析：`min_stock_floor` 作为第 10 个 `RESOLVED_FIELDS` 字段，**仅独立配置级**（不参与站点默认 / 全局默认 / 运行级兜底继承，未配置时来源为 `not_configured`）；**不会激活**无基础行组合（Q2 红线）；负值按 0 并留 note。
  * 引擎：仅在 **DOS 且日均需求 ≤ `DOS_MIN_DEMAND_EPS`** 时生效——库存位置低于保底值即补到保底值，并按最小生产批量向上取整，**绝不读取基础行 s / S**；未配置保底时保持 Q4「不补货 + 标注缺少需求依据」；(s,S) 与 (R,Q) 忽略保底；有需求依据时保底不介入。
  * 标注：新增 `dos_floor_pairs` / `dos_floor_orders`，与 `dos_zero_demand_pairs` / `dos_zero_demand_skipped` 区分（前者「按显式保底补货」，后者「缺少需求依据，未触发」）。

* **自动化验证**：新增 `tests/test_p3c3_policy_demand_basis.py`（15 项）；核心回归 11 文件 **145 项**、DES 回归 3 文件 **26 项**、广域回归 5 文件 **20 项** 全部通过（失败 0 / 错误 0 / 跳过 0，退出码 0）；`ruff check` 本轮 11 个改动文件 `All checks passed!`；本轮无前端改动，**未执行 `npm run build`**（不记 PASS）。日志见 `docs/evidence/p3c3/`（说明见 `README-c3-2b.md`）。

* **基线对照（真实执行）**：以 `git worktree` 稀疏检出基线 `e1bf9fa`（C3-2）与当前工作树跑同一案例、同一组配置并逐叶节点比较——`ss` 连续、`rq` 连续、`ss` 7 天周期三组**逐位一致（0 处差异）**；`dos` 连续组 23 处差异，全部来自 ②：工厂原料组合获得真实需求依据后 DOS 恢复补料（订单准时率 0.5 → 1.0、完工 3 → 8 单、产量 387.63 → 1155.5、利润 33591.45 → 107643.1、持有成本 5159.0 → 14238.66），`dos_zero_demand_pairs` 由 `['PLT_01/RM_01']` 变为空。**口径提示**：该组与 C3-1 之前的隐式 (s,S) 回退版（利润 91690.6、持有 20371.72、库存均值 195.79）也不同——现在按真实 BOM 消耗补料，而不再按基础行 s=200 / S=600 备料，库存均值降至 128.19、持有成本下降约 30%，属口径变更而非回归。

* **旧库零破坏验证（真实执行）**：用基线 `e1bf9fa` 的 engine 构建真实旧库副本（37 张表、无保底表），在当前 engine 下完成**升级 / 契约 / 录入交接 / 删表降级**四向验证：保底表按需创建且为 0 行（不回填），既有 37 张表建表 SQL、列集合、行数全程不变，`inventory_policies` 逐行内容摘要不变，`tables-summary` 契约不含保底表，唯一约束拒绝重复行，新建应用实例（模拟交接）后录入仍在，删表后既有功能仍可用且下次访问自愈重建**空表**（删表会丢失保底配置行，回滚前需先备份）。脚本 `docs/evidence/p3c3/verify_floor_table_zero_impact.py` 只操作副本，结束时校验传入案例目录逐文件哈希未变。

* **已知限制**：保底仅独立配置级（未扩展到站点默认 / 全局默认 / 运行级兜底 / 模板，属「先小后大」的取舍）；保底仅对 DOS 零需求组合生效，不对 (s,S) / (R,Q) 或有需求依据的组合生效；② 不跨站点传递组件需求（跨站点半成品供给的组件需求不在本轮范围）；`inventory_policy_floors` 暂无写入接口与界面（属 C3-3）；本轮新增测试使用 `parallel_mode="serial"`，进程池（pickle）路径未单独验证；`inventory_policy_extensions` 仍缺 `order_up_to_S` / `dos_target_days` / `dos_rop_days` 列；`/des/optimize`、`/des/variation`、`/des/risk-analysis`、`/des/compare-scenarios` 仍未接入按组合计划；全量测试与 GraphHopper 集成未跑。

* **下一步（待启动）**：C3-3 导出与界面（ALX 仿真导出取消 0.35 × s、Min = 再订货点、Safety stock = 用户填的安全库存、来源标注、按同案例 `bm_t1_single_chain` 重建 ALX 对标基线并新旧并排留证、策略配置表与保底表的写入接口与界面）。

### P3.2 Slice C3-3a：ALX 导出取值、来源标注与阻断（2026-12-23）

* **本轮范围**：C3 第三次提交的**前半段（纯后端）**——ALX 仿真导出的库存策略取值口径、来源标注、fail-closed 阻断，以及 ALX 对标基线重建与新旧并排留证；**不含** C3-3b（策略配置写入接口与「策略管理」界面），本轮无前端改动、**未执行 `npm run build`**（不记 PASS）。

* **用户拍板**：取消 `0.35 × s` 且**不保留兼容开关**；Min = 再订货点、Max = 目标上限、Safety stock = **用户填的安全库存**；(R,Q) / DOS 遇到即**阻断导出并列出受影响组合**（fail-closed，不近似成 (s,S)）；C3-3 拆 C3-3a / C3-3b 分别验收；提交但不 push。

* **新增 / 改动**：`engine/exporters/alx_inventory_policy.py`（新增：解析、阻断判定、来源标注与 sidecar 写出）；`engine/exporters/alx_excel.py`（新增 `policy_config` 入参、入口 fail-closed、`Inventory` 段按解析值写、**删除 0.35 × s**、新增「被配置激活但不在既有覆盖范围内」的组合导出行、结尾写 sidecar）；`web/api/routers/runs.py`（导出端点传入情景策略配置、阻断返回 422 并列出组合、`fmt` 新增 `policy_sources`）；`tests/test_p3c3_alx_export_policy.py`（新增 13 项）。

* **口径落地**：① 导出行取值全部来自 `engine.inventory_policy` 的继承解析，与 DES 引擎同一套解析结果（导出无「运行请求」，运行级取模块默认，等价于基础行 (s,S) 语义）；② 组合枚举与引擎一致（DC + 工厂 × 全部 SKU，`has_base_row` 取自既有 16 表）；③ 行集合 = 基础行 ∪ 工厂×成品（未激活写 `InventoryPolicyOnDemand`，沿用旧行为）∪ 被配置激活的其余组合（新增能力），**无配置时基线工作簿不变**；④ 阻断条件三条——生效策略为 `rq` / `dos`、显式周期检查、组合已生效但缺 s/S，命中即抛 `AlxPolicyExportBlocked` 且**不写工作簿、不写 sidecar**；⑤ 来源标注写入工作簿旁 `<名称>_policy_sources.csv`（21 列，逐值记录取值级别与来源标记），**不改动 ALX 工作簿结构**；⑥ 保底与独立批量在 ALX 侧无等价映射，**只标注、不静默填 0**。

* **自动化验证**：新增 `tests/test_p3c3_alx_export_policy.py`（13 项）；导出器相关回归 7 文件 **37 项**、严格对标导出回归 **1 项**，合计 **51 项**全部通过（失败 0 / 错误 0 / 跳过 0）；`ruff check` 本轮 4 个改动文件 `All checks passed!`。日志见 `docs/evidence/p3c3/`（说明见 `README-c3-3a.md`）。

* **ALX 基线重建与新旧对照（真实执行）**：以 `git worktree` 稀疏检出基线 `9ec36ab`（C3-2b）为旧侧、当前工作区为新侧，同案例 `bm_t1_single_chain`、同模板导出严格 / 常规两版并逐表逐格比对——现有基线 vs 旧代码严格 **0 差异**（证明案例目录仍与官方构建器输出一致）、旧严格 vs 新严格 **0 差异**（**严格对标基线数值完全不变**）、旧常规 vs 新常规 **2 处差异且全部在 `Inventory` 安全库存列**（`J2 42 → 0`、`J3 70 → 0`，即取消 0.35 × s）。另在临时根目录做**全量重建核对**：8 个基准案例包 **113 个文件逐文件哈希一致**、8 个 ALX 输入 **0 差异**；确认无副作用后在主仓库正式重建，8 个工作簿各自新增来源标注 sidecar，重建后 `git status --porcelain` 仅剩本轮 4 个代码 / 测试文件。基线工作簿位于 `output/`（被 `.gitignore` 忽略），不入库。

* **导出端点**：`GET /projects/{pid}/scenarios/{sid}/export-alx` 新增 `fmt=policy_sources`；阻断时返回 **422**，`detail.blockers` 逐条给出 `facility_id / sku_id / reason`。

* **本轮自行决定（可回退，待用户确认）**：**显式周期检查也阻断导出**——ALX `Periodic Check` / `Period` / `First Periodic Check` 列语义未在 ALX 3.4.3 实跑核对，导出固定写连续检查会与 Anylo 不一致；若用户更希望「按未验证映射导出并标注」，改 `engine/exporters/alx_inventory_policy.py` 中一处判断即可。sidecar 落地形式（工作簿旁同名 CSV + `fmt=policy_sources`）同属可回退的默认选择。

* **已知缺口**：未配置组合 Anylo 侧是「不补货」而导出仍写 `InventoryPolicyOnDemand`（等价性未核对；ALX `InventoryPolicyNoReplenishment` 样本仅 1 个文件，本轮不改）；DC × 成品无基础行且未被激活时仍不写任何行；ALX 对「Min 与 Safety stock 大小关系」的约束未核对（安全库存大于再订货点时在 sidecar 提示）；`inventory_policy_extensions` 仍缺 `order_up_to_S` / `dos_target_days` / `dos_rop_days` 列；`/des/optimize`、`/des/variation`、`/des/risk-analysis`、`/des/compare-scenarios` 仍未接入按组合计划；`safety_stock_mean` KPI 仍取再订货点均值；进程池（pickle）路径未单独验证；全量测试与 GraphHopper 集成未跑。

* **下一步（待启动）**：C3-3b 策略配置写入接口与独立页面「策略管理」（本期仅库存：按站点 × 产品编辑独立配置——策略类型 / 再订货点 / 安全库存 / 独立批量 / 保底，支持恢复继承与逐项来源徽标；默认值与运行级兜底只读展示；不做策略库模板写入、不做试算图、不做批量应用；含 UI 取证）。

### NO-First Phase 1：删支线、6 页导航与 P3.3 运行前输入硬门禁（2026-12-24）

* **范围与基线**：按 `docs/no-first-architecture-v2.md` 与本轮任务书执行 Phase 1（步骤 0–3）。步骤 0 将 `feat/p3-2-data-studio-ab`（实际顶端 `58eb244`，比任务书多 1 个文档提交）合入 `main`，合并提交 `9db6b30`，附注标签 `archive/pre-no-first-v1` 指向该提交，并从 `main` 建 `refactor/phase1-no-first-cleanup`；**全部仅本地，未 push**，重构分支本轮无提交。

* **步骤 1（删支线）**：先按红线汇报 4 处实质冲突并经用户拍板（orchestrator 迁移、`OperationalSnapshot` 迁入 `engine/sop/contracts.py`、6 个测试同步改造、阻尼与 5 天工作制迁入 `engine/no/modules/capacity_damping.py`），再删除 Simio L2、运营数字孪生、旧厂际快循环共 21 个文件及对应路由、测试与前端页面；未建 `legacy/`。

* **步骤 2（6 页导航）**：一级导航收口为「决策总览与方案对比 / 模型数据与体检 / 路网与绿地选址（GFA）/ 网络优化与 S&OP（NO）/ 风险仿真压测（DES）/ 批跑自动化与治理」，分「决策与数据」「规划、压测与治理」两组；删除 3 个下线页面并清理 import、路由、invalidate 与客户端方法。

* **步骤 3（P3.3 硬门禁）**：Q8-A 只新增 `scenario_confirmations` 表；`engine/run_gate.py` 提供输入哈希（版本 `p33-input-v1`）、情景校验、门禁判定与确认；`web/api/run_gate.py::enforce_run_gate` 不接受任何跳过或强制参数；14 个运行入口已挂门禁；新增 `GET .../run-gate` 与 `POST .../confirm`；前端工坊状态条、NO / DES 门禁条与一键跳回出错单元格已接入。

* **自动化验证**：`pytest tests -q -p no:cacheprovider` 全量 **286 项 / 1 失败 / 0 错误 / 0 跳过**（38 个测试文件），新增 `tests/test_p33_run_gate.py` 22 项全通过；`ruff check .` 为 `All checks passed!`；`npm run build` 退出码 0。唯一失败为 `tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`（GraphHopper 容器 `Exited (143)`、`localhost:8989/health` 不可达），失败断言未改动、未记 PASS。日志 `docs/evidence/phase1/pytest-full-2026-12-24.log` 与同名 `.xml`。该环境失败已于 2026-12-25 单独重跑通过，见「路网测试重跑」条。

* **旧库三向验证**：真实旧库副本升级 / 回滚 / 再升级 / 重建 **16 PASS / 0 FAIL**，源库 SHA-256 前后一致（`docs/evidence/phase1/q8a-real-old-db-three-way.md`）。

* **UI 逐项证据**：Playwright-core + Edge headless，隔离库 + 真实 `sandbox_24w` 案例副本 + 独立 uvicorn 8021，共 9 轮；最终轮 **45 PASS / 0 FAIL / 0 INFO**，`consoleErrors=0`、`pageErrors=0`。过程中修复三处真实缺陷：门禁报告被编辑态清空、跳转焦点在只读态丢失、默认「精简核心列」下目标列不渲染。复核阶段另将左侧导航「网络优化与 S&OP」改为短文案显示（右侧保留 `NO` 徽标）并重采第 9 轮证据。证据见 `docs/evidence/phase1/ui/`，最终轮日志为 `p1_gate_run9.log`。

* **文档同步**：`data/README.md`（删除 `data/simio_template/` 并加下线说明）、`output/README.md`（移除 Simio 交换目录描述、注明求解链迁移）；其他文档的过期引用未改，清单见 `docs/evidence/phase1/residual-search.md`。

* **偏离与处置**：旧快循环求解链迁为 `engine/sop/interplant.py` 与 `engine/sop/fast_loop.py` 以保留 `/runs/monte-carlo` 与 calibrator，Phase 1 暂留、登记为 Phase 2 `NO-L1` 承接后即刻删除；`test_m23_orchestrator.py` 保留并改导入、`test_m41_api.py` 第 3 段直接调用保留求解器；库存策略配置四表只进哈希、不进 ERROR 校验，补登记规范字段规则排入 Phase 2 初期独立小任务。

* **复核拍板（2026-12-25）**：① 门禁维持只阻断 `ERROR`、`csv_sync_pending`、未确认与 `DATA_CHANGED`，本地未回写编辑不阻断（本文件红线措辞已同步为该口径）；② 迁至 `engine/sop/` 的旧求解链 Phase 1 暂留以保住现有调用链，Phase 2 `NO-L1` 承接后即刻删除；③ 不挂门禁入口清单认可、保持不变；④ 库存策略配置四表补登记规范字段规则，排入 Phase 2 初期独立小任务，不阻塞本轮收尾；⑤ 其他文档过期引用留待 Phase 2 统一处理（活跃主文档更新指向 `docs/no-first-architecture-v2.md`，旧阶段文档顶部加归档声明，不逐行重写）；⑥ 左侧导航「网络优化与 S&OP」改为短文案显示并重新构建通过；⑦ GraphHopper 恢复后单独重跑 `tests/test_routing_and_gfa.py`，结果见下条。

* **路网测试重跑（2026-12-25）**：`anylo-graphhopper` 恢复健康（`/health` 返回 200）后单独执行 `pytest tests/test_routing_and_gfa.py -q -p no:cacheprovider`，junit 权威结果 **5 项 / 0 失败 / 0 错误 / 0 跳过**，总耗时 3524.234 秒；全量回归中唯一的失败项已解除。证据 `docs/evidence/phase1/pytest-routing-rerun-2026-12-25.xml` 与同名 `.log`。

* **交付报告**：`docs/phase1-no-first-delivery.md`（含 5 项验收材料与红线自查）。

### NO-First Phase 2：渐进式 NO 引擎（L0→L3）与 Phase 1 承接事项（2026-12-25 启动）

* **范围与基线**：按 `docs/no-first-architecture-v2.md` §3、§6 执行——用模块化 `engine/no/` 逐层替代 `engine/sop/planner.py`（2,126 行单体），并承接 Phase 1 拍板的三项事项（NO-L1 承接后删除旧求解链、库存策略配置四表补登记、文档清理）。基线 `main@56c336d`（Phase 1 合并提交，已推送 `origin`）；工作分支 `refactor/phase2-no-engine` 从 `main` 新建。本轮范围与提交策略的提问超时未应答，按「最小可回退」只做 2.0 准备小任务，**改动仅在工作树，未提交、未推送**。

* **子阶段与独立验收门槛**（与架构文档 §3.3 / §6 一致；每层完成后停下复核，不自行推进下一层）：

  | 子阶段 | 内容 | 独立验收门槛 |
  | :--- | :--- | :--- |
  | 2.0 准备 | 四表补登记字段规则；文档归档声明与口径提示；本计划登记 | 相关测试与 `ruff` 全绿；真实旧库只读试校验零 ERROR 且源库哈希不变 |
  | 2.1 NO-L0 | `ir.py` / `contracts.py` / `module_base.py` / `kernel.py`（< 400 行）/ `compiler.py` + L0 三模块 `flow_balance`、`demand_fulfillment`、`inventory_carry` | 3 节点 × 2 周期 Excel 手算守恒基线误差 < 1e-6；支持厂际直发、总仓→分仓→客户任意跳数与越库 |
  | 2.2 NO-L1 | L0 + `bom_production`、`shift_capacity`、`warehouse_capacity`、`transport_pools`、`rolling_stability`（**切流推迟**：按 2026-12-25 拍板，本层不删 `engine/sop/interplant.py` / `fast_loop.py`） | 与 `tests/test_m_s1_sop_18m.py`、`tests/test_p32_damping_materials_granularity.py` 同输入口径一致（双引擎并行对账已通过）；路由切换与旧求解链清理推迟到 NO-L2 + NO-L3 完整覆盖后一次性原子执行 |
  | 2.3 NO-L2 | L1 + `facility_open_close`、`assets_constraints`、一等公民表 `facility_capacity_tiers`、`tightener.py`（自动紧界 Big-M）、Top-K 候选解池（`NoRunConfig.solution_pool_size`）与 GFA→`Consider` 转换 | GFA 候选点一键导入 `Consider` 并完成开闭择优；跨期开闭无「先开后用」违背；`Initial/Closing Cost` 仅切换当期计提一次、`Other Cost` 随 Open 状态按期计提；至少 1 个 ALX NO 标杆场景对账 |
  | 2.4 NO-L3 | L2 + `custom_constraints`、`tariffs_and_finance`、`piecewise_pricing` | 声明式 MOQ / 单源 / 份额 / 碳排约束免改 Python 代码生效；`kernel.py` < 400 行 |
  | 2.5 收口 | Q8-A 11 张 NO-L2/L3 表持久化 + P3.3 门禁升级；`compiler_l3` + 周/月混合桶 + `Min Throughput`；`/api/sop/*` 切流至 `engine/no/` 并退场 `planner.py` / `interplant.py` / `fast_loop.py` | 真实旧库副本三向验证（只增新表、旧表零变化）；既有 L0/L1/L2 指纹逐字节不变；切流前后数值差异逐项量化、**严禁静默改断言**；`kernel.py` < 400；停在 Phase 2 终验点（未获确认不提交、不推送、不合入 `main`） |
  | 后处理 | `postprocess/path_reconstructor.py`（端到端全路径四张视图）、`postprocess/kpi_gate.py`（已存在） | 可与 L0 / L1 并行；客户 / 产品全链路毛利视图与四张视图口径自洽 |

* **红线承接**：单一规则真相源（新增实体一律先登记 `engine/schema_registry.py`，由 `engine/validation_service.py` 统一执行）；Q8-A 零破坏持久化（只新增独立表，并在旧库副本验证升级 / 回滚 / 重建）；零案例硬编码（`tests/test_engine_decoupling.py` 保持通过）；禁止静默退化（GraphHopper fail-closed、运行门禁无旁路、`kpi_publishable=False` 不当作可发布结果）；文档与实现同步。

* **2.0-a 库存策略配置四表补登记字段规则（已完成，待复核）**：
  * `engine/schema_registry.py` 新增 `inventory_policy_templates` / `inventory_policy_assignments` / `inventory_policy_extensions` / `inventory_policy_floors` 四张表的**字段级**规则（类型 / 必填 / 枚举 / 范围 / 主键），字段集合与仓储层加载列（`_POLICY_*_COLUMNS`）逐列一致；枚举一律引用本模块常量（`INVENTORY_POLICY_TYPES` / `INVENTORY_REVIEW_MODES` / `INVENTORY_ASSIGNMENT_SCOPES` / `INVENTORY_VALUE_SOURCES`）；新增 `POLICY_CONFIG_TABLE_NAMES`。
  * **不登记**跨字段与按策略类型的参数完整性规则（规格「差异方案」未定稿，不凭实现推定）；**不声明外键**（四表按（站点, 产品）与 `inventory_policies` 复合关联，现有单字段外键机制表达不了）；四表**不加入** `APPROVED_TABLE_NAMES`（首期批准范围与 `validate_bundle` 口径不变）。
  * `web/api/routers/projects.py` 的 `tables-summary` 跳过四表：已建库但暂不纳入工坊，既不计入库表清单，也不报成「已登记但未建库表」（写入接口与界面属 C3-3b）。
  * 既有反向断言同步更新：`tests/test_p3c3_policy_storage.py`、`tests/test_p3c3_policy_demand_basis.py`；`tests/test_p32_data_studio_api.py` 增加「四表不出现在汇总」断言；新增 `tests/test_p2_policy_config_registry.py`（10 项）。
  * 验证：6 个相关测试文件 **104 项全部通过**（失败 0 / 错误 0 / 跳过 0）；`ruff check` 6 个改动文件 `All checks passed!`；真实旧库（`output/project.sqlite`，SHA-256 `dc4534eb…`）在副本上只读试校验：扩展表 8 行、其余三表 0 行，**ERROR 0 / WARNING 0 / INFO 0**，源库哈希前后一致，内存内反例触发 `E_ENUM` / `E_RANGE`（证明规则确实执行）。证据 `docs/evidence/phase2/policy-config-registry-real-db.log` 与脚本 `verify_policy_config_registry_real_db.py`。
  * **未接线**：四表仍只进运行门禁输入哈希，**未接入 ERROR 校验**——接线会改变阻断语义，待用户拍板。
  * 已知限制：分配表主键含可空的 `facility_id`，字段模型的重复键检查会跳过含空键值的行，唯一性由数据库唯一约束兜底；`docs/evidence/p3c3/verify_floor_table_zero_impact.py` 中「保底表未登记」的断言是登记前口径，重跑会失败（历史证据按原样保留，未回改）。

* **2.0-b 文档清理（已完成，待复核）**：按 Phase 1 拍板⑤，旧阶段设计文档 `docs/phase3-design.md`、`docs/phase4-design.md`、`docs/phase5-design.md`、`docs/phase6-design.md` 顶部加**归档声明**；活跃主文档 `docs/consultant-workbench-manual.md`、`docs/customer-trial-guide.md`、`docs/case-study-sandbox.md`、`docs/roadmap.md`、`docs/p3-2-data-studio-redesign-spec.md`、`docs/p3-input-experience-handoff.md` 顶部加**口径提示**并指向 `docs/no-first-architecture-v2.md`；不逐行重写；`docs/evidence/p31/*.log` 与 `docs/p3-1-*.md` 历史证据按原样保留。

* **2.0 验收（真实执行）**：`pytest tests -q -p no:cacheprovider --ignore=tests/test_routing_and_gfa.py` **291 项 / 0 失败 / 0 错误 / 0 跳过**（38 个测试文件，含本轮新增 10 项，总耗时 712.311 秒，junit 权威计数），证据 `docs/evidence/phase2/pytest-2.0-full-no-routing.xml` 与同名 `.log`；`ruff check .` 为 `All checks passed!`；本轮无前端改动，**未执行 `npm run build`**（不记 PASS）；`tests/test_routing_and_gfa.py` 本轮未重跑（改动不涉及路网链路，其 2026-12-25 重跑结果仍有效）。

* **2.0 复核拍板（2026-12-25）**：阶段状态记为「**2.0 带条件通过，开发可进入 2.1**」。
  * 条件：补一次依赖完整环境下的独立测试复跑。复核方环境缺 `fastapi` / `sqlalchemy` 等依赖，测试收集失败属环境问题、不记为代码失败；送审 JUnit 已核对为 **291 项 / 0 失败 / 0 错误 / 0 跳过**。
  * ① 同意提交 2.0 检查点：本地提交 `21d8099`（21 个文件，+1031 / −5），**未推送**。
  * ② 四表本轮**不接入**运行门禁 ERROR 校验（未开放工坊写入、未进首期批准范围）。新增两条约束：C3-3b 写入接口落地时必须先执行四表字段校验与跨字段校验；四表正式开放编辑前必须决定是否纳入运行门禁，若运行入口开始直接消费用户可编辑的四表数据，则门禁接线应提前完成。
  * ③ 同意进入 2.1 NO-L0，范围边界：只新增 `engine/no/` 的 L0 结构与三类 L0 模块；不删除 `engine/sop/interplant.py` 与 `engine/sop/fast_loop.py`；不切换 `/api/sop/*` 默认路由；不改库存四表写入语义；不扩大工坊可编辑范围；不改运行门禁规则；不引入案例专属硬编码。
  * 2.1 独立验收必须覆盖：3 节点 × 2 周期手算守恒基线、厂际直发、总仓→分仓→客户多跳、越库、误差 < 1e-6、`kernel.py` < 400 行、结果可重复且输入输出证据绑定。
  * 遗留观察：复核方环境缺依赖（环境问题）；`docs/evidence/phase2` 日志含本机绝对路径，作为分发材料前需脱敏；四表暂从 `tables-summary` 隐藏的兼容策略须在 C3-3b 完成时重新验收。

* **2.1 NO-L0 实施（2026-12-25，未提交，待复核）**：
  * **范围自检**：只新增 `engine/no/` 的 L0 结构与三类 L0 模块；未删除 `engine/sop/interplant.py` / `engine/sop/fast_loop.py`；未切换 `/api/sop/*` 默认路由；未改库存四表写入语义；未扩大工坊可编辑范围；未改运行门禁规则；无案例专属硬编码（`tests/test_engine_decoupling.py` 在全量回归中通过）。
  * **新增文件**：
    * `engine/no/ir.py`（132 行）：不可变 IR（`NoPeriod` / `NoNode` / `NoArc` / `NoDemand` / `NoInventory` / `NoModelInput`）、规范 JSON 与 SHA-256 输入指纹。
    * `engine/no/contracts.py`（121 行）：`NoRunConfig`（构造即校验）与 `NoPlanResult`（成本分解、诊断、假设、指纹、`kpi_publishable=False`）。`OperationalSnapshot` 仍留 `engine/sop/contracts.py`，按 NO-L1 计划迁移。
    * `engine/no/module_base.py`（210 行）：`NoModelModule` 协议、`NoModuleResult`、`NoBuildContext`（IR 派生索引、5 个决策变量族、约束与目标登记辅助）。
    * `engine/no/kernel.py`（188 行，红线 < 400 行）：统一管线「建变量 → 建约束 → 建目标 → 求解 → 提取」，不含任何业务公式；INFEASIBLE 时调 `compute_iis()` 转中文诊断。
    * `engine/no/compiler.py`（517 行）：CaseBundle 或表名字典 → IR，含期限映射、单件成本折算、稀疏化剪枝、fail-closed 校验与显式假设清单。
    * `engine/no/modules/flow_balance.py`（165 行）/ `demand_fulfillment.py`（111 行）/ `inventory_carry.py`（73 行）：L0 三模块。
    * `engine/no/__init__.py`、`engine/no/modules/__init__.py`：docstring 与导出同步。
    * `tests/test_no_l0_engine.py`（20 项）、`docs/evidence/phase2/no-l0/verify_no_l0_acceptance.py`（取证脚本）。
  * **L0 建模口径（已在 IR 假设清单与结果包中显式披露，待用户确认）**：
    * 供给：入度为 0 的非需求站点视为供给源，期内供给无限、不含采购成本。
    * 运输：按单件变动成本线性计价——`PER_KG_WITH_MIN` 取 `rate_per_kg × 单件重量`（最低收费未计入）；`FIXED_PER_TRIP` / `DISTANCE_AND_FIXED` 按整车满载折算单件（需 `capacity_weight_kg > 0`，否则 fail-closed）；整车趟次与运力池属 NO-L1。
    * 时效：忽略 `transit_hours`，期内发货即期内到货。
    * 容量：车道与站点容量未建模。
    * 需求：默认硬约束；`allow_unmet_demand=True` 时按缺货惩罚计价，可选服务下限。
    * 持货：期末库存 × 年费率 × 货值 × 计划期天数 ÷ 365（与 `planner.py` 的「÷ 12」月度口径在 NO-L1 对账时统一）。
    * 越库：`CROSS_DOCK` 按中转节点处理，允许持货并计成本，不强制零库存。
    * 边界 fail-closed：需求超出计划期、需求站点有出向车道或期初库存、SKU / 站点未登记、允许缺货但无惩罚、趟次费率缺整车载重，均显式报错。
  * **验收结果（真实执行）**：
    * `pytest tests/test_no_l0_engine.py` **20 项全部通过**。
    * 全量回归 `pytest tests -q -p no:cacheprovider --ignore=tests/test_routing_and_gfa.py` **311 项 / 0 失败 / 0 错误 / 0 跳过**（652.242 秒，junit 权威计数，= 2.0 的 291 项 + 本轮 20 项），同时满足 2.0 复核条件「补一次依赖完整环境下的独立测试复跑」。
    * `ruff check .` 为 `All checks passed!`；本轮无前端改动，**未执行 `npm run build`**（不记 PASS）。
    * 取证脚本 **33 / 33 项通过**：3 节点 × 2 周期手算基线（目标 166.438356164 = 运输 150 + 持货 16.438356164）、厂际直发（250）、总仓 → 分仓 → 客户多跳（560）、越库（280），误差均 < 1e-6 且逐点守恒通过；两次运行输入 / 输出指纹一致，输入变化后指纹同步变化；`kernel.py` 188 行；不可行场景输出中文 IIS 诊断。
    * 证据：`docs/evidence/phase2/no-l0/`（`summary.md`、`input-*.json`、`output-*.json`、`handcalc-baseline.xlsx`、`pytest-2.1-full-no-routing.xml` 与同名 `.log`）。
  * **收口与遗留**：2.1 已按用户授权提交 `0b065de`（26 个文件，+4555）并推送 `origin/refactor/phase2-no-engine`；L0 口径经 2.1 独立验收认可后进入 2.2；`postprocess` 门禁在 2.2 接入（L0 结果包在 2.2 之前固定 `kpi_publishable=False`）；`docs/evidence/phase2` 日志仍含本机绝对路径。

* **2.2 NO-L1 实施（2026-12-25，已通过独立验收并按拍板收口）**：
  * **范围自检**：只新增 `engine/no/` 的 L1 结构与 5 个 L1 模块；**未删除** `engine/sop/planner.py` / `interplant.py` / `fast_loop.py`；**未切换** `/api/sop/*` 默认路由；未改库存四表写入语义；未扩大工坊可编辑范围；未改运行门禁规则；无案例专属硬编码（`tests/test_engine_decoupling.py` 通过）。**收口阶段按用户授权提交并推送**（见 2.2-e）。
  * **2.2-a 内核扩展加固（先于 L1 模块落地）**：
    * `NoBuildContext.add_objective` 改为按变量累加系数（`_objective_terms` + `objective_terms()`），`kernel.py` 在全部模块 `register_objective` 之后统一写入求解器目标，杜绝多模块对同一变量设系数互相覆写（`engine/sop/solver_backend.py` 的 `SetCoefficient` 为覆盖语义）。
    * 新增节点平衡项登记 `add_balance_term` / `balance_keys` / `balance_terms` / `declare_balance_row`（重复声明抛 `RuntimeError`）/ `finalize_balance_rows`（仅为有项的键建行），`kernel.py` 在全部 `register_constraints` 之后调用；`flow_balance.py` 重构为 `_declare_node_rows` / `_declare_sink_rows`，按 `holding_pairs()` 判定持货。
    * 新增 `tests/test_no_l1_kernel.py`（4 项）。
  * **2.2-b L1 实现**：
    * `bom_production.py`：制造资质边 Deny by Default；生产产出 +1、BOM 耗用按 `component_qty / yield_rate` 以**负系数**注入 `(site, sku, period)` 守恒；采购按 `supply_edges` 注入工厂原料守恒（不经车道，上界取 `max_monthly_capacity_qty`）；BACKUP 角色加 `0.01 × priority_rank` 元/件优先序微调。
    * `shift_capacity.py`：`production_shift_tiers`（`DEFAULT` 与期间专属行回退）、5 天工作制与有效产能系数推导、增开班次、加班与委外；`integer_shifts=True` 时 `requires_mip=True`。
    * `warehouse_capacity.py`：库容峰值（`intra_month_peak_factor`）、出入库吞吐、溢流外租，以及 **`CROSS_DOCK` 期末库存 = 0 硬约束**（落实 2.1 遗留②）；非严格模式下 `WSLK` 惩罚 120000 元/托并计入「诊断松弛惩罚」。
    * `transport_pools.py`：长协固定运力池与现货外协运力池、满载折算（装载率下限 0.2）；`pool_covered_arcs` 为编译器与模块共用的覆盖规则。
    * `rolling_stability.py`：锁定期已确认工单、冻结区、防抖动惩罚、产能调整阻尼（复用 `capacity_damping.py`）；`OperationalSnapshot` 等 5 个快照类迁入 `engine/no/contracts.py`（`engine/sop/contracts.py` 改为再导出）。
    * `compiler_l1.py`（`attach_no_l1`）：以 `dataclasses.replace` 在 L0 IR 上追加 L1 段；fail-closed；制造/采购工厂从 L0 免费供给源**降级为 transit**；被运力池覆盖的车道单件成本置 0（`cost_basis=POOL_BASED`）；同一 `CaseBundle` 可喂两套引擎。
    * `postprocess/kpi_gate.py`：新增 `no_materials_without_supply_info` 与 `evaluate_no_kpi_gate`，`kernel.py` 在 `_build_solved_result` 合并多模块 `relaxations`（累加非空片段）并写入真实 `kpi_publishable` / `kpi_gate_reason`；未求解结果写 `kpi_publishable=False` 与中文原因。
    * 持货显式口径：`NoRunConfig.holding_day_count_basis`（默认 365，校验 > 0），`compiler.py` 用它替代常量；默认 365 时**保持 L0 原措辞不变**（不改 2.1 输入指纹与证据绑定）。落实 2.1 遗留①。
    * `kernel.py` 新增 `default_l1_modules` / `default_modules_for`：IR 含任一 L1 要素时走 L1，否则与 L0 完全一致。
  * **2.2-c 双引擎并行对账（先并行对账，未切流）**：受控 3 个月案例（1 供应商 / 1 工厂 1 产线 / 1 仓 / 1 客户，需求 80 / 140 / 100，需求 320 > 基础产能 300 必须动用产能弹性），同一个 `CaseBundle` 分别喂旧链 `solve_sop_plan`（`mip_optimal` + `strict_hard_constraints` + `require_full_demand_fulfillment`）与 NO-L1（`holding_day_count_basis` 分别跑 360 与 365）。报告 `docs/evidence/phase2/no-l1/reconciliation.md`：
    * 逐项一致：逐期产量、逐期送达量、干线发运总量、产线使用工时、运力池长协托盘合计、持货 + 装卸（剔除 NO 工厂出库装卸）、持货单件成本（basis=360 vs 旧链 ÷12）——最大绝对偏差均为 **0.0**。
    * 两类**已量化**的结构性差异：旧链采购单价固定叠加 1.5 元/件入厂物流附加（640 件 → **960.00 元**）；NO 对工厂干线发运计出库装卸费而旧链只约束不计费（**192.00 元**）。旧链 26,946.67 元 vs NO(360) 26,178.67 元，差 −768.00 = −960.00 + 192.00，**解释后残差 −0.0033 元**（旧链报表两位小数舍入）。
    * ÷365 vs ÷12：basis=360 时 30/360 = 1/12，单件月持货成本与旧链逐项相同；basis=365（默认）按核对因子 `360/365 = 0.9863013698630136` 缩放（实测 `|NO(365) − NO(360) × 因子| = 0.0`），本例持货 40.00 → 39.45 元。**NO 保留 ÷365 精确口径，未退回写死 ÷12**。
    * 成本中性的等价最优解：M01 的 20 件旧链留 `DC_1`、NO 留 `FAC_1`（两地持货单价相同、现货按托线性计价），逐期干线发运与库容峰值存放站点不同，总量与总成本一致。
    * NO 侧结果 `OPTIMAL`、`kpi_publishable=True`、`kpi_gate_reason=""`，目标值自检偏差 ≤ 3.7e-12；指纹：basis=360 输入 `73f48fde…` / 输出 `daf18e47…`，basis=365 输入 `60ec0a45…` / 输出 `eda12393…`。
  * **2.2-d 验收结果（真实执行）**：
    * NO 侧 **48 项全绿**（L0 20 + 内核加固 4 + L1 24，含收口新增的零持货披露单测）；含 `tests/test_engine_decoupling.py` 的 **52 项 / 0 失败 / 0 错误 / 0 跳过**（7.900 秒）。
    * 全量回归 `pytest tests -q -p no:cacheprovider --ignore=tests/test_routing_and_gfa.py` **339 项 / 0 失败 / 0 错误 / 0 跳过**（770.488 秒，junit 权威计数，= 2.1 的 311 + 本轮 28）。
    * `ruff check .` 为 `All checks passed!`；本轮无前端改动，**未执行 `npm run build`**（不记 PASS）。
    * `kernel.py` 274 行（红线 < 400）；`tests/test_routing_and_gfa.py` 本轮未重跑（改动不涉及路网链路）。
    * 证据：`docs/evidence/phase2/no-l1/`（`verify_no_l1_reconciliation.py`、`case/`、`reconciliation.json`、`reconciliation.md`、`pytest-2.2-no-engine.xml`、`pytest-2.2-full-no-routing.xml` 与同名 `.log`）。
  * **本轮修正的缺陷与口径更新**：
    * BOM 耗用符号错误（初版以正系数注入守恒，原料被「生产」而非消耗）→ 改为负系数。
    * `relaxations` 表被后到空表覆盖（松弛实际使用但门禁仍判可发布）→ 改为累加非空片段，并把松弛惩罚计入「诊断松弛惩罚」科目。
    * L1 单测 4 处用例设计缺陷（无意义 `pytest.raises` 残留、清空全部资质边导致模型不可行、阻尼用例需求方向、持货单价取行错位）已修。
    * `tests/test_no_l0_engine.py::test_l0_result_is_reproducible_and_evidence_bound` 的 `kpi_publishable` 断言由 `False` 改为 `True` 且 `kpi_gate_reason == ""`（门禁接入后的预期行为变化）。
    * `compiler_l1.py`：L1 语义确实取代 L0 假设时改写对应假设文本（工厂降级为 transit → 改写「免费供给源」；提供运力池 → 改写「按单件变动成本线性计价」；存在 `CROSS_DOCK` → 改写「越库允许持货」）；**L0 编译器未改动**，2.1 指纹与证据绑定不受影响。
  * **2.2-e 收口（按用户拍板，2026-12-25）**：
    * **六项口径全部按 NO 透明规范口径冻结，不迁就旧链隐藏硬编码**：①③ 采购与委外**不叠加**旧链硬编码的 1.5 元/件入厂物流附加；② **保留** NO 的工厂出库装卸计费（单价为 0 时自然不计费）；④ **不补齐**旧链持货成本硬编码下限（0.2 / 0.08 / 0.3）；⑤ **认可**需求挂在客户站点；⑥ **认可**无库存策略的原料/半成品按 0 计持货，并要求在 `assumptions` 与 `warnings` **均**显式列出涉及的 `(site, sku)`。
    * 第 ⑥ 项落地：`NoBuildContext.zero_holding_pairs()`（返回已登记持货但无库存策略的组合）+ `kernel.py::_zero_holding_notes`，在全部模块 `register_variables` 之后同时写入结果包 `assumptions` 与 `warnings`（已求解 / 未求解两条结果构造路径均覆盖）；新增单测 `test_l1_zero_holding_pairs_are_disclosed_in_assumptions_and_warnings`（断言默认 L1 案例下 `(DC_1, RM_1)` 在两处均出现、且其持货单价为 0）。
    * 修正一处实现缺陷：警告文本在返回时缺尾逗号，被当作字符串而非单元素元组，`warnings.extend` 逐字符扩展（由新增单测捕获）；修正后 `reconciliation.json` 两链 `warnings` 各含一条 `以下 (site, sku) 没有库存策略…：(DC_1, RM_1)`。IR 未变，**输入/输出指纹与对账报告完全一致**（重跑对账脚本已核验：basis=360 输入 `73f48fde…` / 输出 `daf18e47…`，basis=365 输入 `60ec0a45…` / 输出 `eda12393…`）。
    * **切流与旧链暂留**：本轮**不切 `/api/sop/*` 路由、不删 `planner.py` / `interplant.py` / `fast_loop.py`**，待 NO-L2 + NO-L3 完整覆盖 S&OP 现有能力后一次性原子切流与清理。
    * 2.2 全部代码、测试、对账报告与本计划登记提交到 `refactor/phase2-no-engine` 并推送远端，保持干净基线后启动 2.3。
  * **遗留 / 未做**：
    * 双引擎对账**未覆盖**：委外、`CROSS_DOCK` 期末零库存、锁定工单 / 冻结区 / 防抖动 / 产能阻尼、库容溢流（均由 L1 单测覆盖）；安全库存、供应商份额上下限 / MOQ、停线停供事件、周桶粒度、收入与毛利按 NO-L3 与后续阶段处理。
    * 零持货组合仍**不 fail-closed**（按 0 计价并双处披露），如需硬门禁留待后续阶段决定。
    * `docs/evidence/phase2` 日志仍含本机绝对路径，作为分发材料前需脱敏。

* **2.3 NO-L2 实施（2026-12-25，已通过独立验收并按拍板收口）**：
  * **范围自检**：只新增 `engine/no/` 的 L2 结构（`tightener.py`、`solution_pool.py`、`compiler_l2.py`、`gfa_bridge.py`、`modules/facility_open_close.py`、`modules/assets_constraints.py`）与 `engine/schema_registry.py` 的 L2 规则登记；**未删除** `engine/sop/planner.py` / `interplant.py` / `fast_loop.py`；**未切换** `/api/sop/*` 默认路由；未改库存四表写入语义；未扩大工坊可编辑范围；未改运行门禁规则；无案例专属硬编码（`tests/test_engine_decoupling.py` 通过）。**收口阶段按用户授权提交并推送**（见 2.3-h）。
  * **2.3-a 规范字段登记（单一真相源）**：`engine/schema_registry.py` 登记 `site_facility_options`（`inclusion_type` INCLUDE / CONSIDER / EXCLUDE、`initially_open`、`initial_cost`、`closing_cost`、`other_cost_per_day`）、`assets_constraints`（资产组、站点列表、期间范围、`min_open` / `max_open`）、`facility_capacity_tiers`（站点、档位名、容量上限、一次性 CapEx、按期维护固定费）三张表的字段级规则；按 Q8-A 口径**本轮只登记规则、不建 ORM / DB 表、不改既有库表列**，三张表由案例数据包（bundle）直接提供同名列 DataFrame。
  * **2.3-b `tightener.py` 自动紧界 Big-M**：按「需求上界（自该期累计需求 + 期初库存）× BOM 展开系数」与「物理上限（库容 / 出入库吞吐 / 产线可用工时 × 最快速率 / 供应边期间上限 / 最大仓容分档，按最大每托件数折算为件）」取小，为流入、流出、期末持货、自产、采购、委外与源点供给推导站点级 Big-M，**禁止全局 `1e9`**；每条紧界的取值与依据写入结果包 `tight_bounds` 明细表，`tightener_notes` 记录退化情形（缺 `units_per_pallet` 时只用需求上界、BOM 存在环时退化为保守上界）。
  * **2.3-c `facility_open_close.py`（`requires_mip=True`）**：三态纳入（INCLUDE 强制开、EXCLUDE 强制关、CONSIDER 由模型决定；未登记站点视为常开、不建变量）；跨期状态转移 `open[s,t] − open[s,t−1] = opened[s,t] − closed[s,t]`（首期用 `initially_open`）且 `opened + closed ≤ 1`；**`Initial Cost` / `Closing Cost` 只在状态切换当期计提一次**，`Other Cost` 按当期天数在 `Status = Open` 时计提、关仓当期停止（对齐 §8.3 实测口径）；关闭站点的流入 / 流出 / 期末持货 / 自产 / 采购 / 委外全部与 `open[s,t]` 联动归零；`facility_capacity_tiers` 互斥 0-1 档位变量（选中即生效该档容量上限 + 首次生效当期一次性 CapEx + 按期维护固定费；有档位站点跳过 `warehouse_capacity` 自有库容行）；输出对齐 ALX 语义的 `site_state` / `other_costs` / `operating_sites` / `capacity_tiers` / `tight_bounds` / `tightener_notes`，成本科目为「站点开办费 / 站点关闭费 / 站点固定运营费 / 仓容分档投资 / 仓容分档维护费」。
  * **2.3-d `assets_constraints.py`（`requires_mip=True`）**：按站点组与期间范围（`period_from` / `period_to` 含端点，留空为首期 / 末期）约束开启设施总数落在 `[min_open, max_open]`；直接作用在 `facility_open_close` 的 `open[s,t]` 上、不新建变量；引用未登记选址属性的站点时 fail-closed。
  * **2.3-e Top-K 解池与 GFA 衔接**：`NoRunConfig.solution_pool_size`（默认 1；取默认值时从配置指纹中剔除，保持 2.1 / 2.2 指纹不变）；`solution_pool.py` 用后端无关的 No-Good Cut + 严格劣化下界循环产出 `iteration = 1..K`，第 1 套即最优解，实际套数不足时在 `warnings` 如实披露；`gfa_bridge.py` 把 GFA 选址结果一键转换为 `sites` + `site_facility_options`（现状仓 `initially_open=True`、新增候选 `initially_open=False`、纳入类型默认 `CONSIDER`），并入 bundle 时不覆盖已登记行、不臆造车道。
  * **2.3-f 手算单测与 ALX 3.4.3 Pro 标杆对账**：
    * 单测：`tests/test_no_l2_engine.py`（17 项：三态纳入、跨期开仓 / 关仓一次性费用、固定运营费停计、资产数量约束、档位切换与容量绑定、Top-K 严格单调劣化、关闭站点零业务量、4 个 MIP 后端结果一致）与 `tests/test_no_l2_kernel.py`（21 项：`kernel.py` < 400 行红线、L2 三段为空时输入指纹不变、`attach_no_l2` fail-closed、GFA 转换与并入、解池配置校验）。
    * ALX 标杆：`docs/evidence/phase2/no-l2/verify_no_l2_alx_us_dist.py` 对 `NO_US_Distribution_Network`（单期、19 设施 / 70 客户 / 5 SKU / 需求 72,288 件、4 组 `Assets Constraints` Min=Max=1）做三模式对账，报告 `docs/evidence/phase2/no-l2/alx-us-dist-reconciliation.md` / `.json`：
      * **模式 A 逐迭代复算**（10 轮，固定 ALX 该轮弧集与开闭）：运输、入库装卸、出库装卸、`Initial Cost`、`Other Cost` 与合计**逐项差额 0.000000**；104 个（弧 × SKU）流量对全部一致（最大差 0.0）；选址一致；4 组资产约束全部满足。
      * **模式 B 观测弧集优选**（184 条 ALX 实测弧、站点全 `CONSIDER`）：NO 最优解 = ALX 第 1 轮（DC Austin + DC Lynchburg + DC Reno + Port of New Orleans），成本逐项一致，合计 `12,173,230.984306`。
      * **模式 C 全弧集 + Top-K**（补齐 1430 条弧，缺失距离按「球面 × 通道中位绕行系数」回填，`solution_pool_size=10`）：最优解仍等于 ALX 第 1 轮，且**在用弧 100% 为 ALX 实测距离**（回填弧未被采纳）；Top-K 10 套严格单调劣化，与 ALX 10 轮选址集合交集 9 套；把 ALX 10 轮与 NO 解池共 11 套选址逐一固定回全弧集模型复核，**漏掉更优网络 0 套、解池内目标值不一致 0 套**。
      * 口径映射与已解释项：`unit_weight_kg` ← 每件 m³、`units_per_pallet = 1 / 每件 m³`（NO 托盘口径 ≡ ALX m³ 口径）、车道 `PER_KG_WITH_MIN` 单价 = 每 m³ 每公里费率 × 距离、装卸单价 = ALX In/Out 每 m³、不登记 `inventory_policies`（等价 ALX 禁止存储）、`period_days=365` 单期（`Other Cost` = 每日报价 × 365 天）；**Supply Cost 20,160,000.00 不建模**（NO 无制造资质边即无 `supply_edges`），作为已解释常数项。
      * 距离来源：Path1（`Straight=True`）球面距离与 ALX 逐位一致（地球半径 6378.137 km，最大差 2.7e-12 km）；Path2 / 3 / 4 为道路里程、离线不可复现，实测绕行系数中位 1.1411（Port→DC）/ 1.1536（DC→Customer）/ 1.2023（Port→Customer）。
  * **本轮修正的缺陷（由 ALX 对账暴露）**：Top-K 解池原先沿用 `SolverOptions` 默认 MIP Gap 0.005，后一轮可能在 0.5% 间隙内提前停机，**漏掉目标值更优的备选网络**（首轮对账中 ALX 第 5 轮网络 `12,312,998.97` 优于解池第 5 套 `12,325,552.24`，相对差 0.10%；ALX 第 10 轮 `12,350,030.55` 优于解池第 10 套 `12,409,884.87`，相对差 0.48%，均落在默认 Gap 内）。修正：`_run_single` 增加可选 `mip_gap` 形参（为空时沿用默认，不改变既有行为），`solution_pool.py` 以 `POOL_MIP_GAP = 0.0` 逐轮求解，保证「次优」严格成立；未证明最优的候选在 `warnings` 显式披露；新增单测 `test_l2_top_k_pool_rounds_force_zero_mip_gap`（同时断言非解池调用仍为 0.005）。修正后复跑对账：解池与 ALX 交集由 8 套升至 9 套，交叉验证漏项 0。
  * **2.3-g 验收结果（真实执行）**：
    * NO 侧 + 解耦 **105 项 / 0 失败 / 0 错误 / 0 跳过**（12.302 秒，junit 权威计数；= 2.2 同口径 52 项 + L2 新增 38 项 + `test_no_modules_capacity_damping` / `test_no_postprocess_kpi_gate` 15 项）。
    * 全量回归 `pytest tests -q -p no:cacheprovider --ignore=tests/test_routing_and_gfa.py` **377 项 / 0 失败 / 0 错误 / 0 跳过**（768.281 秒，junit 权威计数，= 2.2 的 339 + 本轮 38）。
    * `ruff check .` 为 `All checks passed!`；`kernel.py` 371 行（红线 < 400）；本轮无前端改动，**未执行 `npm run build`**（不记 PASS）；`tests/test_routing_and_gfa.py` 本轮未重跑（改动不涉及路网链路）。
    * 2.2 证据保全：重跑 `docs/evidence/phase2/no-l1/verify_no_l1_reconciliation.py`，输入 / 输出指纹与 2.2 基线逐位一致（basis=360 输入 `73f48fde…` / 输出 `daf18e47…`；basis=365 输入 `60ec0a45…` / 输出 `eda12393…`），仅 `elapsed_seconds` 变化的 `reconciliation.json` 已还原，2.2 证据目录保持干净。
    * 证据：`docs/evidence/phase2/no-l2/`（`verify_no_l2_alx_us_dist.py`、`alx-us-dist-reconciliation.json`、`alx-us-dist-reconciliation.md`、`pytest-2.3-no-engine.xml`、`pytest-2.3-full-no-routing.xml` 与同名 `.log`）。
  * **遗留 / 未做（已按 2026-12-25 独立验收拍板收口）**：
    * 三张 NO-L2 表**本轮未持久化**：**同意按 Q8-A 持久化**，但延至 **2.5 收尾切片**与 NO-L3 新表一次性统一建表与三向验证；本轮保持 `engine/schema_registry.py` 规则登记 + bundle DataFrame 输入。
    * 关闭站点「禁止流入 / 流出 / 生产 / 期末持货」在站点带结转库存时判不可行：**完全接受**（守恒优先，由 IIS 诊断明确指出对应联动约束），不做自动清库。
    * 本轮对标只用 `NO_US_Distribution_Network`；**`NO_Master_Planning`（多周期预生产 + `Open → Closed` 关闭）纳入 2.4 标杆对账集**，不阻塞 2.3 提交。
    * ALX `Demand` 表两行表头语义仍未解码（需求改从输出 `Custom Table 10` 读取）；ALX Path2 / 3 / 4 道路里程离线不可复现，模式 C 的回填距离仅用于敏感性检验。
    * `NoRunConfig` 仍不能调小**单轮（非解池）**求解的 MIP Gap（沿用 `SolverOptions` 默认 0.005）；精确对账需在报告中披露实际 `mip_gap`。
    * 工作树中 `anylo.bat` 的既有本地改动经核查为**用户名乱码**（把 `吴一帆` 写成乱码），非本轮所需改动，已按收口要求**还原为仓库版本**（正确用户名），不纳入 2.3 提交。
  * **2.3-h 收口（按用户拍板，2026-12-25）**：2.3 全部代码、测试、ALX 标杆对账证据与本计划登记提交到 `refactor/phase2-no-engine` 并推送远端，保持干净基线后启动 2.4 NO-L3。
* **2.4 NO-L3 实施（2026-12-25，3 组 ALX 对账已闭环；两项真引擎实算（CTS `reconstruct_paths()` + Master Planning `run_no_plan()`）经用户独立复核通过；2.4-j 两项口径修正、证据重跑与验收已完成，2.4 收尾改动随本次提交纳入 `refactor/phase2-no-engine` 并推送远端，停在 2.5 启动前）**：
  * **范围自检**：本轮只新增 `engine/no/` 的 L3 结构与 `engine/schema_registry.py` 的 L3 规则登记；**未改数据库 DDL**、**未切换 `/api/sop/*`**、**未删除** `engine/sop/planner.py` / `interplant.py` / `fast_loop.py`（留作 2.5 独立切流与持久化切片）；无案例专属硬编码（`tests/test_engine_decoupling.py` 通过）；未新增第三方 Python 依赖。
  * **2.4-a `kernel.py` 瘦身**：IIS 中文诊断装配与结果指纹辅助函数抽到 `engine/no/diagnostics.py`（87 行），默认模块组合抽到 `engine/no/module_registry.py`（97 行）；`kernel.py` 由 371 行降至 **229 行**（红线 < 400，目标 ≤ 260），`__all__` 保持旧导入路径不变。
  * **2.4-b 规范字段登记（单一真相源）**：`engine/schema_registry.py` 登记 8 张 NO-L3 表——`no_business_rules`（`MOQ / SINGLE_SOURCE / SHARE_BOUNDS / CARBON_CAP / WORKING_CAPITAL_CAP / SHARED_CAPACITY_CAP`）、`no_tariffs`（`tariff_type=COMPOUND`、`tax_base=AUTO|COST|PRICE`）、`no_piecewise_rates`（`TIERED_RATE / VOLUME_DISCOUNT`，作用域 `LANE / POOL / SITE / CUSTOMER`）、`no_revenue_rates`、`no_safety_stock_targets`、`no_outage_windows`（`LINE / SUPPLIER / SITE / LANE`）、`no_planning_buckets`（`WEEK / MONTH`）、`no_carbon_factors`（含 `distance_km`）；`TABLES` 共 25 张，新增 `NO_L3_TABLE_NAMES`。按 Q8-A 口径**本轮只登记规则、不建 ORM / DB 表**，建表与三向验证延至 2.5 与 NO-L2 三表统一做。
  * **2.4-c `custom_constraints.py` 表驱动声明式约束**：MOQ（站点出向量 0-1 起订开关，`outflow ≥ min_qty × switch`、`outflow ≤ Big-M × switch`）、单客单品单源（每期每条入向车道一个开关、最多一个上游）、供应商/工厂份额上下限（分子站点组占同 SKU 当期全网供给量份额）、碳排总量上限（流量 ×（每件固定 + 每件每公里 × 距离），缺距离时 fail-closed、不按 0 计）、营运资金上限（期末库存 × 货值，缺货值 fail-closed）、多方式共享运力上下限（按运力池关联车道合计）。所有 Big-M 由 `NoTightener` 推导，**禁止全局 `1e9`**；`custom_constraints` 明细表逐条记录 `rule_id / rule_type / period / scope / sense / lhs / rhs / satisfied / note`（`lhs` / `rhs` 为已登记约束本身，业务阈值写在 `note`）；`enabled=False` 的规则以 `sense=SKIPPED` 显式留痕，不静默消失。
  * **2.4-d `tariffs_and_finance.py` 关税与财务**：严格对齐 §8.3 实测口径 `COMPOUND = ad_valorem × tax_base + fixed_per_unit`；`tax_base=AUTO` 时设施间调拨按 `Products.Cost` 计入 **`关税`**、面向客户按 `Products.Selling Price` 计入 **`客户关税`**；收入与毛利核算、`MAX_PROFIT` 目标模式（收入以负系数进入「总成本 − 收入」目标，等价利润最大化，`cost_breakdown["收入"]` 为负值）与 WACC 营运资金成本；输出 `tariffs` / `revenue` / `working_capital` 明细表；作用域无法解析或缺售价/成本时 fail-closed。
  * **2.4-e `piecewise_pricing.py` 分段费率与量价折扣**：`TIERED_RATE` 边际分段（区间必须首尾相接，后区间启用前前区间必须用满）、`VOLUME_DISCOUNT` 全量折扣（仅支持 LANE，基准单价取车道单件成本）；LANE 作用域以「分段费用 − `flow_balance` 已计基准费用」的调整项进入目标避免重复计价，非 LANE 按绝对费用计入；`pareto_sweep()` 支持 `carbon_cap` / `min_service_level` / `wacc_annual_rate` 三个扫描参数；`piecewise_pricing` 表记录区间量、区间费用、基准费用与调整额。
  * **2.4-f 配套模块与全路径还原器**：`safety_stock.py`（期末库存缺口变量 + 缺口罚金目标项）、`outage_windows.py`（停线 / 停供 / 停站 / 停车道四类事件窗口，能力上界来自 tightener，引用未登记产线或供应边时 fail-closed）、`postprocess/path_reconstructor.py`（确定性按入向流量比例逐层回溯、路径不限三段、`hops` 为 JSON 数组，按 §8.2B 输出 `path_detail` / `gross_margin` / `product_profitability` / `destination_profitability` 四张标准视图）。
  * **2.4-g L3 模块启用口径**：`module_registry.default_l3_modules(config)`；`default_modules_for()` 在「IR 任一 L3 段非空」**或**「`NoRunConfig.wacc_annual_rate > 0`」时启用 L3 组合（`objective_mode` 默认 `MIN_COST`、`wacc_annual_rate` 默认 `0.0`，取默认值时从配置指纹载荷剔除）。
  * **2.4-h 单测**：`tests/test_no_l3_engine.py` **24 项**（登记表与枚举、MOQ 开关、单源、份额、碳排、营运资金、共享运力、禁用规则留痕、关税双科目、MAX_PROFIT、WACC、阶梯费率、全量折扣、非 LANE 折扣拒绝、安全库存、事件窗口、4 视图、L3 段为空时指纹不变、HiGHS 与 Gurobi 结果一致；另含还原器**逐跳归因**、**节点成本按流量份额分摊守恒**与**缺失成本表留痕** 3 项；**2.4-j 后为 27 项**）。
  * **2.4-h 第 2 组 ALX 口径只读核实（`NO_Customers_Profitability_CTS`）**：`docs/evidence/phase2/no-l3/verify_no_l3_alx_cts.py` 只读 ALX 输出，结论落盘 `docs/evidence/phase2/no-l3/alx-cts-cost-to-serve.json` / `.md`：
    * 逐跳自洽：`Cost to Serve, leg k` = 该跳的运输 + 持货 + 入库 + 出库 + 其他 + 关税 + 客户关税 + 开办（leg I 另含 `Supply Cost` / `Production Cost` / `Penalty`），113 行最大残差 `2.3e-13`（leg II）/ `4.5e-13`（leg III）；三跳之和 = `Cost to Serve, total`（残差 `1.8e-12`）；`Profit` = `Revenue` − `Cost to Serve`（残差 `0`）。
    * **科目落跳规则（已证实）**：`Supply Cost` / `Production Cost` / `Penalty` 全部记在 **leg I（源点侧）**；节点级科目（持货 / 其他 / 开办 / 出入库）记在**该节点的出向跳**（样例 BIL-BP-205：leg II 含 Point I 的持货与其他费，leg III 含 Point II 的持货与其他费）。
    * **4 视图契约**：明细按产品聚合与 `Custom Table 3` 逐项一致（数量 / 服务成本 / 营收 / 利润最大差均为 `0`）；按目的地聚合与 `Custom Table 4` 的成本 / 营收 / 利润最大差均为 `0`，仅 `Amount` 因口径不同不可比（明细为 `pcs`，`Custom Table 4` 为 `Pallet`）。
    * 案例合计：数量 `47,741 pcs`、服务成本 `438,002.727033`、营收 `491,493.40`、利润 `53,490.672967`、`Supply Cost` `287,786.80`、`Production Cost` `0`（本案例无生产成本，**生产成本落跳规则无法由本案例证实**）。
  * **2.4-h 还原器科目补齐**：`path_reconstructor.py` 按上述实测口径补齐 `production / purchase / other / initial / closing / inbound / outbound` 科目与逐跳明细（`legs` JSON 数组），分摊基数为「路径量 ÷ 该节点当期流出量」（SKU 相关科目按该 SKU 流出量，节点级科目按全部流出量，采购成本按采购弧当期流量）；目的地节点无出向跳，其节点级成本不归因并写入 `notes`；结果表缺失的科目按 0 归因并留痕，罚金无按路径明细故不归因。
  * **2.4-h 第 1 组 ALX 模式 A 固定流量复算（`NO_Global_Network_Optimization`）**：`docs/evidence/phase2/no-l3/verify_no_l3_alx_global.py` 固定 ALX 第 1 轮实测流量（234 行），按 NO-L3 口径复算并与 `Custom Table 13` 目标成员逐项对比，结论落盘 `alx-global-mode-a.json` / `.md`：
    * **关税双科目（§8.3 核心）逐位证实**：85 条 COMPOUND 关税按 `Groups Sites` / `Groups Customers` / `Groups Groups` / Location ID 展开为 **1220 条**（未展开 0 条、ALX 有值但未匹配税率的弧 0 条）；`tax_base=AUTO` 下设施间按 `Products.Cost` 计入 **Tariffs `7,572,299.80`**、面向客户按 `Products.Selling Price` 计入 **Customer Tariffs `2,611,672.44`**，与 ALX 弧合计及目标成员差分别为 `9.3e-10` / `-4.7e-10`。
    * **收入（MAX_PROFIT 口径）**：按 `Products.Selling Price × Satisfied` 复算 `173,661,280`，与 `Custom Table 10` 合计及目标成员**精确一致**。
    * **供应成本**：20 条供应商出发弧逐行 `Flow × Products.Cost` 最大差 **0.0**，表合计 `75,760,880` = 目标成员。
    * **生产成本**：`Custom Table 6` 合计 `47,887,320` = 目标成员（10 行带 `Min Throughput=10000`）。
    * **运输完全闭合**：弧单价合计 `8,294,846.557` + FTL 车次固定费 `1,981,500`（Airplane `195 × 2500`、Container `498 × 3000`，来自 `Custom Table 11`）= `10,276,346.557` = 目标成员，差 `-3.7e-9`；单价口径为 Path 1 `0.02/pcs·km`、Path 3/5/8 `0.02/m³·km`、Path 4 `0.05/m³·km`。
    * **模式 B（观测弧优选 + 自由选址）本轮不可执行**，阻塞项已写入报告：FTL 固定费按车次取整超出 NO 弧成本模型、`Production` 的 `Min Throughput` 无对应下界约束、BOM 组件消耗无 `compiler_l3` 接线。
  * **2.4-h 第 3 组 ALX 对账（`NO_Master_Planning`，3 轮迭代全部复算）**：`docs/evidence/phase2/no-l3/verify_no_l3_alx_master_planning.py` 逐项复算并与 `Custom Table 13` / `Custom Table 14` 对比，结论落盘 `alx-master-planning.json` / `.md`：
    * **12 期预生产**：每期产量 ≤ `Max Throughput=3200`，全期 `36,820 wheel × 11 USD = 405,020` = 目标成员；**物料平衡期末库存 = 0**（初始库存 `254` + 产量 `36,820` − 满足需求 `37,074` = 0）。
    * **库存结转**：逐站点逐期 `Storage = Initial + In Flow + 当期产量 − Out Flow` 最大差 **0.0**；`Initial(t+1) = Storage(t)` 跨期结转最大差 **0.0**；首期 `Initial` 与输入 `Product Storages`（Site 1 `131` / Site 4 `59` / Site 5 `64`）一致。
    * **持货成本口径证实**：按**平均库存** `(Initial + Storage) / 2 × 每单位每期费率`（日费率 `Laval 1.0` / `DCs 0.2` / `Warehouses 0.7` USD·day⁻¹·m⁻³ × 当期天数 × `0.007 m³/wheel`）复算，最大差 `7.1e-15`，合计 `452.5717` = 目标成员。
    * **开闭选址与资产约束**：状态切换只发生在 `Month 01`，三轮分别关闭 `DC Limoges + DC Auxerre` / `DC Limoges + DC Orleans` / `DC Orleans + DC Auxerre`（`Open → Closed`），`Warehouses` 组 6 座常开；`DCs` 组每期开仓数恒为 **1**，满足 `Assets Constraints (DCs ∈ [1, 2])`；`Initial / Closing Cost = 0`（输入未设开闭成本）。
    * **Top-3 迭代对账**：Objective `443,256.029073` / `442,462.149410` / `441,051.811840`，成员求和差 `0` / `-5.8e-11` / `-5.8e-11`；三轮 `Revenue 1,112,220`、`Production −405,020`、`Other −255,500`、`Carrying −452.5717` 完全相同，**仅运输成本随选址变化**（`−7,991.399` / `−8,785.279` / `−10,195.616`）；迭代 1 与 §8.1 基准 `443,256.03` 差 `-0.00093`（基准按分四舍五入）。
    * **其他成本与运输**：其他成本 = 开仓站点数 `7`（6 仓 + 1 座开仓 DC）× `100 USD/day` × 当期天数，逐行差 `0`、合计 `255,500`；运输逐弧 `费率 × 距离 × 0.007 m³ × 流量` 最大差 `2.8e-14`、无未匹配费率弧；需求满足率 **100%**、`Penalties = 0`。
  * **2.4-h 补：两项真引擎实算对账（用户独立核查后追加，2026-12-25）**：原三份 `verify_no_l3_alx_*.py` 只做 ALX Excel 内部算术自洽、**未实际调用 `engine.no` 代码**，本轮补齐两项**真引擎实算**，均不依赖被拍板延后的三项模式 B 能力：
    * **第 2 组 CTS 实调 `reconstruct_paths()`**：`docs/evidence/phase2/no-l3/verify_no_l3_engine_cts.py` 把 ALX 实测**流量 / 逐跳持货 / 逐跳 Other / 采购 / 需求 / 售价**装入 `NoModelInput`（关税 / 生产 / 开闭 / 出入库按空表装载，故按 0 归因并在 `notes` 留痕），手工装配 `NoPlanResult`（`solver="ALX_REPLAY"`）后直接调用 `engine/no/postprocess/path_reconstructor.py::reconstruct_paths()`，结论落盘 `alx-cts-engine-reconstruct.json` / `.md`：
      * **合计零误差**：营收 `491,493.4`；服务成本 `438,002.727032711` vs ALX `438,002.72703271103`；利润 `53,490.67296728898` vs `...8899`；运输 `106,969.50275705264` vs `...266`；持货 `610.0232757396744`；其他 `42,636.400999918675`；采购 `287,786.8`。
      * **逐路径 113/113 全匹配**（无缺失路径 / 无重复键 / 跳数全部一致）：`qty` 差 0、`revenue` 差 0、`transport` 差 `1.8e-12`、`carrying` 差 `7.1e-15`；`other` 差 `4,286.730152990944`、`purchase` 差 `18,413.088246999436`、`cost_to_serve` / `profit` 差 `22,071.036039965744`（合计一致，差异只在再分配；**该组数字为 2.4-j 口径修正前的首轮结果，修正后已全部收敛到浮点噪声，见 2.4-j**）。
      * 聚合视图：`gross_margin` ↔ CT2 113/113、`product_profitability` ↔ CT3 5/5、`destination_profitability` ↔ CT4 24/24（CT4 `Amount` 单位为 Pallet，与明细 pcs 不可直接比）。
      * **ALX 自身分摊公式已反证为 0 残差**：Other = 站点费率 × 天数 × 路径托盘 ÷ 站点 CT6 出库托盘（最大差 `4.55e-13`）；Carrying = CT7 (站点, SKU) 总额 × 路径量 ÷ CT7 Out Flow（`3.55e-15`）；Supply = 路径量 × `Products.Cost`（`0.0`）。
      * **ALX 自身未归因残差**（CT5 目标成员 − CT1 逐路径归因）：运输 `1,479.031981583801`、持货 `4.8462242603255845`、采购 `4,848.999999999942`、其他 `143.59900008131808`、合计 `6,476.477205925386`（营收差 `5.8e-11`）；定位为 CW 其他成本按 CT6 出库托盘 `282.823` 分摊而路径托盘只有 `280.6395`（差 `2.1835` 托盘 = 下游 DC 留存 Min Stock）、采购残差 = 396 件 Min Stock（CW 229 + North 58 + West 109）对应成本、持货残差全在 CW。
      * **引擎两处分摊口径缺口（合计一致、只在再分配；已在 2.4-j 按用户拍板修复）**：① 采购——`_build_cost_book` 按 `(supplier_id, factory_id, period)` 汇总并按 `lane_outflow`（车道全 SKU 流量）分摊，**丢弃结果表自带的 `raw_sku_id`**（ALX 口径为「路径量 × 该 SKU 单位采购成本」）；② 站点级 Other——还原器按站点出库**件数**分摊，ALX 按**托盘体积**。两者均为分摊基数差异，不是缺失科目。
    * **第 3 组 Master Planning 实调 `run_no_plan()`**：`docs/evidence/phase2/no-l3/verify_no_l3_engine_master_planning.py` 装入 ALX 输入（12 期 / 110 节点 / **131 条观测弧** / 1,200 条需求 / 10 个持货站点 / 9 座选址设施 / 1 条资产约束），`objective_mode=MAX_PROFIT`，结论落盘 `alx-master-planning-engine.json` / `.md`：
      * **阶段 A（`solution_pool_size=3`）**：候选 1 全期保留 `DC Orleans`，与 ALX 迭代 1 同结构并配对（引擎 `443,273.739773` vs ALX `443,256.029073`，差 `17.710700`）；候选 2 / 3 目标值 `443,221.733559` / `443,218.756229`，分别在 **P11 / P12 单期改用 `DC Auxerre`**（其余 11 期仍为 `DC Orleans`，每期开仓数恒为 1、资产约束全部满足），属「跨期换仓」解，与 ALX 迭代 2 / 3 的「全期固定单座 DC」结构不同，故无配对、仅作披露；另做阶段 B 同结构对照。
      * **阶段 B（按 ALX 各迭代选址固定，`solution_pool_size=1`）**：三轮全部 `OPTIMAL`（GUROBI，Gap `≤ 4.0e-15`），引擎利润 `443,273.739773` / `442,479.860110` / `441,069.522540`，与 ALX `443,256.029073` / `442,462.149410` / `441,051.811840` 的差**恒为 `17.710700`**，未解释残差 `≤ 9.0e-11`。
      * **差值完全由持货口径解释**：运输 `7,991.399227` / `8,785.278890` / `10,195.616460`（与 ALX 差 `≤ 2.8e-11`）、生产 `405,020`、其他 `255,500`、收入 `1,112,220` 全部逐位对齐；仅持货 `434.861` vs ALX `452.5717`。按 ALX 逐期费率在**同一库存轨迹**上重算：期末库存口径 `431.6228`、**平均库存口径 `452.5717` = ALX 报告值**，证明引擎库存轨迹与 ALX 完全一致。
      * **决策变量逐项零误差**：逐期期末 / 期初库存 ↔ CT5（96 公共键，最大差 `0.0`；引擎多出的 24 键为两座关闭 DC，值全 0）、流入 / 流出 ↔ CT5（`0.0`）、产量 ↔ CT6（12/12，`0.0`）、送达量 ↔ CT10（1,200/1,200，`0.0`）、车道流量 ↔ CT1（1,284/1,284，`0.0`）、车道运输成本（`≤ 5.7e-14`）；`Assets Constraints` 每期 `open_count = 1` 全部满足。
      * 口径验证：CT1「Transportation Cost, per item」与「Paths 费率 × 距离 × 0.007 m³/wheel」最大差 `5.551e-17`；输入需求聚合（`Demand` + `Historic Demand` 按客户 × 自然月）与 CT10 迭代 1 的 `Demand Min / Max / Satisfied` 1,200 键最大差 `0.0`（合计 `37,074`）。
      * **引擎侧观察（已在 2.4-j 修复）**：解池按「`mip_gap > 0`」判定「未证明最优」，而 Gurobi 返回的 Gap 为 `3.7e-15`（浮点噪声），导致 `warnings` 出现「第 1、2、3 套未证明最优」的假阳性；首轮未改引擎、仅如实披露，2.4-j 引入 `1e-9` 容差后假阳性消失（见 2.4-j）。
  * **2.4-i 验收结果（真实执行）**：
    * NO 侧 + 解耦 **129 项 / 0 失败 / 0 错误 / 0 跳过**（11.210 秒，junit 权威计数；= 检查点 126 项 + 还原器补齐新增 3 项）。
    * 全量回归 `pytest tests -q -p no:cacheprovider --ignore=tests/test_routing_and_gfa.py` **401 项 / 0 失败 / 0 错误 / 0 跳过**（609.344 秒，junit 权威计数，= 检查点 398 项 + 还原器补齐新增 3 项）；**该结果为还原器科目补齐后的终验重跑**（检查点 `cb13381` 时为 398 项 / 762.734 秒）。
    * `ruff check .` 为 `All checks passed!`；`kernel.py` **229 行**（红线 < 400）；本轮无前端改动，**未执行 `npm run build`**（不记 PASS）；`tests/test_routing_and_gfa.py` 本轮未重跑（改动不涉及路网链路）。
    * 2.2 证据保全：2.4 终验再次重跑 `docs/evidence/phase2/no-l1/verify_no_l1_reconciliation.py`，basis=360 输入 `73f48fde…` / 输出 `daf18e47…`、basis=365 输入 `60ec0a45…` / 输出 `eda12393…` 与 2.2 基线**逐位一致**（四项 64 位指纹全等），仅 `elapsed_seconds` 变化的 `reconciliation.json` 已还原。
    * 两项真引擎实算补齐后**复跑**：NO 侧 + 解耦 **129 项 / 0 失败 / 0 错误 / 0 跳过**（16.92 秒，junit 权威计数，证据 `docs/evidence/phase2/no-l3/pytest-2.4-no-engine-recon.xml`）；`ruff check .` 仍为 `All checks passed!`。本轮只新增 `docs/evidence/` 下的对账脚本（ruff `exclude=["docs"]`、pytest `testpaths=["tests"]`），**未改 `engine/` 任何代码**，故 `kernel.py` 仍为 229 行；全量回归 401 项（609.344 秒）与 2.2 基线指纹**本轮未重复跑**（引擎代码零改动，结论沿用上一轮终验证据）。
    * 证据：`docs/evidence/phase2/no-l3/pytest-2.4-no-engine.xml`、`docs/evidence/phase2/pytest-2.4-full-no-routing.xml`、`docs/evidence/phase2/no-l3/verify_no_l3_alx_cts.py`、`docs/evidence/phase2/no-l3/alx-cts-cost-to-serve.json`、`docs/evidence/phase2/no-l3/alx-cts-cost-to-serve.md`、`docs/evidence/phase2/no-l3/verify_no_l3_alx_global.py`、`docs/evidence/phase2/no-l3/alx-global-mode-a.json`、`docs/evidence/phase2/no-l3/alx-global-mode-a.md`、`docs/evidence/phase2/no-l3/verify_no_l3_alx_master_planning.py`、`docs/evidence/phase2/no-l3/alx-master-planning.json`、`docs/evidence/phase2/no-l3/alx-master-planning.md`、`docs/evidence/phase2/no-l3/verify_no_l3_engine_cts.py`、`docs/evidence/phase2/no-l3/alx-cts-engine-reconstruct.json`、`docs/evidence/phase2/no-l3/alx-cts-engine-reconstruct.md`、`docs/evidence/phase2/no-l3/verify_no_l3_engine_master_planning.py`、`docs/evidence/phase2/no-l3/alx-master-planning-engine.json`、`docs/evidence/phase2/no-l3/alx-master-planning-engine.md`、`docs/evidence/phase2/no-l3/pytest-2.4-no-engine-recon.xml`、`docs/evidence/phase2/no-l3/pytest-2.4-final-full.xml`。
  * **2.4-j 拍板与收尾（2026-12-25，用户拍板后实施）**：
    * **用户拍板（4 项）**：① 还原器采购按 `raw_sku_id` 归因、站点级 `Other` 按**托盘出库占比**分摊——立即修改并同步单测；② 解池「未证明最优」判定引入极小浮点容差 `1e-9`——立即修改并补单测；③ 未观测的 490 条法国 WH→Customer 道路弧**不接入外部路网数据源**，保持 131 条实测弧 + 报告如实披露；④ 接受「阶段 A 验证最优解一致 + 阶段 B 固定 ALX 选址三轮复算决策变量零误差」作为第 3 组验收口径，阶段 A 跨期换仓继续如实披露，「可选锁定全期状态不变（禁止中途反复切仓）」登记为 **NO-L2.x 增强项**。模式 B 三项缺口**不扩本轮范围**（FTL 整数车次固定费 → Phase 2 之后的 NO-L3.x 可选扩展；`Production` 最小产量下限 `Min Throughput` → 2.5 轻量扩展；BOM 展开与 `compiler_l3` 接线 → 2.5 与 Q8-A 建表、`/api/sop/*` 切流一并实施），`NO_Global_Network_Optimization` 本轮维持「模式 A 零误差复算 + 如实披露模式 B 三项边界」。
    * **代码改动（仅 2 个引擎文件，最小范围）**：
      * `engine/no/postprocess/path_reconstructor.py`：`_CostBook` 新增 `purchase_by_raw / purchase_residual / purchase_residual_basis / site_pallet_outflow / pallet_factor / lane_sku_outflow`；新增 `_pallet_factors()`（从 `model_input.sku_specs` 读 `units_per_pallet`，按 `1 / units_per_pallet` 折每件托盘数；只要流量涉及的 SKU 有任一未登记有效 `units_per_pallet`，**整体回退件数基数并写入 `notes`**，不混用分母）；采购按 `(supplier_id, factory_id, raw_sku_id, period)` 建表，仅当该采购弧当期确有对应原料 SKU 流量时逐 SKU 归因，其余采购额进入该弧 residual 按剩余流量回退以**保持采购总额守恒**；结果表缺 `raw_sku_id` 时 `purchase_by_raw` 为空、行为与改动前一致；`Other` 只改托盘基数，`initial / closing / inbound / outbound` 仍保持原件数 / 站点流量基数。
      * `engine/no/solution_pool.py`：新增 `POOL_PROVEN_GAP_TOLERANCE = 1e-9`，`unproven` 判定由 `mip_gap > 0.0` 改为 `mip_gap > POOL_PROVEN_GAP_TOLERANCE`，模块 docstring 说明 Gurobi 在 Gap=0 下仍返回 `~1e-15` 浮点噪声。
    * **单测（新增 4 项）**：`tests/test_no_l3_engine.py` 3 项——采购按 `raw_sku_id` 逐 SKU 归因且总额守恒（`900 / 500`，按车道全 SKU 流量平均会给出 `700 / 700`）、站点级 Other 按托盘 5:10 分摊（`100 / 200`）、缺 `units_per_pallet` 时回退件数基数并留痕（`150 / 150` + `notes`）；`tests/test_no_l2_engine.py` 1 项——`3.7e-15` 噪声不再产生「未证明最优」告警，且 Gap `1e-6` 超出容差时仍告警。L3 单测 24 → **27 项**，L2 单测 17 → **18 项**。
    * **CTS 实算对账重跑（口径修正后，`alx-cts-engine-reconstruct.json` / `.md` 已更新）**：`verify_no_l3_engine_cts.py` 新增装载 `sku_specs`（`units_per_pallet = Unit Conversions 的 Amount from / Amount to`，与脚本既有 `pallet_per_unit = Amount to / Amount from` 互为倒数）；合计仍零误差（营收 `491,493.4`、服务成本 `438,002.72703271103`、利润 `53,490.67296728898`、运输 `106,969.50275705264`、持货 `610.0232757396744`、其他 `42,636.40099991868`、采购 `287,786.8`）；**逐路径 113/113 最大差全面收敛到浮点噪声**——`profit` `3.6e-12`、`transport` `1.8e-12`、`carrying` `7.1e-15`、`other` `9.1e-13`、`purchase` `9.1e-13`、逐跳 `purchase` `0.0`；聚合视图 `gross_margin` ↔ CT2 113/113（`≤ 3.6e-12`）、`product_profitability` ↔ CT3 5/5（`≤ 1.5e-11`）、`destination_profitability` ↔ CT4 24/24（`≤ 1.5e-11`）——**首轮的采购 `18,413.09` / Other `4,286.73` / 利润 `22,071.04` 再分配差已消除**。ALX 自身未归因残差 `6,476.477205925386`（下游 DC 留存 Min Stock 托盘 / 件数不进入任何客户路径）**保持不变**，属 ALX 侧口径，与引擎无关。
    * **Master Planning 实算对账重跑（`alx-master-planning-engine.json` / `.md` 已更新）**：阶段 A 三条候选仍全部 `OPTIMAL`（Gap `3.68e-15 / 3.68e-15 / 3.94e-15`），**`warnings` 由 3 条假阳性降为 `[]`**（报告新增「阶段 A 告警」行留痕）；候选 1 仍为全期 `DC Orleans`（引擎 `443,273.739773` vs ALX `443,256.029073`，差 `17.710700`），候选 2 / 3 仍为 P11 / P12 单期换仓解（`443,221.733559` / `443,218.756229`）；阶段 B 三轮 `warnings` 全为空、决策变量仍逐项零误差（车道流量 `0.0`、产量 `0.0`、送达量 `0.0`、库存公共键 `0.0`、车道运输成本 `≤ 5.7e-14`、每期 `open_count = 1`），利润差恒为 `17.710700`（持货计价口径），未解释残差 `≤ 9.0e-11`。
    * **验收（真实执行）**：NO 侧 + 解耦 **133 项 / 0 失败 / 0 错误 / 0 跳过**（= 129 + 4，junit 权威计数，证据 `docs/evidence/phase2/no-l3/pytest-2.4-no-engine-recon-final.xml`）；`ruff check .` 为 `All checks passed!`；`kernel.py` 仍 **229 行**；本轮未重跑耗时的路网全量回归与 2.2 指纹复核（用户明确不要求；本轮引擎改动仅落在还原器再分摊与解池告警判定，未改 `kernel.py` / 求解与指纹计算路径）。
    * **提交与推送**：2.4-j 代码、4 项新单测、两项对账脚本与证据、本计划登记随 2.4 收尾提交纳入 `refactor/phase2-no-engine` 并推送远端；**停在 2.5（持久化 + `compiler_l3` + 切流）启动前**。
  * **遗留 / 未做（2.4 已闭环；以下为已知缺口与已登记的延后 / 增强项）**：
    * **3 组 ALX 3.4.3 Pro 标杆对账已完成（模式 A / 口径核实）**：第 1 组模式 A 逐位对齐（关税双科目 / 收入 / 供应 / 生产 / 运输全部闭合），**模式 B 因三项引擎能力缺口不可执行**（FTL 车次固定费、`Min Throughput` 下界、BOM 组件接线）；第 2 组 Cost to Serve 口径已只读核实并据此补齐还原器科目；第 3 组 12 期预生产 / 库存结转 / 开闭选址 / Top-3 已逐项复算对齐。**用户已拍板不扩本轮范围**：FTL 整数车次固定费登记为 Phase 2 之后的 NO-L3.x 可选扩展、`Min Throughput` 排入 2.5 轻量扩展、BOM 展开与 `compiler_l3` 接线留待 2.5 与 Q8-A 建表及 `/api/sop/*` 切流一并实施。
    * **未与 ALX 逐值对齐的口径遗留**：CTS 运输成本口径（道路里程 / 显示距离、Min Load 0.8、货币转换）尚未逐值对齐；还原器 `Other`（2.4-j 起按托盘出库占比）与采购（按 `raw_sku_id`）已与 ALX 口径对齐并经 CTS 逐路径复核（差 `≤ 9.1e-13`），`Carrying` 仍按件数基数（与 ALX CT7 Out Flow 口径一致，CTS 差 `7.1e-15`）；生产成本落跳规则在 CTS 案例中无生产成本可证实。
    * `planning_buckets` 仅完成 schema / IR 登记，**周 / 月混合桶尚未接线**到编译器与 NO 期间生成。
    * 尚无 `compiler_l3.py`（bundle → IR 的 L3 段接线），当前 L3 单测直接构造 IR；站点组 / Location ID 展开逻辑放在通用编译器还是案例对账脚本预展开，待拍板。
    * `path_reconstructor.py` 的生产 / 采购 / 出入库 / 运营 / 开办 / 关闭科目已按 CTS 实测口径补齐；**生产成本落跳规则**（还原器按「生产节点出向跳」归因）在 CTS 案例无生产成本、第 3 组 ALX 也未提供逐跳 Cost to Serve 视图，仅能证实生产成本按**生产节点**记账（`Custom Table 6` 按 `Facility` 汇总），落跳规则仍无 ALX 逐值证据。
    * CTS 运输成本口径（道路里程 / 显示距离、Min Load 0.8、货币转换）尚未与 ALX 逐值对齐；`Other Cost` / `Carrying Cost` / 采购的**分摊基数**已在 2.4-j 与 ALX 对齐（Other 托盘出库占比、采购 `raw_sku_id`、Carrying 件数），CTS 逐路径差收敛到 `≤ 3.6e-12`。
    * Q8-A 建表延至 2.5；2.4-a～g 为本地检查点 `cb13381`，**2.4 收尾（还原器科目补齐、3 组对账脚本与报告、两项真引擎实算脚本与报告、2.4-j 两项口径修正与 4 项新单测、本计划登记）已按用户授权统一提交并推送 `refactor/phase2-no-engine`**；`anylo.bat` 无本地改动。
    * **两项真引擎实算带出的 4 项待拍板已全部拍板并落地**：① 采购按 `raw_sku_id` + 站点级 Other 按托盘——**已改**（2.4-j）；② 解池 Gap 容差 `1e-9`——**已改**（2.4-j）；③ 490 条未观测弧——**不接入外部路网数据源**，保持 131 条实测弧 + 如实披露；④ 第 3 组对账口径——**接受**「阶段 A 最优解一致 + 阶段 B 固定选址三轮零误差」，跨期换仓继续披露，「可选锁定全期状态不变（禁止中途反复切仓）」登记为 **NO-L2.x 增强项**（本轮未实施）。


* **2.5 收口实施（2026-12-25，进行中：2.5a / 2.5b 已完成并自验通过；2.5c 已完成 S1 列级对照与 S2 适配层（additive，未切流），S3 切流与 2.5d 旧快循环退场未开始；本轮未提交、未推送）**：
  * **2.5a Q8-A 11 张 NO-L2/L3 表持久化 + P3.3 门禁升级（已完成，未提交）**：
    * `engine/storage/models.py` 新增 11 个独立 ORM 行类（`id` 自增主键 + `scenario_pk` 外键 `ondelete=CASCADE` + 业务列），**未改任何既有表列**；NO-L2 三张 `site_facility_options` / `assets_constraints` / `facility_capacity_tiers`，NO-L3 八张 `no_business_rules` / `no_tariffs` / `no_piecewise_rates` / `no_revenue_rates` / `no_safety_stock_targets` / `no_outage_windows` / `no_planning_buckets` / `no_carbon_factors`。
    * `engine/storage/repository.py` 新增 `NO_SCENARIO_TABLES` / `NO_SCENARIO_TABLE_NAMES` / `load_no_scenario_table()` / `load_no_scenario_tables()` / `update_no_scenario_table_in_db()`：规则唯一来源为 `engine/schema_registry.py`，走 `coerce_rows(..., apply_defaults=True)`；有 ERROR / 业务主键冲突 / 外键错误时不写库；`dry_run=True` 只校验；合法提交为按情景原子替换；未登记表名抛 `KeyError`；这 11 张表无案例 CSV 映射，不写案例目录、不产生 `csv_sync_pending`；`delete_project_from_db` 已纳入 11 张新表清理（既有 `production_shift_tiers` 未纳入项目删除清理，属既有缺口，本轮未扩大范围）。
    * `engine/run_gate.py`：`_ScenarioInputs` 增 `no_tables`，`_load_inputs` / `_hash_inputs` / `_validate_inputs` 全部纳入 11 张表，`HASH_VERSION` 由 `p33-input-v1` 升为 **`p33-input-v2`**（旧确认记录判 `DATA_CHANGED`，不漏检新表改动）；门禁零绕过开关保持不变。
    * 真实 `output/project.sqlite`（35,422,208 字节，sha256 前缀 `57005a9906e52374…`）**临时只读副本**三向验证通过：基线 39 表 → 升级 50 表（恰增 11）；既有表 DDL / 列 / 行数 / 内容摘要零变化；新表列为 `id + scenario_pk + registry 声明字段` 且升级后为空；真实情景 `LOK_223 / LOK_223_Baseline` 完成写入 / 读回；写入后输入快照哈希变化、清空后恢复；DROP 11 张新表后与基线完全一致；再次 `init_project_db` 幂等补回空表；**原件未改动**。
    * 单测 `tests/test_no_cutover_q8a.py` 16 项 + 既有 `tests/test_p33_run_gate.py` 22 项 = **38 项 / 0 失败 / 0 错误 / 0 跳过**，证据 `docs/evidence/phase2/no-cutover/pytest-2.5a-q8a.xml`；三向验证脚本与结论 `docs/evidence/phase2/no-cutover/verify_q8a_no_tables_three_way.py`、`q8a-no-tables-three-way.json`、`q8a-no-tables-three-way.md`。
  * **2.5b 编译链收口（已完成，未提交）**：
    * 新增 `engine/no/compiler_l3.py`：`compile_no_l3_model_input(bundle, config, *, no_tables=None, db_url_or_path=None, project_id=None, scenario_id=None, period_id_map=None)`；`no_tables` 与 `db_url_or_path` 互斥、给 db 路径必须同时给 `project_id` + `scenario_id`，存储层惰性导入（`engine/no` 无模块级存储耦合）；按 `no_planning_buckets` 生成期间 → 串联 `compile_no_model_input` → `attach_no_l1` → `attach_no_l2` → 装配 8 张 L3 表；编译期作用域展开（站点编码 / 资产站点组 / `sites` 的 `city`、`region`、`country` / `*`）；结构性 fail-closed。
    * 混合计划桶：`NoPeriod` 增 `days` / `capacity_scale` / `bucket_type`，新增 `period_days_of()` / `period_capacity_scale()`；`shift_capacity` / `warehouse_capacity` / `inventory_carry` / `facility_open_close` 按期折算（自有库容、溢流仓容量、出入库装卸费、加班单价、委外溢价**不折算**，docstring 已记录）；需求按交期落入真实桶归档，桶间隙与超期显式失败；**等长网格 `capacity_scale` 恒 1.0，既有行为与数值逐位不变**。
    * `Production` 最小产量下限（2.4 拍板延后项）：`NoManufacturingEdge.min_throughput_qty`（缺省 `0.0`）；`BomProductionModule(*, min_throughput=False)` 登记 `PROD_ON` 0-1 变量族与 `MINPROD` / `MAXPROD` 约束，M = `max(下限, 全期毛需求（BOM 展开到父项）+ 期初库存 + 下限)`；IR 登记下限但未传标志 → 显式失败；`module_registry` 三个 `default_*_modules(config, model_input=None)` 据此传标志。
    * `OperationalSnapshot` 收口：唯一定义在 `engine/no/contracts.py`，`engine/sop/contracts.py` 兼容再导出（`is` 同一对象已验证）；仓库不存在 `engine/twin/snapshot.py`。
    * 验收（真实执行）：`tests/test_no_cutover_compiler_l3.py` **15 项全绿**；NO 侧 + 门禁 + 解耦 **186 项 / 0 失败 / 0 错误 / 0 跳过**（junit 权威计数，168.876 秒，证据 `docs/evidence/phase2/no-cutover/pytest-2.5b-compiler-l3.xml`）；`ruff check .` 为 `All checks passed!`；`kernel.py` **229 行**（未改动）；NO-L0/L1/L2 指纹基线 `51e238a93c61a92beba541622ad455094284c0ea04e842ec71d5d5c7179327b9` 改动前后逐字节一致；说明文档 `docs/evidence/phase2/no-cutover/2.5b-compiler-l3.md`。
  * **2.5c / 2.5d 进度**：`engine/sop/no_adapter.py` 已新增（2.5c-S2，additive，未切流）；`engine/sop/planner.py`、`interplant.py`、`fast_loop.py` 均仍在；`/api/sop/*` 未切流；`path_reconstructor.py` / `kpi_gate.py` 未接入 NO/S&OP 输出；切流前后数值差异清单与断言变更对照表未做；`/runs/monte-carlo` 与 `engine/calibration/{calibrator,evaluator}.py`、`repository.py` 的 `FastLoopResult` 引用未实查，2.5d 异常停步条款是否触发未知。
  * **待拍板（影响 2.5c 切流口径）**：① `min_throughput_qty` 无数据库持久化路径（11 张 NO 表无该列、既有 `manufacturing_edges` 表列被 Q8-A 冻结），当前仅从 `compiler_l1` 输入 frame 可选列读取，是否新增列 / 新表；② 混合桶下 `period_label` 返回桶 ID（等长网格仍为 `P{序号+1}`），若 2.5c 适配层或既有报表依赖 `P{n}` 命名需拍板；③ 关税按站点对展开后产出多条同 `tariff_id` 的 `NoTariff`（不重复计费），下游报表是否要求 `tariff_id` 唯一；④ 混合桶下 `intra_month_peak_factor` 对周桶沿用同一系数（未按期折算）是否接受。
  * **2.5c / 2.5d 只读勘查（2026-12-25，零代码改动、零删除、未提交）**：结论与证据见 `docs/evidence/phase2/no-cutover/2.5cd-cutover-scout.md`。
    * **2.5d 触发异常停步条款**：`run_fast_loop` 为厂际 GLOP ↔ L1 车间适配器 ↔ 末端 CVRPTW + 月台的三层闭环迭代（`max_iters` / `cap_tol` / `sl_tol` 收敛、产能与提前期反馈、振荡检测、周度牛鞭），`save_fast_loop_run_to_db` 写入 6 张 trace 级专用表（`PlantProductionOrderRow` / `ShopfloorWoFeedbackRow` / `ShopfloorCapacityFeedbackRow` / `InterplantDcFlowRow` / `LastmileScheduleRow` / `OrderTraceRow`）并以 `trace_id` 串联四段式订单追踪；`engine/no` 为单次期间级 MIP，不实现上述跨层迭代与 trace 级落库，也无蒙特卡洛复制统计。依赖面为 4 处生产代码 + **11 个测试文件**（含已绿的 NO 侧 `tests/test_no_postprocess_kpi_gate.py` 与 2.5c 必绿 `tests/test_p32_damping_materials_granularity.py`）。按条款**先停下汇报**，给出 O1 保留旧链（推荐）/ O2 局部退场 / O3 全退场（不建议）三方案待拍板。
    * **2.5c 五项结构性缺口**：G1 `constraint_hooks` 开放扩展点（`FirmWorkOrderLock` / `SupplierMoqHook`）在 `engine/no` 无等价协议；G2 planner 周桶用 `demand_scale=0.25` 等比拆分 + `bundle.events` 日历可用性，与 2.5b 按交期落桶 / `no_outage_windows` 口径不同（切流后 `hybrid_12w_15m` 数值必然变化，须逐项量化）；G3 `SopPlanResult` 6 张 DataFrame 与 NO `result.tables` 的列级对照表尚不存在；G4 IIS / 诊断结构兼容性未核实（`engine/sop/diagnostics.py` vs `engine/no/diagnostics.py`）；G5 删除 `planner.py` 与「5 个 S&OP 测试全绿」冲突（`engine/sop/__init__.py` 再导出、6 个测试文件、2.2 证据脚本 `docs/evidence/phase2/no-l1/verify_no_l1_reconciliation.py` 旧链侧均依赖它）。
    * **不可退场的共享件**：`engine/sop/solver_backend.py`（773 行）被 `engine/no/kernel.py`、`module_base.py`、`solution_pool.py` 与多个 NO 模块直接导入，属双引擎共享后端封装。
    * **建议分阶段**：S1 只读列级对照 + 双引擎逐列差异 → S2 增量 `engine/sop/no_adapter.py`（additive，未知 hook fail-closed）→ S3 逐调用方切流并产出「旧值 → 新值 → 原因」清单 → S4 全绿后再删 `planner.py` 并同步处理再导出、测试导入与 2.2 证据脚本。
  * **2.5c-S1 列级对照（2026-12-25，已完成）**：脚本 `docs/evidence/phase2/no-cutover/s1_column_mapping.py`、原始证据 `s1-column-mapping.json`、结论文档 `2.5c-s1-column-mapping.md`；6 张 `SopPlanResult` 表中 4 张与 NO 结果表近乎 1:1，`cost_breakdown` 中英键映射已列清；新发现 N1 按期成本归因、N2 利用率分母、N3 结构化 IIS、N4 legacy 专有 summary 键与结构化诊断四项缺口，均已拍板。
  * **2.5c-S2 起步：N3 结构化 IIS（2026-12-25，已完成，未提交）**：`engine/no/contracts.py` 的 `NoPlanResult` 增量新增 `iis: dict[str, Any] | None = None`（不可行时结构化报告，已求解为 `None`）；`engine/no/diagnostics.py` 新增 `extract_iis()`（单次提取，供文本与结构化共用）与 `structured_iis_report()`（约束 / 变量界限带 `category` / `period_id` / `entity_id` / `sku_id` / `description_zh` / `suggested_action_zh`，提取失败时 `extracted=False` + `error`，不静默丢字段），`diagnose_unsolved()` 增加 keyword-only `iis` / `iis_error` 参数（向后兼容）；`engine/no/kernel.py` 在不可行分支装配并透传 `iis`。`kernel.py` 由 229 行增至 **243 行**（红线 < 400）；新增 `tests/test_no_cutover_iis.py` 2 项（已求解 `iis is None`；不可行暴露结构化 IIS 且文本诊断与 `kpi_publishable=False` 不变）；NO 侧 + 门禁 + 解耦回归全绿、`ruff check .` 为 `All checks passed!`。**未改任何 IR / 配置 / 输出指纹计算路径。**
  * **2.5c-S2：NO 适配层（2026-12-25，已完成，未提交、未推送）**：新增 `engine/sop/no_adapter.py`（1426 行，**additive**：`planner.py` / `interplant.py` / `fast_loop.py` 零改动、`/api/sop/*` 未切流）与 `tests/test_no_cutover_adapter.py`（17 项）；证据 `docs/evidence/phase2/no-cutover/2.5c-s2-adapter.md`、`pytest-2.5c-s2-adapter.xml`。校验（真实执行）：适配层 17 项 + `test_no_cutover_iis.py` 2 项 + `test_m_s1_sop_18m.py` 3 项 = **22 项 / 0 失败 / 0 错误 / 0 跳过**（6.299 秒），`ruff check` 两个新增文件 `All checks passed!`。
    * **入口与链路**：`solve_sop_plan_via_no(bundle, config, sop_package, constraint_hooks)` → `build_sop_data_package` → 月桶转 `NoPeriod(days=None, capacity_scale=1.0, bucket_type=MONTH)`（标签逐字沿用 `M01…M18`，**不走** `compile_no_l3_model_input` + `no_planning_buckets`，避免按天数/30 缩放破坏 legacy 口径）→ `compile_no_model_input(view, no_config, periods=…)` → `attach_no_l1` → `dataclasses.replace` 附加 L3 要素 → `run_no_plan`（显式 `default_l1_modules` + 可选 `OutageWindowsModule` / `CustomConstraintsModule`，不走 `default_modules_for` 以免无谓强制 MIP）。
    * **已拍板落地**：N1 `flex_mfg_cny` / `overflow_rent_cny` 按 IR 单价逐期精算（含 `period_scale`），五类非经营罚金不分摊、汇总为 `cost_breakdown_cny.unallocated_penalty_cny` + warnings；N2 利用率分母全部取 IR（`transport_load` 无长协配额列，由 IR 补）；N4 复用 `build_sop_diagnostics`，`cap_slack_records` 置空 + warning，`FSLK` / `FUP·FDN` / `SFUP·SFDN` / `WSLK` 分别映射到锁定工单、冻结区、厂际冻结、库容松弛；委外按 legacy「工厂量等分到该厂各产线」闭合 S1 遗留项；锁定工单罚金 25,000、冻结区偏离罚金 4,000、strict 硬锁口径与 legacy **逐值一致**。
    * **受控案例冒烟（3 期 / 1 供应商 1 厂 1 线 1 DC 1 客户 / `mip_optimal`）**：8 项经营成本 legacy `26,946.67` vs 适配层 `26,178.67`（差 **−768.00 = 采购 −960.00（640 件 × 1.5 元/件）+ 持货装卸 +192.00（NO 计入工厂出库装卸）**，闭合且适配层合计 = NO `objective_total`）；`production_load_df` 与 `plan_production_df` **逐行完全一致**；`plan_shipment_df` legacy `100/120/100` vs 适配层 `80/140/100`（生产计划相同，差异在库存落点：legacy M01 末 20 件在 DC、适配层在工厂，M01 营运资金同为 2,400.00）；城配池三期完全一致，干线现货托数随调拨量变化。
    * **fail-closed（8 类）**：`granularity != monthly_18`；`SupplierMoqHook`（**与拍板预期不同**：NO 的 MOQ 约束站点对外供给量，而采购边不经车道 → 会退化为对恒零变量的空约束）；未知 hook；非 `FacilityStateChange` / 非 closed-open 事件；未知事件作用对象；产线停线但该产线未登记 IR 全部 SKU（**NO 侧缺陷**：`outage_windows._production_terms` 对 `ctx.skus` 逐个 `peek` 产量变量，多 SKU 场景必然报错）；需求客户未登记为站点；需求期间不在规划期 / 需求为空。
    * **待拍板（8 项，详见证据 §7）**：① `SupplierMoqHook` 新增 NO 采购 MOQ 规则类型或明确放弃；② 是否修 NO `outage_windows._production_terms`（影响既有 NO 证据与指纹）；③ 需求落点 DC → 客户站点是否接受、客户未登记站点时 fail-closed；④ legacy 采购 `+1.5 元/件` 是否复现（当前仅披露、不改写输入）；⑤ `hybrid_12w_15m`（G2）未拍板 → S3 无法全量切流；⑥ 非经营罚金未分摊余额的呈现位置；⑦ 新增 `summary` / `cost_breakdown_cny` 键是否冲击现有消费者与断言；⑧ S4 前置：`SopPlanResult` / `STRATEGY_PRESETS` 须先迁到共享模块再删 `planner.py`（适配层已自带副本 + parity 测试守护）。
    * **下一步 S3**：逐调用方切流 + 「旧值 → 新值 → 原因」差异清单；**未获确认不提交、不推送**。
  * **2.5c 拍板项 ① ② 落地（2026-12-25，已完成，未提交、未推送）**：证据 `docs/evidence/phase2/no-cutover/2.5c-fixes-moq-outage.md`、junit `pytest-2.5c-fixes-moq-outage.xml`。
    * **① 采购 MOQ**：`NoBusinessRule` 新增 `edge_ids`（只对 MOQ 有效、不落 Q8-A 冻结表列、空值从指纹剔除）；`NoTightener` 新增 `supply_edges_bound` / `supply_edge_bound`（逐边取原料需求上界与供应边期间上限的较小值后求和）；`custom_constraints` 按边逐条约束采购变量 `BUY`，站点口径在「无出向车道但有已登记采购变量」时改用采购变量，同站点同 SKU 车道与采购并存时 fail-closed；适配层 `_translate_supplier_moq` 按 `(供应商, 工厂, 原料)` 逐边翻译 `SupplierMoqHook`（`min_order_qty > 0` 才建规则，NO 侧同键多条边 fail-closed）。**S2 的 `SupplierMoqHook` fail-closed 已按拍板①移除**；对应断言变更已登记（删 `test_supplier_moq_hook_fail_closed`，新增 4 项翻译测试）。
    * **② 停线窗口多 SKU**：`outage_windows._production_terms` 只汇总该产线已登记产量变量的 SKU，仅当该产线无任何已登记 SKU 时才报错（**S2 记录的 NO 侧缺陷已修复**；无停线场景早退、零影响）。
    * 校验（真实执行）：新增 `tests/test_no_cutover_2_5c_fixes.py` 12 项；NO 侧 12 个测试文件 **185 项 / 0 失败 / 0 错误 / 0 跳过**（49.311 秒）；本轮 7 个改动文件 `ruff check` 为 `All checks passed!`；NO-L0/L1/L2 指纹基线 `51e238a9…` 未变。
    * **⑤ `hybrid_12w_15m` 周桶接线（2026-12-25，已完成，未提交、未推送）**：证据 `docs/evidence/phase2/no-cutover/2.5c-hybrid-weekly-buckets.md`、junit `pytest-2.5c-hybrid-weekly.xml`。
      * 期间：前 3 个月各拆 4 个周桶 `W01..W12`（按月内天数 4 等分取整、**日粒度首尾相接不重叠**——NO 编译器要求「起 > 上一桶止」；`capacity_scale=0.25` 沿用 legacy、`days` 取真实天数），后 15 个月沿用月桶；期间数 ≤ 3 退回全月桶。
      * 需求：有明细订单按**真实交期**落桶（客户未登记 / 量非正 / 交期超规划期 → fail-closed）；无明细订单按**周桶天数占该月比例**分摊（拍板⑤）。
      * 锁定工单按 legacy 逐桶 `firm_qty × capacity_scale` 展开；班次分档期间专属行按 `month_id` 展开到该月各周桶标签。
      * 月度归集：NO 结果表先按「桶 → 月」归并（流量 / 成本求和、库存取首桶期初 + 末桶期末、峰值取 max、比率重算、增班与溢流仓按桶 `capacity_scale` 折算后求和），六张会议台账构造器零改动；周桶明细落 `summary["weekly_bucket_detail"]`（增量键）。
      * **hybrid + 上期基线 / 冻结区 / 防抖动 fail-closed**（legacy 月合计 vs NO 逐期，无法忠实表达）；无基线时 `frozen_periods` / `slushy_periods` 传 0 + warning。
      * 断言变更已登记：删除 `test_hybrid_granularity_fail_closed`，替换为「不支持粒度 fail-closed」+「hybrid + 基线 fail-closed」，并新增 8 项 hybrid 用例；`_write_case` 新增 `months` 参数（默认 3，既有数值不变）。
      * 校验（真实执行）：适配层 29 项全绿；NO 侧 12 个测试文件 **194 项 / 0 失败 / 0 错误 / 0 跳过**（65.617 秒）；`ruff check` `All checks passed!`；指纹基线 `51e238a9…` 未变。受控 5 个月案例冒烟：适配层 42,169.33 vs legacy 43,583.33（采购 −1,560.00 = 拍板④的 1.5 元/件、增班 +360.00、持货装卸 +556.00、长协 +1,026.67、现货 −1,796.67），差异清单初稿见证据 §9。
    * **下一步 S3**：逐调用方切流 + 核实 `/api/sop/diagnose-iis` + 在真实案例上产出正式「旧值 → 新值 → 原因」差异清单；随后 S4 与 Phase 2 终验。**未获确认不提交、不推送。**
  * **2.5c-S3 逐调用方切流（2026-12-26，已收口，未提交、未推送）**：证据 `docs/evidence/phase2/no-cutover/2.5c-s3-cutover.md`（已更新为收口结论）、**正式差异清单 `docs/evidence/phase2/no-cutover/2.5c-s3-diff-list.md`**、junit `pytest-2.5c-s3-cutover.xml`（r1）/ `-r2.xml`（r2）/ `-r3.xml`（r3）/ `-r4.xml`（r4，37 项全绿）、性能探针 `probe_100x12_timing.py` + `perf-100x12-timing-presparse.json` / `-sparse-preb1.json` / `perf-100x12-timing.json`。
    * **切流范围（已全部完成）**：`web/api/routers/sop.py`（6 处，含 `/diagnose-iis`）、`engine/sop/calibrator.py`（2 处）、`engine/sop/variance.py`、`engine/erp/exporter.py`、`engine/parsers/alx_no_results.py`（类型导入改自 `contracts`）、`scripts/run_sop_18m.py`（5 处）、`engine/sop/__init__.py`（三个 legacy 公开名别名到 NO 实现）；拍板⑧ 前置迁移已完成（`STRATEGY_PRESETS` / `SopPlanResult` 迁入 `engine/sop/contracts.py`，`planner.py` 保留同名再导出，仍作对照基准）。
    * **本轮修复的契约缺口**：① `summary["applied_hooks"]` 由类名字符串列表改为 legacy 兼容 dict（`name` = `hook.name`，增量 `type` / `translated_to` / `no_rules`；legacy 的 `binary_vars` / `constraints` 计数在 NO 编译期展开，翻译期不臆造）；② `iis_report` 由 NO 原生结构改为 legacy 键集合装配（新增 `engine/sop/diagnostics.py::build_iis_report_from_no_iis`，NO 原生结构保留在增量键 `no_native`）；③ IIS 类别 token 由 NO 词表映射到 legacy 词表（`FIRM_ORDER→FIRM_WORK_ORDER`、`FLOW_BALANCE`/`SINK_BALANCE→MATERIAL_BALANCE`、`WAREHOUSE_STORAGE`/`WAREHOUSE_THROUGHPUT→WAREHOUSE_CAPACITY`、`DEMAND`/`SERVICE_FLOOR→DEMAND_FULFILLMENT`、`CUSTOM_RULE` 按前缀 `MOQ_`/`SRC_`→`SUPPLIER_MOQ`/`SINGLE_SOURCE_LOCK`，成员 `no_category` 保留原值）；④ 解除 `engine.no` ↔ `engine.sop` 循环导入（`calibrator` 函数内延迟导入 + `engine/sop/__init__.py` PEP 562 延迟别名；修复前「先 `import engine.no.*`」直接 `ImportError`）。
    * **校验（真实执行）**：适配层 + IIS + ①②修复三文件 **44 项全绿**；`tests/test_no_cutover_compiler_l3.py` + `tests/test_no_cutover_q8a.py` **31 项全绿**（指纹基线 `51e238a9…` 未漂移）；`ruff check .` 为 `All checks passed!`；`/api/sop/diagnose-iis` 端到端用例已转绿。8 个 S&OP 测试文件：r1 **37 项 / 11 失败** → r2 **37 项 / 9 失败**（0 错误）。
    * **阻塞项（需拍板，未拍板前 S3 不收口、S4 不启动）**：**A** 车道 `rate_type` 超出项目自身 schema enum（6 项失败；`tests/test_m_s1_sop_18m.py` L85–86 `PER_TRIP`、`tests/test_blackbox_invariants.py` L187–264 `PER_KM`，legacy 不读车道费率故静默容忍，NO `_lane_unit_cost` fail-closed；`cases/**` 真实案例零命中；`test_blackbox_invariants` 6 项在 S4 删 `planner.py` 后会撞同一问题）；**B** 100×12 压测性能（断言 `< 15.0` 秒，NO 实测 22.891 / 25.953 秒；探针分解 legacy 1.688 秒 vs NO 内核 `run_no_plan` 28.75 秒，翻译+编译 < 0.15 秒，瓶颈 100% 在 NO 内核，同 Gurobi 同 `OPTIMAL`）；**C** IIS 提取耗时（`ELASTIC_DELETION_IIS` 10.016 秒 vs 断言 `< 5.0` 秒）；**D** ⚠️ **份额硬约束未翻译（本轮新发现的静默能力缺口）**：legacy 把 `supply_edges.min_share_pct`/`max_share_pct`（`SUPPLIER_SHARE`）与 `distribution_edges.min_share_pct`/`max_share_pct`（`DIST_SHARE`）作为硬约束，适配层零翻译、`NoSupplyEdge` 无 share 字段、NO 仅 L3 `SHARE_BOUNDS`（语义为「站点组占全网供给量份额」）且适配层不走 L3 → 切流后份额约束静默失效，legacy 不可行的份额冲突案例在 NO 下可能变可行；**E** 分销边 BACKUP 优先序微调（legacy `0.01 × priority_rank`）NO 侧仅采购/制造实现，待复核（低影响）。
    * **口径待确认**：拍板文字中的持货「÷365」与代码实值 `_HOLDING_DAY_COUNT_BASIS = 360.0` 不一致，需确认。
    * **停步（r1 历史记录，已被下方「收口结论」覆盖）**：S4 与 Phase 2 终验在 r1（9 失败）时未启动，因用户约定「全绿后删除 `planner.py`」。**未提交、未推送。**
    * **收口结论（2026-12-26，覆盖上方「阻塞项 / 口径待确认 / 停步」三条历史记录）**：A–E 与持货基数已全部按用户拍板落地，B1/B2/B3 三项新发现已修复；8 个 S&OP 文件 **37 项 / 0 失败**（r4）、切流守护 5 文件 **75 项 / 0 失败**、指纹 `51e238a9…` 未漂移、`ruff check .` 全绿。**S3 已收口。**
      * **A 车道 `rate_type`（选①）**：`tests/test_m_s1_sop_18m.py` `PER_TRIP`→`FIXED_PER_TRIP`、`tests/test_blackbox_invariants.py` 5 处 `PER_KM`→`DISTANCE_AND_FIXED`，不扩展 schema；车道费率生效引起的断言变化逐项登记在差异清单。
      * **B + C（不放宽阈值，做变量/库存稀疏化）**：`flow_balance` / `module_base` 按 arc 实际可承运 SKU 稀疏化车道流量与库存变量；100×12 NO 适配层 **25.953 s → 1.719 s →（B1 后）2.062 s**（阈值 15.0 s，legacy 1.219 s）；开源 IIS 用例 **10.016 s → 1.01 s**（阈值 < 5.0 s）；变量 474,300 → 30,780 → **28,980**，`S` 变量族 1,800 → **0**。
      * **D 份额硬约束（选①）**：新增 `engine/no/modules/share_bounds.py`（纯线性、无 0-1 变量，登记 `SUPPLIER_SHARE` / `DIST_SHARE` 中文 `ConstraintMeta`），`no_adapter._share_bounds` 完整翻译；70%+70% 份额冲突与 MOQ 冲突 IIS 用例真实 `feasible=False` 并输出中文冲突报告。
      * **E 分销 BACKUP 微调**：分销边补齐 `0.01 × priority_rank`（缺省 0，不影响既有基线指纹）。
      * **持货天数基数**：`_HOLDING_DAY_COUNT_BASIS` 统一为 **`365.0`**（对齐 2.2 拍板与 NO 引擎默认口径），360→365 变动已登记。
      * **B1（选①，封堵 L0 免费供给旁路）**：启用 L1 显式 `supply_edges` 时供应商 SOURCE 节点降级为中转，原料入厂只走 `BUY` 计价并受 MOQ 与份额硬约束；L0（无 `supply_edges`）行为与指纹零变化。
      * **B2（选①）**：`hybrid_12w_15m` 严格以 `pkg.monthly_demand_plan` 为需求总量真相源（前 3 个月按周桶天数占比拆进 `W01..W12`、18 个月总量守恒），明细订单仅在 warnings 披露；hetero 案例 `total_demand_qty` 350.0 → **26,850.0**。
      * **B3**：`engine/no/compiler_l1.py` 新增 `_float_or_default` / `_int_or_default`（仅 `None` / `NaN` / 空串回退，保留显式 `0.0`），替换 10 处 `or <default>`；`compiler_l2.py` / `compiler_l3.py` 排查后无需改动（其默认值本身为 0，不会吞掉有效值）。
      * **差额闭合**：micro 3 节点 × 2 期案例 legacy 19,640.00 vs NO **19,397.26**，差 **−242.74**（采购 −240.00 + 持货 −2.74）精确闭合；全部断言变更逐项登记在 `docs/evidence/phase2/no-cutover/2.5c-s3-diff-list.md` §3。
  * **2.5c-S4 退场 legacy planner（2026-12-26，已完成，未提交、未推送）**：证据 `docs/evidence/phase2/no-cutover/2.5c-s4-retire-planner.md`、junit `pytest-2.5c-s4-sop.xml` / `pytest-2.5c-s4-guards.xml`、NO-only 对账 `docs/evidence/phase2/no-l1/reconciliation-no-only-verify.json`。
    * **删除**：`engine/sop/planner.py`（删除前 1,990 行，SHA256 `b0e2b78b0971e48a0cb94a3ad8784783101dba98b0db33632a21e703893ba9a1`，已被 git 跟踪、可从 HEAD `626573d` 恢复）。
    * **解耦**：`tests/test_no_cutover_adapter.py` 移除 3 处 planner 导入与 `legacy` fixture，三组对照改为**删除前实测导出的冻结基线**（`STRATEGY_PRESETS` 对照 `contracts`；`_classify_load_level` 18 组合；六张台账列集合）；`tests/test_no_postprocess_kpi_gate.py` 移除 `solve_interplant_fast`，工单帧改由 `bundle.manufacturing_edges[["factory_id","sku_id"]]` 构造（门禁判据只读这两列，判定结果与解耦前一致）；`docs/evidence/phase2/no-l1/verify_no_l1_reconciliation.py` 改 **NO-only** 并对照**锁定**的 `reconciliation.json`（只读不重写）；`docs/evidence/phase2/no-cutover/probe_100x12_timing.py` 改 NO-only（输出 `perf-100x12-timing-s4-no-only.json`，不覆盖历史双引擎证据）；`s1_column_mapping.py` 增加 legacy 退场 fail-fast。
    * **死导入清零**：全仓 `*.py` 的 planner 导入命中 **0**；`importlib.import_module("engine.sop.planner")` 抛 `ModuleNotFoundError`；`engine.sop` 三个公开名（`solve_sop_plan` / `diagnose_sop_infeasibility` / `compare_sop_strategies`）均解析到 `engine.sop.no_adapter`。
    * **NO-only 对账**：`numeric_all_ok = true`，`no_360` 26,178.666666666664 / `no_365` 26,178.118721461185 与锁定基线**逐位相同**（`abs_diff = 0.0`），12 张表全部 `ok`；指纹 / 假设 / warnings / modules 逐字一致（本案例供应商 `SUP_1` 无出向车道，未触发 B1 降级）。
    * **回归（真实执行）**：8 个 S&OP 文件 **37 项 / 0 失败 / 0 错误 / 0 跳过**（72.737 s）；切流守护 5 文件 75 项 + KPI 门禁 9 项 + `tests/test_engine_decoupling.py` 4 项 = **88 项 / 0 失败 / 0 错误 / 0 跳过**（54.943 s）；`ruff check .` 为 `All checks passed!`；`engine/no/kernel.py` **243 行**（红线 < 400）。
    * **边界**：`engine/sop/interplant.py` 与 `engine/sop/fast_loop.py` 按 O1 暂留未删（`test_p32_damping_materials_granularity.py`、`test_m22_shopfloor_solvers.py` 仍在用，属 2.5d 范围）；2.5d 未启动。
  * **2.5c-S5 纯分销供应商起点采购计价（2026-12-26，已完成，未提交、未推送）**：证据 `docs/evidence/phase2/no-cutover/2.5c-s3-diff-list.md` §6、终验 `docs/evidence/phase2/no-cutover/phase2-final-verification.md`、junit `pytest-2.5c-s5-sop.xml` / `pytest-2.5c-s5-guards.xml` / `pytest-phase2-final-full-s5.xml`。
    * **缺口**：`distribution_only`（零工厂 / 零 BOM / 无 `supply_edges`）下供应商直供 DC 的干线发运在 legacy 计采购成本，NO 侧 `procurement_cost_cny` 只来自 `BUY` 采购变量 → 恒 0，`tests/test_pure_distribution_pipelines.py` L146 `procurement_cost_cny > 0` 失败（基线工作树确认 HEAD 上通过，属切流引入的真实业务缺口）。
    * **实施（拍板①）**：`NoArc.supply_unit_costs`（缺省空元组、`fingerprint()` 空值剔除，**基线指纹 `51e238a9…` 逐字节不变**）+ `supply_unit_cost()`；`flow_balance` 目标函数追加直供采购单价（与运费分两次累加、**不混算**），`extract` 独立归集「采购成本」并新增 `direct_supply_procurement` 结果表（仅在存在直供单价时出现，未登记时结果包 / 表键 / 科目逐字不变）；`no_adapter` 只对 `_allowed_trunk_skus` 中**起点为 SUPPLIER 站点**的通道定价（**不覆盖供应商→工厂入厂车道**，避免与 L1 `BUY` 重复计价），单价优先 `supplier_catalog.unit_cost_cny`、缺失回退 `products.unit_value`（缺省 100.0）并在 `warnings` 显式披露，`procurement_cost_cny` 与运费分列。
    * **数值**：纯分销案例 `procurement_cost_cny` 0.00 → **7,260,902.40**（与 legacy 逐位相同）、`total_cost_cny` 1,389,793.78 → **8,650,696.18**、`gross_margin_cny` 9,528,274.70 → **2,267,372.30**；与 legacy 仅剩既有持货口径差 **−34,272.00**；S5 后无「成本分解合计与 NO 目标值相差」告警。
    * **单测**：新增 `tests/test_no_cutover_s5_supplier_direct_supply.py` 3 项（多供应商比价 / 报价缺失回退 + warning 披露 / 指纹守护）；**未修改** `tests/test_pure_distribution_pipelines.py` L146，该用例恢复全绿。
  * **Phase 2 终验（2026-12-26，已完成，停在终验点）**：终验报告 `docs/evidence/phase2/no-cutover/phase2-final-verification.md`。
    * **回归（真实执行）**：全量 **488 项 / 1 失败 / 0 错误 / 0 跳过**（1032.91 s，**零代码级失败**）；8 个 S&OP 文件 **37 项 / 0 失败**（93.74 s）；守护 5 文件 + KPI 门禁 + `tests/test_engine_decoupling.py` + S5 新增 3 项 = **91 项 / 0 失败**（56.09 s）；纯分销用例 **1 项 / 0 失败**（99.00 s）。
    * **静态、构建与规模**：`ruff check .` 全绿；`npm run build` 通过（2271 modules，仅 chunk size 警告）；`engine/no/kernel.py` **243 行**（红线 < 400）；`planner.py` 死导入清零（197 个 `*.py` 扫描 **0** 命中、`import_module("engine.sop.planner")` 抛 `ModuleNotFoundError`、三个公开名均解析到 `engine.sop.no_adapter`）；输入指纹基线 `51e238a9…` 未漂移；NO-only 对账 `numeric_all_ok = true`（`no_360` 26,178.666666666664 / `no_365` 26,178.118721461185 逐位相同，12 张表 / 19 个成本科目全 ok，锁定基线 SHA256 未变）。
    * **路网用例（拍板 A）**：`tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints` 记为「**环境依赖未满足**（GraphHopper `127.0.0.1:8989`、OSRM `127.0.0.1:5000` 均未监听，`ANYLO_*` 环境变量 0 个），已在基线树复核非切流回归，**不计 PASS**」；本轮未重启路网容器。
    * **清理**：临时基线工作树 `C:\AI\Anylo-baseline` 已 `git worktree remove`（`git worktree list` 仅剩主树）。
    * **状态**：**未提交、未推送、未合入 `main`**；停在 Phase 2 终验点，待用户确认后再提交 / 推送 / 合入。
  * **Phase 2 收口与遗留小项统一处置（2026-12-26，用户确认终验通过）**：
    * **遗留 1**：`_share_bounds` 对未匹配 IR 车道的份额边**维持 warning 留痕**，不改 fail-closed。
    * **遗留 2**：分销份额组成员判定（NO 侧按「终到该站点且登记承运该 SKU 的全部车道」，比 legacy 略宽）与 NO `assumptions` 中「未建模能力：…供应商份额上下限、最小起订量…」过时措辞，记为**后续轻量清理项**。
    * **遗留 3**：`direct_supply_procurement` 接入 `engine/no/postprocess/path_reconstructor.py` 记为 **Phase 3 首批顺手补齐项**（确保纯分销全路径毛利归因完整）；ALX / ERP 导出**按需延后**。
    * **遗留 4**：2.5d（`engine/sop/interplant.py` / `engine/sop/fast_loop.py`）**维持 O1 暂留**，留待 Phase 3 / 4 退场。
    * **收口操作（已授权）**：本轮全部 2.5（a/b/c/S4/S5）代码、测试、证据与计划更新提交至 `refactor/phase2-no-engine` 并推送；以 `--no-ff` 合入 `main`，在合并节点打附注标签 `milestone/phase2-no-engine-complete`，并推送 `main` 与该标签；实际哈希以 git 历史（分支提交 / 合并提交 / 标签）为准。
    * **下一阶段**：停在 **Phase 3（Headless Server 与可编程底座）** 启动前，等待下一步指令。

### NO-First Phase 3：Headless Server 与可编程底座（2026-12-26 启动，本轮 3.0 + 3.1）

* **分支与状态**：开发分支 `feat/phase3-headless-server`（自干净 `main` `15a660a` 创建）；3.0 + 3.1 已提交 `2baff1d`、3.2 已提交 `519d897`，均已带代理推送至 `origin/feat/phase3-headless-server`；**3.3（DES 压测端点 + CLI + Python SDK + 标准 MCP Server）已验收通过、提交推送，`--no-ff` 合入 `main` 并打附注标签 `milestone/phase3-headless-complete`（已推送）**；停在 **Phase 4（高管商业假设层 + AOP 财务缺口 + GFA→NO→DES 全链路闭环）** 启动前，等待下一步指令。
* **切片 3.0（Phase 2 遗留顺手补齐，零破坏）**：证据 `docs/evidence/phase3/3.0-path-reconstructor/`。
  * **3.0-1（对应 Phase 2 遗留 3）**：`engine/no/postprocess/path_reconstructor.py` 纳入 `direct_supply_procurement`（`_CostBook.direct_supply` 字段、与 `purchase` 表同键去重并追加 note、首跳 `leg I` 归因 `purchase_cost_cny`）；新增 `tests/test_no_path_reconstructor_direct_supply.py` **5 项全绿**；既有 CTS 113 条路径对账复跑 **113 = 113**，差异收敛至浮点噪声（profit 3.64e-12、purchase 9.09e-13）、notes 未变。ALX / ERP 导出仍**按需延后**。
  * **3.0-2（对应 Phase 2 遗留 2 的措辞部分）**：新增 `engine/no/assumptions.py::refresh_unmodeled_assumptions`（条件化改写「未建模能力」行；一项能力都未登记时**返回同一 IR 对象、指纹不变**；`策略预设` 始终保留），接线 `engine/no/compiler_l3.py` 结尾与 `engine/sop/no_adapter.py`（share_bounds 注入后）；新增 `tests/test_no_assumptions_refresh.py` **7 项全绿**（含 L0 基线指纹 `51e238a93c61a92beba541622ad455094284c0ea04e842ec71d5d5c7179327b9` 守护）；NO-only 锁定对账复跑 `numeric_all_ok = true`、输入 / 输出指纹 identical、assumptions / modules / warnings 零漂移，锁定基线 `docs/evidence/phase2/no-l1/reconciliation.json` SHA256 `63723b05…` 未变。**分销份额组成员判定**（遗留 2 剩余部分）仍待后续轻量清理。
* **切片 3.1（子进程隔离 Worker 池 + 持久化任务状态机 + `run_manifest.json`）**：证据 `docs/evidence/phase3/3.1-worker-manifest/`。
  * **Q8-A 零破坏持久化（只增新表）**：`engine/storage/models.py` 新增 `HeadlessJobRow`（`headless_jobs`，`idempotency_key` 唯一约束）/ `HeadlessBatchRow` / `HeadlessBatchItemRow`；`engine/storage/repository.py` 新增 11 个状态机函数（幂等创建、状态更新、列表、脏任务恢复、批次与批次项）。旧库副本三向验证 `passed = true`：原件 sha256 `57005a99…`（35,422,208 字节）未改动，基线 39 表 → 升级 53 表，**既有表差异「无（全等）」**，回滚后与基线逐表全等，重建幂等、新表全空。
  * **子进程隔离执行**：`engine/headless/coordinator.py`（`HeadlessJobCoordinator`，`max_concurrency` 默认 2 可配置）、`worker_entry.py`（`python -m engine.headless.worker_entry --job-dir …`）、`jobs.py`；每任务独立 `subprocess.Popen`，**不使用 `ThreadPoolExecutor` 或共享池**；`request.json` / `result.json` / `run_manifest.json` / `worker.log` 按 `<runs_dir>/headless/<job_id>/` 原子落盘（临时文件 + `os.replace`），**子进程不写 SQLite**、状态表统一由父进程协调器读写；`cancel_job` 对 QUEUED 直接置 `CANCELLED` 不派发、对 RUNNING 杀进程树（Windows `taskkill /PID /T /F`）并回收退出码；单任务超时自动强杀置 `TIMED_OUT`；`max_threads` 经 `run_no_plan(..., max_threads=)` 透传 `SolverOptions.threads`（**未改 `NoRunConfig`**，config 指纹载荷不变）；重启恢复把残留 `RUNNING` / `QUEUED` 显式标 `FAILED`（`PROCESS_INTERRUPTED`）。
  * **不可变审计清单**：`engine/headless/manifest.py` 每次结束（含失败 / 不可行 / 超时 / 取消）原子写 `run_manifest.json`（26 项强制字段 + `objective_total` / `solve_status` / `exit_code` / `rerun_of` 等补充字段；`write_manifest` 命中已存在即 `FileExistsError`），并提供 `verify_deterministic_rerun`（新子进程复跑比对 `input_sha256` / `config_sha256` / `output_sha256` / `objective_total`）。
  * **鉴权预留（本轮不挂路由）**：`engine/headless/auth.py` 的 `ANYLO_API_TOKENS` 策略——未配置时仅放行本机回环（`127.0.0.1` / `::1`），配置后或非本机访问强制校验 Bearer Token（`hmac.compare_digest`）。
  * **新增单测**：`tests/test_headless_manifest.py` **11 项**、`tests/test_headless_coordinator.py` **12 项**（全部真实子进程）。
* **6 项必测场景（真实执行，报告 `docs/evidence/phase3/3.1-worker-manifest/headless-scenarios.md`）**：① 3.0 纯分销采购闭合 + 既有 CTS / 指纹守护回归通过；② 运行中 `cancel_job` → `CANCELLED`、worker pid 与派生 pid 均已退出、后续排队任务正常派发成功；③ 1.5 s 短超时 → 自动强杀 + `TIMED_OUT` + 清单落盘；④ `max_concurrency=2` 提交 4 任务（实测最大并发 2、最大排队 2）+ 相同 `idempotency_key` 返回同一 `job_id` 且不新增任务行；⑤ 同一真实 NO 的 **L0 / L2 / L3** 各跑两次，`input_sha256` / `output_sha256` / 目标值逐位一致，`verify_deterministic_rerun` `identical = true`；⑥ Q8-A 旧库副本三向验证 `passed = true`。
* **回归与红线（真实执行）**：新增单测 + NO / 门禁 / 解耦核心回归共 14 个文件 **175 项 / 0 失败 / 0 错误**（202.94 s，完整输出 `docs/evidence/phase3/3.1-worker-manifest/pytest-core-regression.txt`）；`ruff check .` 全绿（`ruff-check.txt`）；`engine/no/kernel.py` **250 行**（红线 < 400）；L0 基线指纹 `51e238a9…` 未漂移。
* **如实披露**：首轮取证实跑期间本地设备连接中断，该轮出现 1 项失败（`tests/test_headless_coordinator.py::test_idempotency_key_returns_same_job_without_solving_twice`）与 2 项 `ruff I001`（`engine/headless/jobs.py`、`tests/test_no_assumptions_refresh.py` 导入顺序）。ruff 两处已按最小改动修正并复核全绿；该用例单独复跑与本轮全量复跑均通过，**根因未定位**（首轮失败详情未留存，疑为设备离线期间的瞬时环境抖动），如再复发以 `pytest-core-regression.txt` 完整输出定位。
* **本轮内部设计取舍（待复核确认）**：① `max_threads` 走 `run_no_plan(..., max_threads=0)` keyword，不改 `NoRunConfig`；② 取消 / 超时验收使用 worker 请求里的诊断性 `hold_seconds` / `hold_child`（不参与任何业务口径）；③ 鉴权预留落在 `engine/headless/auth.py` 而非 `web/api/config.py`；④ 批次状态随子任务终态滚动（优先级 FAILED > TIMED_OUT > CANCELLED > SUCCEEDED）；⑤ 任务状态语义：`job_status = SUCCEEDED` 表示执行完成并落盘，求解状态单独记 `solve_status`（不可行时 `kpi_publishable = false`）；⑥ 取消 / 超时 / 崩溃的父进程兜底清单 `input_sha256` / `config_sha256` / `output_sha256` 为 `null`；⑦ `artifact_files` 不含 `worker.log`（父进程持有句柄、清单写出时未定稿）；⑧ 状态库与输入案例库建议分文件（规避 Windows 写锁）。
* **Phase 2 遗留状态更新**：遗留 1（`_share_bounds` 未匹配车道维持 warning 留痕）维持；遗留 2 的措辞部分已在 3.0-2 完成、**份额组成员判定仍待清理**；遗留 3（`direct_supply_procurement` 接入还原器）**已在 3.0-1 完成**；遗留 4（2.5d `engine/sop/interplant.py` / `engine/sop/fast_loop.py`）维持 O1 暂留。
* **证据目录备注**：`docs/evidence/phase3/3.0-path-reconstructor/case/` 与 `alx-cts-engine-reconstruct.stdout.json` 为包装脚本生成的临时产物，可按需清理；`3.1-worker-manifest/manifests/` 与 `logs/` 为本轮 6 项场景的清单与日志摘录。

### NO-First Phase 3 切片 3.2：版本化 Headless OpenAPI（`/api/v1/headless/*`）（2026-12-26）

* **状态**：实现 + 验收已完成，**已提交 `519d897` 并带代理推送至 `origin/feat/phase3-headless-server`（`2baff1d..519d897`）**；证据 `docs/evidence/phase3/3.2-headless-api/`（`headless-api-verification.md` / `.json`、`headless-api-pytest.log`、`regression-existing-api.log`；其中「未提交、未推送」为验收当时的快照）。
* **路由与鉴权**：`web/api/routers/headless.py` 以 `APIRouter(prefix="/v1/headless", dependencies=[Depends(require_api_token)])` 挂在既有 `api_router` 下，**实测挂载 10 条路由**（`POST /validate`、`POST /no/solve`、`POST /batches`、`GET /batches/{id}`、`POST /batches/{id}/cancel`、`GET /jobs`、`GET /jobs/{id}`、`POST /jobs/{id}/cancel`、`GET /jobs/{id}/manifest`、`GET /jobs/{id}/result`），与既有 `/api/*` 互不冲突。鉴权沿用 `engine/headless/auth.py`：未配 `ANYLO_API_TOKENS` 仅放行回环、非回环 `403`；配置后缺 / 错 Bearer 一律 `401`（带 `WWW-Authenticate: Bearer`），回环不再豁免。
* **无状态输入**：`engine/headless/inputs.py`（JSON 表字典物化 `case.yaml` + `base/*.csv`、ZIP 解压拒绝路径穿越、`BundleView` 覆盖帧视图、批跑变体 overlay 需求乘子 / 关税乘子 / 候选站点三态，底表缺失与未知字段一律 fail-closed）+ `engine/headless/validation.py`（`audit_case_bundle_report` + 班次阶梯 + NO 表逐张校验，**无任何绕过开关**）。`/validate` 与 `/no/solve` 前置零 `ERROR` 硬门禁：任一 `ERROR` → `422` + 单元格级报告，请求体额外字段（含 `skip_gate`）不参与判定且**不创建任务**。
* **求解与产物**：`/no/solve` 支持 `level`（L0–L3）、`config` + 顶层 `solver_preference` / `solution_pool_size` / `time_limit_seconds`、`timeout_seconds`（作业硬超时，协调器强杀）、`max_threads`、`include_paths`、`sync`、`Idempotency-Key`、`webhook_url`；成功返回目标分解、全路径 4 视图（`tables/paths/*.csv`）、`summary.service`（需求 / 交付 / 缺货 / 服务水平）、`summary.solution_pool`、不可行结构化中文 IIS、`kpi_publishable` / `kpi_gate_reason` 与 `run_manifest` 摘要。
* **有状态批跑**：`/batches` 需 `project_id` + 基准 `scenario_id`，展开 `variants` + `matrix` 笛卡尔积后、`submit_batch` 之前调 `enforce_run_gate`（**零绕过**，未确认输入版本 → `409`）；`GET /batches/{id}` 给批次行、子项进度、已完成项横向对比表与帕累托非支配标记（轴：`objective_total` 最小化 × `service_level` 最大化，另标唯一 `recommended`）；`POST /batches/{id}/cancel` 真实终止运行中子进程。
* **Webhook**：`engine/headless/webhook.py`（stdlib `urllib`，仅 `http/https`，带超时、最多 3 次尝试、指数退避 `backoff * 2**(n-1)`，仅 2xx 算成功；注册落 `<runs_dir>/headless/_webhooks/<key>.json`，投递结果独立追加 `<key>.deliveries.jsonl`）；`engine/headless/coordinator.py` 增加可选 `notifier` 与终态钩子，**投递失败绝不改写任务 / 批次状态**。
* **生命周期与配置**：`web/api/main.py` 的 `_lifespan` 内建 `WebhookNotifier` + `HeadlessJobCoordinator` 并 `start()`（启动即清扫残留 `RUNNING` / `QUEUED`），初始化异常仅 warning、路由返回 `503`（**绝不影响既有 `/api/*`**），关闭时 `coordinator.stop(cancel_running=True)`；`web/api/config.py` 新增 `headless_state_db` / `headless_max_concurrency=2` / `headless_enabled`（env `ANYLO_HEADLESS_STATE_DB` / `ANYLO_HEADLESS_MAX_CONCURRENCY` / `ANYLO_HEADLESS_ENABLED`）+ `resolve_headless_state_db`（状态库与输入案例库分文件）。
* **六组端到端验收（真实执行）**：`tests/test_headless_api.py` **15 项 / 0 失败 / 115.84 s** —— ① 鉴权矩阵；② 无状态 `/validate` + `/no/solve`（JSON 与 ZIP 均跑通并产出全路径 4 视图 + `run_manifest`；含 `ERROR` 输入 `422` 硬阻断，带 `skip_gate` 仍阻断；不可行案例返回结构化中文 IIS）；③ 幂等（`/no/solve` 与 `/batches` 相同 `Idempotency-Key` 返回原 ID、不重复求解）；④ 批跑与取消（8 组情景矩阵并发跑通 + 帕累托对比表；运行中 `POST /jobs/{id}/cancel` 与 `POST /batches/{id}/cancel` 真实终止子进程树）；⑤ Webhook（本地临时接收器验证 3 次重试后成功、目标不可达不影响任务 `SUCCEEDED`、非 http/https `422`）；⑥ 既有 `/api/*` 零破坏（路由清单与前缀隔离、`/api/health` 与 `/api/projects` 正常）。
* **回归与红线（真实执行）**：`tests/test_m41_api.py`、`tests/test_p33_run_gate.py`、`tests/test_solver_backends_and_iis.py`、`tests/test_engine_decoupling.py`、`tests/test_headless_manifest.py`、`tests/test_headless_coordinator.py` 共 **58 项 / 0 失败 / 208.50 s**；`ruff check .` 全绿；`engine/no/kernel.py` **250 行**（红线 < 400）；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）未被改动。
* **验收过程中两处实现修正**：① ZIP / multipart 路径的 `sync`、`include_paths` 来自字符串，原 `bool("false")` 恒真 → 新增 `_as_bool`，并允许 `config` 以 JSON 字符串传入；② `GET /batches/{id}` 读之前先 `coordinator.poll()`，避免批次汇总状态落后于子任务终态（与取消端点一致）。
* **边界与遗留**：`/batches` 的 DB 来源仅支持 L0（`warehouse_capacities` / `transport_capacity_pools` / `monthly_demand_plan` 不是 DB 表，班次阶梯与 11 张 NO 表由 worker 侧补齐），验收矩阵按 L0 实跑；取消 / 超时验收沿用 3.1 诊断钩子，**公开 API 请求体不暴露**；3.3（CLI / SDK / MCP）见下节。

### NO-First Phase 3 切片 3.3：三大可编程入口（CLI + Python SDK + 标准 MCP Server）+ DES 压测端点（2026-12-26）

* **状态**：实现 + 验收已完成，**已提交并带代理推送至 `origin/feat/phase3-headless-server`，`--no-ff` 合入 `main`，并在合并后的 `main` 节点打附注标签 `milestone/phase3-headless-complete`（`main` 与标签均已推送）**；证据 `docs/evidence/phase3/3.3-cli-sdk-mcp/`（`cli-sdk-mcp-verification.md` / `.json`、`cli-pytest.log`、`sdk-pytest.log`、`mcp-pytest.log`、`headless-api-pytest.log`、`phase3-full-regression.log`、`decoupling-pytest.log`、`ruff-check.txt`、`web-ui-build.log`、`quality-gates.txt`）；Phase 3 终验报告 `docs/evidence/phase3/phase3-final-verification.md`。
* **依赖口径**：**零新增第三方依赖**（实测本机已装 `httpx` / `pandas` / `uvicorn` / `yaml` / `numpy`，未装 `mcp` / `typer`）——CLI 用标准库 `argparse`、MCP 用标准库 JSON-RPC 2.0 over stdio、SDK 用既有 `httpx` + `pandas`。
* **DES 压测端点（第 11 条路由）**：`POST /api/v1/headless/des/stress-test`——有状态（`project_id` + `scenario_id`）走 `enforce_run_gate` 运行硬门禁、无状态（JSON / ZIP 案例包）走物化 + 逐张校验 + 零 `ERROR` 硬门禁；复用 `HeadlessJobCoordinator` 子进程执行 `engine/des/` 多 Replication，产出 `otif_band`（mean / p10 / p50 / p90）、`ttr_band`（mean_days / p50_days / p90_days / max_days / triggered_mean_days / trigger_rate）与 `run_manifest.json`；`des_config` 非法一律 `422 CONFIG_INVALID`（`DesConfig(**overrides)` 提前 fail-closed）。**3.2 既有 10 条路由全部在位、零破坏**。
* **门禁口径统一（无绕过路径）**：`web/api/routers/headless.py` 抽取 `_prepare_job_input`（有状态 `enforce_run_gate` / 无状态零 `ERROR`，只给一个 id → `422 BAD_REQUEST`）与 `_build_batch_requests`，`des_stress_test` 与 `create_batch` 均改为调用；CLI / MCP 本地后端直接复用这些函数与端点函数（`coordinator=` 显式传参），**不另立门禁口径**。
* **CLI**（`engine/headless/cli.py`，`[project.scripts] anylo = "engine.headless.cli:main"`，同时支持 `python -m engine.headless.cli`）：本地直连（进程内协调器）与远程（`--server` / `--token`，优先 `ANYLO_SERVER_URL` / `ANYLO_API_TOKEN`）双模式；子命令 `validate` / `solve no` / `batch` / `stress-test des` / `job status|cancel|manifest|result`；退出码 `0` 成功 / `1` 运行期错误 / `2` 参数错误 / `3` 门禁阻断 / `4` 鉴权 / `5` 任务终态非 `SUCCEEDED`；`--out-dir` 落 `job.json` / `run_manifest.json` / `result.json` / `manifest_summary.json` / `tables/**.csv` / 批跑 `batch.json` + `comparison.csv`。本地模式用 `importlib` 独立装载 `web/api/config.py`（绕开 `web/api/__init__.py` 连带拉起 FastAPI）。
* **Python SDK**（`engine/headless/client.py`，包顶层 PEP 562 `__getattr__` **惰性导出**，worker 子进程启动不加载 `httpx` / `pandas`）：`AnyloHeadlessClient` 支持 `base_url` / `token` / `timeout` / `transport` / `client` 注入与上下文管理器；方法 `validate` / `solve_no` / `stress_test_des` / `create_batch` / `get_batch` / `wait_batch` / `cancel_batch` / `get_job` / `wait_job` / `cancel_job` / `get_manifest` / `get_result` / `result_to_dataframes`；异常分层 `AnyloAuthError`（401/403）、`AnyloGateBlockedError`（409/422，携带单元格级 `validation_report` / `reason_code` / `error_code`）、`AnyloJobFailedError`。
* **标准 MCP Server**（`engine/headless/mcp_server.py`，`python -m engine.headless.mcp_server`）：newline-delimited JSON-RPC 2.0 over stdio，实现 `initialize` / `notifications/initialized` / `ping` / `tools/list` / `tools/call`（未实现方法 `-32601`、未知工具 / 参数 / 缺必填 `-32602`，工具错误走 `isError=true` + `structuredContent`）；**严格只暴露 4 个只读 / 计算型工具** `validate_network` / `run_no_scenario` / `diagnose_infeasibility` / `stress_test_des`，`assert_read_only_tools()` + `WRITE_TOOL_KEYWORDS` 自检禁止任何写库工具名；`--mode local|remote` / `ANYLO_MCP_MODE` 切换后端，`main()` 把进程内 `sys.stdout` 改道 `stderr` 保护协议通道。
* **三套真实端到端测试（真实执行）**：`tests/test_headless_cli.py` **5 项 / 0 失败 / 56.18 s**（真实子进程 CLI）；`tests/test_headless_sdk.py` **10 项 / 0 失败 / 47.80 s**（真实 `uvicorn.Server` 线程 + 真实 lifespan + 真实协调器子进程 + `client=TestClient` 无端口注入）；`tests/test_headless_mcp.py` **7 项 / 0 失败 / 16.38 s**（真实子进程 stdin/stdout JSON-RPC 2.0，含「工具清单无写库越权工具」断言、ERROR 阻断、不可行中文 IIS、DES 置信带）。共享夹具 `tests/headless_support.py`（`cases/` 只读目录未改动，工程库一律临时 DB，**未指向** `output/project.sqlite`）。
* **Phase 3 终验（真实执行）**：全仓后端回归 **558 passed / 2 failed / 1051.66 s**（断言更新**前**的一轮）；断言更新后单独复跑 `tests/test_headless_api.py` **15 passed / 0 failed / 89.65 s**、`ruff check .` 全绿；`tests/test_engine_decoupling.py` **4 passed / 6.87 s**；`npm run build`（`web/ui`）通过；`engine/no/kernel.py` **250 行**（红线 < 400）；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）**未改动**。
* **两项失败处置**：① `tests/test_headless_api.py::test_existing_api_routes_untouched`——3.2 的「headless 路由集合恰为 10 条」快照断言与 3.3 新增第 11 条路由**结构性冲突**，实测差异仅为多出 `/api/v1/headless/des/stress-test`；经确认**显式**更新为 11 条（仅追加该路径，其余断言不变，非静默修改），复跑 15/15 全绿，**已收口**；② `tests/test_routing_and_gfa.py::test_routing_and_gfa_api_endpoints`——`route_coords is None`，本机 GraphHopper 停机的路网环境依赖（与 Phase 2 终验同一项），按既有约定如实标注、**不记 PASS**、不重启路网容器。
* **组合回归口径（如实登记）**：断言更新后**未**重跑 17 分钟全仓回归，按受影响面单独复跑 `tests/test_headless_api.py`（15/15）+ `ruff check .`（全绿）；除路网环境项外无其他未复跑验证项。
* **本轮实现修正**：① 目录输入改走 `pack_case_zip`（JSON 表字典会丢 `case.yaml` 的 `horizon_start` / `horizon_weeks` / `scenarios/`，实测导致 worker 报「有 3 条需求超出计划期」）；② `HeadlessJobCoordinator` 改为全关键字参数构造；③ SDK 传输注入收敛——`httpx.ASGITransport` 为异步专用（只有 `aclose()`），ASGI 应用改用 `client=TestClient` 注入，`Authorization` 改为按请求附带（注入外部客户端时令牌仍生效）；④ 经确认显式把 `tests/test_headless_api.py` 的 headless 路由快照断言由 10 条更新为 11 条。
* **口径披露**：DES 任务 `input_sha256` 为 `null`（无 NO IR 指纹口径，**未新造哈希口径**）；DES 摘要新增 `otif_band` / `ttr_band` 会改变 DES 任务 `output_sha256`（无锁定基线），3.1 / 3.2 回归已复跑确认无既有断言受影响；实测 `ttr_band` 全 0 因测试使用 `enable_disruptions=false`；`/batches` 的 DB 来源仍只支持 L0。
* **收口与停步**：3.3 已提交推送、`--no-ff` 合入 `main`、附注标签 `milestone/phase3-headless-complete` 已推送；停在 **Phase 4（高管商业假设层 + AOP 财务缺口 + GFA→NO→DES 全链路闭环）** 启动前，等待下一步指令。

## NO-First Phase 4：高管商业假设层 + AOP 财务缺口 + GFA→NO→DES 全链路闭环

### Phase 4 切片 4.0：契约勘查与设计定稿（2026-12-26）

* **状态**：**契约勘查 + 设计定稿完成（v0.2 设计基线）**——已按 2026-12-26 五项拍板修订；设计规格 `docs/no-first-phase4-design.md`（v0.2）**已提交到分支 `feat/phase4-executive-assumptions`（自 `main@07a2d83`，暂不推送）**，本轮未改任何运行代码。命名说明：`docs/phase4-design.md` 是已归档的旧「阶段 4」（M4.1–M4.4 本地 Web 分析工作台），与 NO-First Phase 4 无关，**不覆盖**。
* **架构口径**：对照 `docs/no-first-architecture-v2.md` §5.1（GFA→NO→DES 同源闭环）、§5.2（商业假设台账与 AOP 缺口瀑布 + 3 方案权衡卡）、§5.3（双层门禁与 AI 治理）、§6 Phase 4 行（独立验收门槛：业务用户无需手改底层 CSV/YAML 即可完成「改假设 → 对比 AOP 缺口 → 一键压测候选方案 → 输出带风险下界与门禁状态的决策简报」）。
* **勘查结论（已复核，可复核位置见设计文档第 2 节）**：① 商业假设台账 / AOP 缺口**代码零实现**，`engine/no/postprocess/financial_gap.py` 缺失；② **GFA→NO 引擎层桥接已存在**（`engine/no/gfa_bridge.py`：`gfa_result_to_no_l2_inputs` / `apply_gfa_inputs_to_bundle`，单测在 `tests/test_no_l2_kernel.py`），但**无任何 API / Headless / UI 入口调用**，且按既有硬约束**不生成车道**（避免臆造距离与费率）；③ **DES 不消费 NO 方案**——`engine/des/compiler.py::compile_case_to_des_network` 把 `bundle.sites` 全量编入网络，不识别 `site_facility_options.inclusion_type` 与开闭决策，NO→DES 必须显式桥接且 fail-closed；④ AOP 四项口径数据源已具备：NO-L3 收入明细（`revenue_cny` / `gross_profit_cny`）与营运资金明细（`ending_qty × unit_value_cny` → `working_capital_cost_cny`）、`path_reconstructor` 全路径 4 视图、3.3 DES `otif_band` / `ttr_band`；⑤ `engine/ai_governance/` 四分权与 `web/api/routers/governance.py`（`/review`、`/reviews`、`/reviews/{id}`、`/reviews/{id}/signoff`）、`web/api/routers/reports.py` 的 `POST /api/reports/export` 已就位，但**未接假设台账 / AOP 缺口 / DES 置信带 / 门禁状态**；⑥ `engine/no/postprocess/kpi_gate.py::evaluate_no_kpi_gate` 已实现 5 判据（求解非最优、MIP Gap 超阈值 `mip_gap > max_mip_gap`——即架构 §5.3 所述「Gap 超阈值」，**已实现**，v0.1 的误述已在 v0.2 更正；另有松弛被触发、无供给信息原料、有效产能振荡）；按拍板 2 **不新增**「AOP 经营缺口」判据——经营缺口是业务事实而非计算失效。
* **红线复核**：`NoRunConfig.fingerprint()`（`engine/no/contracts.py`）对 `solution_pool_size == 1` / `objective_mode == "MIN_COST"` / `wacc_annual_rate == 0.0` 采取「默认值即从载荷剔除」；Phase 4 新增任何 config 旋钮**必须沿用同一模式**，以保持 L0 基线指纹 `51e238a9…` 与 Phase 2 / 3 既有证据不变。
* **切片顺序（已拍板）**：4.1-1 `financial_gap.py` 无状态纯计算（零 DDL、不改 `kernel.py` 与既有指纹）→ 4.1-2 假设台账 + AOP 目标持久化（Q8-A 新表 + 假设集版本/确认）+ 原料价格等新变体字段 + Headless / CLI / SDK / MCP 暴露 → 4.2-1 GFA→NO 一键入口（复用 `gfa_bridge.py`）→ 4.2-2 NO→DES 桥接 + 一键压测（复用 3.3 `des/stress-test`）→ 4.3 AI 质询与决策简报扩展 → 4.4（Phase 4 最后切片）前端「决策总览与方案对比」。分支 `feat/phase4-executive-assumptions`（自 `main@07a2d83`）。
* **拍板结论（2026-12-26，五项 + 分支节奏）**：① **原料价格波动本轮纳入建模**——走数据层内存覆盖（`BundleView` / `apply_variant_overlay`），缩放 `supply_edges.unit_cost_cny` 与 `supplier_catalog.unit_cost_cny`，支持全局或按物料（`raw_sku_id`）乘子；**不改** `NoModelInput` IR 字段结构与 `NoRunConfig`；未传或乘子 = 1.0 时零变更、基线指纹 `51e238a9…` 逐字节不变；采购底表缺失 **fail-closed**。② **AOP 缺口与门禁分离**——经营缺口（未达 AOP 目标）是业务事实，**绝不**纳入 `kpi_publishable` 阻断，改由 `financial_gap` 输出经营状态 `ON_TRACK` / `AT_RISK` / `GAP_EXCEEDED`；仅财务口径残缺（如产品未配售价导致收入归零）时输出独立字段 `gap_publishable = false` + 中文 `gap_gate_reason`，**不静默改变既有 `NoPlanResult.kpi_publishable`**。③ **3 方案来源在计算层解耦**——`financial_gap.py` 接收任意 1..N 套已解 NO 方案（可选附 DES 压测结果），不写死来源；编排层同时支持两类来源且均不改 NO 内核：L2/L3 结构备选（复用 `solution_pool_size` K ≤ 3）与 L0–L3 通用三向经营权衡变体（利润优先 / 现金流优先 / 交付韧性优先，复用既有批跑机制，避免纯 LP 场景解池只有 1 套解）。④ **前端范围**——本轮依次落地 4.1-1 → 4.1-2 → 4.2-1 → 4.2-2 → 4.3（后端 + Headless / CLI / SDK / MCP + 简报导出），**4.4 前端「决策总览与方案对比」单列为 Phase 4 最后切片**；4.3 完成后如实标注待 4.4 闭环，不提前宣称前端验收完成。⑤ **假设台账版本与确认**——有状态正式批跑与正式简报需要「假设集版本哈希 + 确认记录」（Q8-A 新增独立表，沿用 `scenario_confirmations` 的 `409 NOT_CONFIRMED` / `DATA_CHANGED` 硬阻断、无绕过开关）；无状态沙盘试算走零 `ERROR` 校验即可，但输出显式标注 `assumption_set_confirmed = false`。⑥ **分支与节奏**——自 `main@07a2d83` 创建 `feat/phase4-executive-assumptions`，4.0 设计基线提交到该分支（暂不推送），随后进入 4.1-1，停在 4.1-1 验收点。
* **停步点**：4.0 设计基线（v0.2）已提交到 `feat/phase4-executive-assumptions`（**未推送**）；随后进入 **4.1-1**（`engine/no/postprocess/financial_gap.py` 无状态纯计算，零 DDL、不改 `kernel.py` 与既有指纹），完成单测 / 相关回归 / `ruff check` / 证据落盘后停在 **4.1-1 验收点**汇报，**未获确认不提交、不推送**。环境补充：本机 `anylo-graphhopper` 路网容器已恢复运行并迁回主仓库 `infra/graphhopper`，供 4.2-1 实测使用。

### NO-First Phase 4 切片 4.1-1：AOP 财务缺口与多方案权衡（无状态纯计算）（2026-12-26）

* **状态**：首轮实现 → 用户源码复核提出 3 处实质口径与门禁缺陷 → **本轮已在工作树修复并补齐回归测试、全部复跑通过**，停在 **4.1-1 复验点**——代码**未提交、未推送**，未启动 4.1-2；证据 `docs/evidence/phase4/4.1-1-financial-gap/`（`financial-gap-verification.md`、`financial-gap-pytest.log`、`regression-core.log`、`regression-no-l2-l3.log`、`ruff-check.txt`）。
* **范围**：仅新增 `engine/no/postprocess/financial_gap.py` 与 `tests/test_financial_gap.py`，**未改任何既有代码**；零 DDL、未改 `engine/no/kernel.py`（仍 250 行）、未改 `NoRunConfig` / `NoModelInput` 字段结构与 `fingerprint()`、未改 `postprocess/__init__.py` 导出面（与 `path_reconstructor` 一致按模块路径引用）。
* **口径**：`shortfall > 0` 统一表示未达标；收入 / 毛利 / OTIF 越高越好（`目标 − 实际`），库存资金占用越低越好（`实际 − 目标上限`）；OTIF 实际值取 **DES `otif_band` P10**（交付风险下界），不以 NO `service_level` 顶替。
* **毛利口径（复审修复 ②）**：`gross_profit_cny` = `revenue_cny − total_network_cost_cny`（真实全网经营利润），`total_network_cost_cny` 从 `result.cost_breakdown` 汇总**全部成本科目**并显式剔除 `tariffs_and_finance.REVENUE_LABEL`（「收入」）负收入项以避免双算（**MIN_COST / MAX_PROFIT 均适用**）；`cost_breakdown` 为空且传入非空 `reconstruction` 时取 `path_detail["profit_cny"].sum()`；两者皆无则标**毛利口径残缺，不退回标准单位价差**；`notes` 注明口径。NO `revenue` 表的 `gross_profit_cny`（售价 − 标准单位成本）不再直接用于方案对比。
* **库存资金占用口径（复审修复 ①）**：占用额是**存量**，先按 `period` 汇总每期全网占用（`ending_qty × unit_value_cny`），再按 `period_days` 做**时间加权平均**（缺该列或非数值时按**期间数求均值**），不再全表 `sum`；`working_capital_cost_cny` 保持**全期合计**（流量）。新增可选入参 `unit_values: Mapping[str, float] | None = None`：`wacc = 0`（无 `working_capital` 表）但存在 `inventory` 表且传入 `unit_values` 时按期间均值口径计算占用（未覆盖 SKU / 非数值判残缺并列出缺失 SKU；**不传时保持原残缺判定不变**，不改 IR 与模块）。
* **经营状态**：`ON_TRACK` / `AT_RISK` / `GAP_EXCEEDED`（`on_track_tolerance=0.0` / `at_risk_tolerance=0.05`，相对目标比例、显式可配；目标为 0 时按绝对缺口并区分方向；无已判定指标时 `UNKNOWN`）。
* **瀑布**：仅对**毛利缺口**做可加分解（收入效应 = Δ收入 × 实际毛利率；毛利率效应 = 目标收入 × Δ毛利率；恒等式成立，浮点残差 > 1e-6 显式保留残差段）；库存资金占用差额与 OTIF 下界差额标记 `additive=False` 不参与金额求和；AOP 未给目标销量，收入效应不拆量 / 价并在 `note` 说明。
* **门禁分离（拍板 2 + 复审修复 ③）**：经营缺口**绝不**纳入 `kpi_publishable`；仅口径残缺（`revenue` 明细缺失 / 为空 / 非数值、`working_capital` 与 `inventory + unit_values` 均缺失即 `wacc_annual_rate = 0`、设了 OTIF 目标但无 DES `otif_band`、`path_reconstructor` 留痕「IR 未登记收入单价」、毛利无成本来源）时输出独立字段 `gap_publishable = false` + 中文 `gap_gate_reason`，且**只有设了目标的指标**命中残缺才阻断；**只要某指标设了 AOP 目标，命中 `plan.caliber_gaps.get(metric)` 非空或 `gap.actual is None` 任一条件即阻断**（口径残缺优先于「actual 有值」，`revenue_cny = 0.0` 或部分正值同样阻断）；适配器**只读**，不改写 `NoPlanResult.kpi_publishable` / `kpi_gate_reason` 与任何输入表（单测已断言）。
* **方案来源不写死（拍板 3）**：`evaluate_financial_gap` 接收任意 1..N 套 `PlanFinancials`（可选附 DES 摘要），`baseline_plan_id` 指定基线，输出利润 / 资金占用 / OTIF P10 的基线差额与**确定性规则**生成的行动建议（非 AI）；`plan_financials_from_no_result` 为 NO 结果 + 全路径还原 + DES 摘要的适配器。
* **假设集确认标注（拍板 5）**：`assumption_set_confirmed` 显式入参，默认 `false` 并在报告 `notes` 留痕「无状态沙盘试算，未经过假设集版本确认门禁」。
* **实测（真实执行，复审修复后复跑）**：`tests/test_financial_gap.py` **34 passed / 0 failed / 2.26 s**；核心回归（`test_no_postprocess_kpi_gate` / `test_no_path_reconstructor_direct_supply` / `test_no_assumptions_refresh` / `test_engine_decoupling`）**25 passed / 0 failed / 5.81 s**；NO-L2 / L3 回归（`test_no_l3_engine` / `test_no_l2_kernel`）**48 passed / 0 failed / 2.22 s**；`ruff check .` **全绿**。
* **红线核验**：`engine/no/kernel.py` **250 行**；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）**未变**；零 DDL；`git status --porcelain` 为 ` M docs/implementation-plan.md`、`?? docs/evidence/phase4/`、`?? engine/no/postprocess/financial_gap.py`、`?? tests/test_financial_gap.py`。
* **如实披露**：① 首轮新单测 1 项失败，根因是**该新增测试的期望写反方向**（目标为 0 时收入属「越高越好」，超额应记 `ON_TRACK`；实现方向语义正确），已按方向语义改写本切片新增测试，**未触碰任何既有断言**；② 本轮按新口径调整了 **2 条本切片新增测试**的断言（非既有断言）：`test_adapter_reads_tables_and_des_bands_without_mutation` 毛利期望由标准价差 `400.0` 改为全路径还原口径 `370.0`、`test_adapter_flags_empty_revenue_table_and_reconstruction_note` 的 `notes` 由全等改为包含性断言；③ 本轮新增回归测试覆盖 3 处修复：多期占用（3 期持平 = 单期值、成本 = 3 期合计；30/60 天不等长加权 1000 ≠ 期间均值 900；缺 `period_days` 按期间均值；`inventory + unit_values` 回退与未覆盖 SKU 判残缺）、毛利全网口径（MIN_COST / MAX_PROFIT 参数化，两套同收入异网络成本方案毛利 850 / 620、`profit_delta_vs_baseline_cny = -230`；无成本来源判残缺）、门禁（`actual = 0.0` / `500.0` + 非空 `caliber_gaps` 阻断且不改写 `kpi_publishable`；`revenue` 表非空但 `reconstruction.notes` 报「收入单价」残缺亦阻断）；④ **未重跑 17 分钟全仓回归**（本切片仅新增独立模块与新单测，未修改既有代码路径），按受影响面跑核心回归 25 项 + NO-L2/L3 回归 48 项 + `ruff check .`；⑤ 4.1-2 入库（Q8-A 新表 + 旧库三向验证）、原料价格变体字段、Headless / CLI / SDK / MCP 暴露、4.2 / 4.3 / 4.4 均未开始，本切片不含前端。
* **停步点**：停在 **4.1-1 复验点**（不提交、不推送、不启动 4.1-2），等待确认。
* **后续状态（2026-12-26 更新）**：4.1-1 复验通过后已按逐路径暂存**提交**到 `feat/phase4-executive-assumptions`（`ebd1456`，8 files / +1810，**未推送**）。

### NO-First Phase 4 切片 4.1-2：商业假设台账 + AOP 目标持久化 + 原料价格 overlay + 确认门禁 + 四入口暴露（2026-12-26）

* **状态**：实现 + 单测 + 四入口真实端到端 + Q8-A 三向验证 + `ruff` **全部复跑通过**，停在 **4.1-2 验收点**——代码**未提交、未推送**，未启动 4.2-1；证据 `docs/evidence/phase4/4.1-2-assumptions-aop/`（`assumptions-aop-verification.md`、`assumption-ledger-pytest.log`、`regression-no-fingerprint.log`、`e2e-four-entries-pytest.log`、`ruff-check.txt`、`verify_q8a_assumption_tables_three_way.py`、`q8a-assumption-tables-three-way.{json,md}`）。
* **规范登记（单一真相源）**：假设集三表（`business_assumption_sets` / `business_assumptions` / `aop_targets`）字段、枚举、范围与条件规则登记在 `engine/schema_registry.py`，由 `engine/validation_service.py` 统一执行（`coerce_rows` / `validate_frame`），API 与无状态入口**不另写第二套校验**；`ConditionalRule` 新增 `then_le` / `then_lt`（`validation_service` 与 `scripts/p31_data_health_scan.py` 同源扩展）；`AOP_METRICS` ↔ `financial_gap.METRIC_*` 一致性由单测守护。枚举：`ASSUMPTION_SET_STATUSES=("DRAFT","ACTIVE","ARCHIVED")`、`ASSUMPTION_TYPES=("RAW_MATERIAL_PRICE",)`、`ASSUMPTION_SCOPES=("GLOBAL","BY_RAW_SKU")`、`AOP_METRICS=("revenue_cny","gross_profit_cny","working_capital_cny","otif_ratio")`。实现期修正：`coerce_rows` 对 `required=True` 且带默认值的字段仍报 `E_REQUIRED`（默认值只回填可空字段），故 `version` / `status` / `multiplier` 改为 `required=False` + 默认值（`1` / `"DRAFT"` / `1.0`）。
* **Q8-A 零破坏持久化**：只新增 4 张独立表（上述三表 + `assumption_set_confirmations`，每假设集至多一行、覆盖式），**不改任何既有表列**；`APPROVED_TABLE_NAMES` 首期集合未加入新表（既有等值断言不变）。旧库**副本**三向验证 `passed = true`：基线 39 表 → 新增 4 张 4.1-2 新表（另有 14 张既有 ORM 表按既有行为幂等补齐），既有表 DDL / 列 / 索引 / 行数 / 内容摘要**差异为空**；写入假设集后既有表差异仍为空；回滚后与基线**逐表全等**；重建幂等。原件 `output/project.sqlite` 未被触碰（脚本首尾比对 sha256 / 大小 / mtime）。
* **原料价格 overlay（拍板 1）**：`engine/headless/inputs.py` 的 `apply_variant_overlay` 新增 `raw_material_price_multiplier`（全局）与 `raw_material_price_multipliers`（按 `raw_sku_id`），缩放 `supply_edges.unit_cost_cny` 与 `supplier_catalog.unit_cost_cny`；**不改** `NoModelInput` IR 与 `NoRunConfig`；未传或全部 `=1.0` 时**恒等返回空摘要**（不校验底表、不写任何覆盖帧）；采购底表 / 列缺失、乘子 `<=0` / 非有限 / `bool`、未登记物料一律 **fail-closed**。
* **门禁与鉴权（拍板 2 / 5）**：`engine/assumption_gate.py` 统一实现规范化、校验、版本哈希（`HASH_VERSION="p41-assumption-v1"`，行序无关、值变则变）与确认门禁；有状态正式假设集强制校验「版本哈希 + 确认状态」——未确认 `409 NOT_CONFIRMED`、确认后修改 `409 DATA_CHANGED`、存在 `ERROR` `422 VALIDATION_ERROR`（拒绝确认且不写确认记录），**无任何强制绕过开关**（单测对函数签名做口径级守护）；无状态沙盘走零 `ERROR` 校验并显式标注 `assumption_set_confirmed=false`；经营缺口**绝不**改写 `NoPlanResult.kpi_publishable`，口径残缺只经 `gap_publishable` / `gap_gate_reason` 阻断。
* **四入口暴露**：Headless OpenAPI 新增 **6 条路由 / 5 路径**（`POST /assumptions/validate`、`POST /assumptions/evaluate-gap`、`PUT|GET /assumptions/{id}`、`POST /assumptions/{id}/confirm`、`POST /assumptions/{id}/evaluate-gap`），沿用统一 Token 鉴权，作用域取请求体或查询串；`/batches` 新增**可选** `assumption_set_id`（提供即强制门禁，缺省契约不变）；CLI 新增 `assumptions {validate,put,get,confirm,evaluate-gap}`（Local 后端复用 router 同步业务体，Remote 走 SDK）；SDK 新增 5 个方法；MCP Server 新增 `validate_assumption_set` / `evaluate_financial_gap` 两个**只读 / 计算型**工具（共 6 个），`SERVER_VERSION="4.1.2"`，`assert_read_only_tools()` 全绿，**不暴露任何写库工具**（落库与确认只经 REST / CLI / SDK）。`web/api/routers/projects.py` 表清单遍历排除 3 张假设表（运行时行为修正，避免污染既有端点）。
* **既有断言变更（显式登记，非静默）**：headless 路由快照 11 路径 → **16 路径**（仅追加上述 5 个路径）；MCP `EXPECTED_TOOLS` 4 → 6、逐工具 `schema["required"]` 由固定 `["case_path"]` 改为按工具分支、`initialize` instructions 文案 4 → 6 个工具、`SERVER_VERSION` `"3.3.0"` → `"4.1.2"`。未改动任何其他既有断言。
* **实测（真实执行）**：新增单测 + registry / 校验回归 **68 passed / 0 failed / 43.00 s**；NO 侧 + 指纹守护 + 解耦 + 4.1-1 回归 **133 passed / 0 failed / 40.57 s**（含 `test_existing_fingerprint_is_byte_identical` 与 L0 基线指纹守护）；四入口真实端到端 **46 passed / 0 failed / 243.32 s**（API + MCP 28、CLI 6、SDK 12）；Q8-A 三向验证 `passed = true`；`ruff check .` **全绿**。
* **红线核验**：`engine/no/kernel.py` **250 行**；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）**未变**；NO-L0 基线指纹 `51e238a9…` 守护回归通过；`cases/` 只读、零案例硬编码（`tests/test_engine_decoupling.py` 通过）；未使用 `git add .` / `-A`；本轮**未提交、未推送**。
* **如实披露**：① 本轮修正了 3 处**本切片新增测试**的夹具（非既有断言）：头表第二行漏 `name` 触发单元格级 `ERROR`（已补全并新增 `test_normalize_does_not_mask_cell_level_errors` 固化「结构性异常不掩盖 ERROR」口径）、API `PUT` 未带请求体作用域、SDK 批跑夹具 FK 不一致命中 3 个 `E_FK_NOT_FOUND`（fail-closed 行为正确，夹具已改整集一致）；② **未重跑 17 分钟全仓回归**，按受影响面跑上表 5 组；Phase 3 终验记录的 `tests/test_routing_and_gfa.py` 路网环境项与本切片无关；③ 本轮不含前端，4.4 仍为 Phase 4 最后切片。
* **自行决定的边界（须复核）**：假设类型本切片仅登记 `RAW_MATERIAL_PRICE`（需求 / 关税 / 候选站点 / WACC / 目标模式仍走既有变体与 config）；`/batches` 的 `assumption_set_id` 可选但一旦提供即强制门禁；**不做**「台账 → 变体字段」自动翻译（overlay 乘子仍显式传参）；缺口评估端点本轮只接受**显式方案财务口径**（`plans` 列表），job 结果 → `PlanFinancials` 的转换属 4.2 编排层。
* **提交前小修（复核后追加）**：`_apply_raw_price_multipliers` 原要求 `supply_edges` 与 `supplier_catalog` **同时非空**，导致纯分销（只有 `supplier_catalog`）与精简制造输入（只有 `supply_edges`）无法应用原料价格乘子；已改为**两张采购底表至少其一非空**即可生效（对每个非空表校验必需列并缩放；仅两表皆缺失或为空时 fail-closed；按物料乘子仍校验物料须存在于**非空表并集**；未传或 `=1.0` 的零变更逻辑不变）。新增 3 条单测（仅 `supply_edges` 非空 / 仅 `supplier_catalog` 非空 / 两表全空三种形态 fail-closed）；小修后**全量刷新**复跑：台账 + registry/校验 **71 passed / 0 failed / 42.97 s**、指纹守护 **8 passed / 1.79 s**、NO 侧 + 解耦 + 4.1-1 回归 **133 passed / 33.60 s**、四入口端到端 **46 passed / 252.04 s**，`ruff check .` 全绿（证据已刷新）。
* **4.2 编排层待补齐事项（登记，避免 4.4 断链）**：4.1-2 本轮只接**显式 `plans`**、**不做**「台账 → 变体字段」自动翻译，认可该阶段划分；但 **4.2 编排层必须补齐**：① 台账**多类假设**登记（需求 / 关税 / 候选站点 / WACC，本轮仅 `RAW_MATERIAL_PRICE`）；② **台账自动翻译**到 overlay 变体字段与 `NoRunConfig`（沿用「默认值即从载荷剔除」口径，保持 L0 基线指纹 `51e238a9…` 不变）；③ **job 结果直连缺口评估**（NO job 结果 + 全路径还原 + 可选 DES 摘要 → `PlanFinancials` → `evaluate_financial_gap`），使「改假设 → 批跑 → AOP 缺口 → 简报」链路在 4.4 前端接入前闭环。
* **停步点**：4.1-2 复核通过（含上述小修）后已按逐路径暂存**提交**到 `feat/phase4-executive-assumptions`（**未推送**）；随后进入 **4.2-1（GFA → NO 一键入口）**，停在 **4.2-1 验收点**（未获确认不提交、不推送、不启动 4.2-2）。

### NO-First Phase 4 切片 4.2-1：GFA → NO 一键入口（2026-12-26）

* **状态**：实现 + 新增单测 + 四入口真实端到端 + **真实路网（GraphHopper）GFA → NO 端到端实测** + 回归 + `ruff` **全部复跑通过**，停在 **4.2-1 验收点**——代码**未提交、未推送**，未启动 4.2-2；证据 `docs/evidence/phase4/4.2-1-gfa-apply/`（`gfa-apply-verification.md`、`gfa-apply-pytest.log`、`e2e-four-entries-pytest.log`、`regression-no-fingerprint.log`、`ruff-check.txt`、`headless-routes.json`、`real_gfa_apply_e2e.py`、`real-gfa-apply-e2e.json`、`real-gfa-routing-detail.json`）。
* **范围与复用**：复用既有 `engine/no/gfa_bridge.py`（`gfa_result_to_no_l2_inputs` / `apply_gfa_inputs_to_bundle`）**未改动、未重造**；新增 `engine/no/gfa_apply.py`（纯计划构建、零 DB 访问）+ `web/api/routers/headless.py` 的 `gfa_apply_body` 与端点 + CLI `gfa apply` + SDK `apply_gfa`；**MCP 未新增任何工具**。
* **落库口径**：只写 **新增候选**（`is_existing=False`）→ `sites`（`site_type=DC`）+ `site_facility_options`（`inclusion_type=CONSIDER` / `initially_open=False`）；现状仓与其选址属性一律不动；合并后整表提交（既有行原样保留、只追加新行），计划显式登记 `skipped_site_ids` / `skipped_facility_option_site_ids`；`write_back_csv` 恒为 `False`（守住 `cases/` 只读）。
* **车道红线**：**绝不生成车道与费率**——GFA 分配隐含的「候选仓 → 客户」站点对 − 既有 `transport_lanes` = 待补清单，带路网实测 `reference_distance_km` / `reference_transit_hours` 与 `fields_to_register`（`lane_id` / `transport_mode` / `vehicle_type` / `rate_type` / 三项 capacity / 四项费率 / `cutoff_time_hhmm`），只报告不写库；上游（供应商 / 工厂 → 候选仓）车道不在 GFA 分配口径内，需人工另行确认。
* **timezone 口径**（规范必填字段）：显式（`site_timezone` / `site_timezones`）> 从所服务客户站点继承（众数，来源 `INHERITED_FROM_CUSTOMERS`）> 缺失即 **fail-closed**（`422 GFA_SITE_TIMEZONE_REQUIRED` 并列出站点，不臆造）。
* **写入前校验与门禁**：请求形状先校验（`_gfa_config` / `_gfa_cost` / `site_timezones` → `422`）→ `enforce_run_gate`（零绕过）→ `sites` 走 `update_scenario_table_in_db(dry_run=True)` 预校验、`site_facility_options` 走 `coerce_rows` + `validate_frame`（外键上下文取**计划写入后**的 sites，避免先写后失败）→ 任一 `ERROR` 整批 `422` 不写任何表 → 正式写 `sites` 再写 options（options 失败 `422` 并标 `partial_write`）→ 回读 `evaluate_run_gate` 输出 `run_gate_after` / `requires_reconfirm` / `next_steps`；`dry_run=true` 只出计划 / 清单 / 校验结果、不写库；落库后输入哈希必变 → 再次写入被门禁 `409` 阻断。
* **新增路由清单与既有断言变更（显式登记，非静默）**：新增 **1 条** `POST /api/v1/headless/gfa/apply`（沿用统一 Token 鉴权）；headless 路由快照 **16 路径 / 17 条路由 → 17 路径 / 18 条路由**（实测 `headless-routes.json`），仅追加该路径，其余既有断言未改动；MCP 仍 6 个只读 / 计算型工具、`assert_read_only_tools()` 全绿。
* **实测（真实执行）**：新增单测 `tests/test_gfa_apply.py` **11 passed / 0 failed / 5.01 s**；四入口端到端（API + CLI + SDK + MCP + coordinator + manifest）**72 passed / 0 failed / 375.73 s**；NO 侧 + 指纹守护 + 解耦 + 4.1-1 + 假设台账 + 运行门禁 **219 passed / 0 failed / 111.95 s**；`ruff check .` **全绿**；`tests/test_routing_and_gfa.py` 单列 **4 passed / 1 failed / 204.21 s**（失败项 `test_routing_and_gfa_api_endpoints` 的 `route_coords is None`，**待查 GIS 折线项（非 4.2-1 回归、非容器停机）**——同轮日志前段 GraphHopper OD/GFA 已跑通，本轮不动 `engine/routing/*` 与 `/api/routing/*`）。
* **真实路网 GFA → NO 端到端（GraphHopper 就绪，全程临时工程库）**：`active_provider=graphhopper`；GFA `mode=fixed_k` / `k_facilities=1` / `solver=GUROBI` / `routing_provider=graphhopper` / `candidate_pool_size=8` / `coverage_8h_pct=100.0`；新增候选 `GFA_OPT_1`（`timezone=Asia/Shanghai`，来源 `INHERITED_FROM_CUSTOMERS`）+ `site_facility_options`（`CONSIDER` / `initially_open=false`）；`lane_gap` = `GFA_LANES_MISSING`（1 条，`blocking_for_no_run=true`）；落库后 `run_gate_after=DATA_CHANGED`；人工补齐车道后（待补 1 条按清单参考值 + 上游 `PLT_01 → GFA_OPT_1` **真实路网实测 88.541 km / 1.133 h**）`confirm_scenario_inputs` → `OK`；Headless CLI 批跑 NO-L2 **SUCCEEDED / OPTIMAL / `objective_total=51152.33` / `service_level=1.0`**，候选点出现在 `flows` / `inventory` / `operating_sites` / `other_costs` / `site_state` / `tight_bounds` 结果表，终态门禁 `OK`。
* **红线核验**：`engine/no/kernel.py` **250 行**；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）**未变**（全部测试与实测均用临时工程库）；`cases/` 只读、零案例硬编码（`tests/test_engine_decoupling.py` 通过）；NO-L0 基线指纹守护随回归通过；未使用 `git add .` / `-A`；本轮**未提交、未推送**。
* **如实披露 / 待拍板**：① **车道缺失的阻断口径待拍板**——当前为「落库两张表 + HTTP 200 + 响应内 `lane_gap` 显式错误块（`GFA_LANES_MISSING` / 中文 `message` / `missing_lanes` / `blocking_for_no_run=true`）+ CLI 打印到 stderr」，理由是 `transport_lanes` 外键依赖 `sites`、人工无法先登记指向尚不存在站点的车道，若「清单非空即 `409` 阻断写入」会形成死锁；备选口径为「待补清单非空即 `409` 阻断写入」；② `timezone` 允许从所服务客户继承属推断口径（已标来源），是否接受需确认；③ 落库会按规范字段模型重新规范化既有 `sites` 行（值不变、数值类型可能由 `2.0` 归一为 `2`）；④ 实测脚本额外补齐了 `production_shift_tiers`（基准案例缺该表，而 NO-L2 对「提供了 `production_lines`」的输入强制要求班次阶梯，首轮实测因此 `VALIDATION_FAILED` 一次），属**输入补齐步骤**，产品代码不生成该表；⑤ 本案例单一客户使候选点落在唯一客户坐标上，「候选仓 → 客户」参考距离/时长为 `0.0`（几何必然，非路网失败），真实路网证据由上游车道 88.541 km / 1.133 h 提供；⑥ **未重跑 17 分钟全仓回归**，按受影响面跑上表各组；⑦ 本轮不含前端，4.4 仍为 Phase 4 最后切片。
* **停步点**：停在 **4.2-1 验收点**（不提交、不推送、不启动 4.2-2），等待确认。
* **复核与提交（2026-12-26 更新）**：4.2-1 复核通过，两项口径拍板确认——① **车道缺失口径沿用现实现**（落库 `sites` + `site_facility_options`、响应显式返回 `lane_gap` 待补清单、CLI 输出到 stderr，并通过 `DATA_CHANGED` 门禁在补齐车道并重新确认前拦住 NO 求解，**不采用 409 死锁写入**）；② **timezone 继承口径沿用现实现**（显式优先 → 继承所服务客户众数并标记 `INHERITED_FROM_CUSTOMERS` → 缺失 fail-closed）。`tests/test_routing_and_gfa.py` 失败项单列为「**待查 GIS 折线项（非 4.2-1 回归、非容器停机）**」，本轮不动 `engine/routing/*`。4.2-1 已按逐路径暂存提交到 `feat/phase4-executive-assumptions`（未推送）。

### NO-First Phase 4 切片 4.2-2：NO → DES 桥接 + 一键压测 + job 结果转缺口评估（2026-12-26）

* **状态**：实现 + 新增单测 + 四入口真实端到端 + NO/DES 核心回归 + `ruff` **全部复跑通过**，停在 **4.2-2 验收点**——代码**未提交、未推送**，未启动 4.2-3；证据 `docs/evidence/phase4/4.2-2-no-to-des/`（`no-to-des-verification.md`、`no-to-des-pytest.log`、`e2e-four-entries-pytest.log`、`e2e-4.2-2-only-{api,cli,sdk}-pytest.log`、`mcp-read-only-pytest.log`、`regression-no-des-core.log`、`ruff-check.txt`、`headless-routes.json`）。
* **NO → DES 显式桥接（fail-closed）**：新增 `engine/no/des_bridge.py`（纯函数、零 DB、不 import `engine.headless`，`DES_OVERLAY_VERSION="4.2-2.1"`）。`load_no_result_tables(job_dir, iteration)`（`None/1` 读 `tables/*.csv`，`>1` 读 `tables/pool_iter_XX/`）→ `build_des_overlay(...)`（状态来源优先 `operating_sites.status`，否则 `site_state.new_state`，皆无则 `state_source="none"` 全站点标 `NO_STATE_ABSENT_ALWAYS_OPEN`；判定顺序 EXCLUDE→CLOSED / 无状态→常开 / 全 Open / 全 Closed（INCLUDE 却 Closed → `NO_SITE_STATE_CONFLICT`）/ 跨期不一 → `NO_SITE_STATE_MIXED`）→ `apply_des_overlay(view, overlay)`（编译前过滤：未开 / EXCLUDE 站点一律剔除并在 `filter_trace` 显式留痕，覆盖 sites / transport_lanes / distribution_edges / supply_edges / supplier_catalog / manufacturing_edges / production_lines / inventory_policies / facility_expenses；`sourcing_rules` 目标被剔整行删、来源令牌剔除后删空整行否则记 `trimmed`；`events` 按 `target_object` 剔除；`demand_orders` 不剔除）→ `prepare_des_with_overlay(view, overlay)`（校验顺序：车道缺失 `DES_LANE_MISSING` → BOM 感知需求可达 `DES_DEMAND_UNREACHABLE` → 剔除后孤岛 `DES_NETWORK_DISCONNECTED`）。**不再像原 `compile_case_to_des_network` 那样把全部站点保留为可用**。
* **车道 / 运价红线**：**绝不自动生成车道、绝不臆造运价**——过滤后仍被引用但缺登记车道的站点对直接 `DES_LANE_MISSING`（比既有 DES 编译器「合成车道」更严格）。
* **一键压测（复用 3.3）**：`run_des_stress_job` 新增可选 `variant`（`build_no_config` + `resolve_extra_frames` + `apply_variant_overlay` → `BundleView`，失败 `VARIANT_INVALID`）与 `des_overlay_source={no_job_id,no_job_dir,iteration}`（桥接失败转 `JobExecutionError(code,message)`）；写 `job_dir/des_overlay.json` = `{overlay_version, source, des_overlay, filter, validation}` 并登记进 `artifact_rel_paths`；`summary` 仅在存在时追加 `variant` / `des_overlay`（**普通 DES 任务字节不变**）；产出沿用 3.3 的 OTIF P10/P50/P90 + TTR + `run_manifest.json`。`run_no_job` 自本切片起对 `solution_pool` 中 `iteration>1` 的候选另写 `tables/pool_iter_XX/`，`summary.solution_pool` 每条新增 `mip_gap` 与 `cost_breakdown`。
* **job → AOP 缺口闭环**：新增 `engine/no/postprocess/job_financials.py`（`GAP_ADAPTER_VERSION="4.2-2.1"`）——`load_no_job_snapshot`（要求 `NO_SOLVE` + `SUCCEEDED` + `solve_status in ("OPTIMAL","FEASIBLE")`；`iteration>1` 读解池候选表 + `cost_breakdown`，`kpi_publishable=None` 并注明「未单独执行 KPI 发布门禁」）、`load_des_job_snapshot`（要求 `DES_STRESS` + `SUCCEEDED`，从 `summary.des_overlay.source` 取 `{no_job_id, iteration}`）、`plan_financials_from_job`、`build_gap_inputs_from_jobs(plans, *, resolve_job_dir)`。**复用 4.1-1 `financial_gap.py`，经营缺口绝不改写 `kpi_publishable`，口径残缺只走 `gap_publishable` / `gap_gate_reason`**；多方案来源支持单 job、`solution_pool` 指定 iteration（`job_id#iterNN`）与批跑产出的多套策略变体。
* **入口与门禁**：Headless API + CLI + SDK 暴露（沿用统一 Token 鉴权、运行硬门禁与假设集确认门禁，零绕过）；CLI `anylo stress-test from-no <no_job_id>` 与 `anylo assumptions evaluate-gap-from-jobs`（Local / Remote 双后端）；SDK `stress_test_des_from_no` / `evaluate_financial_gap_from_jobs`；**MCP 未改动**（仍 6 个只读 / 计算型工具，`assert_read_only_tools()` 全绿，**未新增任何写库工具**）。
* **新增路由清单与既有断言变更（显式登记，非静默）**：新增 **3 条路由 / 3 个路径**——`POST /api/v1/headless/des/from-no`、`POST /api/v1/headless/assumptions/evaluate-gap-from-jobs`、`POST /api/v1/headless/assumptions/{assumption_set_id}/evaluate-gap-from-jobs`；headless 路由快照 **17 路径 / 18 条路由 → 20 路径 / 21 条路由**（实测 `headless-routes.json`），路由快照断言 `test_existing_api_routes_untouched` 已显式同步（17 → 20），其余既有断言未改动。
* **实测（真实执行）**：新增单测 `tests/test_des_bridge.py` 23 条 + `tests/test_job_financials.py` 18 条 = **41 passed / 0 failed / 4.05 s**；4.2-2 定向端到端 API **4 passed / 48.03 s**、CLI **1 passed / 38.80 s**、SDK **1 passed / 16.47 s**；四入口全量端到端（API + CLI + SDK + MCP）**54 passed / 0 failed / 462.88 s**；MCP 只读自检单跑（`tests/test_headless_mcp.py`，含 `assert_read_only_tools()` / `WRITE_TOOL_KEYWORDS` 断言）**9 passed / 0 failed / 30.40 s**；NO/DES 核心回归（NO L0/L1/L2/L3 + cutover + 路径还原 + KPI 门禁 + 假设刷新 + DES 引擎/实验/基准 + 4.1-1 + 4.1-2 + 4.2-1 + 4.2-2 + 解耦 + coordinator + manifest）**333 passed / 0 failed / 262.97 s**；`ruff check .` **全绿**。
* **红线核验**：`engine/no/kernel.py` **250 行**（`git diff HEAD -- engine/no/kernel.py` 为空）；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）**未变**；`cases/` 只读、零案例硬编码（`tests/test_engine_decoupling.py` 通过）；NO-L0 基线指纹守护随回归通过；未使用 `git add .` / `-A`；本轮**未提交、未推送**。
* **自行决定的边界（须复核）**：① 跨期开闭不一 → `NO_SITE_STATE_MIXED` fail-closed（不做取众数 / 最后一期的静默折中）；② 过滤后仍被引用但缺登记车道的站点对 → `DES_LANE_MISSING`（严格于既有编译器的合成车道）；③ 解池 `iteration>1` 候选表自 4.2-2 起随 NO 任务落盘到 `tables/pool_iter_XX/`（旧任务缺该目录 → `POOL_ITERATION_ARTIFACTS_MISSING`），候选 `kpi_publishable=None`；④ 附带 DES job 必须带 NO→DES overlay 来源且 `no_job_id` / `iteration` 与方案一致，否则 `DES_JOB_NOT_BRIDGED` / `DES_JOB_PLAN_MISMATCH`；⑤ MCP 未新增工具；⑥ `/no/solve` 为无状态端点，有状态 NO job 只能来自 `/batches`，故有状态缺口评估要求 plans 引用的 NO job 为 DB 来源且作用域一致（`422 PLAN_SCOPE_MISMATCH`）。
* **如实披露**：① 首轮回归 1 项失败 `tests/test_headless_coordinator.py::test_real_subprocess_solve_writes_manifest_and_artifacts`（`manifest["git_commit"] != "unknown"`），根因是本次会话 PowerShell **PATH 未包含 git**（`engine/headless/manifest.py::collect_environment` 取不到提交号即记 `unknown`，属既定降级行为）；把 `C:\Program Files\Git\cmd` prepend 到 PATH 后**全量重跑回归 = 333 passed**，**未改动任何断言或产品代码**；② `bm_t1` 在 L0/L2/L3 实测结果表无 `revenue` / `working_capital` / `operating_sites` / `site_state`（`modules` 不含 `facility_open_close`），且 `solution_pool_size=2` 时 `summary.solution_pool` 仍为空，故端到端里 overlay 一律 `state_source="none"` 全开、缺口评估必然命中「财务口径残缺：结果包缺少非空 revenue 明细」（`kpi_publishable=true` + `gap_publishable=false`），`iteration>1` 只能走 `422` 负例；**真实「关闭站点 → 过滤 → DES」正面路径由 `tests/test_des_bridge.py`（bm_t2 等）单测覆盖**；③ **未重跑 17 分钟全仓回归**，按受影响面跑上表各组；④ `tests/test_routing_and_gfa.py` 的 `route_coords is None` 仍按 4.2-1 结论单列为「待查 GIS 折线项（非 4.2-1 回归、非容器停机）」，本轮不动 `engine/routing/*`、未重跑该文件（4.2-2 桥接离线可跑，不依赖路网）；⑤ 本轮不含前端，4.4 仍为 Phase 4 最后切片。
* **对 4.1-2 登记的「4.2 编排层待补齐事项」进度**：本切片已补齐其中 ③ **job 结果直连缺口评估**（NO job + 可选 DES job → `PlanFinancials` → `evaluate_financial_gap`）；① 台账多类假设（需求 / 关税 / 候选站点 / WACC）与 ② 台账自动翻译到 overlay/config 按用户要求**单列为紧随其后的切片 4.2-3**，本轮未启动。
* **停步点**：停在 **4.2-2 验收点**（不提交、不推送、不启动 4.2-3），等待确认。
* **复核与提交（2026-12-26 更新）**：4.2-2 复核通过，第 6 节 5 条边界口径（`NO_SITE_STATE_MIXED` / `DES_LANE_MISSING` / 解池 `pool_iter_XX` 且 `kpi_publishable=None` / 附带 DES job 必须带 overlay 来源且 `no_job_id`+`iteration` 一致 / `/no/solve` 无状态、有状态 NO job 只能来自 `/batches`）全部认可；已按**逐路径暂存**提交到 `feat/phase4-executive-assumptions`（`a41d229`，**未推送**），随后进入 **4.2-3**。

### NO-First Phase 4 切片 4.2-3：商业假设台账全类型补齐 + 台账自动驱动求解（2026-12-26）

* **状态**：实现 + 新增单测 + 四入口真实端到端 + NO/DES 核心回归 + Q8-A 旧库副本三向验证 + `ruff` **全部复跑通过**，停在 **4.2-3 验收点**——代码**未提交、未推送**，未启动 4.3；证据 `docs/evidence/phase4/4.2-3-assumption-compiler/`（`assumption-compiler-verification.md`、`assumption-compiler-pytest.log`、`e2e-4.2-3-only-{api,cli,sdk}-pytest.log`、`e2e-four-entries-pytest.log` 及各入口原始日志、`mcp-read-only-pytest.log`、`regression-no-des-core.log`（及 A/B 两组原始日志）、`ruff-check.txt`、`redlines.txt`、`headless-routes.json`、`dump_headless_routes.py`、`verify_q8a_ledger_tables_three_way.py`、`q8a-ledger-tables-three-way.{json,md}`）。
* **台账类型补齐（单一真相源 `engine/schema_registry.py`）**：`ASSUMPTION_TYPES=("RAW_MATERIAL_PRICE","DEMAND_CHANGE","TARIFF_RATE")`、`ASSUMPTION_SCOPES=("GLOBAL","BY_RAW_SKU","BY_PERIOD")`、`ASSUMPTION_OBJECTIVE_MODES=("MIN_COST","MAX_PROFIT")`、声明式 `ASSUMPTION_TYPE_SCOPES`（`RAW_MATERIAL_PRICE`→GLOBAL/BY_RAW_SKU；`DEMAND_CHANGE`→GLOBAL/BY_PERIOD；`TARIFF_RATE`→GLOBAL）并由其**程序化派生** `business_assumptions` 的 3 条 `ConditionalRule`；`ConditionalRule` 新增 `then_in`（与数值阈值互斥、`then_in` 优先、空值不判定），`engine/validation_service.py` 与 `scripts/p31_data_health_scan.py::check_conditional_rules` 同源扩展、`describe_table_meta` 导出 `then_in`；`BUSINESS_ASSUMPTION_TABLE_NAMES` 扩为五表并纳入 `TABLES` / `__all__`。五类核心假设落点：需求增减 → `demand_multiplier` / `period_demand_multipliers`；关税 → `tariff_multiplier`；候选站点 `INCLUDE`/`CONSIDER`/`EXCLUDE` + 可选 `initially_open` → `candidate_site_states` / `initially_open`；WACC → `NoRunConfig.wacc_annual_rate`；目标模式 → `NoRunConfig.objective_mode`。
* **Q8-A 零破坏持久化**：乘子类（需求增减、关税）**零 DDL** 复用既有 `business_assumptions`；站点三态 + `initially_open`、WACC、目标模式既有列无法承载 → **新增两张独立表**（绝不修改既有表列）：`business_assumption_site_states`（key `assumption_set_id, site_id`）与 `business_assumption_run_params`（key `assumption_set_id`）；`load_business_assumption_set` 返回五表（不存在仍 `None`），`save_business_assumption_set` 整集覆盖写五表并返回 `site_states` / `run_params` 计数。真实旧库**副本**三向验证 `passed = true`：升级只增表、既有表 DDL / 列 / 索引 / 行数 / 内容摘要**差异为空**；写入假设集后既有表差异仍为空；未确认 `409 NOT_CONFIRMED` → 确认 `200` → 确认后修改 `409 DATA_CHANGED`（无绕过）；回滚后与基线**逐表全等**；重建幂等；原件 `output/project.sqlite` 未被触碰。
* **确定性纯函数编译器（新建 `engine/assumption_compiler.py`，零 DB、零求解）**：`compile_assumption_frames(frames) -> AssumptionCompilation(variant, config, applied_assumptions)`、`merge_ledger_with_variant(compilation, variant, *, base_config)`、`build_assumption_block` / `validate_assumption_block`、`TRADEOFF_PRESETS` / `tradeoff_presets(params)` / `tradeoff_batch_variants(params)`；错误 `AssumptionCompileError(code, message)`（`ASSUMPTION_CONFLICT` / `ASSUMPTION_INVALID`）。**冲突与非法值一律 fail-closed**（同一站点既 INCLUDE 又 EXCLUDE、全局 WACC 两个不同值、类型↔作用域错配、重复同键），绝不静默按顺序覆盖。**零变更恒等**：乘子 `1.0` / WACC `0.0` / `MIN_COST` 不产生覆盖键、仅 `effect="IDENTITY"` 留痕，L0 基线指纹 `51e238a9…` 逐字节不变。
* **台账驱动求解（双通道）**：有状态 `/batches` 传 `assumption_set_id` → `router._stateful_assumption_context` **先门禁后编译** → `router._build_batch_requests(..., assumption=None)` 注入（CLI `LocalBackend.batch` 复用）；`engine/headless/jobs.py::_assumption_payload_fields` 校验后写入 `assumption_set_id` / `assumption_version_hash` / `assumption_set_confirmed` / `applied_assumptions` / `assumption_merge_conflicts`（**无台账块时一个键都不写**，未传 `assumption_set_id` 时与既有行为完全一致；块非法 → `JobExecutionError("ASSUMPTION_INVALID")`）。与 `variants` / `matrix` 的合并规则＝**台账作公共商业假设底座、变体矩阵作策略叠加**：变体同字段整体覆盖台账（不逐键合并）、台账 `config` 胜请求级 `base_config`、变体 `config` 胜台账，逐条记入 `merge_conflicts`。无状态沙盘：`/no/solve` 支持可选 `assumption_ledger`（端点与 CLI 共用 `_apply_stateless_ledger`），结果显式标注 `assumption_set_confirmed=false`；**不开放裸 `variant`**。三向经营权衡预设 `PROFIT_FIRST` / `CASH_FIRST`（必填 `wacc_annual_rate>0`）/ `DELIVERY_RESILIENCE`（必填 `min_service_level∈(0,1]`），缺参 / 非法值 fail-closed、不臆造数值，**不改 NO 内核**。
* **入口与红线**：Headless API + CLI + SDK 同步（`assumptions compile` / `assumptions tradeoff-presets`、`solve no --assumption-ledger`、SDK `compile_assumption_set` / `get_tradeoff_presets` / `solve_no(assumption_ledger=…)`），沿用统一 Token 鉴权、运行硬门禁与假设集确认门禁；**MCP 未新增任何工具**（仍 6 个只读 / 计算型，`assert_read_only_tools()` 全绿，**不暴露任何写库工具**）。
* **新增路由清单与既有断言变更（显式登记，非静默）**：新增 **2 条路由 / 2 个路径**（均为无状态计算型）——`POST /api/v1/headless/assumptions/compile`、`POST /api/v1/headless/assumptions/tradeoff-presets`；headless 路由快照 **20 路径 / 21 条路由 → 22 路径 / 23 条路由**（实测 `headless-routes.json`），路由快照断言 `test_existing_api_routes_untouched` 已显式同步，其余既有断言未改动；`tests/test_assumption_ledger.py` 的 `NEW_TABLES` / `NEW_ORM_TABLES` 由三表扩为五表、`test_registry_registers_three_tables_and_enums` 更名为 `test_registry_registers_ledger_tables_and_enums` 且枚举断言改为 4.2-3 口径（并新增 `ASSUMPTION_OBJECTIVE_MODES` / `ASSUMPTION_TYPE_SCOPES` / 条件规则派生断言）；CLI / SDK 模块 docstring 用例条数补为 8 / 10。
* **实测（真实执行）**：新增单测 `tests/test_assumption_compiler.py` 51 + `tests/test_assumption_ledger.py` 32 + `tests/test_assumption_ledger_drive.py` 2 = **85 passed / 0 failed / 22.01 s**；4.2-3 定向端到端 API **5 passed / 46.67 s**、CLI **2 passed / 40.76 s**、SDK **2 passed / 17.30 s**；四入口全量端到端（API 27 + CLI 10 + SDK 16 + MCP 9）**62 passed / 0 failed**（191.08 / 182.20 / 84.85 / 25.78 s）；MCP 只读自检 **9 passed / 25.78 s**；NO/DES 核心回归 A 组 **217 passed / 64.85 s**、B 组 **285 passed / 480.98 s**（合计 **502 passed / 0 failed**，含新增 85）；Q8-A 三向验证 `passed = true`；`ruff check .` **全绿**。
* **正面闭环（`tests/test_assumption_ledger_drive.py`，2 passed）**：真实 `bm_t2_multi_route_failover` 临时副本 + 临时工程库，基线 L3 批跑 `SUCCEEDED / OPTIMAL` / `objective_total=500967.21599999996` / `operating_sites:6` / `revenue:30`，`/des/from-no` dry_run `excluded_site_ids=[]`；台账驱动（`AS-423`：DEMAND_CHANGE `1.1` + `PLT_NORTH=EXCLUDE` + `wacc_annual_rate=0.08` / `objective_mode=MAX_PROFIT` + AOP `revenue_cny=100000`）批跑 `SUCCEEDED / OPTIMAL` / `objective_total=-2260262.0553599996`，`assumption_set_id` / `assumption_version_hash=14ecf6c6…dabbc` / `assumption_set_confirmed=true` / `applied_assumptions` 4 条留痕，`cost_breakdown` 含 `收入: -2956800.0`、`summary.tables` 出现 `working_capital:45`，`/des/from-no` dry_run `excluded_site_ids=["PLT_NORTH"]`（**真实关站、未静默保留**）；有状态缺口评估 `assumption_set_confirmed=true`、`version_hash` 一致、`otif_p50` / `ttr_p90_days` / `revenue_cny` 非空、`kpi_publishable=true` + `gap_publishable=true`（经营缺口**未改写** `kpi_publishable`）。
* **红线核验**：`engine/no/kernel.py` **250 行**（`git diff HEAD -- engine/no/kernel.py` 为空）；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）**未变**；`cases/` 只读、零案例硬编码（`tests/test_engine_decoupling.py` 通过）；NO-L0 基线指纹守护随核心回归通过；未使用 `git add .` / `-A`；本轮**未提交、未推送**。
* **自行决定的边界（须复核）**：① 假设集哈希版本 `HASH_VERSION` 由 `p41-assumption-v1` 升为 **`p423-assumption-v2`**（`_PAYLOAD_KEYS` 五键）——**副作用**：此前已确认的假设集升级后判 `DATA_CHANGED`，需按新版本重新确认；② 两张新表形态：`site_id` 无 DB 级外键（SQLite `foreign_keys=0`），`initially_open` 与 `wacc_annual_rate` / `objective_mode` 各自可空、缺失即不产出覆盖；③ `ConditionalRule.then_in` 与数值阈值互斥、`then_in` 优先、空值不判定；④ 乘子 `1.0` / WACC `0.0` / `MIN_COST` 不产生覆盖键仅 `IDENTITY` 留痕；⑤ 合并规则＝变体同字段整体覆盖台账、台账 `config` 胜 `base_config`、变体 `config` 胜台账，逐条记 `merge_conflicts`；⑥ 目标形状校验落在编译器（API / CLI / SDK 不另写第二套）；⑦ `/no/solve` 仅新增 `assumption_ledger` 通道、不开放裸 `variant`；⑧ `initially_open` 取消 registry 默认值（原 `default=True` 会静默把库内 `False` 改写为 `True`）；⑨ 重复键两道拦截：统一校验先报 `E_DUPLICATE_KEY`（返回帧仍保留重复行），编译器保留第二道 `ASSUMPTION_CONFLICT` 兜底；`validate_assumption_block({})` 与 `None` 同为 no-op。
* **如实披露**：① **本轮补齐的 4.2-3 自身缺口**：`/no/solve` 的 ZIP / multipart 通道把标量放在查询参数或表单字段，`assumption_ledger` 此前未做 JSON 字符串解码，SDK `solve_no(case_path=…)` 场景 `422 assumption_ledger 必须是对象`；已与 `_config_overrides` 一致地接受 JSON 字符串（非法 JSON 仍 `422 ASSUMPTION_PAYLOAD_INVALID`，绝不静默忽略）；② **本切片新增用例的断言修正（非既有断言）**：CLI 冲突用例原断言 stderr 必含 `ASSUMPTION`，实测统一校验先拦重复主键（`VALIDATION_ERROR` + `E_DUPLICATE_KEY`）即非零退出，已改为「非零退出且命中 `E_DUPLICATE_KEY` 或 `ASSUMPTION_*`」；③ **环境性 flake（未改断言与产品代码）**：四入口全量首轮 API 文件 1 项失败 `test_webhook_success_retry_and_unreachable_target`（不可达目标 `wait_idle(60)` 后 `deliveries` 为空，时序 / 负载相关），该用例单跑 **1 passed / 22.06 s**，随后全量复跑 API 文件 **27 passed / 191.08 s**（首轮日志保留为 `e2e-four-entries-api-pytest.first-run-flaky.log`）；④ **正面闭环夹具相对原始案例事实的偏离（必要条件）**：临时案例副本的 `base/inventory_policies.csv` 删除 `PLT_NORTH` 期初库存行——引擎口径「已关闭站点禁止期末持货 + 流量守恒」使持期初库存的站点强制关站必然 `INFEASIBLE`（IIS 明确列出 `FACILITY_CLOSED_ZERO` 与 `FLOW_BALANCE` 冲突）；`cases/` 只读目录本身未动；`production_shift_tiers` 无案例 CSV 映射，只能经 `update_production_shift_tiers_in_db` 落库；⑤ 正面闭环仅覆盖 L3（未跑 L2）；⑥ **未重跑 17 分钟全仓回归**，按受影响面跑上表各组；⑦ `tests/test_routing_and_gfa.py` 仍按 4.2-1 结论单列为「待查 GIS 折线项（非 4.2-1 回归、非容器停机）」，本轮不动 `engine/routing/*`、未重跑该文件；⑧ 本轮不含前端，4.4 仍为 Phase 4 最后切片。
* **停步点**：停在 **4.2-3 验收点**（不提交、不推送、不启动 4.3），等待确认。

### NO-First Phase 4 切片 4.3：分权式 AI 质询接入 + 高管决策简报扩展（2026-12-26）

* **状态**：实现 + 新增单测 + 四入口真实端到端 + 既有治理/报告与 NO/DES 核心回归 + `ruff` **全部复跑通过**，停在 **4.3 验收点**——代码**未提交、未推送**，未启动 4.4；证据 `docs/evidence/phase4/4.3-governance-brief/`（`governance-brief-verification.md`、`executive-unit-pytest.log`、`e2e-4.3-{api,cli,sdk}-pytest.log`、`regression-governance-report-mcp.log`、`regression-no-des-core.log`、`e2e-four-entries-pytest.log`、`e2e-api-batch-matrix-rerun-pytest.log`、`e2e-four-entries-api-rerun-pytest.log`、`ruff-check.txt`、`redlines.txt`、`headless-routes.json`、`headless-routes-dump.txt`、`dump_headless_routes.py`）。
* **分权式 AI 质询（新建 `engine/ai_governance/executive.py`，零破坏既有 `agents.py` / `orchestrator.py` / `isolation.py` / `contracts.py`）**：`EXECUTIVE_ENGINE_VERSION="executive-deterministic-rules-v1"`；`run_executive_governance_review(evidence, *, thresholds=None)` 入口**先深拷贝再只读切片**（`MappingProxyType` + canonical JSON `sha256` + `slice_bytes` + `snapshot_preview`），四角色（异常诊断 / 规则合规 / 对抗式前提证伪 / 知识拓展）复用既有 `_ROLE_SPECS` 白名单与 `RoleIsolationAudit`；产出 `ExecutiveReviewPacket`（`gate_summary`、`isolation_audits`、四角色产出、`mandatory_challenges`、`non_veto_statement`、`no_mutation_statement`）。**零 LLM、零网络、零 DB**，全部为确定性规则；`gate_status ∈ {CHALLENGE_REQUIRED, CLEAR}` 只表述质询状态。
* **治理红线（代码级保证）**：AI **仅行使强制质询权**，无商业决策硬否决权、无任何"否决/放行"写回路径；**不修改**输入表 / 假设台账 / 求解数值（深拷贝 + 只读切片，单测断言输入逐键不变）；**禁止大模型估算任何业务数字**——所有数值直接引用确定性计算结果并附 `evidence_refs` / `technical_detail`。必答质询覆盖：未确认假设集草稿态（`COMP_ASSUMPTION_CONFIRMED` / `PREM_DRAFT_LEDGER`）、`kpi_publishable` 与 `gap_publishable` 不可发布警示（`COMP_KPI_PUBLISHABLE` / `COMP_GAP_PUBLISHABLE`）、未做 DES 压测仅用 NO 服务率代理（`COMP_DES_EVIDENCE` / `PREM_PROXY_OTIF`）、高单点关站/断供致 OTIF P10 下界风险（`COMP_OTIF_FLOOR` / `PREM_SINGLE_POINT_CLOSURE`）、极端乘子与合并冲突（`PREM_EXTREME_MULTIPLIER` / `PREM_MERGE_CONFLICT`）；`COMP_TTR_CEILING` 为 WARN 非必答。阈值 `ExecutiveThresholds`（`min_otif_p10=0.90` / `max_ttr_p90_days=30.0` / `max_excluded_site_ratio=0.30` / `extreme_multiplier_deviation=0.20` / `max_merge_conflicts=0`）越界 fail-closed `422 EXECUTIVE_THRESHOLDS_INVALID`。
* **证据适配（新建 `engine/no/postprocess/executive_evidence.py`，`EXECUTIVE_EVIDENCE_VERSION="4.3.0"`）**：`build_plan_evidence_from_jobs(sources, *, resolve_job_dir)` 以 4.2-2 已校验的 `plan_sources` 为输入，产出方案级 `des_attached` / `otif_band` / `ttr_band` / `des_overlay` / `no_service_level` / `assumption{…}` / `kpi_*`；`no_service_level` 只在 `iteration ∈ (None, 1)` 时取 `summary.service.service_level`（候选解不外推）；`merge_assumption_evidence` **以台账为准**，job 侧 `merge_conflicts` 仅作证据附加、不覆盖台账 `applied_assumptions`。
* **高管决策简报（新建 `engine/no/postprocess/executive_brief.py`，`BRIEF_VERSION="4.3.0"`）**：五段齐备——① 台账摘要与确认态/版本哈希；② AOP 缺口瀑布（毛利**可加**分解 + **非可加**的营运资金占用与 OTIF 下界，分列且合计＝可加段之和）；③ 1..N 套方案权衡卡（毛利、库存资金占用与营运资金成本**分列**、OTIF P10 / TTR P90、确定性行动建议）；④ 双门禁醒目标识（`kpi_*` 与 `gap_*` **严格分离**，徽标三态 `PUBLISHABLE` / `BLOCKED` / `UNDECIDED`，绝不静默美化）；⑤ 分权式 AI 质询清单与前提挑战。导出 `render_executive_brief_html`（自包含 HTML，六节 + `<details>` 折叠工程细节 + 附表）+ `write_executive_brief_xlsx`（7 sheet：`简报摘要` / `方案权衡卡` / `缺口瀑布` / `双门禁` / `AI质询` / `假设台账` / `工程附表`）+ 结构化 JSON；前台通俗中文业务语言，`job_id` / 哈希 / 原始口径说明折叠或归入附表。**确定性推荐**只在双门禁同时通过的方案中按「毛利降序 → OTIF P10 降序 → 库存资金占用升序 → `plan_id` 升序」取首项，否则不给推荐并说明。
* **持久化与入口边界**：**零 DDL**（纯计算 + 产物导出至 `exports/briefs/`，未新增任何表、未改任何既有表列、不写工程库）；既有 `/api/governance/*` 与 `POST /api/reports/export` **一行未改**（4.3 不复用既有落库路径——`/api/governance/review` 硬依赖 `SimulationRunRow.run_id`，NO headless job 不是 `SimulationRunRow`）；Headless API + CLI（`governance executive-review` / `briefs executive`，Local / Remote 双后端）+ SDK（`executive_governance_review` / `export_executive_brief`）；**MCP 未新增任何工具**（仍 6 个只读 / 计算型，`assert_read_only_tools()` 全绿，严禁写库工具）。
* **新增路由清单与既有断言变更（显式登记，非静默）**：新增 **4 条路由 / 4 个路径**——`POST /api/v1/headless/governance/executive-review`（无状态，强制草稿态）、`POST /api/v1/headless/assumptions/{assumption_set_id}/executive-review`（有状态，过确认门禁 + `_ensure_gap_plan_scope` + job 闭环）、`POST /api/v1/headless/briefs/executive`（无状态，`fmt=json|html|xlsx`）、`POST /api/v1/headless/assumptions/{assumption_set_id}/briefs/executive`（有状态，job 闭环）；headless 路由快照 **22 路径 / 23 条路由 → 26 路径 / 27 条路由**（实测 `headless-routes.json`），路由快照断言 `test_existing_api_routes_untouched` 已显式同步，其余既有断言未改动；CLI / SDK 各新增 1 条 4.3 用例并补模块 docstring 条目。
* **实测（真实执行）**：新增单测 `tests/test_executive_governance.py`（20）+ `tests/test_executive_brief.py`（15）= **35 passed / 0 failed / 2.45 s**；4.3 定向端到端 API **4 passed / 42.89 s**、CLI **1 passed / 40.63 s**、SDK **1 passed / 18.02 s**；既有治理/报告/台账/MCP 回归 **209 passed / 47.83 s**（含 MCP 只读自检）；NO/DES 核心回归 **325 passed / 0 failed / 518.90 s**；四入口全量端到端（API 30 + CLI 11 + SDK 17）**57 passed / 1 failed / 629.43 s**，失败项单跑 **1 passed / 26.24 s**、API 文件整文件复跑 **30 passed / 205.58 s**；`ruff check .` **全绿**。
* **红线核验**：`engine/no/kernel.py` **250 行**（`git diff HEAD -- engine/no/kernel.py` 为空）；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）**未变**；`cases/` 只读、零案例硬编码（`tests/test_engine_decoupling.py` 随核心回归通过）；NO-L0 基线指纹 `51e238a9…` 守护随核心回归通过；未使用 `git add .` / `-A`；本轮**未提交、未推送**。
* **自行决定的边界（须复核）**：① `kpi_publishable is not True`（含 `None`）与 `gap_publishable` 非 True 一律按不可发布 / 未判定处理（比要求更严，徽标区分 `BLOCKED` 与 `UNDECIDED`）；② 无状态入口强制 `draft=true` + `assumption_set_confirmed=false`（另以 `source_assumption_confirmed` 如实回显输入态），有状态入口必须过假设集确认门禁；③ 确定性推荐只在双门禁同时通过的方案中产生，否则不给推荐；④ 版本哈希 / `job_id` / 字段名 / 阈值只进折叠块与附表；⑤ 极端乘子按"字段名含 `multiplier`"扫描（覆盖单值与按对象/按期字典），偏离 1.0 ≥ 阈值或取值 ≤ 0 判为极端；⑥ **MCP 不新增工具**；⑦ **零 DDL**，若后续需简报留痕入库须按 Q8-A 另立切片；⑧ 不复用既有治理落库路径。
* **如实披露**：① **环境性 flake（未改断言与产品代码）**：四入口全量首轮 1 项失败 `test_batch_matrix_runs_concurrently_with_pareto_table`——8 个子任务全部 `SUCCEEDED`，但轮询在"子项全终态"即跳出、批级 `batch.status` 仍为 `RUNNING`（聚合刷新时序）；该用例与 4.3 代码无交集，单跑与 API 整文件复跑均全绿；② **既有健壮性缺口（本轮未修）**：`headless.py::solve_no` 的 `status != SUCCEEDED` 分支用 `JSONResponse` 直接序列化含 `DateTime` 列的 job 行，该分支会把本应 `409` 的响应变成 `500 Object of type datetime is not JSON serializable`；一次复现发生在我边跑测试边改源码之时，**推断为自造干扰、未确证**，此后未再复现；属 3.2 既有代码，建议后续切片单独收口；③ 本轮**未重跑 17 分钟全仓回归**，按受影响面跑上表各组；`tests/test_routing_and_gfa.py` 仍按 4.2-1 结论单列为"待查 GIS 折线项"，本轮不动 `engine/routing/*`、未重跑该文件；④ 本轮不含前端，4.4 仍为 Phase 4 最后切片。
* **停步点**：停在 **4.3 验收点**（不提交、不推送、不启动 4.4），等待确认。



### NO-First Phase 4 切片 4.4：前端「决策总览与方案对比」高管闭环（2026-12-26）

* **状态**：前端高管闭环 + 后端最小卫生修复 + 唯一 1 条只读下载路由 + 新增单测 + 既有回归 + `ruff` + `npm run build`（5 次全绿）+ **隔离临时工程库真实浏览器端到端（干净会话 `consoleErrors=0`）全部通过**，停在 **4.4 验收点**——代码**未提交、未推送、未合入 main**，未启动 4.4 之后工作；证据 `docs/evidence/phase4/4.4-executive-ui/`（`executive-ui-verification.md`、`e2e-clean-session.txt`、`brief-download-http-check.txt`、`pytest-new-4.4.log`、`e2e-4.4-api-pytest.log`、`executive-unit-pytest.log`、`regression-governance-report-mcp.log`、`regression-no-des-core.log`、`ruff-check.log`、`npm-build*.log`、`headless-routes.json`、`redlines.txt`、`serve_4_4_e2e.py`、`0*.png`）。
* **承载位置与零回归**：`web/ui/src/pages/OverviewPage.tsx` **只新增 1 个页签**「高管决策闭环」+ 早返回渲染 `ExecutiveWorkspace`；既有三页签与一级菜单 6 页未动；子组件全部在 `web/ui/src/components/executive/`（1 编排 + 5 区域面板 + 1 文案模块 + 1 草稿/载荷模块 + 1 折叠块，共 9 个文件）。前端 API 客户端 `web/ui/src/api/client.ts` 新增 `HEADLESS_BASE` + 18 个 headless 方法，**严格复用 4.1–4.3 既有 `/api/v1/headless/*`**，前端**不重写**校验 / 缺口 / 门禁判定，**无任何强制绕过按钮**。
* **核心业务闭环（5 个联动区域）**：① 商业假设台账与 AOP 目标维护（5 类核心假设 + AOP 四项指标，校验 / 保存 / 读取 / 确认版本，后端中文出错定位）；② 方案生成与一键压测（三向经营权衡预设 + **计划期口径** + 选择既有已解 NO 任务；`POST /des/from-no` 真实进度与 OTIF P10/P50/P90、TTR P90 风险带）；③ AOP 缺口瀑布（毛利**可加**分解，非可加的库存资金占用与 OTIF 下界单列）+ 1..N 张并列权衡卡（毛利、库存资金占用额与营运资金成本**分列**、OTIF P10、TTR P90、确定性行动建议）；④ 双门禁醒目分离（`kpi_publishable` 与 `gap_publishable` 三态中文徽标 + 原因分开呈现，绝不静默美化；另列假设集确认门禁；沙盘显式草稿态）；⑤ 分权式 AI 质询（四角色隔离 + 必答项 + 后端固定权限声明）与决策简报导出（网页版 Blob 下载 + Excel 核对包走新增只读下载路由）。
* **前台文案红线**：默认前台通俗中文业务语言；门禁与阻断提示采用「什么时候触发 → 系统会做什么 → 现场怎么处理」三段式；`job_id` / 版本哈希 / 原始 JSON / 后端口径说明（`card.notes`、`gap.notes`、瀑布 `segment.note`）全部收进「查看技术细节」折叠块；内部方案标识 `plan-N` 统一映射为「方案 N」；后端缺参报错由展示层 `friendlyErrorText()` 映射为中文业务提示（判定与状态码不动）。
* **后端最小卫生修复（4.3 披露项 10）**：`web/api/routers/headless.py` 的 `solve_no` 与 `des/from-no` 非成功分支改用 `jsonable_encoder`（原先直接序列化含 `datetime` 的 job 字典会 500），现返回 **409**；补 1 条单测 `test_solve_no_non_success_branch_returns_409_not_500`。
* **新增路由清单与既有断言变更（显式登记，非静默）**：新增 **1 条只读路由 / 1 个路径** `GET /api/v1/headless/briefs/download?file=`（白名单 `^executive_brief_[0-9a-f]{8}\.(?:html|xlsx)$`，只服务 `exports/briefs/`；不匹配 → `422 BRIEF_FILE_INVALID`；越界或不存在 → `404 BRIEF_FILE_NOT_FOUND`；零写库、不列目录）；headless 路由快照 **26 路径 / 27 路由 → 27 路径 / 28 路由**，路由快照断言 `test_existing_api_routes_untouched` 显式追加 1 条，其余既有断言未改动；**不新增**假设集列表端点（编码由界面输入）；CLI / SDK / MCP **未新增任何工具**（MCP 仍 6 个只读 / 计算型）。
* **持久化**：**零 DDL**（未新增任何表、未改任何既有表列）；E2E 全程使用隔离临时工程库副本，`output/project.sqlite` 未被触碰。
* **实测（真实执行）**：新增 2 条单测 **2 passed / 22.95 s**；`tests/test_headless_api.py` 整文件 **32 passed / 302.57 s**；`test_executive_governance` + `test_executive_brief` **35 passed / 2.96 s**；既有治理/报告/台账/MCP/CLI/SDK 回归组 **204 passed / 389.01 s**；NO/DES 核心回归 **352 passed / 0 failed / 364.61 s**；`ruff check .` **All checks passed**；`npm run build`（`tsc -b && vite build`）**5 次 exit 0**（最终产物 `dist/assets/index-C6MIvqa5.js` 705.85 kB）；下载路由 HTTP 直接核验 200（html / xlsx 以 `PK` 开头）/ 404 / 422；真实浏览器干净会话端到端走通「读取已保存版本 → 批跑 → 一键压测 → 对比 AOP 缺口 → 分权式 AI 质询 → 导出网页版简报 + 核对包」，**`consoleErrors=0`（error / warn 均 0 条）**，浏览器内真实下载核对包 14,055 字节；门禁阻断（未确认即批跑）已演示并截图。
* **红线核验**：`engine/no/kernel.py` **250 行**（`git diff HEAD -- engine/no/kernel.py` 为空）；`output/project.sqlite` sha256 `57005a99…`（35,422,208 字节）**未变**；`cases/` 只读（E2E 取临时副本）；`engine/headless/mcp_server.py` 零改动；**零 DDL**；未使用 `git add .` / `-A`；本轮**未提交、未推送、未合入 main**。
* **自行决定的边界与如实披露（须复核）**：① 新增 1 条只读下载路由 + 路由快照 26/27 → 27/28，不新增假设集列表端点；② 沙盘模式 `/batches` 不带台账（带 `assumption_set_id` 会走确认门禁，沙盘不能绕过），沙盘缺口/质询/简报走无状态端点并强制草稿态，① 区沙盘下禁用保存/读取/确认；③ 沙盘质询不携带 `plan_evidence`，合规核查按「缺少随机压测」如实提示（不伪造证据、不改 4.3 端点）；④ **计划期口径由前端显式传**（`NoRunConfig` 默认 `period_days=30` / `num_periods=2` / `start_date=None`，引擎不从 manifest 推导，台账 `run_params` 不含计划期；默认按工程 `horizon_start` / `horizon_weeks` 预填、每期 30 天；需求交期超计划期时后端 fail-closed 拦下并写中文原因，不静默截断）；⑤ 后端 `tradeoff_batch_variants` 会物化**全部**预设，缺任一必填即 422——即使只勾选「利润优先」也需填齐「库存资金成本年化率」「服务水平下限」（界面已提示、报错已中文化）；⑥ 压测默认 `replications=3` / `seed=42` / `record_traces=false`，中断事件由界面复选框控制；⑦ `DELIVERY_RESILIENCE` 预设若工程数据无缺货惩罚成本会失败并写中文原因（默认不勾选）；⑧ 已知业务坑保留：EXCLUDE 持有期初库存站点必然 INFEASIBLE、EXCLUDE 有 EXCLUSIVE 客户的 DC 致需求不可服务、有状态缺口/质询/简报对手工加入的无状态 job 返 `422 PLAN_SCOPE_MISMATCH`；⑨ 前台仍会透出后端原文「缺少收入口径（revenue 明细）」与业务术语「WACC」（未改后端）；⑩ 前端无测试框架，验收依据 `tsc -b` 严格构建 + 真实浏览器端到端；⑪ 本轮未重跑 `tests/test_routing_and_gfa.py`（待查 GIS 项，不动 `engine/routing/*`）。
* **未决项（须拍板）**：① `web/ui/tsconfig.app.tsbuildinfo` 为被 git 跟踪的构建产物（`npm run build` 会改动），随 4.4 逐路径提交还是改为忽略；② ④ 区门禁原因中的「revenue 明细」与 ② 区预设说明中的「WACC」是否进一步中文化；③ 沙盘质询「缺少随机压测证据」口径是否调整。
* **停步点**：停在 **4.4 验收点**（不提交、不推送、不合入 main、不启动 4.4 之后工作），等待确认。
* **复核与提交（2026-12-27 更新）**：4.4 验收通过，3 项拍板确认——① `git rm --cached web/ui/tsconfig.app.tsbuildinfo` + `.gitignore` 末尾追加 `*.tsbuildinfo`（本地文件保留、不再跟踪该编译缓存）；② 「WACC」与「revenue 明细」文案**保持现状**（不改后端、不额外返工）；③ 沙盘质询「缺少随机压测」提示**保持现状**（如实提示、不伪造证据）。随后按**逐路径暂存**（40 条路径，未使用 `git add .` / `-A`）提交到 `feat/phase4-executive-assumptions`（`eb8f203`，`41 files changed, 4988 insertions(+), 6 deletions(-)`，含 `delete mode web/ui/tsconfig.app.tsbuildinfo`，**未推送**）。

### NO-First Phase 4 终验（2026-12-27）

* **状态**：**Phase 4 终验通过**，停在终验点——**未推送、未合入 main、未打标签**；终验报告 `docs/evidence/phase4/phase4-final-verification.md`，证据 `docs/evidence/phase4/phase4-final/`。分支 `feat/phase4-executive-assumptions` `HEAD = eb8f203`，基线 `main = 07a2d83`；Phase 4 累计 `145 files changed, 26761 insertions(+), 80 deletions(-)`（`main..HEAD` 共 8 个提交：`6eb705a` / `ebd1456` / `6bb46b6` / `9bb6d49` / `a41d229` / `b6ccdb1` / `be2d679` / `eb8f203`）。
* **终验实测（全部真实执行）**：① 全仓后端回归（`pytest -q -o addopts="" --ignore=tests/test_routing_and_gfa.py`）**793 passed / 0 failed / 486 warnings / 1338.28 s**，`PYTEST_EXIT=0`；② 解耦 + L0 指纹守护单列（`test_engine_decoupling.py` + `test_no_assumptions_refresh.py` + `test_no_cutover_compiler_l3.py`）**26 passed / 5.77 s**；③ GIS / 路网文件按用户口径**单列**分两轮：除 API 端点外 **4 passed / 1117.67 s**、`test_routing_and_gfa_api_endpoints` **1 passed / 2743.24 s**（`PYTEST_EXIT=0`）；④ `ruff check .` **All checks passed**；⑤ `web/ui` `npm run build`（`tsc -b && vite build`）**exit 0**（主包 `dist/assets/index-C6MIvqa5.js` 705.85 kB，built in 23.84 s）；⑥ MCP 自检 **TOOL_COUNT=6** + **ASSERT_READ_ONLY=PASS**。本轮后端合计 **798 条通过 / 0 failed**。
* **红线核验**：`engine/no/kernel.py` **250 行**（diff 为空）；`output/project.sqlite` sha256 `57005A9906E52374F50D37458DD9382B3CF1693638FCFB1C2910C604FA633BF4`（35,422,208 字节）**未变**（diff 为空）；`engine/headless/mcp_server.py` **零改动**；**零 DDL**（Phase 4 新增表均为独立新表，未改既有表列）；`cases/` 只读、零案例硬编码；L0 基线指纹 `51e238a9…` **未漂移**；headless 路由快照 **27 路径 / 28 路由**（仅追加）；全程未使用 `git add .` / `-A`。
* **如实披露**：① 历史遗留 GIS 折线项（`test_routing_and_gfa_api_endpoints` 的 `route_coords is None`，4.2-1 记为 `4 passed / 1 failed / 204.21 s`）**本轮未复现**（PASSED），但本轮**未改动** `engine/routing/*` 与 `/api/routing/*`，且该用例依赖真实 GraphHopper（`/info` 200）、单次耗时 45 分钟，**不判定为已修复**，继续按「环境依赖 + 待查 GIS 折线项，非 Phase 4 回归」管理；② 终验期间首次整文件单列运行 **52 分钟未完成**（pytest 非 TTY 输出缓冲、日志不落盘）已**中止**，随后拆分为两轮分别落盘，中止与拆分**未改动任何源码或断言**；③ 本轮终验未重跑 4.4 浏览器端到端（其 `consoleErrors=0` 与下载路由 HTTP 核验证据已随 `eb8f203` 入库）；④ 前端无测试框架，验收依据 `tsc -b` 严格构建 + 真实浏览器端到端；⑤ 4.4 三项拍板（tsbuildinfo 取消跟踪 / 「WACC」与「revenue 明细」文案保持现状 / 沙盘质询「缺少随机压测」提示保持现状）均已按拍板执行或保持。
* **收口（2026-12-27，用户批准按序执行）**：① 按**逐路径暂存**（严禁 `git add .` / `-A`）将终验报告 `docs/evidence/phase4/phase4-final-verification.md`、本终验段与 `docs/evidence/phase4/phase4-final/` 全部日志**单独提交**到 `feat/phase4-executive-assumptions`；② 以临时代理 `-c http.proxy=http://127.0.0.1:7897 -c https.proxy=http://127.0.0.1:7897`（**不写入仓库 git config**）推送该分支到 `origin`；③ 切回 `main` 执行 `git merge --no-ff feat/phase4-executive-assumptions` 完成 NO-First Phase 4 合入；④ 在 `main` 合并提交节点打**附注标签** `milestone/phase4-executive-closed-loop-complete`；⑤ 带同一临时代理参数推送 `origin/main` 与该标签；⑥ 核验本地与远端 `main` / `feat/phase4-executive-assumptions` / 标签指向一致、工作区为干净的 `main`（`output/project.sqlite` 哈希未变），汇报最终提交 / 合并 / 标签哈希后停步。收口完成后的哈希在收口汇报中给出，**不回写本计划**，以保持标签节点即最终状态。


### 第三方独立审计修复 v1（`fix/audit-remediation-v1`，2026-12-27）

* **状态**：第三方独立审计（基于 `main@e3d5577`）检出的 **2×P0 / 4×P1 / 1×P2 共 7 项已按精确口径一次性修复**；新增单测、受影响面定向回归、全仓回归、P1-4 对账脚本实跑、`ruff`、`npm run build`、隔离临时库真实浏览器复验（1440×900 headless Edge CDP）与导出产物核验**全部实跑完成**；**停在验收点——未提交、未推送、未合入 main**。分支 `fix/audit-remediation-v1` 自 `e3d5577` 新建，`HEAD` 仍为 `e3d5577`；验收报告 `docs/evidence/phase4/audit-remediation-v1/audit-remediation-v1-verification.md`，证据同目录。
* **七项口径**：① **P0-1** 聚合前逐行校验关键数值列完整性与有限性，缺失 / 非有限一律拒绝（返回 `None` + `caliber_gaps` 登记表名 / 列名 / 行数 / 首个出错行号），阻断 `gap_publishable` 与确定性推荐，**不改写 `kpi_publishable`**；② **P0-2** `PlanTradeoffCard.waterfall_total_cny` 改 `float | None`，无可加段返回 `None`，JSON / HTML / 7-sheet Excel / 前端一律显示「缺少毛利口径，无法计算」，**绝不显示 `¥0`**；③ **P1-1** 新增 `STATUS_INCOMPLETE`（「口径不全，待补证」）与 `judge_state` / `judged_target_count` / `total_target_count`，已设目标存在未判定项时**绝不报 `ON_TRACK`**、已判定项有 `GAP_EXCEEDED` / `AT_RISK` 时保留最差风险状态，`_actions()` 优先输出「待补齐口径」并**严禁「达标 / 维持方案」话术**；④ **P1-2** `_occupancy_from_inventory()` 与 `_occupancy_from_working_capital()` 复用同一时间加权函数，含 `period_days` 时做**时间加权平均**（同 period 天数矛盾 / 缺失 / 非正值 fail-closed），仅确无该列时等权平均并在 `notes` 披露；⑤ **P1-3** 显式 `mode="graphhopper"` / `"osrm"` 不可达**抛异常 fail-closed**（绝不静默回退 Haversine），仅 `auto` 且 `require_real_road=False` 允许回退并附 `degradation_warning`，两 provider 访问回环地址 `trust_env=False`（不受系统代理干扰），`/api/v1/headless/gfa/apply` 显式路网不可达返回 **503**（绝不以 haversine 200 写库）；⑥ **P1-4** `PeriodMapper` 基于唯一期间 ID 建映射（兼容 `P1..P12` 与 `Month 01..Month 12`，缺期 / 重复 / 未知标签 fail-closed）；⑦ **P2-1** `friendlyErrorText()` 与展示层映射扩充，主界面技术词（`ValueError:` / `unit_value` / `working_capital` / `wacc_annual_rate` / `inventory + unit_values` / 库存策略与缺货惩罚字段 / `solve_status` / 任务与求解状态枚举 / `JOB_` 前缀）全部映射为中文业务提示（保留 `FG_A` / `RM_01` / `CUST_01` 等业务编码），原始异常全文收进「查看技术细节」折叠块。
* **实测（真实执行）**：① 新增单测 3 文件 **37 passed / 14.50 s**；② 受影响面定向回归（新增 3 文件 + `financial_gap` / `executive_brief` / `executive_governance` / `gfa_apply` / `headless_api`（含 `auth_matrix` / `whitelisted_exported_files` / `zip_slip` 全部安全用例）/ `routing_and_gfa`，仅 deselect 45 分钟 GIS 端点用例）**153 passed / 1 deselected / 1473.51 s**；③ 全仓 `pytest -o addopts="" -q`（含该慢 GIS 用例）**833 passed / 2 failed / 6636.53 s**，两项失败在当前工作树复跑 **2 passed / 30.90 s / `PYTEST_EXIT=0`**；④ `verify_no_l3_engine_master_planning.py` 修复前 `KeyError: 'Month 01'` → 修复后 **exit 0**（12 期 / 阈值 1e-06 / 4 次运行 / 全部通过）；⑤ `ruff check .` **All checks passed**；⑥ `web/ui` `npm run build` **exit 0**；⑦ 隔离临时库 + headless Edge 1440×900 复验 `bm_t1`：**9 项断言全绿**、`clean_path.console_errors=0`、`exceptions=0`、`tech_token_hits={}`，失败路径方案级报错与缺口阻断横幅均已中文化且 `tech_hits={}`；⑧ 导出 HTML 简报与 **7-sheet** xlsx 核对包：三项中文口径命中，**不含** `可加项合计：¥0` / `维持当前方案` / `各项口径均达标`。
* **红线核验**：`output/project.sqlite` sha256 `57005A99…BF4`（35,422,208 字节）**未变**；`engine/no/kernel.py` **250 行**（diff 为空）；`cases/` **零改动**；L0 基线指纹 `51e238a9…` 守护 **22 passed**；MCP **6 只读工具**未变；headless 路由 **27 路径 / 28 路由**与已入库快照一致；**零 DDL**；全程未使用 `git add .` / `-A`。
* **如实披露**：① 全仓 2 项失败——`test_web_api_zero_case_hardcoding` 为**本轮引入的注释 token 回归**（`executiveLabels.ts` 注释含 `RM_01`），全仓运行于 11:43:55 启动、该文件 12:13:57 修正，故全仓失败属修复前陈旧状态，修正后单跑与复跑均通过；`test_ledger_drives_batches_and_leaves_version_hash_trail` 以 `REQUEST_MISSING` 失败，属 `coordinator._dispatch_queued` **既有派发时序竞态**（本轮 `headless.py` 仅改 1 行 import + `gfa_apply_body` 14 行，与入队 / 派发无交集；定向回归与复跑均通过），**推断为负载相关 flake、未确证，不判定为已修复**；② P1-1 为不改动既有断言，「零已判定项」仍返回 `UNKNOWN`；③ `_actions()` 文案改为「不给出经营结论，也不得据此建议沿用现有方案」；④ 新增字段均为 additive；⑤ 成本列现逐行校验（fail-closed 收紧）；⑥ 导出产物中的**后端门禁原因原文**仍含 `working_capital` / `wacc_annual_rate` / `inventory + unit_values` / `revenue 明细`（与 4.4 拍板②一致，本轮只改前端展示层）；⑦ P2-1 映射范围超出审计清单（库存策略 / 缺货惩罚 / 求解与任务状态枚举 / `JOB_` 前缀）；⑧ P1-4 运行会重写已入库证据 `docs/evidence/phase2/no-l3/alx-master-planning-engine.{json,md}`；⑨ 失败路径 1 条 console error 为预期的 422 fail-closed；⑩ 前端无测试框架，验收依据 `tsc -b` 严格构建 + 真实浏览器端到端；⑪ 「核心与四入口回归」以全仓 pytest 覆盖。
* **未决项（须拍板）**：① 导出产物后端门禁原因原文是否进一步中文化；② P1-1「零已判定项」是否改 `INCOMPLETE`（需同步改既有断言）；③ `REQUEST_MISSING` 派发时序竞态是否另立切片；④ 是否按逐路径暂存提交 / 推送 / 合入 main（当前一律未执行）；⑤ 隔离复验环境何时清理。
* **停步点**：停在 **审计修复 v1 验收点**（不提交、不推送、不合入 main），等待确认。
* **复核与收口（2026-12-27 更新）**：审计修复 v1 验收通过，5 项拍板确认——① 导出产物**后端门禁原因原文保持现状**（不改后端文案，本轮只做前端展示层映射）；② P1-1「有已设目标但零已判定项」**保持 `UNKNOWN`**（不改动既有断言 `tests/test_financial_gap.py::test_missing_actual_for_targeted_metric_blocks_publish`）；③ `REQUEST_MISSING` 派发竞态**登记为遗留项、不阻塞本轮合入**（见下条）；④ **批准立即收口合入 main**；⑤ 隔离复验环境已停止（`127.0.0.1:8137` 服务进程结束、端口无监听）并已清理 `C:\Temp\anylo_audit_v1` 与 `C:\Temp\edge_audit_v1_profile`。
* **遗留清单（不阻塞本轮，后续单独切片）**：`engine/headless/coordinator.py::_dispatch_queued` 在派发时若任务目录缺少 `request.json` 即 fail-closed 置 `REQUEST_MISSING`。全仓回归中 `tests/test_headless_api.py::test_ledger_drives_batches_and_leaves_version_hash_trail` 曾以该错误码失败一次（受影响面定向回归、单跑与失败复跑均通过，**推断为负载相关时序竞态、未确证**）；本轮未改 `coordinator.py` 与入队 / 派发路径。建议收口方向：入队落盘完成后再置 `QUEUED`，或派发前对 `request.json` 做有限次重试读取。

### 第三方独立审计修复 v2（`fix/audit-remediation-v2`，2026-12-27）

* **状态**：第二轮第三方独立复验（基于 `main@4572710`）已关闭 7 项中的 6 项（两个 P0 均已关闭、零新 P0/P1 回归），仅余 **P1-3「自动回退降级告警透传」** 未闭环。本轮自 `main@4572710` 新建分支 `fix/audit-remediation-v2` 做**最小范围**修复 + 端点级 A/B/C 回归单测 + 1 条 SDK 回环免代理单测；指定实跑与红线核验**全部完成**；**停在验收点——未提交、未推送、未合入 main**（`HEAD` 仍为 `4572710`，`git rev-list --count main..HEAD = 0`）。验收报告 `docs/evidence/phase4/audit-remediation-v2/audit-remediation-v2-verification.md`，证据同目录。
* **修复口径（6 文件 / +385 −6；源文件 5 个 +41 −3，测试文件 1 个 +344 −3）**：① `engine/routing/gfa.py`：`GfaResult` 新增 `degradation_warning: str | None = None` 并纳入 `to_dict()`；`_solve_gfa_from_matrix` 新增入参 `degradation_warning: str | None = None`，**非空时**写入结果字段并向 `notes` 追加一条中文警示「路网降级告警：…」（便于现有读取 `notes` 的前端 / 日志自动呈现）；`run_greenfield_analysis` 与 `run_gfa_k_sweep` 传入 `mat.degradation_warning`；② `web/api/routers/routing.py`：`POST /api/routing/gfa` 顶层响应补充 `degradation_warning`（与 `/api/routing/od-matrix` 同口径，`result.degradation_warning` 亦有值）；③ `web/api/routers/headless.py`：`POST /api/v1/headless/gfa/apply` 的 `gfa` 块与顶层响应均补充 `degradation_warning`（dry_run 早退与正式落库共用同一 `body`，两条路径均覆盖）；④ `engine/headless/cli.py`：`gfa apply` 在 `degradation_warning` 非空时打印到 **stderr**；⑤ `engine/headless/client.py`：`client is None` 且 `base_url` hostname 为回环地址（`localhost` / `::1` / `127.*`）时给 `httpx.Client` 传 `trust_env=False`（与 `GraphHopperProvider` 同口径；注入外部 client 与远端 `base_url` 行为不变）。**不改任何其他路由或求解逻辑；无降级时 `degradation_warning` 为 `None`。**
* **新增单测（`tests/test_audit_remediation_routing.py`，全部新增用例、不改动任何既有断言）**：场景 A（代理环境变量 + 真实回环 mock GraphHopper 可达 → 两端点 200 / `graphhopper` / 告警 `None`）、场景 B（显式 `graphhopper` 不可达 → `dry_run=false` 503 `ROUTING_PROVIDER_UNAVAILABLE` 且 `sites` / `site_facility_options` 零写入）、场景 C（`auto` 不可达 → `dry_run=true` 与 `dry_run=false` 均 200 / `haversine` / 告警非空，覆盖两端点）、SDK 回环免代理 1 条。
* **实测（真实执行）**：`tests/test_audit_remediation_routing.py` **13 passed / 62.95 s**（v1 9 项 + v2 4 项）；`tests/test_gfa_apply.py` **11 passed / 13.05 s**；`tests/test_engine_decoupling.py` **4 passed / 12.71 s**；`tests/test_headless_cli.py` **11 passed / 340.18 s**；`tests/test_headless_api.py` **32 passed / 297.39 s**（含 `auth_matrix`）；`tests/test_headless_sdk.py` **17 passed / 134.58 s**（含 `sdk_auth_errors`）；**默认代理环境**（`HTTP_PROXY=HTTPS_PROXY=http://127.0.0.1:7897`、**不设** `NO_PROXY`）下 `sdk_auth_errors` **1 passed**、`auth_matrix` **1 passed**；L0 基线指纹守护 **22 passed**；`ruff check .` **All checks passed**。
* **反向对照（证明新增用例非空转）**：在 `main@4572710` 的隔离 worktree（修复前源码 + 本轮新增测试）复跑 v2 4 项 → **3 failed / 1 passed**（场景 A 与场景 C 均 `KeyError: 'degradation_warning'`，SDK 用例 `trust_env is True`；场景 B 仍通过，fail-closed 为 v1 既有行为）；worktree 已 `git worktree remove --force` + `prune`，`git worktree list` 仅剩主工作区。代理环境反事实：同一回环服务 `trust_env=True → HTTP 502`、`trust_env=False → HTTP 200`。
* **红线核验**：`output/project.sqlite` sha256 `57005A99…BF4`（35,422,208 字节）**未变**；`engine/no/kernel.py` **250 行**（非空 225 行，diff 为空）；`cases/` **零改动**；L0 基线指纹 `51e238a9…` 守护 **22 passed**；MCP **6 只读工具** + `assert_read_only_tools()` **PASS**；headless 路由 **27 路径 / 28 路由**，与已入库快照 `docs/evidence/phase4/4.4-executive-ui/headless-routes.json` **逐条一致**；**零 DDL**（本轮 diff 内 `CREATE/ALTER/DROP TABLE` 命中 0）；全程未使用 `git add .` / `-A`（本轮未执行任何暂存 / 提交 / 推送）。
* **如实披露**：① `docs/evidence/phase4/audit-remediation-v2/redline-check.log` 中 `KERNEL_TOTAL_LINES=225` 为 PowerShell `Measure-Object -Line` 忽略空行所致，**已在同文件追加 Python `splitlines()` 口径复核：250 行**（非空 225 行，与 v1 一致）；② 反向对照 3 项失败为**预期**（证明用例能检出缺失透传）；③ 场景 A 的 mock GraphHopper 仅覆盖 `/health` + `/info` + `/nearest` + `POST /matrix`（`include_route_polylines=False` 默认值，不触发 `/route`）；④ 本轮**未重跑**全仓 pytest 与前端构建（上一轮第二轮复验已覆盖）；⑤ 上一轮遗留临时目录（`C:\Temp\anylo_audit_v2*` / `C:\Temp\audit2_work` / `C:\Temp\edge_audit_v2*`）**未清理**（清理询问未获答复）；⑥ 上一轮两项非阻塞观察（`extract_case_zip` 跨盘成员 `FileNotFoundError` → 500、仓库内无 `zip_slip` 命名用例）**本轮未扩大范围处理**。
* **停步点**：停在 **审计修复 v2 验收点**（不提交、不推送、不合入 main），等待确认。
