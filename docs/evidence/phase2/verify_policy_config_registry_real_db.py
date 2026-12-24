"""NO-First Phase 2 / 2.0-a：真实旧库上按新登记规则只读试校验库存策略配置四表。

用法（在仓库根目录）::

    python docs/evidence/phase2/verify_policy_config_registry_real_db.py [源库路径]

- 默认源库为 ``output/project.sqlite``；脚本先把源库复制到临时目录，只在副本上读取，
  并在结束时比对源库 SHA-256，证明零写入；
- 用仓储层 ``load_inventory_policy_config`` 读取四表行，逐表执行统一校验服务 ``validate_frame``；
- 再做一次内存内反例（不落库），确认规则确实生效；
- 退出码 0 表示全部检查通过。
"""

from __future__ import annotations

import hashlib
import shutil
import sys
import tempfile
from pathlib import Path

import pandas as pd
from sqlalchemy import select
from sqlalchemy.orm import Session

from engine import schema_registry as registry
from engine.storage.models import ScenarioRow
from engine.storage.repository import init_project_db, load_inventory_policy_config
from engine.validation_service import validate_frame

KEY_TO_TABLE: dict[str, str] = {
    "templates": "inventory_policy_templates",
    "assignments": "inventory_policy_assignments",
    "extensions": "inventory_policy_extensions",
    "floors": "inventory_policy_floors",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    root = Path(__file__).resolve().parents[3]
    src = Path(sys.argv[1]) if len(sys.argv) > 1 else root / "output" / "project.sqlite"
    if not src.exists():
        print(f"FAIL 源库不存在: {src}")
        return 1

    before = sha256(src)
    print(f"源库: {src}")
    print(f"源库 SHA-256（校验前）: {before}")

    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        db_copy = Path(tmp) / "project.sqlite"
        shutil.copy2(src, db_copy)
        engine = init_project_db(db_copy)
        try:
            with Session(engine) as session:
                rows = session.scalars(select(ScenarioRow).order_by(ScenarioRow.id)).all()
                pairs = [(row.project_id, row.scenario_id) for row in rows]
        finally:
            engine.dispose()

        print(f"情景数: {len(pairs)}")
        for project_id, scenario_id in pairs:
            config = load_inventory_policy_config(db_copy, project_id, scenario_id)
            for key, table in KEY_TO_TABLE.items():
                table_rows = config.get(key) or []
                report = validate_frame(table, pd.DataFrame(table_rows))
                counts = report.counts()
                status = "PASS" if counts["ERROR"] == 0 else "FAIL"
                if counts["ERROR"]:
                    failures.append(f"{project_id}/{scenario_id} {table}")
                print(
                    f"[{status}] {project_id}/{scenario_id} {table}: 行数={len(table_rows)} "
                    f"ERROR={counts['ERROR']} WARNING={counts['WARNING']} INFO={counts['INFO']}"
                )
                for issue in report.errors[:10]:
                    print(f"        ERROR {issue.code} field={issue.field} row={issue.row_id}: {issue.message}")

    # 内存内反例：确认登记的规则确实会被执行（不落库）
    bad = pd.DataFrame(
        [
            {
                "facility_id": "DC_EAST",
                "sku_id": "SKU_FG_1",
                "policy_type": "min_max",
                "policy_source": "inherited",
                "review_mode": None,
                "review_period_days": None,
                "reorder_point": -1.0,
                "reorder_point_source": "migrated",
                "safety_stock": 0.0,
                "safety_stock_source": "migrated_unconfirmed",
                "order_qty": None,
                "order_qty_source": "derived",
                "template_code": "",
                "template_version": None,
                "notes": "",
            }
        ]
    )
    negative = validate_frame("inventory_policy_extensions", bad)
    negative_codes = sorted({issue.code for issue in negative.errors})
    print(f"反例（内存内，不落库）错误码: {negative_codes}")
    if not {"E_ENUM", "E_RANGE"} <= set(negative_codes):
        failures.append("内存内反例未触发 E_ENUM / E_RANGE")

    after = sha256(src)
    print(f"源库 SHA-256（校验后）: {after}")
    if after != before:
        failures.append("源库 SHA-256 发生变化（违反只读）")

    print(f"已登记表: {registry.list_table_names()}")
    print(f"库存策略配置四表: {registry.POLICY_CONFIG_TABLE_NAMES}")

    if failures:
        print("FAIL: " + "; ".join(failures))
        return 1
    print("PASS 全部检查通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
