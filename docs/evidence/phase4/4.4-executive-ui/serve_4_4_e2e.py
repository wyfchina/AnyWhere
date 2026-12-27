"""4.4 隔离临时工程库 + 真实前后端服务（浏览器端到端验收专用，不触碰 ``output/project.sqlite``）。

运行：
    $env:PYTHONPATH="C:\\AI\\Anylo"
    python docs/evidence/phase4/4.4-executive-ui/serve_4_4_e2e.py --port 8123 --base C:\\Temp\\anylo_e2e_44

要点：
* 案例取 ``cases/benchmarks/bm_t1_single_chain`` 的**临时副本**（补班次阶梯夹具），``cases/`` 只读；
* 临时 ``project_db / cases_dir / runs_dir / exports_dir / routing_cache_db / headless_state_db``；
* ``ui_dist_dir`` 指向 ``web/ui/dist``（``npm run build`` 产物），由后端挂 ``/assets`` + SPA 回退；
* 服务启动后**再** ``sync_workspace_to_db`` + ``confirm_scenario_inputs``（避免启动期自动同步把已确认
  输入判成 ``DATA_CHANGED``）；
* 不配置 ``ANYLO_API_TOKENS``，按既有策略仅放行本机回环（浏览器走 ``127.0.0.1``）。
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
for extra in (str(ROOT), str(ROOT / "tests")):
    if extra not in sys.path:
        sys.path.insert(0, extra)

import uvicorn  # noqa: E402

from headless_support import CASE_NAME, make_case_copy, make_project_config, sync_and_confirm  # noqa: E402
from web.api.main import create_app  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--base", required=True)
    parser.add_argument("--info", default=None, help="把启动信息写入该 JSON 文件")
    args = parser.parse_args()

    base = Path(args.base)
    base.mkdir(parents=True, exist_ok=True)
    case_dir = make_case_copy(base / "case_src" / CASE_NAME)
    cfg = make_project_config(case_dir, base)
    cfg.ui_dist_dir = ROOT / "web" / "ui" / "dist"

    app = create_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=args.port, log_level="info"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 180.0
    while not server.started:
        if not thread.is_alive():
            raise SystemExit("uvicorn 线程异常退出")
        if time.monotonic() > deadline:
            raise SystemExit("服务启动超时")
        time.sleep(0.1)

    project_id, scenario_id = sync_and_confirm(cfg)
    info = {
        "base_url": f"http://127.0.0.1:{args.port}",
        "project_id": project_id,
        "scenario_id": scenario_id,
        "project_db": str(cfg.project_db),
        "cases_dir": str(cfg.cases_dir),
        "runs_dir": str(cfg.runs_dir),
        "exports_dir": str(cfg.exports_dir),
        "ui_dist_dir": str(cfg.ui_dist_dir),
        "headless_state_db": str(cfg.headless_state_db),
    }
    info_path = Path(args.info) if args.info else base / "e2e-info.json"
    info_path.write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(info, ensure_ascii=False), flush=True)

    try:
        while thread.is_alive():
            time.sleep(0.5)
    except KeyboardInterrupt:
        server.should_exit = True
        thread.join(timeout=60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
