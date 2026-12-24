# 公共数据目录（`data/`）

存放本项目的原始输入数据、anyLogistix 原生模板基准及统一跨层契约样本。**禁止在本目录存放按案例运行的中间输入或实跑导出结果**（业务运行产物统一归入 `output/alx/<case_id>/`）。

## 分层目录约定

| 子目录 | 用途 | 写入规则 |
| :--- | :--- | :--- |
| `data/raw/` | 原始 ERP / MES / TMS 导出样本与沙盘基础数据（8 个文件：`sandbox_config.json`、`production_lines.csv`、`changeover_matrix.csv`、`transport_lanes_and_rates.csv`、`inventory_policies.csv`、`bom.csv`、`supplier_catalog.csv`、`customer_demand_orders.csv`） | **只读**：脚本默认拦截覆盖，确需重建需显式传 `--overwrite-raw` |
| `data/canonical/` | 经契约校验后的统一中间数据（8 个 CSV：`sites.csv`、`products.csv`、`orders_trace.csv`、4 张边界契约表共 5 个 CSV） | 由数据管道生成，强 Schema 校验入口为 `scripts/validate_contracts.py` |
| `data/alx_export_template/` | anyLogistix 3.4.3 原生只读基准底板，严格按实验类型分 4 个子目录存放：<br>• `sim/`（5 份，主底板 `带产线切换的太阳能板生产.xlsx` 与 SQLite `shock_disruption.db`）<br>• `no/`（3 份，主底板 `主规划.xlsx`）<br>• `gfa/`（2 份，主底板 `冷链（多梯队）.xlsx`）<br>• `lmo_gis/`（1 份，`欧洲分销网络（GIS 路线匹配）.xlsx`） | **只读**：严禁修改、覆盖或混入案例实跑产物 |

> NO-First Phase 1（2026-12-24）已删除 `data/simio_template/`（Simio L2 车间联调下线）；历史版本仅保留在 Git 历史与基线标签 `archive/pre-no-first-v1`。
