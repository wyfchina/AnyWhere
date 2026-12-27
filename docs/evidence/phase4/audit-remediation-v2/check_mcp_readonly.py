"""v2 红线复核：MCP 只读工具自检（只读，不写任何工程文件）。

运行：``PYTHONPATH=C:\\AI\\Anylo python docs/evidence/phase4/audit-remediation-v2/check_mcp_readonly.py``
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.headless.mcp_server import TOOL_NAMES, assert_read_only_tools  # noqa: E402

EXPECTED = {
    "validate_network",
    "run_no_scenario",
    "diagnose_infeasibility",
    "stress_test_des",
    "validate_assumption_set",
    "evaluate_financial_gap",
}


def main() -> int:
    assert_read_only_tools()
    names = set(TOOL_NAMES)
    print(f"TOOL_COUNT={len(names)}")
    print("TOOLS=" + ",".join(sorted(names)))
    print(f"EXPECTED_SET_MATCH={names == EXPECTED}")
    print("ASSERT_READ_ONLY=PASS")
    return 0 if names == EXPECTED else 1


if __name__ == "__main__":
    raise SystemExit(main())
