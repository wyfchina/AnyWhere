"""4.2-3 headless 路由清点（实测，不改动任何代码）。

运行：``PYTHONPATH=C:\\AI\\Anylo python docs/evidence/phase4/4.2-3-assumption-compiler/dump_headless_routes.py``
输出：同目录 ``headless-routes.json``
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
OUT = Path(__file__).resolve().parent / "headless-routes.json"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="anylo_routes_") as tmp:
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

    payload = {
        "headless_route_count": len(routes),
        "headless_path_count": len({str(item["path"]) for item in routes}),
        "routes": routes,
    }
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        json.dumps(
            {
                "headless_route_count": payload["headless_route_count"],
                "headless_path_count": payload["headless_path_count"],
            },
            ensure_ascii=False,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
