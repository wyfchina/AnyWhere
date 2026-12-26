"""Phase 3 / 3.0 回归：NO-only 锁定对账（复用 Phase 2 锁定脚本，输出与案例目录改写到本目录）。

Phase 2 的 ``docs/evidence/phase2/no-l1/verify_no_l1_reconciliation.py`` 会重写自身目录下的
案例与 ``reconciliation-no-only-verify.json``（锁定证据目录，禁止改写）。本包装脚本按原路径导入
该模块，只把 ``CASE_DIR`` 与 ``VERIFY_OUT`` 改写到本目录，``LOCKED_BASELINE`` 仍指向锁定基线
（只读），用于验证 3.0（还原器接入直供采购 + assumptions 条件化清理）之后 NO-only 对账逐位不变。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SRC = ROOT / "docs" / "evidence" / "phase2" / "no-l1" / "verify_no_l1_reconciliation.py"
OUT_DIR = Path(__file__).resolve().parent


def main() -> int:
    spec = importlib.util.spec_from_file_location("verify_no_l1_reconciliation", SRC)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.CASE_DIR = OUT_DIR / "case"
    module.VERIFY_OUT = OUT_DIR / "reconciliation-no-only-verify.json"
    return int(module.main())


if __name__ == "__main__":
    raise SystemExit(main())
