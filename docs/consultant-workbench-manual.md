# Anylo 咨询师自用「交付工作台」实战手册

> **口径提示（2026-12-25）**：本文部分章节引用的 Simio L2 联调、`data/simio_template/`、`scripts.run_simio_exchange`、`运营数字孪生`、`scripts.run_fast_loop`、`scripts.run_digital_twin` 已在 NO-First Phase 1 下线（相关脚本与页面已删除），这些命令不可照抄；其余章节仍适用。当前导航与架构以 [`no-first-architecture-v2.md`](no-first-architecture-v2.md) 为准，过期段落待统一修订。

> **用途与定位**：面向隔数月再回来承接新客户的供应链咨询师。目标是在 **30 分钟内** 恢复本地工作环境、判断客户课题适用哪套计算内核、按标准模板灌入客户数据跑通基线与 anyLogistix 往返校验，并在客户会议现场用 Web 看板做交互式推演与简报导出。  
> **形态约定**：全篇采用纯文字 + 可直接复制的 PowerShell 命令 + 速查表格（所有脚本均从仓库根目录 `c:\AI\Anylo` 以 `python -m scripts.<模块名>` 执行，避免模块导入路径报错）。

---

## 第 1 章：5 分钟冷启动与环境自检

### 1.1 运行环境与看板启动
本机已就绪 **Python 3.12.0**（路径：`C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe`）。在仓库根目录打开终端执行：

```powershell
# 1. 快速确认核心环境与代码健康（约 15 秒）
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m ruff check engine scripts tests web
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m pytest -v tests/test_engine_decoupling.py tests/test_m_s1_sop_18m.py tests/test_m_s2_sop_alx_calibration.py

# 2. 启动本地 Web 交付工作台（自动同步 cases/ 与 output/alx/ 至 output/project.sqlite）
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m uvicorn web.api.main:app --host 127.0.0.1 --port 8000
```

服务就绪后在浏览器打开 `http://127.0.0.1:8000/` 即可使用。仅当你修改了 `web/ui/src/` 下的前端界面代码时，才需要进入 `web/ui` 重新构建静态资源：

```powershell
Set-Location c:\AI\Anylo\web\ui; npm run build; Set-Location c:\AI\Anylo
```

### 1.2 目录红线与文件归类规则（防止把模板和跑批数据混在一起）

| 目录 | 定位与内容 | 读写红线 |
| :--- | :--- | :--- |
| `data/alx_export_template/` | anyLogistix 3.4.3 原生基准底板，严格按 `sim/`、`no/`、`gfa/`、`lmo_gis/` 分放 | **只读禁改**：绝不混入客户跑批产物 |
| `data/simio_template/` | `Anylo_ISA95_Reference.spfx` 车间标准参考模型 | **只读基线**：仅客户按需微调，脚本绝不自动覆盖 |
| `data/raw/` & `docs/pdf/` & `software/` | 原始基准样本、行业参考报告与 Server 3.4.6 接口参考产物 | **只读禁改** |
| `cases/<case_id>/` | **每个新客户独立一个目录**：含 `case.yaml`、`base/*.csv`、`scenarios/*.yaml` | **主数据源**：建新项目全写在这里 |
| `output/alx/<case_id>/inputs/{sim,no,gfa}/` | Anylo 导出的待导入 anyLogistix 工作簿（`.xlsx` / `.db`） | 脚本写入，供桌面版 ALX 导入 |
| `output/alx/<case_id>/outputs/{sim,no,gfa}/` | 从桌面版 ALX 实跑导回的结果表（按情景建子目录） | 人工从 ALX 导回，供系统自动识别入库 |
| `output/project.sqlite` | 平台唯一规范工程 SQLite 数据库 | `uvicorn` 启动时自动幂等同步，不手工建散库 |

---

## 第 2 章：新项目 30 秒分诊表（先选路，别拿错工具）

收到客户需求与初步数据后，先对照下表确定主引擎与交付链路，避免用错模型：

| 客户业务课题特征 | 主推交付工作流 | 核心算法与模块 | 是否必须桌面版 ALX / Simio |
| :--- | :--- | :--- | :--- |
| **未来 12–24 个月产-仓-运容量匹配、扩班/外租仓/长协与现货运力取舍** | **`18月 S&OP 匹配` 主线** | 模式 B（OR-Tools MIP 秒算 4 策略）+ 代表周标定 + 模式 A（60 表 NO 对账） | 会中全靠模式 B 独立运行；**会前权威精算导出 ALX NO** |
| **区域供需缺口大，需评估增设新分拨仓或重心选址** | **GFA 选址前哨** | 导出 33 表 GFA 工作簿 → 桌面 ALX 求候选坐标 → 回写新站点做 NO/S&OP ROI 评估 | **需要桌面版 ALX GFA** |
| **半年内断供/停机冲击测试、牛鞭效应、末端时间窗错配归因与周度纠偏** | **24 周三层联动 + 数字孪生** | L1 快速三层闭环（`run_fast_loop`）+ 四段归因 + `运营数字孪生` 快照推演 + ALX SIM | 快循环可独立运行；需行业标准离散报告时补跑 **ALX SIM** |
| **客户质疑车间换型耗时、设备排队或关键工序节拍不准** | **L2 Simio 车间标定** | 基于 ISA-95 标准接口通过 Simio MCP (`51310`) 或文件交换回写有效产能 | **需要开启桌面版 Simio 联动**（否则用内置 L1） |
| **宇航总装/重型 ETO/6–10 层深 BOM 齐套与长周期件风险预投** | **仅复用 Anylo 工程/看板壳，切换专用规划内核** | 停用 ALX 物流网主模型，切换至 **DDMRP 随机解耦模型** 或 **SC Plan ETO/MPS 内核** | 不适用常规 ALX 网流模板 |

