"""第四批冻结结果：评分复核、计数诊断、配对及设备层级区间。"""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from analyze_algorithm_round3 import interval, wilson
from run_algorithm_matrix import write_json
from threadpoolctl import threadpool_limits


def features(trials: list[dict], labels: list[str], k: int) -> dict[str, np.ndarray]:
    """数量错误和执行错误不进入条件RMSE，但保留在成功率分母。"""
    n, size = len(trials), len(labels)
    data = {name: np.zeros((n, size)) for name in ("valid", "squared", "success", "resolution")}
    data["bias"] = np.zeros((n, size, k))
    data["maximum"] = np.full((n, size), np.nan)
    data["timing"] = np.full((n, size), np.nan)
    data["output_count"] = np.full((n, size), -1)
    for i, t in enumerate(trials):
        truth = np.sort(t["truth"])
        assert len(truth) == k
        for j, label in enumerate(labels):
            if label in t["times_ms"]:
                data["timing"][i, j] = t["times_ms"][label]
            if label in t["errors"]:
                continue
            values = np.sort(t["estimates"].get(label, []))
            data["output_count"][i, j] = len(values)
            if len(values) != k or not np.all(np.isfinite(values)):
                continue
            error = values - truth
            data["valid"][i, j] = 1
            data["squared"][i, j] = np.mean(error**2)
            data["bias"][i, j] = error
            data["maximum"][i, j] = max(abs(error))
            data["success"][i, j] = max(abs(error)) <= 1
            data["resolution"][i, j] = (
                max(abs(error)) < (truth[1] - truth[0]) / 2 if k == 2 else np.nan
            )
    return data


def boots(data: dict[str, np.ndarray], seed: int, hardware: bool = False) -> dict[str, np.ndarray]:
    """共享重采样权重支持配对；固定硬件采用先设备、后设备内试验的层级抽样。"""
    n = len(data["valid"])
    rng = np.random.default_rng(seed)
    if hardware:
        assert n == 2000
        weights = np.zeros((2000, n))
        devices = rng.integers(0, 20, (2000, 20))
        for b in range(2000):
            indices = (devices[b, :, None] * 100 + rng.integers(0, 100, (20, 100))).ravel()
            weights[b] = np.bincount(indices, minlength=n)
    else:
        weights = rng.multinomial(n, np.full(n, 1 / n), size=2000).astype(float)
    count = weights @ data["valid"]
    mse = np.divide(
        weights @ data["squared"], count, out=np.full_like(count, np.nan), where=count > 0
    )
    correct = data["correct_counter"][:, None]
    correct_valid = weights @ (data["valid"] * correct)
    correct_mse = np.divide(
        weights @ (data["squared"] * correct),
        correct_valid,
        out=np.full_like(count, np.nan),
        where=correct_valid > 0,
    )
    correct_total = weights @ correct
    correct_success = np.divide(
        weights @ (data["success"] * correct),
        correct_total,
        out=np.full_like(count, np.nan),
        where=correct_total > 0,
    )
    return dict(
        rmse=np.sqrt(mse),
        success=100 * (weights @ data["success"]) / n,
        resolution=100 * (weights @ data["resolution"]) / n,
        rmse_given_correct_counter=np.sqrt(correct_mse),
        success_given_correct_counter=100 * correct_success,
    )


