"""诊断绝对角度代价的非唯一匹配；仅新增旁路统计，不修改正式指标。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from run_algorithm_matrix import CASES, LABELS, write_json
from scipy.optimize import linear_sum_assignment


def audit(root: Path) -> list[dict]:
    """比较成对观测的角度集合与匹配，排序 RMSE 仅作为诊断。"""
    manifest = json.loads((root / "results.json").read_text(encoding="utf-8"))
    indexed = {(row["group"], row["case"], row["snr_db"]): row for row in manifest}
    rows = []
    for case in CASES:
        for snr in range(-10, 21, 5):
            first, second = (
                json.loads(
                    (Path(indexed[group, case, snr]["directory"]) / "trials.json").read_text(
                        encoding="utf-8"
                    )
                )
                for group in ("arena_default", "training_scale")
            )
            for label in LABELS[:-1]:
                differences, changes, sorted_first, sorted_second = [], [], [], []
                for a, b in zip(first, second):
                    p = np.sort(a["estimates"].get(label, []))
                    q = np.sort(b["estimates"].get(label, []))
                    truth = np.sort(a["truth"])
                    if len(p) != 2 or len(q) != 2:
                        continue
                    differences.append(float(np.max(np.abs(p - q))))
                    _, match_a = linear_sum_assignment(np.abs(p[:, None] - truth))
                    _, match_b = linear_sum_assignment(np.abs(q[:, None] - truth))
                    if not np.array_equal(match_a, match_b):
                        costs = [
                            float(np.sum(np.abs(p - truth))),
                            float(np.sum(np.abs(p - truth[::-1]))),
                        ]
                        changes.append(
                            {
                                "trial": a["trial"],
                                "estimate_first": p.tolist(),
                                "estimate_second": q.tolist(),
                                "truth": truth.tolist(),
                                "pairing_first": match_a.tolist(),
                                "pairing_second": match_b.tolist(),
                                "first_two_assignment_l1_costs": costs,
                            }
                        )
                    sorted_first.append(float(np.mean((p - truth) ** 2)))
                    sorted_second.append(float(np.mean((q - truth) ** 2)))
                rows.append(
                    {
                        "case": case,
                        "snr_db": snr,
                        "algorithm": label,
                        "paired_valid": len(differences),
                        "max_angle_set_difference_deg": max(differences) if differences else None,
                        "pairing_changes": changes,
                        "sorted_rmse_first_diagnostic": float(np.sqrt(np.mean(sorted_first)))
                        if sorted_first
                        else None,
                        "sorted_rmse_second_diagnostic": float(np.sqrt(np.mean(sorted_second)))
                        if sorted_second
                        else None,
                    }
                )
    write_json(root / "matching_ambiguity.json", {"formal_metrics_unchanged": True, "rows": rows})
    return rows


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    records = audit(args.input)
    print(
        json.dumps(
            {
                "comparisons": len(records),
                "conditions_with_pairing_changes": sum(bool(r["pairing_changes"]) for r in records),
            }
        )
    )
