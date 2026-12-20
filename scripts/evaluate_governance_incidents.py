"""Run the versioned governance incident evaluation suite."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from engine.ai_governance.evaluation import evaluate_incident_cases

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--dataset",
        type=Path,
        default=ROOT / "cases" / "governance" / "incident-eval-v1.json",
    )
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    dataset = json.loads(args.dataset.read_text(encoding="utf-8"))
    result = evaluate_incident_cases(dataset["cases"])
    result["dataset_id"] = dataset["dataset_id"]
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)


if __name__ == "__main__":
    main()
