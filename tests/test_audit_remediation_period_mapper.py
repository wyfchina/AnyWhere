"""第三方独立审计修复 v1 单测：P1-4 ALX 主计划引擎对账脚本的期间映射。

脚本本体：``docs/evidence/phase2/no-l3/verify_no_l3_engine_master_planning.py``。

覆盖口径（全部为**新增**用例）：

* 统一基于**唯一期间 ID** 建立映射，同时兼容 ``P1..P12`` 与 ``Month 01..Month 12`` 标签；
* 缺期 / 重复 / 未知标签一律 fail-closed（绝不静默丢行或按 0 顶替）。

脚本的真实数据实跑（退出码 0、12 期逐期对账全通过）见
``docs/evidence/phase4/audit-remediation-v1/verify-no-l3-master-planning-AFTER.log``。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

from engine.no.ir import NoPeriod

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "docs"
    / "evidence"
    / "phase2"
    / "no-l3"
    / "verify_no_l3_engine_master_planning.py"
)


def _load_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("verify_no_l3_engine_master_planning", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _periods(labels: list[str]) -> tuple[NoPeriod, ...]:
    return tuple(
        NoPeriod(
            index=index,
            label=label,
            start_date=f"2027-{index + 1:02d}-01",
            end_date=f"2027-{index + 1:02d}-28",
        )
        for index, label in enumerate(labels)
    )


@pytest.fixture(scope="module")
def script() -> ModuleType:
    return _load_script()


def test_p14_resolves_both_p_and_month_labels(script: ModuleType) -> None:
    mapper = script.PeriodMapper(_periods([f"Month {i:02d}" for i in range(1, 13)]))

    assert mapper.ids == tuple(range(12))
    assert mapper.resolve("Month 01", where="t") == 0
    assert mapper.resolve("Month 12", where="t") == 11
    assert mapper.resolve("P1", where="t") == 0
    assert mapper.resolve("P12", where="t") == 11
    assert mapper.resolve("P01", where="t") == 0
    assert mapper.resolve("month 03", where="t") == 2  # 大小写不敏感
    assert mapper.label(0) == "Month 01"


def test_p14_unknown_label_fails_closed(script: ModuleType) -> None:
    mapper = script.PeriodMapper(_periods(["P1", "P2", "P3"]))

    with pytest.raises(ValueError, match="无法识别的期间标签"):
        mapper.resolve("Month 13", where="flows")
    with pytest.raises(ValueError, match="无法识别的期间标签"):
        mapper.resolve("", where="flows")


def test_p14_duplicate_period_id_fails_closed(script: ModuleType) -> None:
    periods = (
        NoPeriod(index=0, label="Month 01", start_date="2027-01-01", end_date="2027-01-31"),
        NoPeriod(index=0, label="Month 01 副本", start_date="2027-01-01", end_date="2027-01-31"),
    )

    with pytest.raises(ValueError, match="期间映射存在重复 / 冲突"):
        script.PeriodMapper(periods)


def test_p14_conflicting_alias_fails_closed(script: ModuleType) -> None:
    """同一别名指向不同期间 → 构造期 fail-closed（绝不按顺序覆盖）。"""
    periods = (
        NoPeriod(index=0, label="P2", start_date="2027-01-01", end_date="2027-01-31"),
        NoPeriod(index=1, label="P1", start_date="2027-02-01", end_date="2027-02-28"),
    )

    with pytest.raises(ValueError, match="期间映射存在重复 / 冲突"):
        script.PeriodMapper(periods)


def test_p14_missing_period_fails_closed(script: ModuleType) -> None:
    mapper = script.PeriodMapper(_periods(["Month 01", "Month 02", "Month 03"]))

    mapper.require_all_periods({0, 1, 2}, where="flows")  # 全期齐备 → 不报错
    with pytest.raises(ValueError, match="期间缺失"):
        mapper.require_all_periods({0, 1}, where="flows")


def test_p14_duplicate_keys_fail_closed(script: ModuleType) -> None:
    script.PeriodMapper.reject_duplicates([(0, "A", "B"), (1, "A", "B")], where="flows")

    with pytest.raises(ValueError, match="期间键重复"):
        script.PeriodMapper.reject_duplicates([(0, "A", "B"), (0, "A", "B")], where="flows")
