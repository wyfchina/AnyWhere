# 输出目录（`output/`）

统一存放各业务案例的 **anyLogistix 输入/输出文件**、模式 B 优化产物、快速闭环交换快照及统一规范工程库 `output/project.sqlite`。

- 本目录下生成的运行与导出产物（除本 `README.md` 外）默认被 `.gitignore` 忽略，不纳入版本控制。
- **规范工程库**：全平台统一读写唯一规范数据库 `output/project.sqlite`（不再保留分散的 `.db` / `.sqlite` 副本）。

## anyLogistix 业务案例文件归类规则（强制）

按 **案例（`<case_id>`）→ 进出方向（`inputs` / `outputs`）→ 实验类型（`sim` / `no` / `gfa`）** 三层结构严格隔离：

```text
output/alx/<case_id>/
├── inputs/
│   ├── sim/     # 由 Anylo 导出的待导入 ALX SIM 情景工作簿（如 baseline.xlsx / *.db）
│   ├── no/      # 由 Anylo 导出的待导入 ALX NO 60 表 S&OP 工作簿
│   └── gfa/     # 由 Anylo 导出的待导入 ALX GFA 33 表选址工作簿
└── outputs/
    ├── sim/     # 从桌面版 ALX SIM 实跑导回的结果，按情景建子目录（如 base/ shock/ mitigation/）
    ├── no/      # 从桌面版 ALX NO 实跑导回的结果，按版本/批建子目录（如 consensus_18m/）
    └── gfa/     # 从桌面版 ALX GFA 实跑导回的选址结果
```

## 其他输出目录

| 目录 / 文件 | 用途 |
| :--- | :--- |
| `output/project.sqlite` | 平台唯一规范工程 SQLite 数据库（由 `web/api/bootstrap.py` 自动扫描 `cases/` 与 `output/alx/<case_id>/outputs/sim/*` 同步） |
| `output/sop/` | 18 个月 S&OP 模式 B（OR-Tools MIP）CLI 求解明细（`sandbox_18m_plan/`）与对账快照 |
| `output/web_exports/` | Web 看板实时生成的下载文件、简报与 ALX 临时交互交换目录 |
| `output/fast_loop/` | L1 快速三层闭环与蒙特卡洛收敛汇总报告（求解链已迁至 `engine/sop/fast_loop.py`；Phase 2 起由 `engine/no/` 承接） |
| `output/clustering_report/` | 阶段 3 聚类压缩保真度报告 |

> NO-First Phase 1（2026-12-24）已下线 Simio L2 联调：`output/simio_exchange/` 不再产出，历史版本仅保留在 Git 历史与基线标签 `archive/pre-no-first-v1`。
