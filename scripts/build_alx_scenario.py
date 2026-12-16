"""通用 anyLogistix 3.4.3 场景工作簿构建 CLI（与具体案例完全解耦）。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from engine.exporters.alx_excel import export_case_to_alx_excel  # noqa: E402
from engine.exporters.alx_sqlite import export_bundles_to_alx_sqlite  # noqa: E402
from engine.scenario_loader import load_case_scenario  # noqa: E402
from engine.storage import sync_case_to_db  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="从声明式案例包生成 anyLogistix 3.4.3 导入工作簿")
    parser.add_argument("--case", type=Path, required=True, help="案例目录（含 case.yaml 与 base/）")
    parser.add_argument("--scenario", type=str, default="baseline", help="场景补丁名（默认 baseline）")
    parser.add_argument("--all", action="store_true", help="批量生成 cases/<id>/scenarios/ 下全部场景")
    parser.add_argument("--out", type=Path, default=None, help="自定义单场景输出路径")
    parser.add_argument("--template", type=Path, default=None, help="自定义只读 ALX 模板路径")
    parser.add_argument("--sqlite-out", type=Path, default=None, help="可选：将生成的场景一并打包为 ALX 原生多场景 .db")
    parser.add_argument("--sqlite-template", type=Path, default=None, help="可选：ALX 原生 SQLite 结构模板")
    parser.add_argument("--project-db", type=Path, default=None, help="可选：同步写入规范工程库 project.sqlite")
    args = parser.parse_args()

    if args.all:
        scen_dir = args.case / "scenarios"
        names = sorted(p.stem for p in scen_dir.glob("*.yaml")) if scen_dir.is_dir() else ["baseline"]
        if not names:
            names = ["baseline"]
    else:
        names = [args.scenario]

    bundles = []
    for name in names:
        bundle = load_case_scenario(args.case, name)
        bundles.append(bundle)
        out_path = (
            args.out
            if (args.out is not None and not args.all)
            else Path("output") / "alx" / bundle.manifest.case_id / "inputs" / "sim" / f"{name}.xlsx"
        )
        export_case_to_alx_excel(bundle, out_path, template_path=args.template)
        print(
            f"[OK] {bundle.manifest.case_id}/{name} -> {out_path} "
            f"(sites={len(bundle.sites)}, products={len(bundle.products)}, events={len(bundle.events)})"
        )

    if args.sqlite_out is not None and bundles:
        export_bundles_to_alx_sqlite(bundles, args.sqlite_out, template_db=args.sqlite_template)
        print(f"[OK] 多场景 ALX 原生 SQLite 已生成: {args.sqlite_out} ({len(bundles)} 个场景)")

    if args.project_db is not None:
        res = sync_case_to_db(args.case, args.project_db, scenario_names=names)
        print(f"[OK] 规范工程库已同步: {args.project_db} (project={res['project_id']}, scenarios={res['scenarios']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
