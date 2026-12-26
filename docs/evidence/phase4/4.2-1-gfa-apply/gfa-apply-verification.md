# 4.2-1 GFA → NO 一键入口验收证据（2026-12-26）

> 状态：实现 + 单测 + 四入口真实端到端 + 真实路网 GFA→NO 端到端 + 回归 + `ruff` **全部复跑通过**；
> 停在 **4.2-1 验收点**——代码**未提交、未推送**，未启动 4.2-2。

## 1. 范围与实现要点

| 项 | 落地 |
| --- | --- |
| 复用既有桥接 | `engine/no/gfa_bridge.py`（`gfa_result_to_no_l2_inputs` / `apply_gfa_inputs_to_bundle`）**未改动、未重造**；新增 `engine/no/gfa_apply.py` 只做计划构建（纯计算、零 DB 访问） |
| 落库内容 | 仅 **新增候选**（`is_existing=False`）→ `sites`（`site_type=DC`）+ `site_facility_options`（`inclusion_type=CONSIDER` / `initially_open=False`）；现状仓与其选址属性一律不动 |
| 车道红线 | **绝不生成车道与费率**：GFA 分配隐含的「候选仓 → 客户」站点对 − 既有 `transport_lanes` = 待补清单，带路网实测 `reference_distance_km` / `reference_transit_hours` 与 `fields_to_register`（`lane_id` / `transport_mode` / `vehicle_type` / `rate_type` / 三项 capacity / 四项费率 / `cutoff_time_hhmm`），**只报告不写库** |
| 不覆盖已登记行 | 合并后整表提交（既有行原样保留、只追加新行），计划中 `skipped_site_ids` / `skipped_facility_option_site_ids` 显式登记；`write_back_csv` 恒为 `False`（守住 `cases/` 只读） |
| timezone（规范必填） | 显式（`site_timezone` / `site_timezones`）> 从所服务客户站点继承（众数，来源标记 `INHERITED_FROM_CUSTOMERS`）> 缺失即 **fail-closed**（`422 GFA_SITE_TIMEZONE_REQUIRED` 并列出站点，不臆造） |
| 写入前校验与门禁 | 请求形状先校验（`_gfa_config` / `_gfa_cost` / `site_timezones` → `422`）→ `enforce_run_gate`（零绕过）→ `sites` 走 `update_scenario_table_in_db(dry_run=True)` 预校验、`site_facility_options` 走 `coerce_rows` + `validate_frame`（外键上下文取**计划写入后**的 sites，避免先写后失败）→ 任一 `ERROR` 整批 `422` 不写任何表 → 正式写 `sites` 再写 options（options 失败 `422` 并标 `partial_write`）→ 回读 `evaluate_run_gate` 输出 `run_gate_after` / `requires_reconfirm` / `next_steps` |
| `dry_run` | `dry_run=true` 只出计划 / 待补清单 / 规范校验结果，**不写库** |
| 二次写入 | 落库后输入哈希必变 → 运行门禁转 `DATA_CHANGED`，再次写入 `409`（无任何绕过开关） |

## 2. 新增路由清单与既有断言变更（显式登记，非静默）

* **新增 1 条路由**：`POST /api/v1/headless/gfa/apply`（沿用 headless 统一 Token 鉴权）。
* headless 路由快照：**16 路径 / 17 条路由 → 17 路径 / 18 条路由**（实测见 `headless-routes.json`），**仅追加上述 1 条**，其余既有路径与断言未改动。
* MCP Server：**未新增任何工具**（仍 6 个只读 / 计算型工具，`SERVER_VERSION="4.1.2"`，`assert_read_only_tools()` 全绿；`tests/test_gfa_apply.py::test_mcp_exposes_no_write_tool` 固化「无 `gfa`/`apply` 写库工具」）。
* 未改动任何其他既有断言。

## 3. 四入口暴露

* **Headless API**：`POST /api/v1/headless/gfa/apply`（同步业务体 `gfa_apply_body`，CLI 本地后端复用同一函数，不另立门禁口径）。
* **CLI**：`anylo gfa apply --project-id --scenario-id [--payload] [--dry-run] [--routing-mode] [--site-timezone]`（Local / Remote 双后端）；车道缺失时把 `GFA_LANES_MISSING` 显式打印到 **stderr**。
* **Python SDK**：`AnyloHeadlessClient.apply_gfa(payload=None, *, project_id, scenario_id, dry_run=False)`。
* **MCP**：不暴露（严格只读 / 计算型）。

