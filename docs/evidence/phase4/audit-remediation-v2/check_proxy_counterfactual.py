"""v2 佐证：代理环境变量下回环地址的 trust_env 反事实探针（只读，不写任何工程文件）。

运行（需带代理环境变量且**不设** ``NO_PROXY``）::

    HTTP_PROXY=http://127.0.0.1:7897 HTTPS_PROXY=http://127.0.0.1:7897 \
    PYTHONPATH=C:\\AI\\Anylo python docs/evidence/phase4/audit-remediation-v2/check_proxy_counterfactual.py

结论口径：同一回环服务，``trust_env=True``（修复前 SDK 口径）会被系统代理劫持而失败，
``trust_env=False``（修复后 SDK / GraphHopperProvider 口径）直连成功。
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args: object) -> None:
        return

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        raw = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def main() -> int:
    print(f"ENV_HTTP_PROXY={os.environ.get('HTTP_PROXY')}")
    print(f"ENV_HTTPS_PROXY={os.environ.get('HTTPS_PROXY')}")
    print(f"ENV_NO_PROXY={os.environ.get('NO_PROXY')}")

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"
    print(f"LOOPBACK_BASE_URL={base_url}")
    try:
        for trust_env in (True, False):
            try:
                with httpx.Client(base_url=base_url, timeout=5.0, trust_env=trust_env) as client:
                    response = client.get("/health")
                print(f"trust_env={trust_env} -> HTTP {response.status_code}")
            except Exception as exc:  # noqa: BLE001 - 探针需如实记录失败类型
                print(f"trust_env={trust_env} -> {type(exc).__name__}: {exc}")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
