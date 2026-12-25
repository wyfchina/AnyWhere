"""Anylo NO-First 渐进式网络优化包。

Phase 2 / NO-L0 起，本包承载最小可运行内核：``ir``（不可变模型输入）、
``contracts``（运行配置与结果包）、``module_base``（模块协议与建模上下文）、
``kernel``（统一求解管线）、``compiler``（案例数据包 → IR），以及 ``modules``
下的 L0 业务模块（流量守恒、需求满足、库存持有）。
``postprocess`` 仍只承载 Phase 1 迁入的 KPI 发布门禁；L1–L3 能力按计划逐层叠加。
"""