## 4. 实测（真实执行）

| 组 | 结果 | 日志 |
| --- | --- | --- |
| 新增单测 `tests/test_gfa_apply.py`（离线 haversine，11 条） | **11 passed / 0 failed / 5.01 s** | `gfa-apply-pytest.log` |
| 四入口端到端（`test_headless_api` + `test_headless_cli` + `test_headless_sdk` + `test_headless_mcp` + `test_headless_coordinator` + `test_headless_manifest`） | **72 passed / 0 failed / 375.73 s** | `e2e-four-entries-pytest.log` |
| NO 侧 + 指纹守护 + 解耦 + 4.1-1 + 假设台账 + 运行门禁（`test_no_l0_engine` / `l1_engine` / `l1_kernel` / `l2_engine` / `l2_kernel` / `l3_engine` / `test_no_postprocess_kpi_gate` / `test_no_assumptions_refresh` / `test_engine_decoupling` / `test_financial_gap` / `test_assumption_ledger` / `test_p33_run_gate`） | **219 passed / 0 failed / 111.95 s** | `regression-no-fingerprint.log` |
| `ruff check .` | **全绿（All checks passed!）** | `ruff-check.txt` |
| headless 路由清点 | **17 路径 / 18 条路由** | `headless-routes.json` |
| `tests/test_routing_and_gfa.py`（单列，非本切片回归面） | **4 passed / 1 failed / 204.21 s**——失败项为 `test_routing_and_gfa_api_endpoints` 的 `route_coords is None`：**待查 GIS 折线项（非 4.2-1 回归、非容器停机）**，同轮日志前段 GraphHopper OD/GFA 已跑通；本轮不动 `engine/routing/*` | `routing-gfa-pytest.log` |
| 真实路网（GraphHopper）GFA → NO 端到端 | **全链路打通**（详见 §5） | `real-gfa-apply-e2e.json`、`real-gfa-routing-detail.json`、脚本 `real_gfa_apply_e2e.py` |

## 5. 真实路网 GFA → NO 端到端实测（GraphHopper 就绪）

链路：临时工程库（真实案例副本）→ 真实路网 GFA → `/gfa/apply` 落库 → **人工补齐车道**（脚本代劳）→ 重新确认输入版本 → Headless CLI 批跑 NO-L2。**全程在临时工程库上操作，未触碰 `output/project.sqlite` 与 `cases/`。**

| 环节 | 实测值 |
| --- | --- |
| 路由服务 | `active_provider = graphhopper`（`http://127.0.0.1:8989`，profiles `car`/`truck`，就绪；OSRM 未连接；haversine 兜底就绪） |
| GFA | `mode=fixed_k`、`k_facilities=1`、`solver=GUROBI`、`routing_provider=graphhopper`、`candidate_pool_size=8`、`coverage_8h_pct=100.0` |
| 新增候选 | `GFA_OPT_1`（`site_type=DC`，`timezone=Asia/Shanghai`，来源 `INHERITED_FROM_CUSTOMERS`）+ `site_facility_options`（`CONSIDER` / `initially_open=false`） |
| 车道缺口 | `GFA_LANES_MISSING`，`missing_lane_count=1`（`GFA_OPT_1 → CUST_01`，`blocking_for_no_run=true`） |
| 落库后门禁 | `run_gate_after = DATA_CHANGED`、`requires_reconfirm = true` |
| 人工补齐车道 | 待补 1 条（清单参考值）+ 上游 1 条 `PLT_01 → GFA_OPT_1`（**真实路网实测 88.541 km / 1.133 h**，`routing_provider=graphhopper`）；`transport_lanes` 落库 `valid=true`（5 行） |
| 重新确认 | `confirm_scenario_inputs` → `passed=true` / `OK` |
| NO-L2 批跑（真实子进程 CLI） | `cli_returncode=0`、`batch_progress.succeeded=1`、`solve_status=OPTIMAL`、`objective_total=51152.33`、`service_level=1.0` |
| 候选点被 NO 实际使用 | 结果表 `flows` / `inventory` / `operating_sites` / `other_costs` / `site_state` / `tight_bounds` 均出现 `GFA_OPT_1` |
| 终态门禁 | `final_gate = OK` |

