"""Phase 3 / 3.0-2：NO 过时「未建模能力」假设行的**条件化**清理（指纹护栏验收）。

要点：

* ``assumptions`` 属于 ``NoModelInput.fingerprint()`` 载荷（未被剔除），因此只在相关能力
  **确已在 IR 中登记**时才改写；未登记时必须逐字不动（返回同一个 IR 对象）；
* 既有 NO-L0 基线指纹 ``51e238a9…`` 不得受影响；
* 「策略预设」是 S&OP 层概念（``engine.sop.contracts.STRATEGY_PRESETS``），NO IR 不建模，
  始终保留在未建模清单中。
"""

from __future__ import annotations

from engine.no.assumptions import UNMODELED_PREFIX, refresh_unmodeled_assumptions
from engine.no.ir import (
    BUCKET_TYPE_WEEK,
    RULE_TYPE_MOQ,
    RULE_TYPE_SHARE_BOUNDS,
    NoArc,
    NoBusinessRule,
    NoDemand,
    NoInventory,
    NoManufacturingEdge,
    NoModelInput,
    NoNode,
    NoOutageWindow,
    NoPeriod,
    NoShareBound,
    NoSkuSpec,
)

BASELINE_FINGERPRINT = "51e238a93c61a92beba541622ad455094284c0ea04e842ec71d5d5c7179327b9"
OUTDATED_LINE = (
    "未建模能力：停线/停供事件、供应商份额上下限、最小起订量、策略预设与周桶粒度"
    "（按 NO-L3 商业规则与后续阶段处理）。"
)


def _ir(**overrides) -> NoModelInput:
    params: dict = {
        "periods": (NoPeriod(0, "P1", "2027-01-01", "2027-01-30"),),
        "nodes": (
            NoNode("SUP_01", "SUPPLIER", "source"),
            NoNode("PLT_SZ", "PLANT", "transit"),
            NoNode("CUST_SH", "CUSTOMER", "sink"),
        ),
        "arcs": (NoArc("L1", "SUP_01", "PLT_SZ", (("RM_01", 1.5),), "PER_KG_WITH_MIN"),),
        "skus": ("RM_01", "SKU_A1"),
        "demands": (NoDemand("CUST_SH", "SKU_A1", 0, 100.0),),
        "inventories": (NoInventory("PLT_SZ", "RM_01", 10.0, 0.25),),
        "assumptions": (OUTDATED_LINE,),
        "sku_specs": (NoSkuSpec("SKU_A1", 20.0, 100.0),),
    }
    params.update(overrides)
    return NoModelInput(**params)


def _share_bound() -> NoShareBound:
    return NoShareBound(
        bound_id="SB1",
        scope="DIST_LANE",
        member_id="L1",
        group_site_id="PLT_SZ",
        sku_id="SKU_A1",
        min_share=0.2,
    )


def _moq_rule() -> NoBusinessRule:
    return NoBusinessRule(
        rule_id="R_MOQ",
        rule_type=RULE_TYPE_MOQ,
        site_ids=("SUP_01",),
        sku_ids=("RM_01",),
        min_qty=50.0,
    )


def test_no_capability_registered_keeps_assumptions_and_fingerprint() -> None:
    ir = _ir()
    refreshed = refresh_unmodeled_assumptions(ir)
    assert refreshed is ir
    assert refreshed.assumptions == (OUTDATED_LINE,)
    assert refreshed.fingerprint() == ir.fingerprint()


def test_ir_without_unmodeled_line_is_untouched() -> None:
    ir = _ir(assumptions=("A1",))
    assert refresh_unmodeled_assumptions(ir) is ir


def test_registered_capabilities_are_removed_from_unmodeled_line() -> None:
    ir = _ir(share_bounds=(_share_bound(),), business_rules=(_moq_rule(),))
    refreshed = refresh_unmodeled_assumptions(ir)

    assert refreshed is not ir
    line = refreshed.assumptions[0]
    assert line.startswith(UNMODELED_PREFIX)
    assert "供应商份额上下限" not in line
    assert "最小起订量" not in line
    assert "停线/停供事件" in line
    assert "周桶粒度" in line
    assert "策略预设" in line

    modeled = refreshed.assumptions[1]
    assert modeled.startswith("已建模能力：")
    assert "供应商份额上下限" in modeled
    assert "最小起订量" in modeled

    # 指纹随假设文案变化（assumptions 属指纹载荷），变更说明中如实登记
    assert refreshed.fingerprint() != ir.fingerprint()


