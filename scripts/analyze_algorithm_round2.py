"""第二批冻结结果的独立评分、试验级置信区间和配对比较。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from run_algorithm_matrix import write_json
from threadpoolctl import threadpool_limits


def wilson(successes: int, total: int) -> list[float]:
    """95% Wilson 区间，失败保留在总试验数内。"""
    z = 1.959963984540054
    p = successes / total
    denominator = 1 + z * z / total
    center = (p + z * z / (2 * total)) / denominator
    half = z * np.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denominator
    return [max(0, center - half) * 100, min(1, center + half) * 100]


def interval(samples: np.ndarray) -> list[float | None]:
    """不可定义的重采样不伪造为零，缺失次数另行记录。"""
    values = samples[np.isfinite(samples)]
    return np.quantile(values, [0.025, 0.975]).tolist() if len(values) else [None, None]


def cnn_domain(condition: dict) -> list[str]:
    """依据冻结模型元信息标记训练条件差异，不剔除这些样本。"""
    flags = []
    if condition["N"] != 200:
        flags.append("快拍数不同于训练的 200")
    if not -10 <= condition["snr"] <= 20:
        flags.append("SNR 超出训练范围")
    if abs(condition["angles"][1] - condition["angles"][0]) < 3:
        flags.append("间隔小于训练最小 3 度")
    if any(abs(a - round(a)) > 1e-10 for a in condition["angles"]):
        flags.append("真值不在训练整数角网格")
    if condition.get("rho", 0) > 0:
        flags.append("相关信源未在模型训练元信息声明覆盖")
    if condition["group"] == "arena_default" and condition["snr"] != 0:
        flags.append("信源功率不同于训练尺度")
    return flags


def analyze(root: Path, output: Path) -> None:
    """校验全量与原指标一致，按条件共享重采样权重。"""
    protocol = json.loads((root / "protocol.json").read_text(encoding="utf-8"))
    manifest = json.loads((root / "results.json").read_text(encoding="utf-8"))
    expected = {"formal": 390, "confirm": 8, "pilot": 12}[protocol["phase"]]
    if len(manifest) != expected or len({r["key"] for r in manifest}) != expected:
        raise ValueError("条件数不完整或含重试，请核查，不得丢弃失败")
    output.mkdir(parents=True, exist_ok=False)
    rows, paired, anomalies, power_paired = [], [], [], []
    power_reference = {}
    for position, entry in enumerate(manifest):
        if entry["status"] != "completed":
            raise ValueError(f"条件 {entry['key']} 未完成，请保留失败并核查")
        for name, digest in entry["files_sha256"].items():
            assert (
                hashlib.sha256((Path(entry["directory"]) / name).read_bytes()).hexdigest() == digest
            )
        trials = json.loads((Path(entry["directory"]) / "trials.json").read_text(encoding="utf-8"))
        n = protocol["trials"]
        assert len(trials) == n and [t["trial"] for t in trials] == list(range(n))
        labels = list(entry["metrics"])
        size = len(labels)
        squared = np.zeros((n, size))
        bias = np.zeros((n, size, 2))
        valid = np.zeros((n, size))
        maximum = np.full((n, size), np.nan)
        success = np.zeros((n, size))
        resolved = np.zeros((n, size))
        errors = np.zeros(size, dtype=int)
        wrong_count = np.zeros(size, dtype=int)
        grid_errors = np.zeros(size, dtype=int)
        for i, trial in enumerate(trials):
            truth = np.sort(trial["truth"])
            assert len(truth) == 2
            for j, label in enumerate(labels):
                if label in trial["errors"]:
                    errors[j] += 1
                    continue
                values = np.sort(trial["estimates"].get(label, []))
                if len(values) != 2:
                    wrong_count[j] += 1
                    continue
                step = 1.0 if label == "CNN" else 0.1
                if label.split("/")[0] in ("CBF", "MVDR", "MUSIC", "CNN"):
                    grid_errors[j] += bool(
                        np.any(np.abs(values / step - np.round(values / step)) > 1e-8)
                    )
                difference = values - truth
                valid[i, j] = 1
                squared[i, j] = np.mean(difference**2)
                bias[i, j] = difference
                maximum[i, j] = np.max(np.abs(difference))
                success[i, j] = maximum[i, j] <= 1
                resolved[i, j] = maximum[i, j] < abs(truth[1] - truth[0]) / 2
        count = valid.sum(axis=0)
        mse = np.divide(squared.sum(axis=0), count, out=np.full(size, np.nan), where=count > 0)
        rmse = np.sqrt(mse)
        seed = (
            202611294000
            + entry["condition"]["index"]
            + (1000 if protocol["phase"] == "confirm" else 0)
        )
        rng = np.random.default_rng(seed)
        weights = rng.multinomial(n, np.full(n, 1 / n), size=2000).astype(float)
        boot_count = weights @ valid
        boot_mse = np.divide(
            weights @ squared, boot_count, out=np.full((2000, size), np.nan), where=boot_count > 0
        )
        boot_rmse = np.sqrt(boot_mse)
        boot_success = (weights @ success) / n * 100
        boot_resolved = (weights @ resolved) / n * 100
        physical_index = entry["condition"]["index"]
        if entry["condition"]["group"] == "arena_default":
            power_reference[physical_index] = (
                labels,
                rmse,
                success.mean(axis=0) * 100,
                resolved.mean(axis=0) * 100,
                boot_rmse,
                boot_success,
                boot_resolved,
            )
        elif physical_index in power_reference:
            old_labels, old_rmse, old_success, old_resolved, br, bs, bd = power_reference.pop(
                physical_index
            )
            assert old_labels == labels
            for j, label in enumerate(labels):
                power_paired.append(
                    {
                        "index": physical_index,
                        "algorithm": label,
                        "contrast": "training_scale - arena_default",
                        "rmse_difference": rmse[j] - old_rmse[j],
                        "rmse_difference_ci": interval(boot_rmse[:, j] - br[:, j]),
                        "success_difference_pp": success[:, j].mean() * 100 - old_success[j],
                        "success_difference_ci": interval(boot_success[:, j] - bs[:, j]),
                        "resolution_difference_pp": resolved[:, j].mean() * 100 - old_resolved[j],
                        "resolution_difference_ci": interval(boot_resolved[:, j] - bd[:, j]),
                    }
                )
        boot_bias = [
            np.divide(
                weights @ bias[:, :, k],
                boot_count,
                out=np.full((2000, size), np.nan),
                where=boot_count > 0,
            )
            for k in (0, 1)
        ]
        for j, label in enumerate(labels):
            saved = entry["metrics"][label]
            np.testing.assert_allclose(
                [rmse[j], success[:, j].mean(), resolved[:, j].mean()],
                [
                    saved["rmse_mean"] if saved["rmse_mean"] is not None else np.nan,
                    saved["success_rate"],
                    saved["resolution_probability"],
                ],
                atol=1e-10,
                rtol=1e-10,
            )
            assert count[j] == saved["num_valid"]
            timing = [t["times_ms"][label] for t in trials if label in t["times_ms"]]
            maximum_valid = maximum[np.isfinite(maximum[:, j]), j]
            row = {
                **entry["condition"],
                "key": entry["key"],
                "phase": protocol["phase"],
                "algorithm": label,
                "training_domain_flags": cnn_domain(entry["condition"]) if label == "CNN" else [],
                "n_total": n,
                "n_valid": int(count[j]),
                "execution_errors": int(errors[j]),
                "count_errors": int(wrong_count[j]),
                "grid_violations": int(grid_errors[j]),
                "rmse": rmse[j],
                "rmse_ci": interval(boot_rmse[:, j]),
                "success": float(success[:, j].mean() * 100),
                "success_ci": wilson(int(success[:, j].sum()), n),
                "resolution": float(resolved[:, j].mean() * 100),
                "resolution_ci": wilson(int(resolved[:, j].sum()), n),
                "bias": (bias[:, j].sum(axis=0) / count[j]).tolist() if count[j] else [None, None],
                "bias_ci": [interval(b[:, j]) for b in boot_bias],
                "p95_max_error": float(np.quantile(maximum_valid, 0.95))
                if len(maximum_valid)
                else None,
                "mean_ms": float(np.mean(timing)) if timing else None,
                "median_ms": float(np.median(timing)) if timing else None,
                "pinv_trials": sum(
                    bool(t.get("info", {}).get(label, {}).get("used_pinv")) for t in trials
                )
                if label == "MVDR"
                else None,
                "undefined_bootstrap": int(np.sum(~np.isfinite(boot_rmse[:, j]))),
            }
            rows.append(row)
            baseline = label.split("/")[0] if "/" in label else "MUSIC"
            if baseline != label:
                b = labels.index(baseline)
                paired.append(
                    {
                        "key": entry["key"],
                        "algorithm": label,
                        "reference": baseline,
                        "rmse_difference": rmse[j] - rmse[b],
                        "rmse_difference_ci": interval(boot_rmse[:, j] - boot_rmse[:, b]),
                        "success_difference_pp": float(
                            (success[:, j] - success[:, b]).mean() * 100
                        ),
                        "success_difference_ci": interval(boot_success[:, j] - boot_success[:, b]),
                        "resolution_difference_ci": interval(
                            boot_resolved[:, j] - boot_resolved[:, b]
                        ),
                    }
                )
            anomalies.append(
                {
                    "key": entry["key"],
                    "algorithm": label,
                    "directory": entry["directory"],
                    "failed_trials": np.flatnonzero(success[:, j] == 0).tolist(),
                    "worst_trial": int(np.nanargmax(maximum[:, j])) if count[j] else None,
                }
            )
        print(f"analyzed {position + 1}/{expected} {entry['key']}", flush=True)
    write_json(output / "metrics.json", rows)
    write_json(output / "paired.json", paired)
    write_json(output / "power_paired.json", power_paired)
    write_json(output / "anomalies.json", anomalies)
    write_json(
        output / "summary.json",
        {
            "scoring_version": 2,
            "conditions": expected,
            "metric_rows": len(rows),
            "observations": expected * protocol["trials"],
            "estimates": sum(r["n_total"] for r in rows),
            "execution_errors": sum(r["execution_errors"] for r in rows),
            "count_errors": sum(r["count_errors"] for r in rows),
            "grid_violations": sum(r["grid_violations"] for r in rows),
            "wall_seconds": sum(r["wall_seconds"] for r in manifest),
            "source_manifest_sha256": hashlib.sha256(
                (root / "results.json").read_bytes()
            ).hexdigest(),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        analyze(args.input, args.output)
