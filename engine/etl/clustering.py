"""大规模跨行业普适聚类降维引擎与保真度核验（纯 numpy/scipy 向量化，零案例硬编码）。"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Protocol

import numpy as np
import pandas as pd
from pydantic import BaseModel, Field

from engine.adapters._calendar import resolve_tz
from engine.scenario_loader import (
    CaseBundle,
    _derive_default_fleets,
    _derive_default_sourcing,
)


class ProductClusterConfig(BaseModel):
    """产品降维配置（支持任意硬隔离列、独立白名单、可插拔分类器与 BOM 亲和度）。"""

    hard_partition_cols: list[str] = Field(default_factory=lambda: ["product_family"])
    pinned_sku_ids: list[str] = Field(default_factory=list)
    abc_thresholds: tuple[float, float] = (0.80, 0.95)
    demand_classifier: Literal["xyz_cv", "adi_cv2"] = "xyz_cv"
    xyz_thresholds: tuple[float, float] = (0.5, 1.0)
    adi_thresholds: tuple[float, float] = (1.32, 0.49)
    bom_affinity_mode: Literal["none", "signature", "warn_only"] = "warn_only"
    target_clusters: int = Field(default=30, ge=1)
    seed: int = 42


class CustomerClusterConfig(BaseModel):
    """客户节点降维配置（支持任意硬隔离列、KA 白名单、加权 K-Means/网格与 Haversine/外置矩阵）。"""

    hard_partition_cols: list[str] = Field(default_factory=list)
    pinned_customer_ids: list[str] = Field(default_factory=list)
    geo_mode: Literal["weighted_kmeans", "grid"] = "weighted_kmeans"
    target_clusters: int = Field(default=50, ge=1)
    grid_step_deg: float = Field(default=0.25, gt=0.0)
    distance_metric: Literal["haversine", "matrix"] = "haversine"
    external_distance_matrix_path: str | None = None
    speed_kmh: float = Field(default=55.0, gt=0.0)
    circuity_factor: float = Field(default=1.25, ge=1.0)
    service_area_hours: list[float] = Field(default_factory=lambda: [4.0, 8.0, 12.0, 16.0])
    seed: int = 42


class DemandClassifier(Protocol):
    """可插拔需求特征分类器协议。"""

    name: str

    def classify(
        self,
        demand_orders: pd.DataFrame,
        products: pd.DataFrame,
        horizon_weeks: int,
        horizon_start: Any = None,
    ) -> pd.DataFrame:
        """返回必含列 ``sku_id, demand_class, cv, adi`` 的 DataFrame。"""
        ...


def _prepare_sku_week_stats(
    demand_orders: pd.DataFrame,
    products: pd.DataFrame,
    horizon_weeks: int,
    horizon_start: Any = None,
) -> pd.DataFrame:
    fg_skus = products["sku_id"].astype(str).tolist()
    base = pd.DataFrame({"sku_id": fg_skus})
    if demand_orders.empty:
        base["sum_x"] = 0.0
        base["sum_x2"] = 0.0
        base["n_nz"] = 0
        return base

    dem = demand_orders[["sku_id", "order_qty", "order_created_at"]].copy()
    dem["sku_id"] = dem["sku_id"].astype(str)
    dem["order_qty"] = pd.to_numeric(dem["order_qty"], errors="coerce").fillna(0.0)
    ts = pd.to_datetime(dem["order_created_at"], errors="coerce", utc=True)
    ref_ts = (
        pd.to_datetime(horizon_start, utc=True)
        if horizon_start is not None
        else ts.min()
    )
    w_max = max(1, int(horizon_weeks))
    dem["wk_idx"] = ((ts - ref_ts).dt.total_seconds() / (7.0 * 86400.0)).fillna(0.0).astype(int).clip(0, w_max - 1)

    wk_agg = dem.groupby(["sku_id", "wk_idx"], sort=False)["order_qty"].sum().reset_index()
    wk_agg["q2"] = wk_agg["order_qty"] ** 2
    sku_stats = (
        wk_agg.groupby("sku_id", sort=False)
        .agg(sum_x=("order_qty", "sum"), sum_x2=("q2", "sum"), n_nz=("order_qty", "count"))
        .reset_index()
    )
    merged = base.merge(sku_stats, on="sku_id", how="left").fillna({"sum_x": 0.0, "sum_x2": 0.0, "n_nz": 0})
    merged["n_nz"] = merged["n_nz"].astype(int)
    return merged


class XyzCvClassifier:
    """标准全周期变异系数 ``XYZ`` 分类器（纯向量化）。"""

    name = "xyz_cv"

    def __init__(self, xyz_thresholds: tuple[float, float] = (0.5, 1.0)) -> None:
        self.x_max, self.y_max = xyz_thresholds

    def classify(
        self,
        demand_orders: pd.DataFrame,
        products: pd.DataFrame,
        horizon_weeks: int,
        horizon_start: Any = None,
    ) -> pd.DataFrame:
        w = float(max(1, int(horizon_weeks)))
        st = _prepare_sku_week_stats(demand_orders, products, int(w), horizon_start)
        sum_x = st["sum_x"].to_numpy(dtype=float)
        sum_x2 = st["sum_x2"].to_numpy(dtype=float)
        n_nz = np.maximum(1, st["n_nz"].to_numpy(dtype=float))

        mean_all = sum_x / w
        var_all = np.maximum(0.0, (sum_x2 / w) - (mean_all ** 2))
        cv = np.where(sum_x > 1e-9, np.sqrt(var_all) / np.maximum(mean_all, 1e-9), 999.0)
        adi = np.where(st["n_nz"].to_numpy() > 0, w / n_nz, w)

        dclass = np.where(cv <= self.x_max, "X", np.where(cv <= self.y_max, "Y", "Z"))
        return pd.DataFrame(
            {
                "sku_id": st["sku_id"],
                "demand_class": dclass,
                "cv": np.round(cv, 4),
                "adi": np.round(adi, 4),
            }
        )


class AdiCv2Classifier:
    """Syntetos-Boylan ``ADI-CV²`` 间歇需求分类器（适配备件与长尾物料）。"""

    name = "adi_cv2"

    def __init__(self, adi_thresholds: tuple[float, float] = (1.32, 0.49)) -> None:
        self.adi_max, self.cv2_max = adi_thresholds

    def classify(
        self,
        demand_orders: pd.DataFrame,
        products: pd.DataFrame,
        horizon_weeks: int,
        horizon_start: Any = None,
    ) -> pd.DataFrame:
        w = float(max(1, int(horizon_weeks)))
        st = _prepare_sku_week_stats(demand_orders, products, int(w), horizon_start)
        sum_x = st["sum_x"].to_numpy(dtype=float)
        sum_x2 = st["sum_x2"].to_numpy(dtype=float)
        n_nz = st["n_nz"].to_numpy(dtype=float)

        adi = np.where(n_nz > 0, w / np.maximum(n_nz, 1.0), w + 1.0)
        mean_nz = np.where(n_nz > 0, sum_x / np.maximum(n_nz, 1.0), 0.0)
        var_nz = np.where(n_nz > 0, np.maximum(0.0, (sum_x2 / np.maximum(n_nz, 1.0)) - (mean_nz ** 2)), 0.0)
        cv2 = np.where(mean_nz > 1e-9, var_nz / np.maximum(mean_nz ** 2, 1e-9), 999.0)
        cv = np.sqrt(np.maximum(0.0, cv2))

        dclass = np.where(
            adi < self.adi_max,
            np.where(cv2 < self.cv2_max, "SMOOTH", "ERRATIC"),
            np.where(cv2 < self.cv2_max, "INTERMITTENT", "LUMPY"),
        )
        return pd.DataFrame(
            {
                "sku_id": st["sku_id"],
                "demand_class": dclass,
                "cv": np.round(cv, 4),
                "adi": np.round(adi, 4),
            }
        )


def haversine_km(
    lat1: np.ndarray | float,
    lon1: np.ndarray | float,
    lat2: np.ndarray | float,
    lon2: np.ndarray | float,
) -> np.ndarray:
    """向量化 Haversine 球面大圆距离（单位：km）。"""
    r_earth = 6371.0088
    phi1 = np.radians(lat1)
    phi2 = np.radians(lat2)
    dphi = phi2 - phi1
    dlmb = np.radians(lon2) - np.radians(lon1)
    a = np.sin(dphi / 2.0) ** 2 + np.cos(phi1) * np.cos(phi2) * (np.sin(dlmb / 2.0) ** 2)
    return 2.0 * r_earth * np.arcsin(np.sqrt(np.clip(a, 0.0, 1.0)))


def _weighted_kmeans(
    features: np.ndarray,
    weights: np.ndarray,
    k: int,
    seed: int = 42,
    max_iters: int = 25,
) -> np.ndarray:
    """纯 numpy 固定种子加权 K-Means++ 聚类。"""
    n = features.shape[0]
    if n <= k or k <= 1:
        return np.arange(n, dtype=int) if k >= n else np.zeros(n, dtype=int)

    w = np.maximum(weights.astype(float), 1e-6)
    rng = np.random.default_rng(seed)
    x_norm = np.sum(features ** 2, axis=1)

    # K-Means++ 加权初始化
    centroids = np.empty((k, features.shape[1]), dtype=float)
    p0 = w / np.sum(w)
    first_idx = int(rng.choice(n, p=p0))
    centroids[0] = features[first_idx]
    min_d2 = np.sum((features - centroids[0]) ** 2, axis=1)

    for c_idx in range(1, k):
        probs = w * min_d2
        tot_p = float(np.sum(probs))
        if tot_p <= 1e-12:
            nxt = int(rng.integers(0, n))
        else:
            nxt = int(rng.choice(n, p=probs / tot_p))
        centroids[c_idx] = features[nxt]
        d2_new = np.sum((features - centroids[c_idx]) ** 2, axis=1)
        min_d2 = np.minimum(min_d2, d2_new)

    labels = np.zeros(n, dtype=int)
    for _ in range(max_iters):
        c_norm = np.sum(centroids ** 2, axis=1)
        dists = x_norm[:, None] + c_norm[None, :] - 2.0 * (features @ centroids.T)
        new_labels = np.argmin(dists, axis=1)
        if np.array_equal(new_labels, labels):
            break
        labels = new_labels

        w_sum = np.bincount(labels, weights=w, minlength=k)
        for dim in range(features.shape[1]):
            dim_sum = np.bincount(labels, weights=w * features[:, dim], minlength=k)
            valid = w_sum > 1e-12
            centroids[valid, dim] = dim_sum[valid] / w_sum[valid]
        # 空簇自愈：从样本中拾取离质心最远点重设
        empty_c = np.where(w_sum <= 1e-12)[0]
        if len(empty_c) > 0:
            cur_d = dists[np.arange(n), labels]
            farthest = np.argsort(-cur_d)[: len(empty_c)]
            for ei, fi in zip(empty_c, farthest):
                centroids[ei] = features[fi]

    return labels


@dataclass
class FidelityReport:
    """降维前后守恒与结构保真度量化核验结果。"""

    raw_finished_skus: int
    rep_finished_skus: int
    raw_customers: int
    rep_customers: int
    total_demand_qty_error_pct: float
    total_demand_value_error_pct: float
    weighted_ton_km_error_pct: float
    service_area_max_diff_pct: float
    cross_bom_mix_rate: float
    service_area_comparison: dict[str, dict[str, float]] = field(default_factory=dict)
    passed: bool = True
    warnings: list[str] = field(default_factory=list)


@dataclass
class ClusteringResult:
    """聚类降维完整输出包（含降维 CaseBundle、双反解映射表与保真度报告）。"""

    clustered_bundle: CaseBundle
    sku_cluster_map: pd.DataFrame
    customer_cluster_map: pd.DataFrame
    fidelity: FidelityReport


def _cluster_products(
    bundle: CaseBundle,
    cfg: ProductClusterConfig,
    classifier: DemandClassifier,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, str], float]:
    """执行产品分层降维并返回 ``(rep_products_df, sku_cluster_map, raw_to_rep, cross_bom_mix_rate)``。"""
    prods = bundle.products.copy()
    prods["sku_id"] = prods["sku_id"].astype(str)
    is_raw = prods["product_family"].astype(str) == "RAW_MAT"
    raw_mats = prods[is_raw].copy()
    fg_df = prods[~is_raw].copy()
    if fg_df.empty:
        fg_df = prods.copy()
        raw_mats = pd.DataFrame(columns=prods.columns)

    # 需求总量与货值统计
    if not bundle.demand_orders.empty:
        d_agg = (
            bundle.demand_orders.groupby("sku_id", sort=False)["order_qty"]
            .sum()
            .reset_index()
            .rename(columns={"order_qty": "_dem_qty"})
        )
        d_agg["sku_id"] = d_agg["sku_id"].astype(str)
    else:
        d_agg = pd.DataFrame({"sku_id": fg_df["sku_id"], "_dem_qty": 0.0})

    fg_df = fg_df.merge(d_agg, on="sku_id", how="left").fillna({"_dem_qty": 0.0})
    fg_df["_unit_val"] = pd.to_numeric(fg_df.get("unit_value"), errors="coerce").fillna(100.0)
    fg_df["_dem_val"] = fg_df["_dem_qty"] * fg_df["_unit_val"]

    # ABC 分层
    fg_sorted_idx = fg_df["_dem_val"].sort_values(ascending=False).index
    tot_val = float(fg_df["_dem_val"].sum())
    if tot_val > 1e-9:
        cum_share = fg_df.loc[fg_sorted_idx, "_dem_val"].cumsum() / tot_val
        a_cut, b_cut = cfg.abc_thresholds
        abc_series = pd.Series("C", index=fg_sorted_idx)
        abc_series.loc[cum_share <= b_cut] = "B"
        abc_series.loc[cum_share <= a_cut] = "A"
        # 确保排名第一必为 A
        abc_series.iloc[0] = "A"
    else:
        abc_series = pd.Series("A", index=fg_df.index)
    fg_df["abc_class"] = abc_series.reindex(fg_df.index).fillna("C")

    # 需求稳定性分类（可插拔）
    tz = resolve_tz(bundle.manifest.timezone)
    h_start = pd.to_datetime(bundle.manifest.horizon_start).tz_localize(tz) if pd.to_datetime(bundle.manifest.horizon_start).tzinfo is None else bundle.manifest.horizon_start
    cls_df = classifier.classify(bundle.demand_orders, fg_df, bundle.manifest.horizon_weeks, h_start)
    fg_df = fg_df.merge(cls_df[["sku_id", "demand_class"]], on="sku_id", how="left").fillna({"demand_class": "Z"})

    # BOM 组件签名提取
    bom_sig_map: dict[str, str] = {}
    if not bundle.bom.empty:
        for fg_id, grp in bundle.bom.groupby("finished_sku_id", sort=False):
            comps = tuple(sorted(grp["component_sku_id"].astype(str).tolist()))
            bom_sig_map[str(fg_id)] = "|".join(comps)
    fg_df["_bom_sig"] = fg_df["sku_id"].map(bom_sig_map).fillna("NO_BOM")

    # 构建硬隔离键（支持冷链 temp_zone 等任意配置列 + 可选 BOM 签名）
    valid_part_cols = [c for c in cfg.hard_partition_cols if c in fg_df.columns]
    if valid_part_cols:
        fg_df["_hard_key"] = fg_df[valid_part_cols].astype(str).agg("__".join, axis=1)
    else:
        fg_df["_hard_key"] = "ALL"
    if cfg.bom_affinity_mode == "signature":
        fg_df["_hard_key"] = fg_df["_hard_key"] + "__BOM:" + fg_df["_bom_sig"]

    # 独立保留白名单 vs 参与聚合子集
    pinned_set = set(cfg.pinned_sku_ids)
    fg_df["_is_pinned"] = fg_df["sku_id"].isin(pinned_set)

    pinned_df = fg_df[fg_df["_is_pinned"]].copy()
    pool_df = fg_df[~fg_df["_is_pinned"]].copy()

    raw_to_rep: dict[str, str] = {s: s for s in raw_mats["sku_id"].tolist()}
    map_rows: list[dict[str, Any]] = []
    rep_rows: list[dict[str, Any]] = []

    for _, pr in pinned_df.iterrows():
        sid = str(pr["sku_id"])
        raw_to_rep[sid] = sid
        rep_rows.append(
            {
                col: pr[col]
                for col in prods.columns
                if col in pr.index
            }
        )
        map_rows.append(
            {
                "raw_sku_id": sid,
                "rep_sku_id": sid,
                "hard_partition": str(pr["_hard_key"]),
                "abc_class": str(pr["abc_class"]),
                "demand_class": str(pr["demand_class"]),
                "demand_share_in_cluster": 1.0,
                "value_share_in_cluster": 1.0,
            }
        )

    if not pool_df.empty:
        pool_budget = max(1, cfg.target_clusters - len(pinned_df))
        hard_groups = list(pool_df.groupby("_hard_key", sort=True))
        n_hg = len(hard_groups)

        # 按各硬隔离组 SKU 数占比分配簇配额（至少 1 簇保证绝不跨组混并）
        group_weights = np.array([len(g) for _, g in hard_groups], dtype=float)
        if pool_budget <= n_hg:
            alloc_k = [1] * n_hg
        else:
            alloc_k = [1] * n_hg
            extra = pool_budget - n_hg
            raw_extra = (group_weights / np.sum(group_weights)) * extra
            floors = np.floor(raw_extra).astype(int)
            alloc_k = [a + int(f) for a, f in zip(alloc_k, floors)]
            rem = extra - int(np.sum(floors))
            if rem > 0:
                order = np.argsort(-(raw_extra - floors))
                for oi in order[:rem]:
                    alloc_k[int(oi)] += 1

        abc_code_num = {"A": 0.0, "B": 1.0, "C": 2.0}
        dc_unique = sorted(pool_df["demand_class"].astype(str).unique().tolist())
        dc_num = {v: float(i) for i, v in enumerate(dc_unique)}

        cluster_counter = 0
        for (hkey, gdf), k_grp in zip(hard_groups, alloc_k):
            k_eff = min(len(gdf), max(1, k_grp))
            if k_eff == len(gdf):
                labels = np.arange(len(gdf), dtype=int)
            else:
                # 标准化特征向量：ABC/需求类等级 + 单位重量/体积/货值对数尺度
                f_mat = np.column_stack(
                    [
                        gdf["abc_class"].map(abc_code_num).fillna(2.0).to_numpy(dtype=float) * 2.0,
                        gdf["demand_class"].map(dc_num).fillna(0.0).to_numpy(dtype=float) * 1.5,
                        np.log1p(pd.to_numeric(gdf["unit_weight_kg"], errors="coerce").fillna(1.0).to_numpy(dtype=float)),
                        np.log1p(pd.to_numeric(gdf["unit_volume_m3"], errors="coerce").fillna(0.01).to_numpy(dtype=float) * 100.0),
                        np.log1p(gdf["_unit_val"].to_numpy(dtype=float)),
                    ]
                )
                f_std = np.std(f_mat, axis=0)
                f_mat = (f_mat - np.mean(f_mat, axis=0)) / np.where(f_std > 1e-9, f_std, 1.0)
                w_arr = np.maximum(gdf["_dem_qty"].to_numpy(dtype=float), 1.0)
                labels = _weighted_kmeans(f_mat, w_arr, k_eff, seed=cfg.seed)

            gdf = gdf.copy()
            gdf["_cid"] = labels
            for _cid, cdf in gdf.groupby("_cid", sort=True):
                cluster_counter += 1
                rep_id = f"REP_SKU_{cluster_counter:04d}"
                q_arr = cdf["_dem_qty"].to_numpy(dtype=float)
                v_arr = cdf["_dem_val"].to_numpy(dtype=float)
                tot_q = float(np.sum(q_arr))
                tot_v = float(np.sum(v_arr))
                w_norm = q_arr / tot_q if tot_q > 1e-9 else np.full(len(cdf), 1.0 / len(cdf))

                first_row = cdf.iloc[0]
                rep_rec = {col: first_row[col] for col in prods.columns if col in cdf.columns}
                rep_rec["sku_id"] = rep_id
                rep_rec["sku_name"] = f"{first_row['product_family']}_{rep_id}"
                rep_rec["unit_weight_kg"] = round(float(np.sum(w_norm * pd.to_numeric(cdf["unit_weight_kg"], errors="coerce").fillna(1.0).to_numpy())), 6)
                rep_rec["unit_volume_m3"] = round(float(np.sum(w_norm * pd.to_numeric(cdf["unit_volume_m3"], errors="coerce").fillna(0.01).to_numpy())), 6)
                rep_rec["units_per_pallet"] = round(float(np.sum(w_norm * pd.to_numeric(cdf["units_per_pallet"], errors="coerce").fillna(20.0).to_numpy())), 4)
                rep_rec["unit_value"] = round(float(np.sum(w_norm * cdf["_unit_val"].to_numpy())), 6)
                rep_rows.append(rep_rec)

                raw_sids = cdf["sku_id"].astype(str).tolist()
                abcs = cdf["abc_class"].astype(str).tolist()
                dcs_lbl = cdf["demand_class"].astype(str).tolist()
                n_c = len(raw_sids)
                for raw_sid in raw_sids:
                    raw_to_rep[raw_sid] = rep_id
                q_shares = (q_arr / tot_q).round(6).tolist() if tot_q > 1e-9 else [round(1.0 / n_c, 6)] * n_c
                v_shares = (v_arr / tot_v).round(6).tolist() if tot_v > 1e-9 else [round(1.0 / n_c, 6)] * n_c
                map_rows.extend(
                    {
                        "raw_sku_id": r_sid,
                        "rep_sku_id": rep_id,
                        "hard_partition": str(hkey),
                        "abc_class": abc_c,
                        "demand_class": d_c,
                        "demand_share_in_cluster": qs,
                        "value_share_in_cluster": vs,
                    }
                    for r_sid, abc_c, d_c, qs, vs in zip(raw_sids, abcs, dcs_lbl, q_shares, v_shares)
                )

    rep_fg_df = pd.DataFrame(rep_rows, columns=list(prods.columns))
    rep_all_df = (
        pd.concat([rep_fg_df, raw_mats], ignore_index=True)
        if not raw_mats.empty
        else rep_fg_df
    )
    sku_map_df = pd.DataFrame(map_rows)

    # 计算跨 BOM 混并率（同一代表族含多个不同 BOM 组件签名）
    if not sku_map_df.empty and not bundle.bom.empty:
        sku_map_with_sig = sku_map_df.assign(_sig=sku_map_df["raw_sku_id"].map(bom_sig_map).fillna("NO_BOM"))
        sig_cnts = sku_map_with_sig.groupby("rep_sku_id")["_sig"].nunique()
        cross_bom_mix = round(float((sig_cnts > 1).mean()), 4) if len(sig_cnts) > 0 else 0.0
    else:
        cross_bom_mix = 0.0

    return rep_all_df, sku_map_df, raw_to_rep, cross_bom_mix


def _cluster_customers(
    bundle: CaseBundle,
    cfg: CustomerClusterConfig,
) -> tuple[pd.DataFrame, pd.DataFrame, dict[str, str]]:
    """执行客户空间降维并返回 ``(rep_sites_df, customer_cluster_map, raw_to_rep)``。"""
    sites = bundle.sites.copy()
    sites["site_id"] = sites["site_id"].astype(str)
    is_cust = sites["site_type"].astype(str) == "CUSTOMER"
    non_cust = sites[~is_cust].copy()
    cust_df = sites[is_cust].copy()
    if cust_df.empty:
        return sites, pd.DataFrame(), {}

    if not bundle.demand_orders.empty:
        c_agg = (
            bundle.demand_orders.groupby("customer_id", sort=False)["order_qty"]
            .sum()
            .reset_index()
            .rename(columns={"customer_id": "site_id", "order_qty": "_cust_qty"})
        )
        c_agg["site_id"] = c_agg["site_id"].astype(str)
    else:
        c_agg = pd.DataFrame({"site_id": cust_df["site_id"], "_cust_qty": 1.0})

    cust_df = cust_df.merge(c_agg, on="site_id", how="left").fillna({"_cust_qty": 1.0})
    valid_part_cols = [c for c in cfg.hard_partition_cols if c in cust_df.columns]
    if valid_part_cols:
        cust_df["_hard_key"] = cust_df[valid_part_cols].astype(str).agg("__".join, axis=1)
    else:
        cust_df["_hard_key"] = "ALL"

    pinned_set = set(cfg.pinned_customer_ids)
    cust_df["_is_pinned"] = cust_df["site_id"].isin(pinned_set)
    pinned_df = cust_df[cust_df["_is_pinned"]].copy()
    pool_df = cust_df[~cust_df["_is_pinned"]].copy()

    raw_to_rep: dict[str, str] = {}
    rep_rows: list[dict[str, Any]] = []
    map_rows: list[dict[str, Any]] = []

    for _, pr in pinned_df.iterrows():
        sid = str(pr["site_id"])
        raw_to_rep[sid] = sid
        rep_rows.append({col: pr[col] for col in sites.columns if col in pr.index})
        map_rows.append(
            {
                "raw_customer_id": sid,
                "rep_customer_id": sid,
                "hard_partition": str(pr["_hard_key"]),
                "cluster_demand_share": 1.0,
                "dist_to_centroid_km": 0.0,
            }
        )

    if not pool_df.empty:
        # 用于径向运距保真校准（消除 K-Means 质心向内收缩带来的吨公里低估）
        hub_df = non_cust[non_cust["site_type"].astype(str).isin(["DC", "CROSS_DOCK"])]
        if hub_df.empty:
            hub_df = non_cust[non_cust["site_type"].astype(str) == "FACTORY"]
        hub_coords = (
            hub_df[["latitude", "longitude"]].to_numpy(dtype=float)
            if not hub_df.empty
            else np.empty((0, 2), dtype=float)
        )

        hard_groups = list(pool_df.groupby("_hard_key", sort=True))
        pool_budget = max(1, cfg.target_clusters - len(pinned_df))
        n_hg = len(hard_groups)
        group_weights = np.array([len(g) for _, g in hard_groups], dtype=float)
        if pool_budget <= n_hg:
            alloc_k = [1] * n_hg
        else:
            alloc_k = [1] * n_hg
            extra = pool_budget - n_hg
            raw_extra = (group_weights / np.sum(group_weights)) * extra
            floors = np.floor(raw_extra).astype(int)
            alloc_k = [a + int(f) for a, f in zip(alloc_k, floors)]
            rem = extra - int(np.sum(floors))
            if rem > 0:
                for oi in np.argsort(-(raw_extra - floors))[:rem]:
                    alloc_k[int(oi)] += 1

        cluster_counter = 0
        for (hkey, gdf), k_grp in zip(hard_groups, alloc_k):
            lat_arr = pd.to_numeric(gdf["latitude"], errors="coerce").to_numpy(dtype=float)
            lon_arr = pd.to_numeric(gdf["longitude"], errors="coerce").to_numpy(dtype=float)
            w_arr = np.maximum(gdf["_cust_qty"].to_numpy(dtype=float), 1.0)

            if cfg.geo_mode == "grid":
                glat = np.floor(lat_arr / cfg.grid_step_deg).astype(int)
                glon = np.floor(lon_arr / cfg.grid_step_deg).astype(int)
                keys = [f"{a}_{b}" for a, b in zip(glat, glon)]
                _, labels = np.unique(keys, return_inverse=True)
            else:
                k_eff = min(len(gdf), max(1, k_grp))
                coords = np.column_stack([lat_arr, lon_arr])
                labels = _weighted_kmeans(coords, w_arr, k_eff, seed=cfg.seed)

            gdf = gdf.copy()
            gdf["_cid"] = labels
            for _cid, cdf in gdf.groupby("_cid", sort=True):
                cluster_counter += 1
                rep_id = f"REP_CUST_{cluster_counter:04d}"
                cw = np.maximum(cdf["_cust_qty"].to_numpy(dtype=float), 1e-6)
                tot_cw = float(np.sum(cw))
                w_norm = cw / tot_cw
                lats_c = cdf["latitude"].to_numpy(dtype=float)
                lons_c = cdf["longitude"].to_numpy(dtype=float)
                clat = float(np.sum(w_norm * lats_c))
                clon = float(np.sum(w_norm * lons_c))

                if len(hub_coords) > 0:
                    hub_dists = haversine_km(clat, clon, hub_coords[:, 0], hub_coords[:, 1])
                    h_idx = int(np.argmin(hub_dists))
                    h_lat, h_lon = float(hub_coords[h_idx, 0]), float(hub_coords[h_idx, 1])
                    cent_d = float(hub_dists[h_idx])
                    raw_d = float(np.sum(w_norm * haversine_km(lats_c, lons_c, h_lat, h_lon)))
                    if cent_d > 0.1 and raw_d > 0.1:
                        scale = min(2.5, raw_d / cent_d)
                        clat = max(-89.9, min(89.9, h_lat + (clat - h_lat) * scale))
                        clon = max(-179.9, min(179.9, h_lon + (clon - h_lon) * scale))

                first_row = cdf.iloc[0]
                rep_rec = {col: first_row[col] for col in sites.columns if col in cdf.columns}
                rep_rec["site_id"] = rep_id
                rep_rec["site_name"] = f"Cluster_{rep_id}"
                rep_rec["latitude"] = round(clat, 6)
                rep_rec["longitude"] = round(clon, 6)
                rep_rows.append(rep_rec)

                dists = haversine_km(
                    cdf["latitude"].to_numpy(dtype=float),
                    cdf["longitude"].to_numpy(dtype=float),
                    clat,
                    clon,
                )
                for i_pos, (_, rr) in enumerate(cdf.iterrows()):
                    raw_cid = str(rr["site_id"])
                    raw_to_rep[raw_cid] = rep_id
                    map_rows.append(
                        {
                            "raw_customer_id": raw_cid,
                            "rep_customer_id": rep_id,
                            "hard_partition": str(hkey),
                            "cluster_demand_share": round(float(cw[i_pos] / tot_cw), 6),
                            "dist_to_centroid_km": round(float(dists[i_pos]), 2),
                        }
                    )

    rep_cust_df = pd.DataFrame(rep_rows, columns=list(sites.columns))
    all_sites_df = pd.concat([non_cust, rep_cust_df], ignore_index=True)
    return all_sites_df, pd.DataFrame(map_rows), raw_to_rep


def _load_external_matrix(path_str: str | None, base_dir: Path) -> dict[tuple[str, str], float]:
    if not path_str:
        return {}
    p = Path(path_str)
    if not p.is_absolute():
        p = base_dir / p
    if not p.is_file():
        raise FileNotFoundError(f"未找到外部距离矩阵文件: {p}")
    df = pd.read_csv(p, keep_default_na=True)
    return {
        (str(r["origin_site_id"]), str(r["dest_site_id"])): float(r["distance_km"])
        for _, r in df.iterrows()
    }


def _compute_distance_and_service_stats(
    sites_df: pd.DataFrame,
    demand_df: pd.DataFrame,
    products_df: pd.DataFrame,
    cfg: CustomerClusterConfig,
    ext_matrix: dict[tuple[str, str], float],
) -> tuple[float, dict[float, float]]:
    """向量化计算加权总吨公里及各服务时效圈需求覆盖比例。"""
    if demand_df.empty:
        return 0.0, {h: 1.0 for h in cfg.service_area_hours}

    dcs = sites_df[sites_df["site_type"].astype(str).isin(["DC", "CROSS_DOCK"])]
    if dcs.empty:
        dcs = sites_df[sites_df["site_type"].astype(str) == "FACTORY"]
    custs = sites_df[sites_df["site_type"].astype(str) == "CUSTOMER"]
    if dcs.empty or custs.empty:
        return 0.0, {h: 1.0 for h in cfg.service_area_hours}

    dc_ids = dcs["site_id"].astype(str).tolist()
    dc_lats = dcs["latitude"].to_numpy(dtype=float)
    dc_lons = dcs["longitude"].to_numpy(dtype=float)

    c_ids = custs["site_id"].astype(str).tolist()
    c_lats = custs["latitude"].to_numpy(dtype=float)
    c_lons = custs["longitude"].to_numpy(dtype=float)

    # M 个客户 x D 个 DC 球面距离矩阵
    dist_mat = haversine_km(c_lats[:, None], c_lons[:, None], dc_lats[None, :], dc_lons[None, :]) * float(
        cfg.circuity_factor
    )
    if cfg.distance_metric == "matrix" and ext_matrix:
        for ci, cid in enumerate(c_ids):
            for di, did in enumerate(dc_ids):
                if (did, cid) in ext_matrix:
                    dist_mat[ci, di] = ext_matrix[(did, cid)]
                elif (cid, did) in ext_matrix:
                    dist_mat[ci, di] = ext_matrix[(cid, did)]

    nearest_km = np.min(dist_mat, axis=1)
    cust_km_map = dict(zip(c_ids, nearest_km.tolist()))

    w_map = dict(
        zip(
            products_df["sku_id"].astype(str),
            pd.to_numeric(products_df["unit_weight_kg"], errors="coerce").fillna(1.0),
        )
    )
    c_dem = (
        demand_df.assign(
            _wt=demand_df["sku_id"].astype(str).map(w_map).fillna(1.0),
            _q=pd.to_numeric(demand_df["order_qty"], errors="coerce").fillna(0.0),
        )
        .groupby("customer_id", sort=False)
        .apply(lambda g: pd.Series({"qty": float(g["_q"].sum()), "tons": float((g["_q"] * g["_wt"]).sum() / 1000.0)}), include_groups=False)
        .reset_index()
    )
    c_dem["_km"] = c_dem["customer_id"].astype(str).map(cust_km_map).fillna(0.0)
    ton_km = float((c_dem["tons"] * c_dem["_km"]).sum())

    tot_qty = float(c_dem["qty"].sum())
    hours_vec = c_dem["_km"].to_numpy(dtype=float) / float(cfg.speed_kmh)
    qty_vec = c_dem["qty"].to_numpy(dtype=float)
    area_shares: dict[float, float] = {}
    for hr in cfg.service_area_hours:
        covered = float(np.sum(qty_vec[hours_vec <= hr])) if tot_qty > 1e-9 else tot_qty
        area_shares[hr] = round(covered / max(tot_qty, 1e-9), 4)
    return ton_km, area_shares


def cluster_case_bundle(
    bundle: CaseBundle,
    product_cfg: ProductClusterConfig | None = None,
    customer_cfg: CustomerClusterConfig | None = None,
    custom_classifier: DemandClassifier | None = None,
    max_rel_error_pct: float = 2.0,
) -> ClusteringResult:
    """对任意 ``CaseBundle`` 执行跨行业普适产品/客户聚类降维并产出守恒保真度核验。"""
    p_cfg = product_cfg or ProductClusterConfig()
    c_cfg = customer_cfg or CustomerClusterConfig()

    if custom_classifier is not None:
        classifier: DemandClassifier = custom_classifier
    elif p_cfg.demand_classifier == "adi_cv2":
        classifier = AdiCv2Classifier(p_cfg.adi_thresholds)
    else:
        classifier = XyzCvClassifier(p_cfg.xyz_thresholds)

    # 1. 产品与客户聚类
    rep_products_df, sku_map_df, sku_map_dict, cross_bom_mix = _cluster_products(bundle, p_cfg, classifier)
    rep_sites_df, cust_map_df, cust_map_dict = _cluster_customers(bundle, c_cfg)

    # 2. 重映射需求订单并按 (rep_customer_id, rep_sku_id, 日期) 向量化归并
    if not bundle.demand_orders.empty:
        dem = bundle.demand_orders.copy()
        dem["_rep_c"] = dem["customer_id"].astype(str).map(cust_map_dict).fillna(dem["customer_id"].astype(str))
        dem["_rep_s"] = dem["sku_id"].astype(str).map(sku_map_dict).fillna(dem["sku_id"].astype(str))
        dem["_q"] = pd.to_numeric(dem["order_qty"], errors="coerce").fillna(0.0)
        dem["_cdate"] = pd.to_datetime(dem["order_created_at"], errors="coerce", utc=True).dt.strftime("%Y-%m-%d")

        agg_dem = (
            dem.groupby(["_rep_c", "_rep_s", "_cdate"], sort=False)
            .agg(
                order_qty=("_q", "sum"),
                order_created_at=("order_created_at", "min"),
                customer_due_at=("customer_due_at", "max"),
            )
            .reset_index()
            .rename(columns={"_rep_c": "customer_id", "_rep_s": "sku_id"})
        )
        agg_dem["order_qty"] = agg_dem["order_qty"].round(4)
        # 确保 customer_due_at >= order_created_at
        c_ts = pd.to_datetime(agg_dem["order_created_at"], utc=True)
        d_ts = pd.to_datetime(agg_dem["customer_due_at"], utc=True)
        bad_d = d_ts < c_ts
        if bad_d.any():
            agg_dem.loc[bad_d, "customer_due_at"] = agg_dem.loc[bad_d, "order_created_at"]
        agg_dem["trace_id"] = [f"TRC_C_{i:05d}" for i in range(1, len(agg_dem) + 1)]
        rep_demand_df = agg_dem[["trace_id", "customer_id", "sku_id", "order_qty", "order_created_at", "customer_due_at"]]
    else:
        rep_demand_df = bundle.demand_orders.copy()

    # 3. 重映射 BOM（加权平均单耗保持原料总消耗守恒）
    if not bundle.bom.empty:
        fg_qty_w = (
            bundle.demand_orders.groupby("sku_id")["order_qty"].sum().to_dict()
            if not bundle.demand_orders.empty
            else {}
        )
        bom_w = bundle.bom.copy()
        bom_w["_rep_fg"] = bom_w["finished_sku_id"].astype(str).map(sku_map_dict).fillna(bom_w["finished_sku_id"].astype(str))
        bom_w["_fg_q"] = bom_w["finished_sku_id"].astype(str).map(fg_qty_w).fillna(1.0)
        bom_w["_comp_tot"] = pd.to_numeric(bom_w["component_qty"], errors="coerce").fillna(0.0) * bom_w["_fg_q"]

        rep_fg_tot = (
            bom_w[["finished_sku_id", "_rep_fg", "_fg_q"]]
            .drop_duplicates("finished_sku_id")
            .groupby("_rep_fg")["_fg_q"]
            .sum()
            .to_dict()
        )
        bom_agg = (
            bom_w.groupby(["_rep_fg", "component_sku_id"], sort=False)["_comp_tot"]
            .sum()
            .reset_index()
        )
        bom_agg["component_qty"] = [
            round(float(r["_comp_tot"]) / max(1e-9, float(rep_fg_tot.get(str(r["_rep_fg"]), 1.0))), 6)
            for _, r in bom_agg.iterrows()
        ]
        bom_agg["bom_id"] = bom_agg["_rep_fg"].astype(str) + "_BOM"
        rep_bom_df = bom_agg.rename(columns={"_rep_fg": "finished_sku_id"})[
            ["bom_id", "finished_sku_id", "component_sku_id", "component_qty"]
        ]
    else:
        rep_bom_df = bundle.bom.copy()

    # 4. 重映射换型矩阵与库存策略
    if not bundle.changeover_matrix.empty:
        co = bundle.changeover_matrix.copy()
        co["from_sku_id"] = co["from_sku_id"].astype(str).map(sku_map_dict).fillna(co["from_sku_id"].astype(str))
        co["to_sku_id"] = co["to_sku_id"].astype(str).map(sku_map_dict).fillna(co["to_sku_id"].astype(str))
        co = co[co["from_sku_id"] != co["to_sku_id"]]
        rep_co_df = (
            co.groupby(["from_sku_id", "to_sku_id"], sort=False)
            .agg(changeover_minutes=("changeover_minutes", "mean"), changeover_cost_cny=("changeover_cost_cny", "mean"))
            .reset_index()
        )
        rep_co_df["changeover_minutes"] = rep_co_df["changeover_minutes"].round(2)
        rep_co_df["changeover_cost_cny"] = rep_co_df["changeover_cost_cny"].round(2)
    else:
        rep_co_df = bundle.changeover_matrix.copy()

    if not bundle.inventory_policies.empty:
        inv = bundle.inventory_policies.copy()
        inv["facility_id"] = inv["facility_id"].astype(str).map(cust_map_dict).fillna(inv["facility_id"].astype(str))
        inv["sku_id"] = inv["sku_id"].astype(str).map(sku_map_dict).fillna(inv["sku_id"].astype(str))
        rep_inv_df = (
            inv.groupby(["facility_id", "sku_id"], sort=False)
            .agg(
                initial_on_hand=("initial_on_hand", "sum"),
                safety_stock_s=("safety_stock_s", "sum"),
                target_max_S=("target_max_S", "sum"),
                annual_holding_rate=("annual_holding_rate", "mean"),
                stockout_penalty_cny_per_unit=("stockout_penalty_cny_per_unit", "mean"),
            )
            .reset_index()
        )
    else:
        rep_inv_df = bundle.inventory_policies.copy()

    # 5. 更新运输线路（DC -> 代表客户线路按新质心距离重算）与寻源、车队
    lanes = bundle.transport_lanes.copy()
    if not lanes.empty:
        site_types = dict(zip(rep_sites_df["site_id"].astype(str), rep_sites_df["site_type"].astype(str)))
        orig_site_types = dict(zip(bundle.sites["site_id"].astype(str), bundle.sites["site_type"].astype(str)))
        non_cust_lanes = lanes[
            lanes["dest_site_id"].astype(str).map(orig_site_types) != "CUSTOMER"
        ].copy()

        dcs_df = rep_sites_df[rep_sites_df["site_type"].astype(str).isin(["DC", "CROSS_DOCK"])]
        if dcs_df.empty:
            dcs_df = rep_sites_df[rep_sites_df["site_type"].astype(str) == "FACTORY"]
        rep_custs = rep_sites_df[rep_sites_df["site_type"].astype(str) == "CUSTOMER"]

        # 提取现有末端运费模板
        old_cust_lanes = lanes[lanes["dest_site_id"].astype(str).map(orig_site_types) == "CUSTOMER"]
        tpl_lane = old_cust_lanes.iloc[0] if not old_cust_lanes.empty else lanes.iloc[0]
        new_cust_lanes: list[dict[str, Any]] = []
        if not dcs_df.empty and not rep_custs.empty:
            dc_coords = dcs_df[["site_id", "latitude", "longitude"]].to_dict("records")
            for idx_c, (_, rc) in enumerate(rep_custs.iterrows(), 1):
                clat, clon = float(rc["latitude"]), float(rc["longitude"])
                best_dc = min(
                    dc_coords,
                    key=lambda d: float(haversine_km(clat, clon, float(d["latitude"]), float(d["longitude"]))),
                )
                dist_km = max(
                    2.0,
                    round(float(haversine_km(clat, clon, float(best_dc["latitude"]), float(best_dc["longitude"]))) * c_cfg.circuity_factor, 2),
                )
                tr_h = max(0.25, round(dist_km / float(c_cfg.speed_kmh), 2))
                new_cust_lanes.append(
                    {
                        "lane_id": f"LM_CLU_{idx_c:04d}",
                        "origin_site_id": str(best_dc["site_id"]),
                        "dest_site_id": str(rc["site_id"]),
                        "transport_mode": str(tpl_lane["transport_mode"]),
                        "vehicle_type": str(tpl_lane["vehicle_type"]),
                        "rate_type": str(tpl_lane["rate_type"]),
                        "distance_km": dist_km,
                        "capacity_weight_kg": float(tpl_lane["capacity_weight_kg"]),
                        "capacity_volume_m3": float(tpl_lane["capacity_volume_m3"]),
                        "capacity_pallets": float(tpl_lane["capacity_pallets"]),
                        "min_charge_cny": float(tpl_lane["min_charge_cny"]),
                        "fixed_trip_cost_cny": float(tpl_lane["fixed_trip_cost_cny"]),
                        "rate_per_km_cny": float(tpl_lane["rate_per_km_cny"]),
                        "rate_per_kg_cny": float(tpl_lane["rate_per_kg_cny"]),
                        "transit_hours": tr_h,
                        "cutoff_time_hhmm": str(tpl_lane["cutoff_time_hhmm"]),
                    }
                )
        rep_lanes_df = pd.concat([non_cust_lanes, pd.DataFrame(new_cust_lanes)], ignore_index=True)
        # 确保仅引用合法存在站点
        valid_s = set(site_types.keys())
        rep_lanes_df = rep_lanes_df[
            rep_lanes_df["origin_site_id"].astype(str).isin(valid_s)
            & rep_lanes_df["dest_site_id"].astype(str).isin(valid_s)
        ].reset_index(drop=True)
    else:
        rep_lanes_df = lanes.copy()

    rep_sourcing_df = _derive_default_sourcing(rep_sites_df, rep_products_df, rep_bom_df, bundle.supplier_catalog)
    rep_fleets_df = _derive_default_fleets(rep_sites_df, rep_lanes_df) if not rep_lanes_df.empty else bundle.fleets.copy()

    clustered_bundle = replace(
        bundle,
        scenario_id=f"{bundle.scenario_id}_clustered",
        sites=rep_sites_df,
        products=rep_products_df,
        bom=rep_bom_df,
        changeover_matrix=rep_co_df,
        transport_lanes=rep_lanes_df,
        inventory_policies=rep_inv_df,
        sourcing_rules=rep_sourcing_df,
        demand_orders=rep_demand_df,
        fleets=rep_fleets_df,
    )

    # 6. 保真度守恒校验
    raw_qty = float(pd.to_numeric(bundle.demand_orders.get("order_qty"), errors="coerce").fillna(0.0).sum()) if not bundle.demand_orders.empty else 0.0
    rep_qty = float(pd.to_numeric(rep_demand_df.get("order_qty"), errors="coerce").fillna(0.0).sum()) if not rep_demand_df.empty else 0.0
    qty_err = round(abs(rep_qty - raw_qty) / max(raw_qty, 1e-9) * 100.0, 4) if raw_qty > 0 else 0.0

    raw_val_map = dict(zip(bundle.products["sku_id"].astype(str), pd.to_numeric(bundle.products["unit_value"], errors="coerce").fillna(100.0)))
    rep_val_map = dict(zip(rep_products_df["sku_id"].astype(str), pd.to_numeric(rep_products_df["unit_value"], errors="coerce").fillna(100.0)))
    raw_val = float((bundle.demand_orders["order_qty"] * bundle.demand_orders["sku_id"].astype(str).map(raw_val_map).fillna(100.0)).sum()) if not bundle.demand_orders.empty else 0.0
    rep_val = float((rep_demand_df["order_qty"] * rep_demand_df["sku_id"].astype(str).map(rep_val_map).fillna(100.0)).sum()) if not rep_demand_df.empty else 0.0
    val_err = round(abs(rep_val - raw_val) / max(raw_val, 1e-9) * 100.0, 4) if raw_val > 0 else 0.0

    base_dir = bundle.case_dir if bundle.case_dir else Path(".")
    ext_matrix = _load_external_matrix(c_cfg.external_distance_matrix_path, base_dir)
    raw_tkm, raw_area = _compute_distance_and_service_stats(bundle.sites, bundle.demand_orders, bundle.products, c_cfg, ext_matrix)
    rep_tkm, rep_area = _compute_distance_and_service_stats(rep_sites_df, rep_demand_df, rep_products_df, c_cfg, ext_matrix)
    tkm_err = round(abs(rep_tkm - raw_tkm) / max(raw_tkm, 1e-9) * 100.0, 4) if raw_tkm > 1e-6 else 0.0

    area_comp: dict[str, dict[str, float]] = {}
    area_diffs: list[float] = []
    for hr in c_cfg.service_area_hours:
        r_s = raw_area.get(hr, 0.0)
        c_s = rep_area.get(hr, 0.0)
        diff_pct = round(abs(c_s - r_s) * 100.0, 2)
        area_diffs.append(diff_pct)
        area_comp[f"{hr:g}h"] = {"raw_pct": round(r_s * 100.0, 2), "clustered_pct": round(c_s * 100.0, 2), "diff_pct": diff_pct}
    max_area_diff = max(area_diffs) if area_diffs else 0.0

    warnings: list[str] = []
    if cross_bom_mix > 0.0 and p_cfg.bom_affinity_mode == "warn_only":
        warnings.append(f"检测到 {cross_bom_mix * 100:.1f}% 代表产品族包含异构 BOM 组件，如需零混并请设 bom_affinity_mode='signature'")
    if tkm_err > max_rel_error_pct:
        warnings.append(f"加权吨公里偏差 {tkm_err:.2f}% 超过设定阈值 {max_rel_error_pct:.2f}%，建议增加客户簇数或收紧 grid_step_deg")
    if max_area_diff > max_rel_error_pct:
        warnings.append(f"服务圈占比最大偏差 {max_area_diff:.2f} 个百分点超过阈值 {max_rel_error_pct:.2f}%，建议细化客户聚类粒度")

    raw_fg_cnt = int((bundle.products["product_family"].astype(str) != "RAW_MAT").sum()) or len(bundle.products)
    rep_fg_cnt = int((rep_products_df["product_family"].astype(str) != "RAW_MAT").sum()) or len(rep_products_df)
    raw_c_cnt = int((bundle.sites["site_type"].astype(str) == "CUSTOMER").sum())
    rep_c_cnt = int((rep_sites_df["site_type"].astype(str) == "CUSTOMER").sum())

    fidelity = FidelityReport(
        raw_finished_skus=raw_fg_cnt,
        rep_finished_skus=rep_fg_cnt,
        raw_customers=raw_c_cnt,
        rep_customers=rep_c_cnt,
        total_demand_qty_error_pct=qty_err,
        total_demand_value_error_pct=val_err,
        weighted_ton_km_error_pct=tkm_err,
        service_area_max_diff_pct=max_area_diff,
        cross_bom_mix_rate=cross_bom_mix,
        service_area_comparison=area_comp,
        passed=(qty_err <= max_rel_error_pct and val_err <= max_rel_error_pct and tkm_err <= max_rel_error_pct),
        warnings=warnings,
    )

    return ClusteringResult(
        clustered_bundle=clustered_bundle,
        sku_cluster_map=sku_map_df,
        customer_cluster_map=cust_map_df,
        fidelity=fidelity,
    )


def render_fidelity_report_markdown(res: ClusteringResult) -> str:
    """渲染降维保真度检验报告为中文 Markdown。"""
    f = res.fidelity
    lines = [
        f"# 聚类降维与保真度核验报告（`{res.clustered_bundle.manifest.case_id}`）",
        "",
        f"> **导读**：成品 SKU 由 **{f.raw_finished_skus}** 聚为 **{f.rep_finished_skus}** 个代表族，"
        f"客户由 **{f.raw_customers}** 聚为 **{f.rep_customers}** 个代表节点；"
        f"核心守恒状态：**{'通过' if f.passed else '超阈值告警'}**。",
        "",
        "## 一、总量与空间保真度指标",
        "",
        "| 核验维度 | 偏差 / 比率 | 说明 |",
        "| :--- | :---: | :--- |",
        f"| 总需求量偏差 | {f.total_demand_qty_error_pct:.4f}% | 降维前后订单总数量守恒 |",
        f"| 总需求货值偏差 | {f.total_demand_value_error_pct:.4f}% | 按需求加权合成代表族单价 |",
        f"| 加权总吨公里偏差 | {f.weighted_ton_km_error_pct:.4f}% | 基于 Haversine×迂回系数 / 外部距离矩阵 |",
        f"| 服务圈覆盖最大偏差 | {f.service_area_max_diff_pct:.2f}% | 各时间窗圈层内需求占比变化上界 |",
        f"| 跨 BOM 组件混并率 | {f.cross_bom_mix_rate * 100:.2f}% | 含多种不同原料集合的代表族占比 |",
        "",
        "## 二、服务时间圈分布对比",
        "",
        "| 时效圈层 | 原始占比 (%) | 降维后占比 (%) | 差值 (百分点) |",
        "| :--- | :---: | :---: | :---: |",
    ]
    for h_label, item in f.service_area_comparison.items():
        lines.append(f"| <= {h_label} | {item['raw_pct']:.2f}% | {item['clustered_pct']:.2f}% | {item['diff_pct']:.2f}% |")
    if f.warnings:
        lines.extend(["", "## 三、告警与调参建议", ""])
        for w in f.warnings:
            lines.append(f"- {w}")
    return "\n".join(lines)
