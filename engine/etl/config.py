"""声明式企业级脏数据 ETL 配置模型与扩展钩子协议（对齐 Phase 3 v0.2 Spec）。"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import pandas as pd
import yaml
from pydantic import BaseModel, Field

from engine.scenario_loader import CaseManifest


class SourceSpec(BaseModel):
    """数据源读取配置（支持单文件与 glob 多文件分片合并）。"""

    source_id: str = Field(min_length=1)
    target_table: str | None = None
    path: str = Field(min_length=1)
    format: Literal["csv", "xlsx", "sqlite"] = "csv"
    sheet_name: str | int = 0
    sql_table: str | None = None
    encoding: str = "utf-8"


class JoinSpec(BaseModel):
    """声明式多表装配规则（支持订单头/行表、主副表关联）。"""

    target_table: str = Field(min_length=1)
    left_source_id: str = Field(min_length=1)
    right_source_id: str = Field(min_length=1)
    left_on: list[str] = Field(min_length=1)
    right_on: list[str] = Field(min_length=1)
    how: Literal["inner", "left"] = "left"
    suffixes: tuple[str, str] = ("", "_r")


class UnitConversionSpec(BaseModel):
    """两级单位换算规则：优先匹配 ``(sku_id, raw_unit)``，未命中回退全局字典。"""

    sku_col: str | None = "sku_id"
    unit_col: str | None = None
    qty_cols: list[str] = Field(default_factory=lambda: ["order_qty"])
    target_unit: Literal["pcs", "kg", "m3", "pallet"] = "pcs"
    sku_unit_factors: dict[str, dict[str, float]] = Field(default_factory=dict)
    global_unit_factors: dict[str, float] = Field(default_factory=lambda: {"pcs": 1.0})
    unknown_unit_action: Literal["quarantine", "flag"] = "quarantine"


class CurrencyRateSpec(BaseModel):
    """多币种统一折算规则。"""

    target_currency: str = "CNY"
    currency_col: str | None = None
    amount_cols: list[str] = Field(default_factory=list)
    rates_to_target: dict[str, float] = Field(
        default_factory=lambda: {"CNY": 1.0, "RMB": 1.0, "USD": 7.2, "EUR": 7.8}
    )


class CleaningPolicySpec(BaseModel):
    """脏数据检测、修复与隔离策略（零静默丢失，极值默认仅标记）。"""

    orphan_action: Literal["quarantine", "flag"] = "quarantine"
    geo_missing_action: Literal["lookup_then_quarantine", "lookup_then_flag"] = (
        "lookup_then_quarantine"
    )
    negative_stock_action: Literal["clamp_zero", "quarantine", "flag"] = "clamp_zero"
    non_positive_qty_action: Literal["quarantine", "flag"] = "quarantine"
    due_before_create_action: Literal["clamp_due", "quarantine", "flag"] = "clamp_due"
    default_lead_time_hours: float = Field(default=48.0, gt=0.0)
    outlier_method: Literal["none", "modified_zscore", "iqr"] = "modified_zscore"
    outlier_threshold: float = Field(default=4.5, gt=0.0)
    outlier_group_cols: list[str] = Field(default_factory=lambda: ["sku_id"])
    outlier_exempt_waves: list[str] = Field(default_factory=list)
    outlier_action: Literal["flag", "cap", "quarantine"] = "flag"


class EtlMappingConfig(BaseModel):
    """声明式 ETL 顶层配置。"""

    case_manifest: CaseManifest
    sources: list[SourceSpec] = Field(min_length=1)
    joins: list[JoinSpec] = Field(default_factory=list)
    column_mappings: dict[str, dict[str, str]] = Field(default_factory=dict)
    defaults: dict[str, dict[str, Any]] = Field(default_factory=dict)
    unit_conversions: dict[str, UnitConversionSpec] = Field(default_factory=dict)
    currency_conversions: dict[str, CurrencyRateSpec] = Field(default_factory=dict)
    geo_lookup_path: str | None = None
    cleaning: CleaningPolicySpec = Field(default_factory=CleaningPolicySpec)
    base_dir: str | None = None


TransformHook = Callable[[dict[str, pd.DataFrame], EtlMappingConfig], dict[str, pd.DataFrame]]


def load_etl_config(config_path: Path) -> EtlMappingConfig:
    """加载 YAML 声明式 ETL 配置文件，并自动锚定相对路径基准目录。"""
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    cfg = EtlMappingConfig.model_validate(raw)
    if cfg.base_dir is None:
        cfg = cfg.model_copy(update={"base_dir": str(config_path.resolve().parent)})
    return cfg
