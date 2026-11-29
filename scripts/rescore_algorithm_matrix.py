"""只读冻结估计，另存评分 v2、新旧对照及带优劣方向的图谱。"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from run_algorithm_matrix import write_json
from summarize_algorithm_matrix import plot

from arena.core.metrics.compute import compute_metrics
from arena_api import Estimate


def rescore(root: Path, output: Path, figures: Path) -> None:
    """验证旧证据哈希，独立排序统计并与生产 v2 对照，拒绝覆盖输出。"""
    if output.exists():
        raise ValueError("重算输出已存在，请选择新目录以保留旧结果")
    manifest = json.loads((root / "results.json").read_text(encoding="utf-8"))
    old = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    assert len(manifest) == 70 and len(old["rows"]) == 490
    for item in manifest:
        for name, digest in item["files_sha256"].items():
            assert (
                hashlib.sha256((Path(item["directory"]) / name).read_bytes()).hexdigest() == digest
            )
    lookup = {(r["group"], r["case"], r["snr_db"]): r for r in manifest}
    rows, comparison, anomalies = [], [], []
    for previous in old["rows"]:
        item = lookup[previous["group"], previous["case"], previous["snr_db"]]
        trials = json.loads((Path(item["directory"]) / "trials.json").read_text(encoding="utf-8"))
        label = previous["algorithm"]
        assert len(trials) == 500
        estimates = [np.asarray(t["estimates"][label]) for t in trials]
        truths = [np.asarray(t["truth"]) for t in trials]
        assert all(label not in t["errors"] for t in trials)
        assert all(len(p) == len(q) == 2 for p, q in zip(estimates, truths))
        differences = np.asarray([np.sort(p) - np.sort(q) for p, q in zip(estimates, truths)])
        maximum = np.max(np.abs(differences), axis=1)
        # 逐源偏差仍对应原真值数组的列，不把排序后的列偷偷改作身份。
        original_order = np.asarray(
            [d[np.argsort(np.argsort(q))] for d, q in zip(differences, truths)]
        )
        updated = {
            **previous,
            "rmse_deg": float(np.sqrt(np.mean(differences**2))),
            "success_pct": float(np.mean(maximum <= 1) * 100),
            "resolution_pct": float(
                np.mean(maximum < np.asarray([abs(q[1] - q[0]) / 2 for q in truths])) * 100
            ),
            "max_error_p95_deg": float(np.quantile(maximum, 0.95)),
            "max_error_deg": float(np.max(maximum)),
            "bias_source1_deg": float(np.mean(original_order[:, 0])),
            "bias_source2_deg": float(np.mean(original_order[:, 1])),
        }
        actual = compute_metrics(
            [Estimate.from_angles(p) for p in estimates],
            truths[0],
            threshold_deg=1,
            truths=truths,
            scoring_version=2,
        )
        np.testing.assert_allclose(
            [updated["rmse_deg"], updated["success_pct"] / 100, updated["resolution_pct"] / 100],
            [actual["rmse_mean"], actual["success_rate"], actual["resolution_probability"]],
            atol=1e-12,
            rtol=1e-12,
        )
        assert actual["num_valid"] == 500
        rows.append(updated)
        entry = {k: previous[k] for k in ("group", "case", "snr_db", "algorithm")}
        for metric in (
            "rmse_deg",
            "success_pct",
            "resolution_pct",
            "max_error_p95_deg",
            "bias_source1_deg",
            "bias_source2_deg",
        ):
            entry[metric + "_v1"] = previous[metric]
            entry[metric + "_v2"] = updated[metric]
            entry[metric + "_delta"] = updated[metric] - previous[metric]
        comparison.append(entry)
        anomalies.append(
            {
                "key": item["key"],
                "algorithm": label,
                "failed_accuracy_trials": [t["trial"] for t, e in zip(trials, maximum) if e > 1],
            }
        )
    output.mkdir(parents=True, exist_ok=False)
    write_json(
        output / "summary.json",
        {
            **old,
            "scoring_version": 2,
            "rows": rows,
            "source_summary_sha256": hashlib.sha256(
                (root / "summary.json").read_bytes()
            ).hexdigest(),
            "reused_estimates": True,
        },
    )
    write_json(output / "comparison.json", comparison)
    write_json(output / "anomaly_index.json", anomalies)
    with (output / "comparison.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(comparison[0]))
        writer.writeheader()
        writer.writerows(comparison)
    for metric in ("rmse_deg", "success_pct", "resolution_pct"):
        plot(rows, figures, metric, scoring_version=2)
    counts = {
        metric: sum(abs(r[metric + "_delta"]) > 1e-10 for r in comparison)
        for metric in ("rmse_deg", "success_pct", "resolution_pct")
    }
    print(json.dumps({"rows_verified": len(rows), "changed_rows": counts}, ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--figures", type=Path, required=True)
    args = parser.parse_args()
    rescore(args.input, args.output, args.figures)
