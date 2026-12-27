"""v2 红线复核：headless 路由快照清点（只读，不写任何工程文件）。

运行：``PYTHONPATH=C:\\AI\\Anylo python docs/evidence/phase4/audit-remediation-v2/check_headless_routes.py``

* 口径与 ``docs/evidence/phase4/4.4-executive-ui/dump_headless_routes.py`` 完全一致
  （临时目录 + ``auto_bootstrap=False``，只读 ``app.routes``）；
* 与已提交的 4.4 快照 ``docs/evidence/phase4/4.4-executive-ui/headless-routes.json``
  逐条比对（路径 + 方法），本脚本**不重写**任何既有证据文件。
"""

from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from web.api.config import AppConfig  # noqa: E402
from web.api.main import create_app  # noqa: E402

HEADLESS_PREFIX = "/api/v1/headless"
SNAPSHOT = ROOT / "docs" / "evidence" / "phase4" / "4.4-executive-ui" / "headless-routes.json"
EXPECTED_ROUTES = 28
EXPECTED_PATHS = 27


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="anylo_routes_v2_") as tmp:
        base = Path(tmp)
        cfg = AppConfig(
            root_dir=ROOT,
            project_db=base / "project.sqlite",
            cases_dir=base / "cases",
            runs_dir=base / "runs",
            exports_dir=base / "exports",
            ui_dist_dir=base / "ui_dist",
            auto_bootstrap=False,
            routing_cache_db=base / "routing_cache.sqlite",
            headless_state_db=base / "headless_state.sqlite",
            headless_max_concurrency=2,
            headless_enabled=True,
        )
        app = create_app(cfg)

    routes: list[dict[str, object]] = []
    for route in app.routes:
        path = getattr(route, "path", "")
        if not path.startswith(HEADLESS_PREFIX):
            continue
        methods = sorted(m for m in (getattr(route, "methods", None) or set()) if m != "HEAD")
        routes.append({"path": path, "methods": methods})
    routes.sort(key=lambda item: (str(item["path"]), list(item["methods"])))  # type: ignore[arg-type]

    route_count = len(routes)
    path_count = len({str(item["path"]) for item in routes})
    print(f"HEADLESS_ROUTE_COUNT={route_count} (expected {EXPECTED_ROUTES})")
    print(f"HEADLESS_PATH_COUNT={path_count} (expected {EXPECTED_PATHS})")
    print(f"ROUTE_COUNT_OK={route_count == EXPECTED_ROUTES}")
    print(f"PATH_COUNT_OK={path_count == EXPECTED_PATHS}")

    if SNAPSHOT.exists():
        committed = json.loads(SNAPSHOT.read_text(encoding="utf-8"))
        committed_routes = committed.get("routes") or []
        identical = committed_routes == routes
        print(f"SNAPSHOT={SNAPSHOT.relative_to(ROOT).as_posix()}")
        print(f"SNAPSHOT_ROUTE_COUNT={committed.get('headless_route_count')}")
        print(f"SNAPSHOT_PATH_COUNT={committed.get('headless_path_count')}")
        print(f"ROUTES_IDENTICAL_TO_SNAPSHOT={identical}")
        if not identical:
            current_keys = {(str(r["path"]), tuple(r["methods"])) for r in routes}  # type: ignore[arg-type]
            snapshot_keys = {(str(r["path"]), tuple(r["methods"])) for r in committed_routes}
            print(f"ONLY_CURRENT={sorted(current_keys - snapshot_keys)}")
            print(f"ONLY_SNAPSHOT={sorted(snapshot_keys - current_keys)}")
    else:
        print("SNAPSHOT_MISSING=True")

    return 0 if (route_count == EXPECTED_ROUTES and path_count == EXPECTED_PATHS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