---

## 第 3 章：从 0 到 1 建新客户模型的 6 步标准流程

### Step 1：搭建 `cases/<case_id>/` 案例骨架（含最小可运行模板与字段速查）

新建目录结构：
```text
cases/<客户id>/
├── case.yaml
├── base/           # 10 张基础 CSV 必填（另有 4 张 S&OP 增量表可选）
└── scenarios/
    └── baseline.yaml
```

#### 1.1 最小可运行 `case.yaml`（可直接复制替换）

```yaml
case_id: client_demo_01
description: 某客户多厂多仓跨层供应链模型（如：3 工厂 x 4 仓 x 12 客户 x 8 SKU）
scenario_version: '3.4.3'
scenario_type: SIM
horizon_start: '2027-01-04T00:00:00'
horizon_weeks: 24
timezone: Asia/Shanghai
currency: CNY
alx_export_currency: USD
cny_per_usd: 7.2
default_country: China
alx_template_path: data/alx_export_template/sim/带产线切换的太阳能板生产.xlsx
alx_no_template_path: data/alx_export_template/no/主规划.xlsx
alx_gfa_template_path: data/alx_export_template/gfa/冷链（多梯队）.xlsx
lmo_window_days: 7
```

以及最小 `scenarios/baseline.yaml`：
```yaml
scenario_id: ClientDemo_Baseline
description: 客户现状基线情景
```

#### 1.2 10 张基础 CSV 必填字段速查表（`cases/<case_id>/base/*.csv`，UTF-8-BOM 编码）

> **口径红线**：全表除明确标注小时/分钟/天的列外，时间列统一使用 ISO 格式 `YYYY-MM-DDTHH:MM:SS`，金额统一人民币元（CNY），重量千克（kg），体积立方米（m³）。

| 文件名 | 全部表头字段（务必与表头拼写完全一致） | 关键字段含义与枚举口径 |
| :--- | :--- | :--- |
| `sites.csv` | `site_id`, `site_name`, `site_type`, `latitude`, `longitude`, `timezone`, `open_hours_json`, `dock_gates_count`, `city`, `region`, `country` | `site_type` 枚举：`SUPPLIER` / `FACTORY` / `DC` / `CROSS_DOCK` / `CUSTOMER`；`open_hours_json` 如 `{"shipping": "07:00-18:00"}` |
| `products.csv` | `sku_id`, `sku_name`, `product_family`, `base_unit`, `unit_weight_kg`, `unit_volume_m3`, `units_per_pallet`, `unit_value` | 原料的 `product_family` 必须填 **`RAW_MAT`**；成品填业务族名（如 `FAM_A`）；`base_unit` 用 `pcs` 等标准单位 |
| `bom.csv` | `bom_id`, `finished_sku_id`, `component_sku_id`, `component_qty` | 目前支持单层/展开后原料→成品消耗关系，`component_qty` 为单件成品消耗组件数量 |
| `supply_edges.csv` | `edge_id`, `supplier_id`, `factory_id`, `raw_sku_id`, `role`, `priority_rank`, `unit_cost_cny`, `lead_time_hours`, `reliability_pct`, `max_monthly_capacity_qty`, `min_share_pct`, `max_share_pct`, `min_order_qty` | **纯图边表 1（取代旧 `supplier_catalog.csv`）**：`role` 填 `SOLE`（独家）/ `PRIMARY` / `BACKUP`；支持定向供货工厂、真实月产能上限与采购份额上下限 |
| `manufacturing_edges.csv` | `edge_id`, `factory_id`, `line_id`, `sku_id`, `bom_id`, `role`, `priority_rank`, `rate_units_per_hour`, `processing_cost_cny_per_unit`, `yield_rate` | **纯图边表 2**：按 `工厂×产线×单品` 严格声明制造资质与节拍（`EXCLUSIVE` / `PRIMARY` / `BACKUP`），未声明则严禁排产或导出 |
| `distribution_edges.csv` | `edge_id`, `origin_site_id`, `dest_site_id`, `sku_id`, `role`, `priority_rank`, `sourcing_policy`, `split_ratio`, `min_share_pct`, `max_share_pct`, `lane_id` | **纯图边表 3（取代旧 `sourcing_rules.csv`）**：声明合法 `工厂→DC` 与 `DC→客户` 通路；支持单品或 `*` 通配，支持 `SINGLE` / `PRIORITY` / `SPLIT_RATIO` / `CLOSEST` |
| `production_lines.csv` | `line_id`, `factory_id`, `line_name`, `supported_families`, `daily_shift_hours`, `rate_units_per_hour`, `processing_cost_cny_per_unit` | 产线基础资产表；实际生产资质以 `manufacturing_edges.csv` 为准（旧案例保留兼容） |
| `changeover_matrix.csv` | `from_sku_id`, `to_sku_id`, `changeover_minutes`, `changeover_cost_cny` | 仅需填不同成品之间切换行（同 SKU 切换默认 0） |
| `transport_lanes_and_rates.csv` | `lane_id`, `origin_site_id`, `dest_site_id`, `transport_mode`, `vehicle_type`, `rate_type`, `distance_km`, `capacity_weight_kg`, `capacity_volume_m3`, `capacity_pallets`, `min_charge_cny`, `fixed_trip_cost_cny`, `rate_per_km_cny`, `rate_per_kg_cny`, `transit_hours`, `cutoff_time_hhmm` | `transport_mode`：`FTL`/`LTL`；`rate_type` 严格使用 **`FIXED_PER_TRIP`** / **`DISTANCE_AND_FIXED`** / **`PER_KG_WITH_MIN`**；`cutoff_time_hhmm` 如 `18:00` |
| `inventory_policies.csv` | `facility_id`, `sku_id`, `initial_on_hand`, `safety_stock_s`, `target_max_S`, `annual_holding_rate`, `stockout_penalty_cny_per_unit` | 覆盖工厂和仓库对应的原料与成品行；采用 `(s, S)` 补货策略参数 |
| `facility_expenses.csv` | `facility_id`, `expense_type`, `value_cny`, `time_unit`, `product_unit`, `time_period` | 站点固定与场地费（如 `FACILITY_COST`、`OTHER_COST`），`time_unit` 用 `month`/`day` |
| `customer_demand_orders.csv` | `trace_id`, `customer_id`, `sku_id`, `order_qty`, `order_created_at`, `customer_due_at`, `demand_wave` | `trace_id` 全表唯一；订单量须 > 0 且 `customer_due_at > order_created_at` |