def test_all_capabilities_registered_keeps_only_strategy_preset() -> None:
    ir = _ir(
        periods=(NoPeriod(0, "P1", "2027-01-01", "2027-01-07", bucket_type=BUCKET_TYPE_WEEK),),
        outage_windows=(
            NoOutageWindow("EV1", "LANE", "L1", "P1", "P1", capacity_factor=0.5),
        ),
        share_bounds=(_share_bound(),),
        business_rules=(_moq_rule(),),
    )
    refreshed = refresh_unmodeled_assumptions(ir)
    assert refreshed.assumptions[0] == (
        "未建模能力：策略预设（按 NO-L3 商业规则与后续阶段处理）。"
    )
    assert refreshed.assumptions[1].startswith("已建模能力：")
    for name in ("停线/停供事件", "供应商份额上下限", "最小起订量", "周桶粒度"):
        assert name in refreshed.assumptions[1]


def test_share_bounds_business_rule_counts_as_modeled() -> None:
    ir = _ir(
        business_rules=(
            NoBusinessRule(
                rule_id="R_SHARE",
                rule_type=RULE_TYPE_SHARE_BOUNDS,
                site_ids=("PLT_SZ",),
                sku_ids=("SKU_A1",),
                min_share=0.3,
            ),
        )
    )
    refreshed = refresh_unmodeled_assumptions(ir)
    assert "供应商份额上下限" not in refreshed.assumptions[0]
    assert "供应商份额上下限" in refreshed.assumptions[1]


def test_l0_baseline_fingerprint_is_not_broken() -> None:
    """既有 NO-L0 基线指纹守护用例的同构 IR：不得因 3.0-2 发生任何漂移。"""
    model_input = NoModelInput(
        periods=(
            NoPeriod(0, "P1", "2027-01-01", "2027-01-30"),
            NoPeriod(1, "P2", "2027-01-31", "2027-03-01"),
        ),
        nodes=(
            NoNode("SUP_01", "SUPPLIER", "source"),
            NoNode("PLT_SZ", "PLANT", "transit"),
            NoNode("CUST_SH", "CUSTOMER", "sink"),
        ),
        arcs=(NoArc("L1", "SUP_01", "PLT_SZ", (("RM_01", 1.5),), "PER_KG_WITH_MIN"),),
        skus=("RM_01", "SKU_A1"),
        demands=(NoDemand("CUST_SH", "SKU_A1", 0, 100.0, None, ("T1",)),),
        inventories=(NoInventory("PLT_SZ", "RM_01", 10.0, 0.25, None),),
        assumptions=("A1",),
        warnings=(),
        sku_specs=(NoSkuSpec("SKU_A1", 20.0, 100.0),),
        manufacturing_edges=(NoManufacturingEdge("PLT_SZ", "LINE_SZ_1", "SKU_A1", 50.0, 2.0),),
    )
    assert model_input.fingerprint() == BASELINE_FINGERPRINT
    assert refresh_unmodeled_assumptions(model_input) is model_input
    assert model_input.fingerprint() == BASELINE_FINGERPRINT


def test_compiler_l3_rewrites_only_when_capability_registered() -> None:
    """compiler_l3 接线：空 L3 表时假设逐字不变；登记停线事件后该能力移出未建模清单。"""
    import pandas as pd
    from test_no_cutover_compiler_l3 import _bundle, _config, _no_tables

    from engine.no.compiler_l3 import compile_no_l3_model_input

    empty = compile_no_l3_model_input(
        _bundle(),
        _config(),
        no_tables=_no_tables(
            no_outage_windows=pd.DataFrame(), no_business_rules=pd.DataFrame()
        ),
    )
    assert OUTDATED_LINE in empty.assumptions

    with_event = compile_no_l3_model_input(_bundle(), _config(), no_tables=_no_tables())
    assert with_event.outage_windows
    line = next(text for text in with_event.assumptions if text.startswith(UNMODELED_PREFIX))
    assert "停线/停供事件" not in line
    assert any(text.startswith("已建模能力：") for text in with_event.assumptions)
