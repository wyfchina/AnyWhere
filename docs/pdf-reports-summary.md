# `docs/pdf/` 参考报告研究汇总

> 本文档整理了 `docs/pdf/` 下全部 **11 份**行业与官方参考 PDF 的核心目标、技术方法、特色及对 Anylo 项目的架构映射结论。原始 PDF 位于 `docs/pdf/`，均按只读资料保留。

---

## 一、11 份报告分类与参考度总览

| 分类 | 报告文件 | 来源 / 年份 | 核心议题 | 对“车间—厂际—最后一公里”集成的参考度 |
| :--- | :--- | --- | --- | :--- |
| **外部集成与跨层建模** | `docs/pdf/SimPlan_SCM_Simulation及分析.pdf` | SimPlan AG（含中文解析） | `anyLogistix + Plant Simulation + Python` 混合工具链与四墙内外分工 | **极高** |
| **外部集成与跨层建模** | `docs/pdf/decision-lab-presentation-alx23.pdf` | Decision Lab / 2023 | 用 AnyLogic PML 扩展 ALX 产线/装卸队列并经 JDBC 直写 SQL | **极高** |
| **外部集成与跨层建模** | `docs/pdf/What’s-New-in-anyLogistix-and-the-Road-Ahead-Faster-Starts-Deeper-Analytics-Clearer-Decisions.pdf` | anyLogistix 官方 / 2026.06 | 2026 新特性：最后一公里优化（LMO）、仿真产线、CTS、路线图 | **极高** |
| **外部集成与跨层建模** | `docs/pdf/SimWell-Engineering-Scenario-Agility-A-Framework-for-Tactical-Planning-in-anyLogistix.pdf` | SimWell / 2025 | `Pychain`（Kedro + Polars + Pandera）自动化数据管道与场景管理器 | **高** |
| **外部集成与跨层建模** | `docs/pdf/SimWell-Breaking-Boundaries.pdf` | SimWell / 2024 | `ERP → Python ETL → ALX NO → Python 后处理 → Power BI` 战术闭环 | **高** |
| **方法论与落地避坑** | `docs/pdf/Best-Practices-Supply-Chain-Design-and-Optimization-Projects.pdf` | SimWell | 供应链网络优化项目成败要素、数据/运输核对清单与软硬约束调试法 | **中高** |
| **方法论与落地避坑** | `docs/pdf/Beer-on-Time-Every-Time-Powered-by-anyLogistix.pdf` | TBS Development | 大型欧洲啤酒企业多级仓网与城配/城际运价优化实战 | **中** |
| **数字孪生与 AI 框架** | `docs/pdf/The-Future-of-Supply-Chain-Simulation-in-the-Era-of-Digital-Twins-AI-and-anyLogistix.pdf` | Dmitry Ivanov / 2026 | 福特三层数字孪生、Agentic DT 与 ICARUS 框架 | **中** |
| **数字孪生与 AI 框架** | `docs/pdf/berlin-school-presentation-alx23.pdf` | Dmitry Ivanov / 2023 | 供应链数字孪生压力测试、韧性分级与中断响应 | **中低** |
| **单点行业案例** | `docs/pdf/GFA-and-NO-of-Liquefied-Petroleum-Gas-Distribution-Network-in-Bihar-Using-anyLogistix.pdf` | NIT Jamshedpur / 2026 | 印度比哈尔邦 LPG 灌装厂与配送网络 GFA + NO 选址对比 | **低** |
| **单点行业案例** | `docs/pdf/IIM-Jammu-Analyzing-the-Impact-of-Transportation-Policies-on-Supply-Chain-Efficiency-and-Sustainability.pdf` | IIM Jammu / 2024 | 印度运动服饰供应链运输策略对效率与碳排放的仿真评估 | **低** |

---

## 二、各报告目标、方法与特色逐篇说明

### 第一组：外部集成、跨层仿真与平台原生能力（核心 5 篇）

