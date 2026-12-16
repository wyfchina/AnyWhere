---
name: alx-integration-architect
description: 当需要设计或实现 anyLogistix 外部集成、基于 /open/* OpenAPI 的自动化批跑脚本、Excel/外部数据库导入导出管道，或评估 anyLogistix 原生能力与外部扩展边界时使用。
---

# anyLogistix 外部集成架构师技能

用于指导在本项目中开发、评审 anyLogistix 外部接口连接器（`AlxConnector`）、数据导入导出管道及多引擎集成架构。

## 使用步骤

1. **核对架构边界**：先阅读 [方案设计](../../../docs/solution-design.md) §2 与 §5，确认所需能力是否已被 anyLogistix `3.4.6` 原生覆盖（如 `NO`、`SIM`、`LMO`、`Production Lines`），避免重复开发求解器或离散事件核心。
2. **核对真实接口规范**：查阅 [OpenAPI 端点速查](references/alx-openapi-endpoints.md)（基于 `software/extracted/openapi.json` 生成），确认接口路径、HTTP 方法与 `operationId`。需要请求体/响应体细节时，直接用 Python 检索 `software/extracted/openapi.json` 中的对应 `components.schemas`。
3. **遵循标准批跑生命周期**：
   - `POST /open/user/license/pick`（Server 模式占席，桌面版按宿主策略）
   - `GET /open/project/open-by-name` → `POST /open/scenario/copySynchronously`（严禁直接覆盖基线场景）
   - `POST /open/import/import-scenario-existing` 或 `import-database-existing`（先做本地 Pandera 校验，再调用导入）
   - `GET /open/experiments/validation-status` → `GET /open/experiments/run`（或 `run-synchronously`）→ 轮询 `status`
   - 若为 LMO 实验：经 `/open/lmo/*` 检视并回写 `Milk Runs` / `Shipments` 至场景
   - `GET /open/experiments/results` / `chart-table-data` / `export-page` 提取结果
   - `finally` 块强制调用 `GET /open/project/close` 与 `POST /open/user/license/drop` 释放锁与席位。

## 强制红线

- **严禁绕过许可校验**：不允许构造伪造许可响应或修改 `software/` 下提取文件来规避官方 Team License Server 或桌面版授权。
- **严禁直写 ALX 内部应用库**：所有数据写入必须走官方 `/open/import/*`、标准 Excel 导入或受支持的外部中间库导入接口，禁止直接 `INSERT/UPDATE` anyLogistix 内部运行表。
- **凭据零落盘**：API Key、数据库密码、OAuth2 Secret 一律通过环境变量注入，禁止硬编码进脚本或日志。
