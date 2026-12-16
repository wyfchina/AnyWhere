"""大规模 SKU 与客户聚类降维 CLI（导出降维案例包、反解映射表与保真度报告）。"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path

import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.etl.clustering import (  # noqa: E402
    CustomerClusterConfig,
    ProductClusterConfig,
    cluster_case_bundle,
    render_fidelity_report_markdown,
)
from engine.etl.pipeline import _write_clean_case_dir  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402
from engine.storage import sync_case_to_db  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="对大规模案例包执行跨行业普适产品/客户聚类降维并验证保真度")
    parser.add_argument("--case", type=Path, required=True, help="输入案例目录")
    parser.add_argument("--scenario", type=str, default="baseline", help="加载场景（默认 baseline）")
    parser.add_argument("--product-cfg", type=Path, default=None, help="可选：产品聚类配置 YAML")
    parser.add_argument("--customer-cfg", type=Path, default=None, help="可选：客户聚类配置 YAML")
    parser.add_argument("--target-skus", type=int, default=30, help="目标代表产品族数")
    parser.add_argument("--target-customers", type=int, default=50, help="目标代表客户数")
    parser.add_argument("--geo-mode", choices=["weighted_kmeans", "grid"], default="weighted_kmeans", help="空间聚类算法")
    parser.add_argument("--demand-classifier", choices=["xyz_cv", "adi_cv2"], default="xyz_cv", help="需求稳定性分类器")
    parser.add_argument("--bom-affinity", choices=["none", "signature", "warn_only"], default="warn_only", help="BOM 亲和度模式")
    parser.add_argument("--out-case", type=Path, default=None, help="可选：输出降维后的案例包目录")
    parser.add_argument("--report-dir", type=Path, default=Path("output/clustering_report"), help="反解映射与保真度报告输出目录")
    parser.add_argument("--project-db", type=Path, default=None, help="可选：将降维案例同步至规范工程库（需搭配 --out-case）")
    args = parser.parse_args()

    bundle = load_case_scenario(args.case, args.scenario)
    if args.product_cfg is not None:
        p_cfg = ProductClusterConfig.model_validate(yaml.safe_load(args.product_cfg.read_text(encoding="utf-8")) or {})
    else:
        p_cfg = ProductClusterConfig(
            target_clusters=args.target_skus,
            demand_classifier=args.demand_classifier,
            bom_affinity_mode=args.bom_affinity,
        )

    if args.customer_cfg is not None:
        c_cfg = CustomerClusterConfig.model_validate(yaml.safe_load(args.customer_cfg.read_text(encoding="utf-8")) or {})
    else:
        c_cfg = CustomerClusterConfig(
            target_clusters=args.target_customers,
            geo_mode=args.geo_mode,
        )

    res = cluster_case_bundle(bundle, product_cfg=p_cfg, customer_cfg=c_cfg)

    args.report_dir.mkdir(parents=True, exist_ok=True)
    res.sku_cluster_map.to_csv(args.report_dir / "sku_cluster_map.csv", index=False, encoding="utf-8-sig")
    res.customer_cluster_map.to_csv(args.report_dir / "customer_cluster_map.csv", index=False, encoding="utf-8-sig")
    (args.report_dir / "fidelity_report.md").write_text(render_fidelity_report_markdown(res), encoding="utf-8")
    (args.report_dir / "fidelity_report.json").write_text(
        json.dumps(dataclasses.asdict(res.fidelity), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if args.out_case is not None:
        _write_clean_case_dir(res.clustered_bundle, args.out_case, args.scenario)
        if args.project_db is not None:
            sync_case_to_db(args.out_case, args.project_db, scenario_names=[args.scenario])

    f = res.fidelity
    print(
        f"[OK] 聚类降维完成: SKUs {f.raw_finished_skus}->{f.rep_finished_skus}, "
        f"Custs {f.raw_customers}->{f.rep_customers} | qty_err={f.total_demand_qty_error_pct:.4f}% | "
        f"val_err={f.total_demand_value_error_pct:.4f}% | ton_km_err={f.weighted_ton_km_error_pct:.4f}% | "
        f"passed={f.passed}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