#### 1. `SimPlan_SCM_Simulation及分析.pdf`（74 页）
- **目标**：展示如何通过多工具组合（SimChain Toolset）覆盖从战略选址、端到端网络仿真到工厂内部流程及运行期数字孪生的全链路供应链分析，并在末尾中文附录中阐明 `SimChain-BSK`、`Python`、`Plant Simulation` 与 `anyLogistix` 的边界分工。
- **方法**：构建 **anyLogistix**（网络层 GFA/CPLEX 优化、预算/现金流、风险分析）+ **SimChain-BSK / Plant Simulation**（基于数据库的站内外一体化离散事件仿真库，细化到资源、班次、换线、特种周转箱回流与城配）+ **Python**（数据清洗、启发式/GA/Tabu 路径与牛奶线优化、AI/ML 补位）三引擎协同链路；接入 ERP/SCM/TMS/MES/CRM 快照形成运行期短期预测与预警，并以 ZF、Beiersdorf、VW 等项目验证。
- **特色说明**：给出了“何时优化、何时仿真”以及“厂外用 ALX、厂内用专业离散事件仿真”的明确判据（第 42–46 页、第 72–73 页）：涉及产线节拍、换型、WIP 与过程级队列问题，不应硬塞入纯优化或粗粒度网络模型，而应通过数据库边界与网络层协同。

#### 2. `decision-lab-presentation-alx23.pdf`（22 页）
- **目标**：为快消烘焙企业（烘焙厂 → 一级仓 → 二级仓 → 零售商，2 天交期约束）构建可扩展的供应链仿真平台，突破 anyLogistix 标准内置块的逻辑限制，并与企业既有 SQL/BI 体系集成。
- **方法**：基于官方提供的 **AnyLogic Process Modeling Library（PML）** 开放模型，在仿真引擎层定制 5 项能力：（1）装卸月台与人员动态抢占队列；（2）分品类烘焙产线日工时/排队上限及下游一级仓反向停线检查；（3）`Order` / `ProductionOrder` 订单级溯源匹配；（4）Dijkstra 最短路径 + 外部 SQL 优先路径/非越库仓表；（5）运行结束通过 JDBC 直写客户 SQL 数据库并接入 Power BI。
- **特色说明**：直接展示了在 ALX 内部向车间/月台下钻并与外部 SQL 双向集成的工程可行路径，同时也说明标准 ALX 块未对外开放全量逻辑修改 API，深度内嵌定制需依赖官方可扩展模板与 AnyLogic Java 开发能力。

#### 3. `What’s-New-in-anyLogistix-and-the-Road-Ahead-Faster-Starts-Deeper-Analytics-Clearer-Decisions.pdf`（21 页）
- **目标**：发布 anyLogistix 2025–2026 年度核心功能演进及后续路线图。
- **方法与更新内容**：
  - **免费在线 Sandbox**：免部署、全功能（非商业用途）、带行业模板引导；
  - **Last-Mile Optimization（LMO）**：支持分作业类型营业时间窗（收货/装车/生产/订单处理）、单趟最大运时与空闲时长、自有+第三方车队（复用与回场）、装卸月台门数量与车型匹配，输出 Milk Run 与发运排程并回写 `Shipping` 表；
  - **Production Lines（仿真产线）**：原生支持多产线、产品间换型时间/成本矩阵（`Changeover Settings`）、单线/多线占用、积压队列策略（`FIFO`/`LIFO`/`Big First`/`Small First`/`Inventory Left`/优先级与 Bypass）及订单级产线耗时输出；
  - **Cost to Serve（CTS）与控制增强**：复用 NO 结果拆分至客户×产品毛利；支持按时长/截止时间点暂停仿真（`RUN FOR`/`RUN UNTIL`）；支持多方案单位标准化对比与分段距离复合运价公式；后续路线图包含 Single Source 约束、Professional Server SSO 等。
- **特色说明**：明确划定了 anyLogistix 原生能力在“产线换型/排队”和“带月台/时间窗的最后一公里 Milk Run”上已覆盖的范围，为外部集成架构避免重复开发提供直接依据。

