"""2.5c-N3：``NoPlanResult.iis`` 结构化 IIS 报告（additive，不改指纹与既有契约）。"""

from __future__ import annotations

from engine.no.contracts import NoRunConfig
from tests.test_no_l0_engine import START, _baseline_bundle, _bundle, _order, _run


def test_solved_result_has_no_iis() -> None:
    config = NoRunConfig(period_days=30, num_periods=2, start_date=START)
    _model_input, result = _run(_baseline_bundle(), config)

    assert result.status == "OPTIMAL"
    assert result.iis is None


def test_infeasible_result_exposes_structured_iis() -> None:
    bundle = _bundle(
        sites=[
            {"site_id": "SUP_1", "site_type": "SUPPLIER"},
            {"site_id": "CUST_1", "site_type": "CUSTOMER"},
        ],
        products=[{"sku_id": "SKU_A", "unit_weight_kg": 10.0, "unit_value": 100.0}],
        lanes=[],
        demand=[_order("D1", "CUST_1", 10.0, "2027-01-15")],
    )
    config = NoRunConfig(period_days=30, num_periods=1, start_date=START)
    _model_input, result = _run(bundle, config)

    assert result.status == "INFEASIBLE"
    assert result.iis is not None
    assert result.iis["extracted"] is True
    assert result.iis["error"] is None
    assert isinstance(result.iis["constraints"], list)
    assert isinstance(result.iis["var_bounds"], list)
    assert isinstance(result.iis["notes"], list)
    assert result.iis["method"]
    # 文本诊断与 KPI 门禁结论保持不变
    assert result.diagnostics
    assert result.kpi_publishable is False