#### 1.3 可选 4 张 18 月 S&OP 增量 CSV（`base/*.csv`，无表时自动向后兼容推导）

咨询初期客户若还没有精细的月度仓容/班次/运力池表，**可先不建这 4 张表**，系统会根据 `sites.csv`、`production_lines.csv`、`transport_lanes_and_rates.csv` 与订单表自动推导 18 个月口径；待项目二期深挖时再按需补齐即可：

| 可选文件名 | 必填字段 | 可选字段（不填用默认值） | 业务作用 |
| :--- | :--- | :--- | :--- |
| `warehouse_capacities.csv` | `site_id`, `max_storage_pallets`, `max_monthly_inbound_pallets`, `max_monthly_outbound_pallets` | `effective_from_period`, `intra_month_peak_factor`, `inbound_handling_cost_cny_per_pallet`, `outbound_handling_cost_cny_per_pallet`, `overflow_rental_max_pallets`, `overflow_rental_cost_cny_per_pallet_month` | 定义自有库容上限、入出库月吞吐上限与外租溢流仓费率 |
| `production_shift_tiers.csv` | `line_id` | `base_shifts`, `max_shifts`, `hours_per_shift_month`, `calibrated_effective_cap_ratio`, `extra_shift_fixed_cost_cny_per_month`, `max_overtime_hours_per_month`, `overtime_cost_cny_per_hour`, `subcontract_allowed`, `subcontract_max_units_per_month`, `subcontract_premium_cny_per_unit` | 定义标准班次、增班固定费、加班工时与单价、外协产量上限 |
| `transport_capacity_pools.csv` | `pool_id`, `scope` (`INTERPLANT_TRUNK`/`LASTMILE_REGION`), `origin_site_id`, `dest_site_or_region`, `contract_capacity_pallets_per_month`, `contract_cost_cny_per_pallet` | `spot_overflow_max_pallets_per_month`, `spot_overflow_cost_cny_per_pallet`, `avg_pallet_utilization` | 拆分干线与末端长协配额 vs 现货溢价运力池 |
| `monthly_demand_plan.csv` | `period_id` (`M01`..`M18`), `customer_or_region_id`, `sku_id`, `forecast_qty` | `demand_version` (`CONSENSUS`/`UPSIDE_15` 等), `dc_id`, `locked_qty`, `unit_selling_price_cny` | 承载 18 个月多版本需求预测（销售协同/上冲/下行） |

---

### Step 2：脏数据接入、契约体检与可选聚类降维

1. **客户原始脏表清洗导入**（若直接手工整理好 10 张标准 CSV 可跳过此步）：
   ```powershell
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_etl --config <etl_mapping.yaml> --out-case cases/<客户id> --project-db output/project.sqlite
   ```
   检查终端输出 `quarantined=0` 或打开 `output/etl_report/` 确认被隔离坏行已处置；也可使用 `python -m scripts.validate_contracts` 校验四张跨层边界契约。
2. **大规模客户/SKU 聚类压缩**（客户点 > 100 或 SKU > 80 导致桌面版 ALX 跑太慢时使用）：
   ```powershell
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_clustering --case cases/<客户id> --target-skus 30 --target-customers 50 --out-case cases/<客户id>_clustered
   ```
   查看 `output/clustering_report/fidelity_report.md` 确认聚类失真度可控后再进建模。

---

### Step 3：秒级跑通基线与实绩校准（先验证可行性，再导桌面版 ALX）

1. **走 18 月 S&OP 主线**：
   ```powershell
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m plan --case cases/<客户id> --scenario baseline --strategy compare --out-dir output/sop/<客户id>_plan
   ```
   **过关判据**：4 套策略均在 `< 5s` 内返回 `OPTIMAL` 或 `FEASIBLE`，无报错。
2. **走 24 周三层联动主线**：
   ```powershell
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_fast_loop --case cases/<客户id> --scenario baseline --project-db output/project.sqlite --out-dir output/fast_loop/<客户id>
   ```
   **过关判据**：终端打印 `converged = True` 且契约校验通过；如需用客户历史实绩标定参数，运行：
   ```powershell
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_calibration --case cases/<客户id> --actuals-dir <历史实绩目录> --apply-yaml cases/<客户id>/scenarios/calibrated_baseline.yaml
   ```

---

### Step 4：桌面版 anyLogistix 往返操作清单