#### 4. `SimWell-Engineering-Scenario-Agility-A-Framework-for-Tactical-Planning-in-anyLogistix.pdf`（30 页）
- **目标**：解决供应链团队建好首个 baseline 模型后，因业务高频变更导致手工整理 Excel 慢、导入易出错、受限于少数 ALX 专家的瓶颈。
- **方法**：构建基于 Python 的 **Pychain** 数据管道框架（**Kedro** + **Polars** + **Pandera**），按 `Raw → Intermediate → Primary → Model Input → Model` 分层；编写自定义 Kedro Dataset，校验并输出 NO 实验所需的全部 **58 张表（325 列）**，支持直接读写 anyLogistix Pro Server 及解析输出，并在上层提供 **Scenario Manager** 供业务员参数化派生场景。
- **特色说明**：确立了“数据强校验前置到导入前”的外部集成工程标准，据报告称将新场景开发周期缩短 70%，是本项目管道层可复用的直接参考范式。

#### 5. `SimWell-Breaking-Boundaries.pdf`（19 页）
- **目标**：将北美头部造纸企业的 anyLogistix 应用从一次性战略选址工具升级为与 SAP/ERP 联动的季度/月度**战术级生产与运输联合规划闭环**。
- **方法**：建立 `ERP / 主数据 → Python ETL → ALX Network Optimization → Python 自研后处理（解析全路径用于排产）→ Power BI 验证看板 → Production Planner` 闭环；利用 `Custom Constraints`（标签变量 + 二元变量 + Big-M）实现最小单源起订量（36,000）与单客户单品单源约束，并通过收紧公式将单次求解耗时从 8–12 小时压缩至 4 小时。
- **特色说明**：提供了大规模真实商用模型在“外部 ETL + ALX 求解 + 自研后处理 + BI 回流”闭环中的性能调优与分事业部解耦经验。

---

### 第二组：方法论与项目落地避坑指南（2 篇）

#### 6. `Best-Practices-Supply-Chain-Design-and-Optimization-Projects.pdf`（26 页）
- **目标**：梳理供应链设计与优化项目的常见失败原因，提供标准化的立项、数据校验、运输建模与软硬约束调试手册。
- **方法**：量化四阶段工时分布（25% 目标与数据核验、30% 运输建模、20% 首轮运行与排错、25% 场景对比与决策），提出 Paper Twin（纸面孪生）、历史发运桑基图、四阶段数据核对清单（`Discussed → Received → Verified → Validated`）、新增线路运价回归/ML 估算以及**先软约束加惩罚项诊断、再逐步固化硬约束**的建模流程。
- **特色说明**：以 LTL 误建为 FTL 导致基线运费偏差 18%、节降估算从 \$4.2M 虚高一倍（修正为 \$2.1M）为例，强调运输计费策略与单位换算在跨系统建模中的决定性影响。

#### 7. `Beer-on-Time-Every-Time-Powered-by-anyLogistix.pdf`（13 页）
- **目标**：为年产 3,000 万十升的欧洲大型啤酒企业优化多级仓网数量、选址、容量及仓间/城配干线路由。
- **方法**：采用 `As-Is → GFA 选址 → To-Be NO` 三阶段建模；将 15,000+ 送货点聚类为 ~300 个客户群，1 厂 + 43 仓（含虚拟仓处理回路），350+ SKU，12 月期，~7,000 条自定义约束，在 32 vCore / 128 GB Linux Server 上单次求解约 1.5 小时。
- **特色说明**：指出强求优化基线与历史人工决策 95–99% 贴合会迫使模型加过多人工限制；同时揭示了不同包装（玻璃瓶/PET/易拉罐/桶装）毛净重比与吨公里运价叠加时按包装拆源供货的降本规律。

---

### 第三组：数字孪生与 AI 协同框架（2 篇）

