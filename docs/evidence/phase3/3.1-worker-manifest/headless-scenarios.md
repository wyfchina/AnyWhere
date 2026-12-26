# Phase 3 / 3.1 必测场景实跑报告（真实子进程）

- 生成时间（UTC）：2026-12-26T00:36:33Z
- 结论：**通过**
- 清单与日志摘要：`manifests/`、`logs/`（同目录）

## ② 真实子进程取消

- worker pid `11040` / 派生 pid `20216`：均已退出
- 被取消任务：`JOB_3f1a7bb92d4041f4` → `CANCELLED`（error_code `CANCELLED`）
- 后续排队任务：`JOB_1b8f34f06493449b` → `SUCCEEDED`（取消后正常派发）
- 清单：`docs/evidence/phase3/3.1-worker-manifest/manifests/cancel-JOB_3f1a7bb92d4041f4.run_manifest.json`

## ③ 真实子进程超时

- 超时阈值：1.5s；任务 `JOB_fcde76ff018f4888` → `TIMED_OUT`（error_code `TIMEOUT`）
- 清单：`docs/evidence/phase3/3.1-worker-manifest/manifests/timeout-JOB_fcde76ff018f4888.run_manifest.json`（exit_code `1`）

## ④ 并发与幂等

- 提交 4 个任务、并发上限 2：观测最大并发 2、最大排队 2
- 幂等键 `idem-evidence`：首次 `JOB_df82a0a26d1c40b4`，重复提交返回 `JOB_df82a0a26d1c40b4`（created=False），任务行数 5

## ⑤ 可复现性

| 层级 | input_sha256 | output_sha256 | 目标值 | 独立复跑 |
| --- | --- | --- | --- | --- |
| L0 | `f5c15d8009b842e1…` | `67340f9304587ecd…` | 5794.9848 | 一致 |
| L2 | `31f5467f529f44b5…` | `64d49c8a63b109ae…` | 51962.3568 | 一致 |
| L3 | `f59c58c0fc5a50a5…` | `64d49c8a63b109ae…` | 51962.3568 | 一致 |

## ⑥ Q8-A 旧库副本三向验证

- 脚本退出码 0；passed=`True`；failures=`[]`
- 报告：`docs/evidence/phase3/3.1-worker-manifest/q8a-headless-tables-three-way.md`

## ① 新增单测 + 核心回归 + ruff + 红线

- pytest（14 个文件）退出码 0，耗时 207.62s（完整输出：`docs/evidence/phase3/3.1-worker-manifest/pytest-core-regression.txt`）
- ruff check . 退出码 0（完整输出：`docs/evidence/phase3/3.1-worker-manifest/ruff-check.txt`）
- `engine/no/kernel.py` 行数：250（红线 < 400）
- 3.0 证据引用：{'alx-cts-engine-reconstruct.json': 'docs/evidence/phase3/3.0-path-reconstructor/alx-cts-engine-reconstruct.json', 'reconciliation-no-only-verify.json': 'docs/evidence/phase3/3.0-path-reconstructor/reconciliation-no-only-verify.json'}

```

<frozen importlib._bootstrap>:488
<frozen importlib._bootstrap>:488
  <frozen importlib._bootstrap>:488: DeprecationWarning: builtin type SwigPyObject has no __module__ attribute

<frozen importlib._bootstrap>:488
<frozen importlib._bootstrap>:488
  <frozen importlib._bootstrap>:488: DeprecationWarning: builtin type swigvarlink has no __module__ attribute

tests/test_engine_decoupling.py::test_universal_exporter_works_on_heterogeneous_case
  C:\AI\Anylo\tests\test_engine_decoupling.py:171: DeprecationWarning: 案例 hetero_case 尚未迁移至纯图边表 (supply_edges.csv / manufacturing_edges.csv / distribution_edges.csv)，已按旧格式严格无兜底模式在内存中转换为图边（兼容路径将在后续版本移除）。
    bundle = load_case_scenario(case_dir, "shock")

tests/test_engine_decoupling.py::test_universal_exporter_works_on_heterogeneous_case
tests/test_engine_decoupling.py::test_scenario_overlay_derives_shock_and_mitigation
tests/test_engine_decoupling.py::test_parse_real_alx_results_and_compare
tests/test_engine_decoupling.py::test_parse_real_alx_results_and_compare
tests/test_engine_decoupling.py::test_parse_real_alx_results_and_compare
tests/test_engine_decoupling.py::test_parse_real_alx_results_and_compare
tests/test_engine_decoupling.py::test_parse_real_alx_results_and_compare
  C:\Users\吴一帆\AppData\Local\Programs\Python\Python312\Lib\site-packages\openpyxl\styles\stylesheet.py:237: UserWarning: Workbook contains no default style, apply openpyxl's default
    warn("Workbook contains no default style, apply openpyxl's default")

-- Docs: https://docs.pytest.org/en/stable/how-to/capture-warnings.html
175 passed, 14 warnings in 202.94s (0:03:22)
```

