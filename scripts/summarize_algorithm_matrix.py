"""从冻结矩阵的逐次结果独立重算指标、保留异常并生成性能图谱。"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

import numpy as np
from run_algorithm_matrix import CASES, LABELS, write_json
from scipy.optimize import linear_sum_assignment


def summarize(root: Path) -> list[dict]:
    """逐文件验哈希，按显式匹配重算，数量错误绝不进入条件 RMSE。"""
    manifest = json.loads((root / "results.json").read_text(encoding="utf-8"))
    if len(manifest) != 70 or len({row["key"] for row in manifest}) != 70:
        raise ValueError("正式矩阵不是 70 个唯一条件，请人工核查失败/重试记录")
    rows = []
    extremes = []
    for item in manifest:
        if item["status"] != "completed" or item["actual_trials"] != 500:
            raise ValueError("存在未完成条件，禁止将部分运行报告为完整矩阵")
        directory = Path(item["directory"])
        for filename, digest in item["files_sha256"].items():
            assert hashlib.sha256((directory / filename).read_bytes()).hexdigest() == digest
        trials = json.loads((directory / "trials.json").read_text(encoding="utf-8"))
        assert len(trials) == 500 and [t["trial"] for t in trials] == list(range(500))
        for label in LABELS:
            squared, signed, maximum, times, bad_trials = [], [], [], [], []
            success = resolution = execution_errors = count_errors = 0
            for trial in trials:
                truth = np.asarray(trial["truth"])
                estimate = np.asarray(trial["estimates"].get(label, []))
                failed = label in trial["errors"]
                execution_errors += failed
                count_errors += not failed and len(estimate) != len(truth)
                if label in trial["times_ms"]:
                    times.append(trial["times_ms"][label])
                if failed or len(estimate) != len(truth):
                    bad_trials.append(trial["trial"])
                    continue
                # 不复用 Arena 指标函数；匹配目标依照现有绝对角度代价约定。
                pred_idx, truth_idx = linear_sum_assignment(np.abs(estimate[:, None] - truth))
                difference = estimate[pred_idx] - truth[truth_idx]
                error = np.max(np.abs(difference))
                squared.append(float(np.mean(difference**2)))
                signed.append(difference[np.argsort(truth_idx)])
                maximum.append(float(error))
                success += error <= 1.0
                resolution += error < abs(truth[1] - truth[0]) / 2
                if error > 1:
                    bad_trials.append(trial["trial"])
            valid = len(squared)
            rmse = float(np.sqrt(np.mean(squared))) if valid else None
            saved = item["metrics"][label]
            np.testing.assert_allclose(
                rmse if rmse is not None else np.nan,
                saved["rmse_mean"] if saved["rmse_mean"] is not None else np.nan,
                atol=1e-10,
                rtol=1e-10,
            )
            np.testing.assert_allclose(
                [success / 500, resolution / 500],
                [saved["success_rate"], saved["resolution_probability"]],
                atol=1e-12,
            )
            assert valid == saved["num_valid"]
            row = {
                "group": item["group"],
                "case": item["case"],
                "snr_db": item["snr_db"],
                "algorithm": label,
                "n_total": 500,
                "n_valid": valid,
                "rmse_deg": rmse,
                "success_pct": success / 5,
                "resolution_pct": resolution / 5,
                "execution_errors": int(execution_errors),
                "count_errors": int(count_errors),
                "max_error_p95_deg": float(np.quantile(maximum, 0.95)) if valid else None,
                "max_error_deg": max(maximum) if valid else None,
                "bias_source1_deg": float(np.mean(signed, axis=0)[0]) if valid else None,
                "bias_source2_deg": float(np.mean(signed, axis=0)[1]) if valid else None,
                "mean_ms": float(np.mean(times)) if times else None,
                "median_ms": float(np.median(times)) if times else None,
            }
            rows.append(row)
            extremes.append(
                {
                    "key": item["key"],
                    "algorithm": label,
                    "directory": str(directory),
                    "failed_accuracy_or_execution_trials": bad_trials,
                }
            )
    with (root / "metrics.csv").open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    write_json(root / "anomaly_index.json", extremes)
    write_json(
        root / "summary.json",
        {
            "conditions": 70,
            "observations": 35000,
            "estimates": 245000,
            "independently_recomputed_rows": len(rows),
            "execution_errors": sum(row["execution_errors"] for row in rows),
            "count_errors": sum(row["count_errors"] for row in rows),
            "wall_seconds": sum(item["wall_seconds"] for item in manifest),
            "data_bytes": sum(p.stat().st_size for p in root.rglob("*") if p.is_file()),
            "rows": rows,
        },
    )
    return rows


def plot(rows: list[dict], output: Path, metric: str, scoring_version: int = 1) -> None:
    """两协议分列、五角度组分行；零误差保留，不用伪造正数替代。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    output.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update(
        {
            "font.size": 10,
            "font.family": ["Microsoft YaHei", "DejaVu Sans"],
            "axes.spines.top": False,
            "axes.spines.right": False,
            "pdf.fonttype": 42,
        }
    )
    fig, axes = plt.subplots(5, 2, figsize=(11, 15), sharex=True)
    names = {
        "rmse_deg": "RMSE（°） ↓",
        "success_pct": "成功率（%） ↑",
        "resolution_pct": "分辨概率（%） ↑",
    }
    for col, group in enumerate(("arena_default", "training_scale")):
        for row_idx, case in enumerate(CASES):
            ax = axes[row_idx, col]
            for index, label in enumerate(LABELS):
                points = sorted(
                    [
                        r
                        for r in rows
                        if r["group"] == group and r["case"] == case and r["algorithm"] == label
                    ],
                    key=lambda r: r["snr_db"],
                )
                ax.plot(
                    [p["snr_db"] for p in points],
                    [p[metric] for p in points],
                    marker=["o", "s", "^", "v", "D", "P", "X"][index],
                    markersize=4,
                    linestyle=["-", "--", "-.", ":", "--", "-.", "-"][index],
                    label=label,
                )
            ax.set_ylabel(f"{case}\n{names[metric]}")
            ax.grid(alpha=0.2)
            if metric == "rmse_deg":
                ax.set_yscale("symlog", linthresh=0.01)
                ax.set_ylim(0, 150)
            else:
                ax.set_ylim(-3, 103)
            ax.set_xticks(list(range(-10, 21, 5)))
            if row_idx == 4:
                ax.set_xlabel("SNR (dB)")
        axes[0, col].annotate(group, xy=(0.5, 1.04), xycoords="axes fraction", ha="center")
    fig.suptitle(f"评分 v{scoring_version} · {names[metric]}", y=1.015)
    fig.legend(
        *axes[0, 0].get_legend_handles_labels(),
        loc="upper center",
        ncol=7,
        frameon=False,
        bbox_to_anchor=(0.5, 1),
    )
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    fig.savefig(output / f"{metric}.pdf", bbox_inches="tight")
    fig.savefig(output / f"{metric}.png", bbox_inches="tight", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--figures", type=Path, required=True)
    parser.add_argument(
        "--metric", choices=["rmse_deg", "success_pct", "resolution_pct", "all"], default="all"
    )
    args = parser.parse_args()
    result_rows = summarize(args.input)
    for metric_name in (
        ["rmse_deg", "success_pct", "resolution_pct"] if args.metric == "all" else [args.metric]
    ):
        plot(result_rows, args.figures, metric_name)
    print("490 rows verified; metrics, anomaly index and figures saved")