#### 8. `The-Future-of-Supply-Chain-Simulation-in-the-Era-of-Digital-Twins-AI-and-anyLogistix.pdf`（18 页）
- **目标**：阐述在数字孪生与 Agentic AI 时代，机理仿真/优化模型与大语言模型、多智能体协同的演进架构。
- **方法**：以福特汽车三层数字孪生（企业内冲压/焊装/涂装/总装→发运、Tier-1 网络、深层网络）及欧盟 CERERE 项目为案例，提出四级数字孪生演进（Digital → Cognitive → Intelligent → Agentic DT）与 ICARUS 框架，并演示大模型代理经由 **API / MCP** 读取 anyLogistix 模型诊断利润差异、校核 `(s, S)` 参数与生成 `Events` 断链场景。
- **特色说明**：清晰界定了 anyLogistix 在企业级数字孪生架构中的位置——处于底层的确定性运营分析与 OR 模型层，通过 API/MCP 与上层数据采集代理及人工决策门控协同，而非用 AI 替代求解器。

#### 9. `berlin-school-presentation-alx23.pdf`（14 页）
- **目标**：探讨基于 anyLogistix 的供应链断链压力测试与韧性管理数字孪生框架。
- **方法**：梳理网络计划层与工厂执行层（CPS/AGV/MES/RFID）的数字化技术矩阵，区分独立离线仿真模型与具备实时数据流、多模型联动和前后处理外部集成的数字孪生系统。
- **特色说明**：属于第 8 篇 2026 报告的前序概念框架，适合作为数字孪生与韧性分级定义的参考背景。

---

### 第四组：单点行业与学术案例（2 篇）

#### 10. `GFA-and-NO-of-Liquefied-Petroleum-Gas-Distribution-Network-in-Bihar-Using-anyLogistix.pdf`（48 页）
- **目标**：评估印度比哈尔邦 38 个地区 LPG 配送网络（1 炼油厂、7 既有灌装厂）增设配送中心的效果。
- **方法**：依次运行直线 GFA、真实路网 GFA（GFA with Roads）及 3 套年度 NO 对比方案（现状、+1 DC、+2 DC）。
- **特色说明**：标准教学与学术选址对比示例，直观展示直线距离与真实路网距离在流成本估算上的差异；不包含外部系统集成或车间/末端细节。

#### 11. `IIM-Jammu-Analyzing-the-Impact-of-Transportation-Policies-on-Supply-Chain-Efficiency-and-Sustainability.pdf`（37 页）
- **目标**：结合联合国 SDGs，评估不同运输策略（FTL/LTL、排放标准）对运动服饰供应链效率、库存与碳足迹的影响。
- **方法**：使用 anyLogistix 离散事件仿真对比含/不含 CO₂ 排放计算的实验结果，分析入厂原料与出厂成品发运排程及库存时序波动。
- **特色说明**：偏学术文献综述与碳排指标演示案例，不含外部系统集成内容。

---

## 三、对 Anylo 项目的核心架构结论

1. **三层跨尺度不可硬耦合为单模型**：车间层（秒/分钟级）、厂际层（天/周/月级）与最后一公里层（小时级）应通过**统一中间数据契约**松耦合协同，而非强行进行步长级实时联合仿真。
2. **充分复用 anyLogistix 原生能力，不重复造轮子**：厂际层的 NO/SIM/Risk/CTS，以及最后一公里的 LMO（月台门、营业时间窗、车队复用、Milk Run 回写 `Shipping`）与仿真产线基础规则（`Production Lines`）均已原生具备；外部开发聚焦**数据管道（Kedro/Polars/Pandera 模式）**、**跨层迭代编排（OpenAPI/DB）**、**可插拔车间适配器**以及**全链路归因看板**。
3. **先软约束验证数据闭环，再逐层细化**：在车间工具未定型前，按 `L0（原生 Production Lines 占位）→ L1（轻量 Python 代理）→ L2（专业车间软件或 MES 回放）` 演进，确保契约先行、随时可换。