1. **生成待导入工作簿（统一归入 `output/alx/<客户id>/inputs/`）**：
   ```powershell
   # 导出 SIM (批量输出所有场景至 output/alx/<客户id>/inputs/sim/<场景名>.xlsx + 多场景 SQLite)
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.build_alx_scenario --case cases/<客户id> --all --sqlite-out output/alx/<客户id>/inputs/sim/<客户id>_all.db

   # 导出 18 月 NO (60表) 与 GFA (33表)
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m export-no --case cases/<客户id> --out output/alx/<客户id>/inputs/no/<客户id>_NO.xlsx
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m export-gfa --case cases/<客户id> --out output/alx/<客户id>/inputs/gfa/<客户id>_GFA.xlsx
   ```
   *(注：若只导出单个情景并自定义文件名，可去掉 `--all` 改用 `--scenario <名称> --out ...`)*。
2. **桌面版 ALX 3.4.3 运行与导回规范**：
   - 将 `inputs/` 下对应工作簿导入桌面版 anyLogistix；
   - 运行 SIM 后，将导出结果表整体放入 `output/alx/<客户id>/outputs/sim/<情景文件夹名>/`（如 `base/`、`shock/`、`mitigation/`）；
   - 运行 NO 后，将 14 张汇总结果（含 `All （所有数据）.xlsx`）放入 `output/alx/<客户id>/outputs/no/<版本名>/`（如 `consensus_18m/`）。
3. **跨引擎同屏对账与自动入库**：
   ```powershell
   C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m reconcile-no --case cases/<客户id> --no-path output/alx/<客户id>/outputs/no/<版本名>
   ```
   重启或刷新 `uvicorn`（`http://127.0.0.1:8000/`）时，`bootstrap.py` 与 `/api/sop/meta` 会自动发现上述 `outputs/sim/` 与 `outputs/no/` 数据源。

---

### Step 5：微观代表周标定与可选 Simio L2 联调

- **L1 峰值代表周物理标定**（推荐常规项目默认使用）：
  ```powershell
  C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m calibrate --case cases/<客户id> --scenario baseline
  ```
  或直接在 Web 看板 **`18月 S&OP 匹配`** 点击 `代表周物理标定`，自动测算产线换型折损与末端装车/月台排队并回灌 18 月模型。