def summarize(
    c: dict,
    key: str,
    labels: list[str],
    data: dict[str, np.ndarray],
    bootstrap: dict[str, np.ndarray],
    count_values: np.ndarray,
    hardware: bool = False,
) -> list[dict]:
    """分别汇总全样本概率、条件精度和完整计时边界。"""
    rows = []
    n, k = len(data["valid"]), c["K"]
    correct = count_values == k
    n_correct = int(correct.sum())
    for j, label in enumerate(labels):
        valid = int(data["valid"][:, j].sum())
        mse = data["squared"][:, j].sum() / valid if valid else np.nan
        maximum = data["maximum"][:, j]
        finite = maximum[np.isfinite(maximum)]
        timing = data["timing"][:, j]
        timing = timing[np.isfinite(timing)]
        success = float(data["success"][:, j].mean() * 100)
        out = data["output_count"][:, j]
        n_correct_valid = int(data["valid"][correct, j].sum())
        correct_success = int(data["success"][correct, j].sum())
        rows.append(
            dict(
                **c,
                key=key,
                algorithm=label,
                n_total=n,
                n_valid=valid,
                n_correct_counter=n_correct,
                n_correct_counter_valid=n_correct_valid,
                rmse_given_correct_counter=np.sqrt(
                    data["squared"][correct, j].sum() / n_correct_valid
                )
                if n_correct_valid
                else None,
                rmse_given_correct_counter_ci=interval(
                    bootstrap["rmse_given_correct_counter"][:, j]
                ),
                success_given_correct_counter=100 * correct_success / n_correct
                if n_correct
                else None,
                success_given_correct_counter_ci=interval(
                    bootstrap["success_given_correct_counter"][:, j]
                )
                if hardware
                else wilson(correct_success, n_correct)
                if n_correct
                else [None, None],
                execution_errors=int(np.sum(out == -1)),
                count_errors=int(np.sum((out != -1) & (out != k))),
                output_not_requested=int(np.sum((out >= 0) & (out != count_values))),
                rmse=np.sqrt(mse),
                rmse_ci=interval(bootstrap["rmse"][:, j]),
                success=success,
                success_ci=interval(bootstrap["success"][:, j])
                if hardware
                else wilson(int(data["success"][:, j].sum()), n),
                resolution=float(data["resolution"][:, j].mean() * 100) if k == 2 else None,
                resolution_ci=interval(bootstrap["resolution"][:, j])
                if hardware
                else wilson(int(data["resolution"][:, j].sum()), n)
                if k == 2
                else [None, None],
                bias=data["bias"][:, j].sum(axis=0) / valid if valid else [None] * k,
                source_rmse=np.sqrt((data["bias"][:, j] ** 2).sum(axis=0) / valid)
                if valid
                else [None] * k,
                p95_max_error=float(np.quantile(finite, 0.95)) if len(finite) else None,
                worst_error=float(finite.max()) if len(finite) else None,
                mean_ms=float(timing.mean()) if len(timing) else None,
                median_ms=float(np.median(timing)) if len(timing) else None,
                n_timed=len(timing),
                undefined_bootstrap=int(np.sum(~np.isfinite(bootstrap["rmse"][:, j]))),
                interval_unit="20 hardware draws x 100 trials" if hardware else "trial",
                cnn_domain_flags=[
                    "off-grid angles",
                    "array impairment" if c["kind"] != "none" else "ideal array",
                ]
                if label == "CNN"
                else [],
            )
        )
    return rows


def pair_rows(
    key: str,
    labels: list[str],
    rows: list[dict],
    boot: dict[str, np.ndarray],
    reference: str = "MUSIC",
) -> list[dict]:
    """由共享重采样分布形成算法间配对差值区间。"""
    b = labels.index(reference)
    result = []
    for j, label in enumerate(labels):
        if j != b:
            result.append(
                dict(
                    key=key,
                    algorithm=label,
                    reference=reference,
                    rmse_difference=rows[j]["rmse"] - rows[b]["rmse"],
                    rmse_difference_ci=interval(boot["rmse"][:, j] - boot["rmse"][:, b]),
                    success_difference_pp=rows[j]["success"] - rows[b]["success"],
                    success_difference_ci=interval(boot["success"][:, j] - boot["success"][:, b]),
                )
            )
    return result


