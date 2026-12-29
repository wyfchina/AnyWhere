# Anylo ↔ CDM_UNS 边界适配层（`ANYLO-CDM-01`）

本目录落实 `BL-006` 通用应用接入规范（R1–R6），保留 Anylo 既有引擎与案例数据不变：

- `network_adapter.py`：模式 A 消费主档（生成 `case.yaml` + `base/*.csv`）、模式 B 只读消费 FDL 实绩校准（输出有效产能折减建议并保留设备级换型桶）、模式 D 仿真回流（仅写 `network_gis_cost` / `solver_opt` 视图与 `dataOrigin="simulation"` 假设，保持 `anchorSha256` 严格不变）。