- **L2 Simio 高保真联调**（仅当客户需要工业级车间节拍核验时启用）：
  1. 在本机打开 Simio 并加载 [Anylo_ISA95_Reference.spfx](file:///c:/AI/Anylo/data/simio_template/Anylo_ISA95_Reference.spfx)，启用 Interactive MCP（监听 `http://localhost:51310/`）；
  2. 执行一键闭环，或在 Web **`Simio L2 联调`** 页触发同步（注意：自动化仅写内存表并运行，**绝不覆盖保存 `.spfx` 源文件**）：
     ```powershell
     C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_simio_exchange run-mcp --case-dir cases/<客户id> --scenario baseline --factory-id <工厂编码>
     ```
     *(多厂网络请通过 `--factory-id` 按瓶颈/专属厂切片运行；未传时所有路由枢纽也会自动带 `WC_<factory_id>_` 前缀隔离防串单)*
- **100 供应商 × 12 工厂大规模纯图边压测生成**：
  ```powershell
  C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.generate_network_100x12_case --out output/generated_cases/enterprise_100x12
  ```

---

### Step 6：派生客户假设场景（What-If）

禁止复制整份 `base/*.csv`。所有“旺季暴涨 / 工厂停机 / 供应商断供 / 加安全库存 / 投资快速换型”全部在 `cases/<客户id>/scenarios/<新情景名>.yaml` 中写增量补丁（或直接在 Web 看板顶部点击 `派生情景` 弹窗生成）：

```yaml
scenario_id: ClientDemo_Shock
description: 停机2天 + 旺季波峰1.35倍 + 主供应商断供5天
period_demand_multipliers:
  W12: 1.35
inventory_multipliers:
- site_type: DC
  safety_stock_multiplier: 1.35
  target_max_multiplier: 1.35
changeover_time_multiplier: 0.75
events:
- event_id: EVT_STOP_FAC_01
  name: 主工厂临时停机
  event_type: FacilityStateChange
  target_kind: Object
  target_object: PLT_SZ
  new_state: Temporarily closed
  occurrence_type: Date
  occurrence_at: '2027-02-10T00:00:00'
  probability: 1.0
```

---

## 第 4 章：客户会议 5 步现场演示动线与答疑要点

在客户 S&OP 会议或高管汇报现场，建议严格按以下 5 步切换看板页面（从宏观算账到微观说服，避免一上来陷进技术细节）：

1. **开局锁定问题（`18月 S&OP 匹配`）**：先用共识预测展示 **`策略 A（现状刚性）` vs `策略 D（联合最优）`**，看 4 张顶层 KPI 卡对比——让管理层一眼看到“如果不改变现有资源约束，哪个月缺货、丢失多少毛利”，再用四色热力图下钻红色超载单元格指明瓶颈究竟在产线、仓库还是运力池。
2. **揭示隐形损耗（`代表周物理标定`）**：现场点击 **`代表周物理标定`**，展示“原本拍脑袋按 94% 工时和 85% 装车率算账，其实掩盖了多少换型损失和散单低配载，回灌后真实总成本会多出多少、运力多出几个溢出月”，建立模型贴近车间的可信度。
3. **打消算法黑盒疑虑（`载入 ALX NO 实跑对账`）**：打开 Mode A（桌面版 ALX CPLEX）与 Mode B（内置 OR-Tools MIP）的跨引擎对账表，证明两者在 18 个月总营收与交付率上高度对齐、成本差异全部来自明确透明的固定场地费与分层运价科目，随后即可放心在会上实时切 `UPSIDE_15` / `DOWNSIDE_10` 做敏感性推演。
4. **验证短周期韧性与追责落地（`总览与方案对比` + `车间瓶颈与四段归因` + `运营数字孪生`）**：切换 24 周离散仿真三情景，用真实数字说明“囤安全库存提升服务水平究竟要牺牲多少表内利润”，并展示断链事件注入与应急对策比较。
5. **当场导出决策留痕**：点击右上角 **`简报`**（生成多场景对比 HTML 汇报包）或 **`Excel`**，会后直接发给客户与会团队留档。

### 高频客户追问标准答复口径
- **问：“为什么方案 C/D 毛利率比方案 A 低了 0.1%，你却推荐它？”**  
  答：整体毛利率被加急现货运费微幅摊薄了 0.1%，但新增挽回订单本身的边际毛利率超过 60%，实打实为公司多赚回上百万元绝对毛利额；不能为守住 0.1% 表面比率放弃真金白银。
- **问：“为什么 Mode A（ALX NO）和 Mode B 可变成本口径有差？”**  
  答：ALX NO 按商业底座规则把工厂与仓库月度固定运维费单列在 `Other Costs` 计入总成本，而 Mode B 显式分拆长协与高价现货运价及入厂附加费；剔除固定费用项后，两引擎总营收和交付率误差趋近于零，均经过交叉验证。

---

## 第 5 章：高频踩坑与排错速查卡（防忘备忘录）

| 问题现象 | 真实根因 | 一步解决做法 |
| :--- | :--- | :--- |
| **PowerShell 报错 `&&` 无效或找不到模块 `No module named 'engine'`** | Windows PowerShell 5.1 不支持 `&&`，直接 `python scripts/xxx.py` 未把根目录加入 `sys.path` | 改用分号 `;` 连接命令，且所有脚本统一使用 **`python -m scripts.xxx`** 调用 |
| **ALX 3.4.3 导入弹窗：`不是有效的 anyLogistix 场景模板`** | `openpyxl` 默认不生成 `xl/sharedStrings.xml` 与定制 XML 头 | 检查是否调用了规范导出器（内部已带 `_patch_ooxml_for_alx`），勿手动用 openpyxl 另存覆盖 |
| **ALX 3.4.3 报错：`重复的名字 'pcs'` / `Groups ... not found` / `Processing Cost` 无效值** | `Units` 表误写内置单位；`Groups` 主表漏写父组（如 `Suppliers`）；处理成本类型必须为 `InShipmProc` / `OutShipmProc` | 确保使用最新 [alx_no_excel.py](file:///c:/AI/Anylo/engine/exporters/alx_no_excel.py) 与 [alx_gfa_excel.py](file:///c:/AI/Anylo/engine/exporters/alx_gfa_excel.py)，切勿手改导出后的 `Units`/`Groups` 页 |
| **ALX 3.4.3 进入 LMO 报 500 强转异常** | `Loading and Unloading Gates` 或 `Time Windows` 表误入了 `SUPPLIER` 站点 | 导出器中已跳过 `SUPPLIER`，若客户手工加表务必只保留工厂、仓与客户 |
| **S&OP 或排程求解器报 `INFEASIBLE`（不可行）** | 常见于需求总量 > 产线极限产能+委外上限，或刚性策略未放开惩罚/缺货松弛 | 改用 `strategy=compare` 先看惩罚项与松弛量落点，按“先软约束诊断 → 再核对基础工时/单位换算”排查 |
| **看板显示旧场景、重复运行或旧路径 404** | 修改了 `cases/` 或迁移过 `output/alx/` 目录，`output/project.sqlite` 仍缓存着老记录 | 在没有打开的服务时删掉 `output/project.sqlite`，重新启动 `uvicorn` 自动重建干净工程库 |
| **Simio L2 MCP 连接超时或报错** | 桌面端 Simio 未打开、未加载参考 `.spfx`，或未启用 `51310` Interactive MCP | 先人工打开 [Anylo_ISA95_Reference.spfx](file:///c:/AI/Anylo/data/simio_template/Anylo_ISA95_Reference.spfx) 并确认 MCP 监听于 `http://localhost:51310/` |
| **解耦测试失败 `test_engine_has_zero_case_hardcoding`** | 误将新客户站点/产线/SKU 编码写死在 `engine/` 或 `web/` 代码里 | 立刻把所有具体业务 ID 移回 `cases/<客户id>/` 与 YAML，禁止写死在代码逻辑层 |

---

## 第 6 章：一页纸 CLI 命令速查表与上会前 5 分钟检查清单

### 6.1 全常用命令速查表（直接替换 `<客户id>` 执行）

```powershell
# === A. 启动 Web 交付工作台 ===
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m uvicorn web.api.main:app --host 127.0.0.1 --port 8000

# === B. 脏数据 ETL 与契约校验 ===
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_etl --config <etl.yaml> --out-case cases/<客户id> --project-db output/project.sqlite
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.validate_contracts

# === C. 大规模客户/SKU 聚类压缩与基线实绩校准 ===
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_clustering --case cases/<客户id> --target-skus 30 --target-customers 50 --out-case cases/<客户id>_clustered
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_calibration --case cases/<客户id> --actuals-dir <实绩目录> --apply-yaml cases/<客户id>/scenarios/calibrated_baseline.yaml

# === D. 18 个月 S&OP（秒算 4 策略 / 导出 NO & GFA / 对账 / 代表周标定） ===
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m plan --case cases/<客户id> --scenario baseline --strategy compare --out-dir output/sop/<客户id>_plan
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m export-no --case cases/<客户id> --out output/alx/<客户id>/inputs/no/<客户id>_NO.xlsx
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m export-gfa --case cases/<客户id> --out output/alx/<客户id>/inputs/gfa/<客户id>_GFA.xlsx
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m reconcile-no --case cases/<客户id> --no-path output/alx/<客户id>/outputs/no/<版本目录>
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m calibrate --case cases/<客户id> --scenario baseline

# === D2. ERP 只读抽数熔断、滚动防抖、人工复核导出与 Plan vs Actual 复盘 ===
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m erp-sync --case cases/<客户id> --erp-dir <erp_drop_dir> --frozen-months 1 --churn-penalty 25 --run-plan
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m export-erp --case cases/<客户id> --out-dir output/sop/<客户id>_erp_review
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_sop_18m plan-vs-actual --case cases/<客户id> --actuals <actuals.json>

# === E. 24 周 SIM 导出、快循环闭环与多情景解析对比 ===
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.build_alx_scenario --case cases/<客户id> --scenario baseline --out output/alx/<客户id>/inputs/sim/baseline.xlsx --sqlite-out output/alx/<客户id>/inputs/sim/<客户id>_all.db
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_fast_loop --case cases/<客户id> --scenario baseline --project-db output/project.sqlite --out-dir output/fast_loop/<客户id>
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.parse_and_compare --scenario base=output/alx/<客户id>/outputs/sim/base --scenario shock=output/alx/<客户id>/outputs/sim/shock --project-db output/project.sqlite --project-id <客户id>

# === F. Simio L2 车间联调与运营数字孪生 ===
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_simio_exchange run-mcp --case-dir cases/<客户id> --scenario baseline
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m scripts.run_digital_twin rolling --case-dir cases/<客户id> --scenario baseline --snapshot <snapshot.json> --output-dir output/twin/<客户id>

# === G. 交付前全量质量守卫 ===
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m ruff check engine scripts tests web
C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\python.exe -m pytest -v -m "not alx_live and not simio_live"
```

### 6.2 见客户前 5 分钟核对清单
- [ ] **工程与汇率锁定**：确认 Web 顶栏所选工程为本次客户（非默认 `sandbox_24w`），核对 `case.yaml` 中 `cny_per_usd` 汇率与展示币种开关（CNY / USD）。
- [ ] **双模对账已落地**：若会上要展示 ALX 权威对比，确认 `outputs/no/<版本>/` 与 `outputs/sim/*/` 文件齐全，且在 `18月 S&OP 匹配` 点过一遍 `载入 ALX NO 实跑对账` 无异常报错。
- [ ] **What-If 版本验证**：在会议室网络/单机环境下提前切过一次 `UPSIDE_15` 与 `代表周物理标定`，确认热力图和图表渲染秒开且无空白页。
- [ ] **简报打包兜底**：提前点一次顶部 `简报` 与 `Excel`，将生成的离线 HTML 汇报包存至桌面，防现场投屏突发状况。

---

## 第 7 章：全平台数据流、核心假设与界面按钮/图表背后机制

> 本章解决“点完按钮、看完图表之后，数据从哪里来、经过了什么假设、什么时候会失真”的问题，供咨询师在客户现场被追问算法口径时快速核对。

### 7.1 端到端数据流总图

```text
[1. 数据源层] cases/<客户id>/ (case.yaml + base/*.csv + scenarios/*.yaml)
       │
       ▼  顶部「同步」/ 启动扫描（校验基础图边与场景定义）
[2. 工程真相库] output/project.sqlite（统一存放主数据、场景树、运行快照与追踪台账）
       │
       ├──▶ [数据工坊] 外键/坐标体检 ─▶ 聚类降维（SKU/客户簇） ─▶ 历史实绩四维参数校准
       │
       ├──▶ [18月 S&OP 匹配] OR-Tools MIP（4 策略秒算）/ 导出 ALX NO(60表)・GFA(33表) / 实跑回读对账
       │          ▲
       │          └── 代表周物理标定（峰值月÷4.33 → L1车间换型 + VRP/月台 → 回写有效产能系数）
       │
       ├──▶ [总览 / 财务 / 运营碳排 / 车间归因]
       │          ▲  L1 快循环（厂际↔车间↔末端 迭代收敛）或 ALX 实跑结果入库
       │          └── 统一按基准运行计算 Δ%、币种汇率换算、并集/交集对齐
       │
       ├──▶ [Simio L2 联调] ISA-95 9 表双向契约（MCP 直连或文件交换）→ L1 vs L2 有效产能比对账
       │
       └──▶ [运营数字孪生] 时点快照覆写（库存/在途/WIP/事件）→ 1–12周滚动预警 → 应急对策 ROI 权衡
```

---

### 7.2 四大核心计算引擎的前提假设与失真边界

| 计算引擎 | 处理机制（做了什么） | 核心假设与前提 | 何时会失真（踩坑边界） |
| :--- | :--- | :--- | :--- |
| **1. L1 快循环三层闭环**（用于「快循环」按钮、车间归因、部分财务/碳排指标） | 厂际分配 → 车间排程（按换型矩阵与日历扣减有效产能）→ 末端 VRP 装车与月台排队；将有效产能折减与月台延误回传下一轮重排，默认最多迭代 4 轮 | 1. 车间按确定性派工规则顺序排产；2. 末端配送由 OR-Tools CVRPTW 按波次发车；3. 需求与能力在仿真窗口内完整给定 | 1. 无法替代存在复杂 AGV 死锁、跨工序随机返工的精细工厂模型（需切 **Simio L2**）；2. 默认单次运行是确定性的，随机波动需看多 Replication 置信带 |
| **2. 18 月 S&OP MIP**（用于「秒算 4 策略对比」） | 以月（或前 12 周+远期 15 月）为桶，在常规产能/加班/外租仓/临采运力边界内，联合优化生产、库存预建与跨区调拨，使总毛利最大或总成本最小 | 1. **月内均匀聚合**：不逐单模拟日内排队与每次换型，默认把月度需求平滑在一个月内完成；2. 换型与月台折损需靠「代表周物理标定」以系数形式注入 | 1. 若未做代表周标定，月度排产会按“100% 名义产能”乐观排布；2. 若季节性集中在某月底几天突击发货，月度桶会掩盖旬/周内爆仓 |
| **3. 代表周物理标定**（用于「代表周物理标定」按钮） | 选预测总需求最大的峰值月，将月需求 `÷ 4.33` 折算为周均需求，单厂周需求 `≥ 30` 拆 3 波次混产，先跑 L1 车间排程得有效产能比（下限截断 `0.35`），再跑末端 VRP+月台得装载率与出库折减，最后用标定前后重跑 `mip_optimal` 对比 | 1. 假设峰值月最具瓶颈代表性；2. 假设周内多波次混产足以代表日常换型强度 | 1. 若某些低销量长尾月份恰巧 SKU 极度零散导致换型比峰值月更多，需手动指定目标月而非仅依赖峰值月；2. 若车间实际瓶颈在换模工装数量而非切换时间，需改接 Simio L2 |
| **4. ALX 实跑解析与对账**（用于「回传 ALX」「载入 ALX NO 实跑对账」） | 读取 anyLogistix 导出的结果工作簿/CSV（如产品流、库存、成本、Milk Run、BMW 置信带），统一映射到平台指标注册表与内置模型做口径对齐 | 1. 默认 ALX 导出语言/表名符合 3.4.3/3.4.6 规范；2. 对比双方必须对应同一场景与需求版本 | 1. **跨引擎机制差值**：ALX 离散事件（SIM）按连续随机事件触发，L1 按周期波次触发，两者存在约 1%–5% 的机制性差值属正常现象；2. 早期导出若漏勾统计表，对比篮会自动显示「未导出」 |

---

### 7.3 9 大模块核心按钮与图表的「机制 — 前提 — 边界」速查

#### 模块 1：总览与方案对比
- **顶部 6 项 KPI 卡 & 深度矩阵 / 帕累托排行**：
  - **处理机制**：以对比篮内指定的「基准方案」为 `0%`，其余方案计算绝对值与 `Δ%`；按成本/换型越低越好、服务/利润/产量越高越好进行红绿着色；方案数 `> 6` 时自动切为“帕累托前沿散点图”（识别不被其他方案同时在成本和服务上全面碾压的非劣解）。
  - **前提与边界**：切换「并集(含未导出)」保留全部指标并将缺失项标为「未导出」；切换「严格交集」仅保留所有方案共有的指标。若基准方案本身缺失某指标，该行不会显示 `Δ%`。
- **「派生变体」**：
  - **处理机制**：在原场景目录下写入增量 YAML 覆写（仅改供应商上限、事件、寻源比例或产线班次等局部参数），不复制全套 CSV。
  - **前提与边界**：若上游 Base 场景的主数据 CSV 被修改，所有挂在它下面的派生变体会同步继承变化。

#### 模块 2：18月 S&OP 匹配
- **「秒算 4 策略对比」 & 4 策略对比表**：
  - **处理机制**：同一份数据连跑 4 套策略开关：`现状刚性边界`（全部弹性关闭）→ `淡季预生产+外租溢流仓` → `旺季增班加班+现货外协运力` → `MIP 联合全局最优`（全部弹性打开）。
  - **前提与边界**：`现状刚性边界` 若在旺季无解，系统会按高额缺货惩罚计算未满足需求并给出缺口提示，而不会直接报错崩溃。
- **「18 个月产-仓-运资源负荷热力图」**：
  - **处理机制**：按月统计各产线/仓库/干线的常规负荷率及动用的加班/外租仓/临采运力占比；点击单元格下钻显示当月弹性资源用量。
  - **前提与边界**：模式 B 视角反映 MIP 计划负荷；切到「模式 A · ALX NO (CPLEX)」时展示的是外部 CPLEX 实跑流量。
- **「锁定当前为上期基线」**（配合「冻结期月数」与「防抖惩罚 元/件」）：
  - **处理机制**：把当前选中策略求出的生产量与调拨量锁为上期基线；后续改参数或切需求版本重算时，前 `N` 个冻结月强制按上期执行，非冻结月每改动 1 件施加改排惩罚。
  - **前提与边界**：该锁定保存在当前前端会话中用于滚动对比；若冻结期内遇到突发设备减产导致物理上绝对完不成原计划，系统会触发冲突诊断提示而非静默违约。
- **「ERP 门禁自检」 & 「导出 ERP 复核包」**：
  - **处理机制**：自检运行 6 项数据与业务一致性校验，区分拦截放行的硬阻塞（`HARD_BLOCK`）与提示告警（`WARN`）；导出包将求解后的月度生产、调拨与运力明细整理为多 Sheet Excel 供计划/采购/物流人工签字。
- **「Plan vs Actual 复盘」**：
  - **处理机制**：核对历史月份计划与实绩的预测误差（WAPE）、产线达产率与运费偏差，并反推出下一周期建议的产线有效产能系数；若未上传真实实绩表，默认按示例演练模式生成模拟偏差供演示。

#### 模块 3：财务 P&L 与对账
- **「P&L 损益瀑布拆解」 & 「多方案成本结构堆叠图」**：
  - **处理机制**：把营收作为起点，逐项扣减采购、加工、换型、运输与持有场地费得到净利，并按全局币种开关（USD / CNY）及 `case.yaml` 汇率实时折算。
  - **前提与边界**：若某方案来自外部 ALX 且未导出部分费用分项，对应科目按 0 或缺失处理，柱高只反映已导出口径。
- **「随机实验多 Replication 置信带」**：
  - **处理机制**：绘制同一场景在多次随机种子下的 Best / Mean / Worst 曲线。
  - **前提与边界**：仅当对比篮内存在 ALX 风险/对比实验导出或蒙特卡洛批量运行数据时才会显示，单次确定性运行无此带状区间。

#### 模块 4：GIS 网络与服务区
- **「4h–16h 公路服务覆盖圈测算」**：
  - **处理机制**：以枢纽（DC/工厂）为中心，按 `直线半径 = 公路均速 (默认 55 km/h) × 时长 (4/8/12/16h) ÷ 曲折系数 (默认 1.25)` 画圆，统计圆内覆盖的客户数与需求量占比。
  - **前提与边界**：属于规划阶段的几何可达性估算，不考虑高速封闭、桥梁限重或城市早晚高峰实时拥堵；无外网时可一键切至「离线经纬网格」。

#### 模块 5：库存、运输与碳排
- **「多方案时序叠加」**：
  - **处理机制**：按统一时间轴叠加各方案的库存、服务水平与牛鞭效应曲线；超过 6 个方案时自动开启 Focus+Context 高亮聚焦，仅突出基准与当前聚焦方案。
- **「装载率 / 月台排队 / Milk Runs 明细」**：
  - **处理机制**：快循环方案展示 CVRPTW 真实分箱装载率与 DC 月台排队时长；ALX 方案展示去重后的末端 Milk Run 路径与订单履约拆分（准时/延迟/丢单）。

#### 模块 6：车间瓶颈与四段归因
- **「多方案厂内产线负荷」 & 「顺序换型热点矩阵 / 周度产能折减」**：
  - **处理机制**：横向对比各产线有效加工、换型损耗与空闲工时；热力矩阵展示从 SKU A 切到 SKU B 的累计换型工时，识别最“伤产能”的切换组合。
- **「全链路四段式 `trace_id` 因果归因下钻」**：
  - **处理机制**：要求运行批次包含 `orders_trace` 台账（即跑过 L1 快循环），按订单 `trace_id` 串联展示「车间工单执行 → DC 与干线 → 末端月台 → 客户交付」四段时间戳与根因标签。仅跑外部 ALX 而未跑 L1 时，此台账为空。

#### 模块 7：Simio L2 联调
- **「通道 1：MCP 直连」 & 「通道 2：文件/API 交换」**：
  - **处理机制**：通过 ISA-95 标准 9 表双向契约下发工单；通道 1 在写入前会先校验 Simio 模型的契约版本号与模型名（Pre-flight 门禁），**仅写入内存临时行运行，绝不自动覆盖保存 `.spfx` 源文件**。
  - **前提与边界**：通道 1 依赖本机已打开对应 Simio 模型并开启 Interactive MCP（默认端口 `51310`）；无桌面环境时切到通道 2 生成并预览 9 表交换批次。

#### 模块 8：运营数字孪生
- **「运行滚动推演」 & 「推进至下一期 (+7天)」**：
  - **处理机制**：以 `as_of` 时点人工覆写或导入的“当前库存 + 在途 ETA + 车间 WIP + 活动风险事件”为初态，向前滚动推演 `1–12` 周的库存覆盖率与产线负荷；按指纹追踪每条预警在跨期推进时的状态演变（`NEW` → `PERSISTING` / `ESCALATED` → `RESOLVED`）。
  - **前提与边界**：默认预警红黄线为安全库存覆盖率 `<100%` 黄色 / `<50%` 红色、产线负荷 `>85%` / `>93%`、OTIF `<95%` / `<90%`、月台等待 `>25min` / `>55min`。
- **「应急对策量化权衡矩阵」**：
  - **处理机制**：针对选定预警并行测算多种应急动作（如跨区调拨、空运加急、启用备选供应商、加班赶工等），按「挽回订单毛利 − 追加动作成本 = 净收益 & ROI」自动标出推荐方案。

#### 模块 9：数据工坊与校准
- **「规范体检」**：校验经纬度范围、库存 `(s, S)` 上下限是否倒挂、订单是否存在孤儿站点/SKU 外键、非正单量。
- **「聚类降维保真度」**：按 `product_family` 等硬隔离列分组，结合 ABC/XYZ 需求分类与 BOM 亲和度聚合代表 SKU 族；客户按加权 K-Means 或经纬度网格聚合，同时核算地理重心偏移与结构保真度。
- **「年度基线校准」**：基于上传的历史 `period_actuals.csv`（及可选 `cost_actuals.json`），在设定的搜索轮次与仿真预算上限内搜索「提前期、换型耗时、库存策略、运价费率」四维最优乘子，并绘制单维灵敏度曲线供签收。

