"""Phase 3 / 3.0-1 回归：ALX CTS 全路径对账（复用 Phase 2 锁定脚本，输出改写到本目录）。

Phase 2 的 ``docs/evidence/phase2/no-l3/verify_no_l3_engine_cts.py`` 会把结果写回自身所在目录
（锁定证据，禁止覆盖）。本包装脚本按原路径导入该模块、只把 ``EVIDENCE_DIR`` 改写为本目录，
再调用其 ``main()``，用于验证 3.0-1（``direct_supply_procurement`` 接入还原器）之后
既有 CTS 全路径对账口径逐位不变。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "docs" / "evidence" / "phase2" / "no-l3" / "verify_no_l3_engine_cts.py"


def main() -> None:
    spec = importlib.util.spec_from_file_location("verify_no_l3_engine_cts", SRC)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.EVIDENCE_DIR = Path(__file__).resolve().parent
    module.main()


if __name__ == "__main__":
    main()
