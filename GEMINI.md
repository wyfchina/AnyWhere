# Anylo 项目规则

> 本文件在 AI 助手于本项目下工作时自动加载（单文件上限 24KB），请保持精炼。

## 1. 项目简介
- 项目名称：Anylo（anyLogistix 跨层外部集成仿真平台）
- 项目目标：以 anyLogistix 为厂际网络与最后一公里核心底座，通过标准化中间数据层与可插拔适配器契约进行外部集成，实现**车间层（工具无关、可插拔）↔ 厂际网络层（NO / SIM / Risk）↔ 最后一公里层（LMO / 外部求解）**的三层联动仿真与全链路归因分析，覆盖三类核心联动（厂际分工 ↔ 车间换型与产能博弈、车间排产波动 → 下游缺货与牛鞭效应、末端时间窗与月台约束 → 倒逼发运与生产节拍）。详见 `docs/solution-design.md`。
- 规划技术栈：Python 3.10+（本机实测推荐 **Python 3.12.0** `C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`，已预装 `pandas`/`numpy`/`pydantic`/`openpyxl`/`httpx`/`fastapi`/`ortools`/`pytest`/`ruff`）+ FastAPI + Web 看板（待阶段 2+ 落地）。
- 跨层时间粒度：车间层（秒/分钟级，由可插拔 `ShopfloorAdapter` 承载）、厂际层（天/周/月级，anyLogistix NO/SIM）、最后一公里层（小时级，anyLogistix LMO / 外部求解）。
- 核心原则：
  - 现阶段**不绑定具体车间仿真工具**，通过 4 张跨层边界契约表（见 `docs/data-dictionary.md`）解耦上游数据、车间引擎与 anyLogistix。
  - 严格遵守要求：所有自动化批跑与联调 尽全力建立 anyLogistix 实例。
  - 确定性数值计算与求解完全归属仿真/优化引擎，AI 仅承担管道辅助、约束质询与归因解释。

## 2. 目录结构约定
```text
Anylo/
├── GEMINI.md                    # 本文件：AI 必读的项目规则
├── CLAUDE.md                    # 通过 @GEMINI.md 同步引用本项目规则
├── pyproject.toml               # Python 工程配置与工具约定
├── .gitignore                   # Git 忽略规则（输出、缓存、大体积只读镜像产物）
├── .agents/
│   └── skills/                  # 项目专用技能（可提交 Git 与团队共享）
│       ├── alx-integration-architect/
│       ├── cross-layer-contract-validator/
│       └── alx-reference-researcher/
├── docs/                        # 公共文档（方案设计、数据字典、引擎设计、报告汇总）
│   └── pdf/                     # 行业与官方参考 PDF（11 份，只读）
├── cases/                       # 声明式业务案例包（case.yaml + base/*.csv + scenarios/*.yaml）
├── data/                        # 公共输入数据、只读原生模板（alx_export_template）与交换目录
├── assets/                      # 架构图（SVG/PNG）与模板资源
├── output/                      # 运行结果、场景导出、对比报告与追踪输出
├── software/                    # Server 3.4.6 逆向与评估留存参考产物（只读，含 openapi.json）
├── engine/                      # 零案例硬编码通用引擎（contracts/scenario_loader/exporters/parsers/adapters/reconcile）
├── scripts/                     # 通用场景构建/结果对比 CLI 与沙盘示例生成器
├── web/                         # [规划中] FastAPI 后端与全链路联动分析看板
└── tests/                       # 契约校验、OOXML 兼容与引擎解耦单元测试
```

## 3. 公共资料存放位置
| 类型 | 路径 |
| :--- | :--- |
| 业务/架构说明文档 | `docs/` |
| 行业与官方参考报告 | `docs/pdf/`（索引与摘要见 `docs/pdf-reports-summary.md`） |
| 公共数据、契约样本 | `data/` |
| 架构图、静态模板资源 | `assets/` |
| 计算结果与归因输出 | `output/` |
| Server 3.4.6 参考产物与接口规范 | `software/`（接口全集：`software/extracted/openapi.json`） |
| AI 按需查阅的技能参考资料 | `.agents/skills/<技能名>/references/` |

详细文档索引（按需阅读）：
- 方案设计：`docs/solution-design.md`（v0.1，含三层职责分工、三类跨层联动闭环、车间可插拔演进 L0→L2 与许可边界）
- 数据字典：`docs/data-dictionary.md`（v0.4，含声明式案例包、4 张核心跨层边界契约表、`Trace ID` 溯源口径与 anyLogistix 3.4.3 / 3.4.6 映射）
- 引擎设计：`docs/engine-design.md`（v0.2，含零案例硬编码通用引擎、`CaseBundle`/`AlxExcelExporter`/`AlxResultsParser`、可插拔 `ShopfloorAdapter`/`SimulationBackend` 与 AI 治理边界）
- 产品路线图：`docs/roadmap.md`（v1.1，对标 SimPlan 的阶段 0~7 架构决策与阶段 S1~S3 18 个月月度 S&OP 主线演进与门禁）
- 18 个月 S&OP 架构规格：`docs/sop-18m-design.md`（v0.2，含双模同源 A/B 架构、ALX 60 表 NO / 33 表 GFA 映射、4 张增量契约表、OR-Tools MIP 模型、代表周标定闭环与 M-S1~M-S3 规划）
- PDF 报告研究汇总：`docs/pdf-reports-summary.md`（11 份参考 PDF 的目标、方法、特色及架构启示）

## 4. 工作规范
- 所有说明、注释、文档默认使用**中文**编写，遵循平实技术表达，区分“已核验事实”与“规划设计”。
- 修改文件前先阅读相关内容，保持现有风格一致。
- 不得修改或删除 `docs/pdf/` 中的原始参考报告与 `software/` 中的只读参考产物；不得覆盖 `data/raw/` 中的原始数据与 `data/alx_export_template/{sim,no,gfa,lmo_gis}/` 原生底板；案例级 ALX 输入/输出统一归入 `output/alx/<case_id>/{inputs,outputs}/{sim,no,gfa}/`，其余结果写入 `output/`。
- 重要变更完成后，简要说明修改了哪些文件及原因。
- 调用本地 Docker 或需连接本地受许可 anyLogistix 实例的脚本/测试，按需在沙箱外执行，并在测试中通过 `alx_live` 标记隔离。

## 5. 技能使用
项目技能位于 `.agents/skills/`，任务匹配技能描述时请先阅读对应 `SKILL.md` 再执行：
- `alx-integration-architect`：设计或实现 anyLogistix `/open/*` OpenAPI 批跑、Excel/DB 导入导出或评估原生能力与外部扩展边界时使用。
- `cross-layer-contract-validator`：设计、评审或校验 4 张跨层边界契约表、跨层总量/时间窗对账、FTL/LTL 运价与软硬约束调试时使用。
- `alx-reference-researcher`：需要从 `docs/pdf/`（11 份报告）或 `software/`（Server 3.4.6 产物）检索依据以佐证方案设计时使用。
