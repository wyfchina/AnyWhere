"""Anylo NO-First 渐进式网络优化包。

Phase 1 边界：本包只承载从旧支线迁出的两类可复用能力——``engine.no.modules``
（产能调整阻尼与 5 天工作制产能核算规则）与 ``engine.no.postprocess``（KPI 发布门禁），
不含 kernel / ir / 求解器实现；NO-L0 → NO-L3 的求解器重写属于 Phase 2。
"""