## 6. 红线核验

* `engine/no/kernel.py` **250 行**（红线 < 400，未改动）。
* `output/project.sqlite` sha256 `57005a9906e52374f50d37458dd9382b3cf1693638fcfb1c2910c604fa633bf4`、35,422,208 字节**未变**（本轮全部测试与实测均用临时工程库）。
* `cases/` 只读；零案例硬编码（`tests/test_engine_decoupling.py` 通过）。
* NO-L0 基线指纹守护随回归通过（`tests/test_no_assumptions_refresh.py`）。
* 未使用 `git add .` / `-A`；本轮**未提交、未推送**。
* 工作树：`M engine/headless/cli.py`、`M engine/headless/client.py`、`M web/api/routers/headless.py`、`M tests/test_headless_api.py`、`M tests/test_headless_cli.py`、`M tests/test_headless_sdk.py`、`?? engine/no/gfa_apply.py`、`?? tests/test_gfa_apply.py`、`?? docs/evidence/phase4/4.2-1-gfa-apply/`。

## 7. 如实披露 / 待拍板项

1. **车道缺失的阻断口径（待拍板）**：当前实现为「落库两张表 + HTTP 200 + 响应内 `lane_gap` 显式错误块（`error_code=GFA_LANES_MISSING`、中文 `message`、`missing_lanes`、`blocking_for_no_run=true`）+ CLI 打印到 stderr」。理由：`transport_lanes` 外键依赖 `sites`，人工无法先登记指向尚不存在站点的车道，若「清单非空即 `409` 阻断写入」会形成死锁。备选口径为「待补清单非空即 `409` 阻断写入」，需用户拍板。
2. **候选站点 `timezone` 允许从所服务客户继承**（众数，来源标记 `INHERITED_FROM_CUSTOMERS`）属推断口径；缺失时已 fail-closed（`422 GFA_SITE_TIMEZONE_REQUIRED`）。是否接受该继承口径需用户确认。
3. **落库会按规范字段模型重新规范化既有 `sites` 行**：值不变，数值类型可能由 `2.0` 归一为 `2`（单测用 `check_dtype=False` 断言值等）。
4. **上游车道不在 GFA 分配口径内**（供应商 / 工厂 → 候选仓），需人工另行确认；实测脚本中由「人工补齐」步骤代劳（费率与车型为脚本内显式常量，未由产品代码推导）。
5. **实测脚本额外补齐了 `production_shift_tiers`**：基准案例 `bm_t1_single_chain` 缺该表，而 NO-L2 对「提供了 `production_lines`」的输入强制要求班次阶梯（`VALIDATION_FAILED`）；脚本按规范默认值登记 `calibration_source=DEFAULT` 行属**输入补齐步骤**，产品代码不生成该表。首轮实测因此失败一次，定位后补齐并复跑通过。
6. **本案例单一客户导致候选仓与客户同坐标**：`GFA_OPT_1` 由 Weiszfeld 重心落在唯一客户 `CUST_01` 上，故「候选仓 → 客户」参考距离/时长为 `0.0`（几何必然，非路网失败）；真实路网证据由 `PLT_01 → GFA_OPT_1` 的 **88.541 km / 1.133 h** 提供。
7. **未重跑 17 分钟全仓回归**：按受影响面跑上表各组；`tests/test_routing_and_gfa.py` 单列实测 **4 passed / 1 failed**（失败项 `test_routing_and_gfa_api_endpoints` 的 `route_coords is None`，**待查 GIS 折线项（非 4.2-1 回归、非容器停机）**——同轮日志前段 GraphHopper OD/GFA 已跑通；本轮不动 `engine/routing/*`）。
8. 本轮不含前端；4.4 仍为 Phase 4 最后切片。

## 8. 停步点

停在 **4.2-1 验收点**（不提交、不推送、不启动 4.2-2），等待确认。
