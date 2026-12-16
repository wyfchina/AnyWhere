---
name: alx-reference-researcher
description: 当需要从 docs/pdf/ 中的 11 份行业与官方参考报告，或 software/ 中的 anyLogistix Server 3.4.6 技术参考产物中检索证据、佐证架构选型或核对原生功能边界时使用。
---

# anyLogistix 参考资料检索技能

用于在调研阶段、设计评审或回答具体技术问题时，精准定位本地已沉淀的 PDF 报告与 Server `3.4.6` 参考产物，避免盲目整文件读取造成上下文浪费。

## 使用步骤

1. **先查索引再定位**：先阅读 [PDF 报告快速索引](references/pdf-index.md) 与 [报告研究汇总](../../../docs/pdf-reports-summary.md)，锁定目标报告文件名与对应页码/主题。
2. **按需增量核对原件**：
   - 常规概览直接引用 `docs/pdf-reports-summary.md`；
   - 需核对具体数字、表格或原图时，再用 Python `pymupdf` 提取目标 PDF 的指定页码文本，或对含架构图页使用 `read_file` 查看页面截图。
3. **核对软件参考产物**：
   - 查询接口字段或端点时，优先检索 `software/extracted/openapi.json`；
   - 查询容器拓扑与环境变量时，读取 `software/anylogistix-pro-server-setup/` 或 `software/extracted/app_jar_configs/` 中的具体配置文件。
4. **严格区分结论来源**：回复中必须显式标注哪些结论来自“PDF 原文/截图”、哪些来自“Server 3.4.6 产物实测”、哪些属于“架构推断”。

## 注意事项

- 严禁修改 `docs/pdf/` 与 `software/` 下的任何原始文件。
- 不要一次性打印全量 11 份 PDF 文本到终端，必须按主题过滤目标文件与页码范围。
