"""ERP/WMS/TMS 只读连接器（阶段 S4：SQL 只读视图抽取 + 落地文件目录读取）。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd
from pydantic import BaseModel, Field
from sqlalchemy import create_engine, text

from engine.sop.contracts import (
    InTransitShipmentRecord,
    InventorySnapshotRecord,
    OperationalSnapshot,
    RollingDemandOrderRecord,
    WipOrderRecord,
)


class ErpTableMapping(BaseModel):
    """通用 ERP/WMS/TMS 表名与字段别名映射（适配异构企业账套）。"""

    inventory_table: str = "erp_inventory"
    in_transit_table: str = "erp_in_transit"
    firm_wo_table: str = "erp_firm_work_orders"
    open_orders_table: str = "erp_open_sales_orders"
    monthly_actuals_table: str = "erp_monthly_actuals"
    column_aliases: dict[str, str] = Field(default_factory=dict)


@dataclass
class ErpSyncBundle:
    """从外部 ERP 只读抽取的标准化中间数据包（未篡改历史底表）。"""

    snapshot: OperationalSnapshot | None
    raw_inventory: list[dict[str, Any]] = field(default_factory=list)
    raw_in_transit: list[dict[str, Any]] = field(default_factory=list)
    firm_work_orders: list[dict[str, Any]] = field(default_factory=list)
    monthly_actuals_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    locked_demand_df: pd.DataFrame = field(default_factory=pd.DataFrame)
    source_desc: str = ""
    synced_at: str = ""
    parse_errors: list[str] = field(default_factory=list)


def _normalize_df(df: pd.DataFrame, aliases: dict[str, str]) -> pd.DataFrame:
    if df.empty:
        return df
    out = df.copy()
    if aliases:
        rename_map = {k: v for k, v in aliases.items() if k in out.columns and v not in out.columns}
        if rename_map:
            out = out.rename(columns=rename_map)
    return out


def _records_to_sync_bundle(
    snapshot_id: str,
    as_of: str,
    inv_df: pd.DataFrame,
    tr_df: pd.DataFrame,
    wo_df: pd.DataFrame,
    ord_df: pd.DataFrame,
    act_df: pd.DataFrame,
    source_desc: str,
) -> ErpSyncBundle:
    parse_errors: list[str] = []
    raw_inv = inv_df.to_dict("records") if not inv_df.empty else []
    raw_tr = tr_df.to_dict("records") if not tr_df.empty else []

    firm_wos: list[dict[str, Any]] = []
    wip_models: list[WipOrderRecord] = []
    if not wo_df.empty:
        for _, r in wo_df.iterrows():
            rd = dict(r)
            firm_wos.append(
                {
                    "wo_id": str(rd.get("wo_id") or f"WO_{len(firm_wos) + 1}"),
                    "line_id": str(rd.get("line_id") or ""),
                    "factory_id": str(rd.get("factory_id") or ""),
                    "sku_id": str(rd.get("sku_id") or ""),
                    "period_id": str(rd.get("period_id") or "M01"),
                    "firm_qty": rd.get("firm_qty", rd.get("remaining_qty", 0.0)),
                    "hard_lock": bool(rd.get("hard_lock", True)),
                }
            )
            if rd.get("factory_id") and rd.get("expected_finish_at"):
                try:
                    wip_models.append(
                        WipOrderRecord(
                            wo_id=str(rd.get("wo_id") or f"WO_{len(firm_wos)}"),
                            factory_id=str(rd["factory_id"]),
                            sku_id=str(rd["sku_id"]),
                            remaining_qty=float(rd.get("remaining_qty", rd.get("firm_qty", 0.0))),
                            completed_qty=float(rd.get("completed_qty", 0.0) or 0.0),
                            expected_finish_at=pd.to_datetime(rd["expected_finish_at"]).to_pydatetime(),
                            line_id=str(rd["line_id"]) if rd.get("line_id") else None,
                        )
                    )
                except Exception as exc:
                    parse_errors.append(f"WIP 行解析跳过: {exc}")

    inv_models: list[InventorySnapshotRecord] = []
    for row in raw_inv:
        try:
            inv_models.append(
                InventorySnapshotRecord(
                    site_id=str(row.get("site_id", "")),
                    sku_id=str(row.get("sku_id", "")),
                    on_hand_qty=float(row.get("on_hand_qty", 0.0)),
                    reserved_qty=float(row.get("reserved_qty", 0.0) or 0.0),
                )
            )
        except Exception as exc:
            parse_errors.append(f"库存行未通过基础 Schema（留待熔断器拦截）: {exc}")

    tr_models: list[InTransitShipmentRecord] = []
    for row in raw_tr:
        try:
            tr_models.append(
                InTransitShipmentRecord(
                    shipment_id=str(row.get("shipment_id", "")),
                    origin_site_id=str(row.get("origin_site_id", "")),
                    dest_site_id=str(row.get("dest_site_id", "")),
                    sku_id=str(row.get("sku_id", "")),
                    qty=float(row.get("qty", 0.0)),
                    eta_at=pd.to_datetime(row.get("eta_at")).to_pydatetime(),
                )
            )
        except Exception as exc:
            parse_errors.append(f"在途行未通过基础 Schema（留待熔断器拦截）: {exc}")

    roll_models: list[RollingDemandOrderRecord] = []
    if not ord_df.empty and {"trace_id", "customer_id", "sku_id", "order_qty", "order_created_at", "customer_due_at"}.issubset(
        set(ord_df.columns)
    ):
        for _, r in ord_df.iterrows():
            try:
                roll_models.append(
                    RollingDemandOrderRecord(
                        trace_id=str(r["trace_id"]),
                        customer_id=str(r["customer_id"]),
                        sku_id=str(r["sku_id"]),
                        order_qty=float(r["order_qty"]),
                        order_created_at=pd.to_datetime(r["order_created_at"]).to_pydatetime(),
                        customer_due_at=pd.to_datetime(r["customer_due_at"]).to_pydatetime(),
                        is_locked=bool(r.get("is_locked", True)),
                    )
                )
            except Exception as exc:
                parse_errors.append(f"订单行解析跳过: {exc}")

    # 若原始表含无效数值，仍返回 snapshot_dict（通过 raw_inventory 喂给熔断器拦截），不直接崩溃
    snap: OperationalSnapshot | None = None
    if not parse_errors or (len(inv_models) == len(raw_inv) and len(tr_models) == len(raw_tr)):
        snap = OperationalSnapshot(
            snapshot_id=snapshot_id,
            as_of=pd.to_datetime(as_of).to_pydatetime(),
            inventory=inv_models,
            in_transit=tr_models,
            wip_orders=wip_models,
            rolling_orders=roll_models,
            notes=f"ERP 只读同步自 {source_desc}",
        )

    return ErpSyncBundle(
        snapshot=snap,
        raw_inventory=raw_inv,
        raw_in_transit=raw_tr,
        firm_work_orders=firm_wos,
        monthly_actuals_df=act_df,
        locked_demand_df=ord_df,
        source_desc=source_desc,
        synced_at=datetime.now(tz=timezone.utc).isoformat(),
        parse_errors=parse_errors,
    )


class ErpReadOnlyConnector(ABC):
    """ERP/WMS/TMS 只读抽数连接器抽象契约。"""

    @abstractmethod
    def pull_sync_bundle(self, snapshot_id: str = "ERP_SYNC", as_of: str | None = None) -> ErpSyncBundle:
        """只读拉取当前时点库存、在途、锁定工单、在手订单与实绩表。"""


def _assert_readonly_select(sql: str) -> None:
    cleaned = sql.strip().lstrip("(").upper()
    if not (cleaned.startswith("SELECT ") or cleaned.startswith("WITH ")):
        raise ValueError(f"安全红线拦截：只读 ERP 连接器仅允许 SELECT/WITH 查询，收到：{sql[:60]}")
    for forbidden in ("INSERT ", "UPDATE ", "DELETE ", "DROP ", "ALTER ", "TRUNCATE ", "CREATE "):
        if forbidden in cleaned:
            raise ValueError(f"安全红线拦截：查询中不得包含写操作关键字 {forbidden.strip()}")


class SqlErpReadOnlyConnector(ErpReadOnlyConnector):
    """基于 SQLAlchemy 只读查询的 ERP/数据库视图连接器（支持 SQLite / PostgreSQL / MSSQL）。"""

    def __init__(
        self,
        db_url: str,
        table_queries: dict[str, str] | None = None,
        mapping: ErpTableMapping | None = None,
    ) -> None:
        self.db_url = db_url
        self.table_queries = table_queries or {}
        self.mapping = mapping or ErpTableMapping()

    def _read_table_or_query(self, conn: Any, key: str, default_table: str) -> pd.DataFrame:
        if key in self.table_queries:
            q = self.table_queries[key]
            _assert_readonly_select(q)
            df = pd.read_sql_query(text(q), conn)
            return _normalize_df(df, self.mapping.column_aliases)

        tbl_exists = pd.read_sql_query(
            text("SELECT name FROM sqlite_master WHERE type IN ('table','view') AND name=:n"),
            conn,
            params={"n": default_table},
        ) if self.db_url.startswith("sqlite") else None
        if tbl_exists is not None and tbl_exists.empty:
            return pd.DataFrame()
        try:
            df = pd.read_sql_table(default_table, conn)
        except Exception:
            try:
                safe_tbl = "".join(ch for ch in default_table if ch.isalnum() or ch == "_")
                df = pd.read_sql_query(text(f"SELECT * FROM {safe_tbl}"), conn)
            except Exception:
                return pd.DataFrame()
        return _normalize_df(df, self.mapping.column_aliases)

    def pull_sync_bundle(self, snapshot_id: str = "ERP_SQL_SYNC", as_of: str | None = None) -> ErpSyncBundle:
        as_of_str = as_of or datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        engine = create_engine(self.db_url)
        try:
            with engine.connect() as conn:
                inv_df = self._read_table_or_query(conn, "inventory", self.mapping.inventory_table)
                tr_df = self._read_table_or_query(conn, "in_transit", self.mapping.in_transit_table)
                wo_df = self._read_table_or_query(conn, "firm_work_orders", self.mapping.firm_wo_table)
                ord_df = self._read_table_or_query(conn, "open_sales_orders", self.mapping.open_orders_table)
                act_df = self._read_table_or_query(conn, "monthly_actuals", self.mapping.monthly_actuals_table)
        finally:
            engine.dispose()

        return _records_to_sync_bundle(
            snapshot_id=snapshot_id,
            as_of=as_of_str,
            inv_df=inv_df,
            tr_df=tr_df,
            wo_df=wo_df,
            ord_df=ord_df,
            act_df=act_df,
            source_desc=f"SQL({self.db_url.split('///')[-1]})",
        )


class FileErpDropConnector(ErpReadOnlyConnector):
    """基于 ERP 定时落地文件目录（CSV/XLSX）的只读连接器。"""

    def __init__(self, drop_dir: Path, mapping: ErpTableMapping | None = None) -> None:
        self.drop_dir = Path(drop_dir)
        self.mapping = mapping or ErpTableMapping()

    def _read_file(self, stem: str) -> pd.DataFrame:
        for ext, reader in ((".csv", pd.read_csv), (".xlsx", pd.read_excel)):
            fp = self.drop_dir / f"{stem}{ext}"
            if fp.is_file():
                df = reader(fp)
                return _normalize_df(df, self.mapping.column_aliases)
        return pd.DataFrame()

    def pull_sync_bundle(self, snapshot_id: str = "ERP_FILE_SYNC", as_of: str | None = None) -> ErpSyncBundle:
        if not self.drop_dir.is_dir():
            raise FileNotFoundError(f"ERP 落地目录不存在: {self.drop_dir}")
        as_of_str = as_of or datetime.now(tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
        inv_df = self._read_file(self.mapping.inventory_table)
        tr_df = self._read_file(self.mapping.in_transit_table)
        wo_df = self._read_file(self.mapping.firm_wo_table)
        ord_df = self._read_file(self.mapping.open_orders_table)
        act_df = self._read_file(self.mapping.monthly_actuals_table)
        return _records_to_sync_bundle(
            snapshot_id=snapshot_id,
            as_of=as_of_str,
            inv_df=inv_df,
            tr_df=tr_df,
            wo_df=wo_df,
            ord_df=ord_df,
            act_df=act_df,
            source_desc=f"DIR({self.drop_dir})",
        )


def sync_bundle_to_gate_snapshot_dict(sync_bundle: ErpSyncBundle) -> dict[str, Any]:
    """将 ``ErpSyncBundle`` 转为供熔断器逐行检查的字典结构（保留潜在脏行不被 Pydantic 提前屏蔽）。"""
    return {
        "snapshot_id": sync_bundle.snapshot.snapshot_id if sync_bundle.snapshot else "ERP_RAW_SNAPSHOT",
        "inventory": sync_bundle.raw_inventory,
        "in_transit": sync_bundle.raw_in_transit,
    }