def analyze(root: Path, output: Path) -> None:
    """校验清单、文件哈希和正式指标；保存全部错误索引，不筛选好看的结果。"""
    output.mkdir(parents=True, exist_ok=False)
    protocol = json.loads((root / "protocol.json").read_text(encoding="utf-8"))
    entries = json.loads((root / "results.json").read_text(encoding="utf-8"))
    expected = {"pilot": 22, "formal": 893, "confirm": 42}[protocol["phase"]]
    assert len(entries) == len({e["key"] for e in entries}) == expected
    rows, paired, counters, anomalies = [], [], [], []
    hardware_groups, paths = defaultdict(list), defaultdict(list)
    error_messages = Counter()
    for i, entry in enumerate(entries):
        assert entry["status"] == "completed"
        c, key = entry["condition"], entry["key"]
        for name, digest in entry["files_sha256"].items():
            assert (
                hashlib.sha256((Path(entry["directory"]) / name).read_bytes()).hexdigest() == digest
            )
        trials = json.loads((Path(entry["directory"]) / "trials.json").read_text(encoding="utf-8"))
        assert len(trials) == entry["actual_trials"] == c["n"]
        assert [t["trial"] for t in trials] == list(range(c["n"]))
        labels = list(entry["metrics"])
        data = features(trials, labels, c["K"])
        counts = np.array([t["source_count"] for t in trials])
        data["correct_counter"] = (counts == c["K"]).astype(float)
        # 同一随机路径共享bootstrap种子，跨算法/知情/计数器比较保持试验配对。
        seed = 2026113040000 + c["seed_slot"]
        boot = boots(data, seed)
        current = summarize(c, key, labels, data, boot, counts)
        for j, row in enumerate(current):
            saved = entry["metrics"][labels[j]]
            row["pinv_trials"] = (
                sum(bool(t.get("info", {}).get(labels[j], {}).get("used_pinv")) for t in trials)
                if labels[j] == "MVDR"
                else None
            )
            row["grid_violations"] = 0
            if labels[j] in ("CBF", "MVDR", "MUSIC", "CNN"):
                step = 1 if labels[j] == "CNN" else 0.1
                for trial in trials:
                    grid_indices = np.asarray(trial["estimates"].get(labels[j], [])) / step
                    off_grid = np.any(abs(grid_indices - np.round(grid_indices)) > 1e-8)
                    row["grid_violations"] += int(off_grid)
                assert row["grid_violations"] == 0
            np.testing.assert_allclose(
                [
                    row["rmse"],
                    row["success"] / 100,
                    row["resolution"] / 100 if row["resolution"] is not None else np.nan,
                ],
                [
                    saved["rmse_mean"] if saved["rmse_mean"] is not None else np.nan,
                    saved["success_rate"],
                    saved["resolution_probability"]
                    if saved["resolution_probability"] is not None
                    else np.nan,
                ],
                atol=1e-10,
                rtol=1e-10,
            )
            assert row["n_valid"] == saved["num_valid"]
            for t in trials:
                if labels[j] in t["errors"]:
                    error_messages[(labels[j], t["errors"][labels[j]])] += 1
            anomalies.append(
                dict(
                    key=key,
                    algorithm=labels[j],
                    failed_trials=np.flatnonzero(data["success"][:, j] == 0).tolist(),
                    worst_trial=int(np.nanargmax(data["maximum"][:, j]))
                    if row["n_valid"]
                    else None,
                )
            )
        rows.extend(current)
        paired.extend(pair_rows(key, labels, current, boot))
        counters.append(
            dict(
                **c,
                key=key,
                theoretical_signal_rank=1 if c["kind"] == "rho" and c["value"] == 1 else c["K"],
                n_total=len(trials),
                accuracy=float(np.mean(counts == c["K"]) * 100),
                accuracy_ci=wilson(int(np.sum(counts == c["K"])), len(trials)),
                under=float(np.mean(counts < c["K"]) * 100),
                over=float(np.mean(counts > c["K"]) * 100),
                histogram=np.bincount(counts, minlength=16).tolist(),
            )
        )
        if c["case"] == "B":
            identity = json.dumps(
                {k: v for k, v in c.items() if k not in ("device", "index", "seed_slot")},
                sort_keys=True,
            )
            hardware_groups[identity].append((entry, data, counts))
        if c["case"] in ("C", "D", "E"):
            identity = json.dumps(
                {k: v for k, v in c.items() if k not in ("index", "known", "count_method", "cnn")},
                sort_keys=True,
            )
            paths[identity].append((entry, labels, current, boot))
        print("analyzed", i + 1, expected, key, flush=True)
    hardware_rows, hardware_paired = [], []
    for identity, blocks in hardware_groups.items():
        if len(blocks) != 20:
            assert protocol["phase"] == "pilot"
            continue
        blocks.sort(key=lambda b: b[0]["condition"]["device"])
        c = json.loads(identity)
        data = {name: np.concatenate([block[1][name] for block in blocks]) for name in blocks[0][1]}
        counts = np.concatenate([b[2] for b in blocks])
        labels = list(blocks[0][0]["metrics"])
        boot = boots(data, 2026113050000, hardware=True)
        key = "hardware_" + blocks[0][0]["key"]
        current = summarize(c, key, labels, data, boot, counts, hardware=True)
        hardware_rows.extend(current)
        hardware_paired.extend(pair_rows(key, labels, current, boot))
    path_paired, correct_counter_agreement = [], []
    for group in paths.values():
        baseline = next(
            g
            for g in group
            if g[0]["condition"]["count_method"] == "true" and not g[0]["condition"]["known"]
        )
        baseline_trials = None
        if baseline[0]["condition"]["case"] in ("D", "E"):
            baseline_trials = json.loads(
                (Path(baseline[0]["directory"]) / "trials.json").read_text(encoding="utf-8")
            )
        for entry, labels, current, boot in group:
            if entry["key"] == baseline[0]["key"]:
                continue
            if baseline_trials is not None:
                actual_trials = json.loads(
                    (Path(entry["directory"]) / "trials.json").read_text(encoding="utf-8")
                )
                checked, disagreements = 0, []
                for oracle, actual in zip(baseline_trials, actual_trials):
                    if actual["source_count"] != entry["condition"]["K"]:
                        continue
                    checked += 1
                    # 同一观测且K正确时，应与真K路径逐次一致；计时不在比较范围内。
                    if (
                        actual["estimates"] != oracle["estimates"]
                        or actual["errors"] != oracle["errors"]
                    ):
                        disagreements.append(actual["trial"])
                correct_counter_agreement.append(
                    dict(
                        key=entry["key"],
                        oracle_key=baseline[0]["key"],
                        checked_trials=checked,
                        disagreement_trials=disagreements,
                    )
                )
            for j, label in enumerate(labels):
                b = baseline[1].index(label)
                path_paired.append(
                    dict(
                        key=entry["key"],
                        reference_key=baseline[0]["key"],
                        algorithm=label,
                        success_difference_pp=current[j]["success"] - baseline[2][b]["success"],
                        success_difference_ci=interval(
                            boot["success"][:, j] - baseline[3]["success"][:, b]
                        ),
                        rmse_difference=current[j]["rmse"] - baseline[2][b]["rmse"],
                        rmse_difference_ci=interval(boot["rmse"][:, j] - baseline[3]["rmse"][:, b]),
                    )
                )
    for name, data in (
        ("metrics", rows),
        ("paired", paired),
        ("counter_metrics", counters),
        ("hardware_metrics", hardware_rows),
        ("hardware_paired", hardware_paired),
        ("path_paired", path_paired),
        ("anomalies", anomalies),
        ("correct_counter_agreement", correct_counter_agreement),
    ):
        write_json(output / f"{name}.json", data)
    write_json(
        output / "errors.json",
        [dict(algorithm=k[0], message=k[1], count=v) for k, v in error_messages.items()],
    )
    write_json(
        output / "summary.json",
        dict(
            conditions=len(entries),
            metric_rows=len(rows),
            estimates=sum(r["n_total"] for r in rows),
            execution_errors=sum(r["execution_errors"] for r in rows),
            count_errors=sum(r["count_errors"] for r in rows),
            hardware_groups=len(hardware_groups),
            path_pairs=len(path_paired),
            correct_counter_checked=sum(r["checked_trials"] for r in correct_counter_agreement),
            correct_counter_disagreements=sum(
                len(r["disagreement_trials"]) for r in correct_counter_agreement
            ),
            wall_seconds=sum(e["wall_seconds"] for e in entries),
            source_manifest_sha256=hashlib.sha256((root / "results.json").read_bytes()).hexdigest(),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        analyze(args.input, args.output)
