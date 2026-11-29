"""保存第二批精度失效的复核观测，并展示固定网格的近端射寻峰样例。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from audit_algorithm_round2 import reference_covariance
from run_algorithm_matrix import write_json
from threadpoolctl import threadpool_limits

from arena.core.config import ExperimentConfig
from arena.core.rng import RNGTree
from arena.core.runner.core import build_scene


def diagnose(root: Path, output: Path) -> None:
    """只重建已登记核验样本，既不追加性能试验，也不修改原始估计。"""
    output.mkdir(parents=True, exist_ok=False)
    records = []
    example = None
    for phase in ("formal", "confirm"):
        manifest = json.loads((root / phase / "results.json").read_text(encoding="utf-8"))
        indexed = {row["key"]: row for row in manifest}
        audit = json.loads((root / f"{phase}_audit/audit.json").read_text(encoding="utf-8"))
        scenes = {}
        saved = {}
        for row in audit["reference"]:
            entry = indexed[row["key"]]
            truth = np.sort(entry["condition"]["angles"])
            angles = np.sort(row["formal_angles"])
            if len(angles) == 2 and np.max(abs(angles - truth)) <= 1:
                continue
            key = (row["key"], row["trial"])
            if key not in saved:
                if row["key"] not in scenes:
                    config = ExperimentConfig.model_validate_json(
                        (Path(entry["directory"]) / "config.json").read_text(encoding="utf-8")
                    )
                    scenes[row["key"]] = (build_scene(config)[0], config.scenario.seed)
                scene, seed = scenes[row["key"]]
                obs = scene.generate(RNGTree(seed).for_trial(row["trial"]))
                path = output / f"{phase}_{row['key']}_{row['trial']}.npz"
                temporary = path.with_suffix(".tmp.npz")
                np.savez_compressed(temporary, X=obs.X, covariance=obs.covariance(), truth=truth)
                temporary.replace(path)
                saved[key] = str(path)
            records.append({"phase": phase, **row, "observation_file": saved[key]})
            if (
                phase == "formal"
                and row["key"] == "training_scale_163_C2_+30"
                and row["algorithm"] == "MUSIC"
                and row["trial"] != 0
            ):
                example = {**row, "observation_file": saved[key]}
    write_json(output / "performance_failures.json", records)
    assert example is not None
    with np.load(example["observation_file"], allow_pickle=False) as sample:
        grid = np.linspace(-90, 90, 1801)
        angles, spectrum = reference_covariance(sample["covariance"], 2, "music", grid)
    peaks = np.flatnonzero((spectrum[1:-1] > spectrum[:-2]) & (spectrum[1:-1] > spectrum[2:])) + 1
    positive = grid >= 75
    maximum = float(grid[positive][np.argmax(spectrum[positive])])
    example.update(
        positive_local_peaks=grid[peaks][grid[peaks] >= 75].tolist(),
        positive_region_maximum=maximum,
    )
    write_json(output / "near_endfire_example.json", example)
    write_json(
        output / "summary.json",
        {
            "failed_reference_rows": len(records),
            "observations": len(list(output.glob("*.npz"))),
            "selection": "已登记公式核验样本中最大配对角误差超过 1 度者；非全量失败观测",
        },
    )
    temporary = output / "plot_data.tmp.npz"
    np.savez_compressed(temporary, grid=grid, angles=angles, spectrum=spectrum)
    temporary.replace(output / "plot_data.npz")


def plot(output: Path, figures: Path) -> None:
    """独立绘图环境只读取冻结谱值，不重算估计。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    with np.load(output / "plot_data.npz", allow_pickle=False) as data:
        grid, angles, spectrum = data["grid"], data["angles"], data["spectrum"]
    plt.rcParams.update({"font.family": ["Microsoft YaHei", "DejaVu Sans"], "pdf.fonttype": 42})
    fig, axes = plt.subplots(1, 2, figsize=(12, 4))
    for ax in axes:
        ax.plot(grid, 10 * np.log10(np.maximum(spectrum, 1e-15)), label="MUSIC 固定网格谱")
        for i, truth in enumerate((-85, 85)):
            ax.axvline(truth, color="black", linestyle="--", label="真值" if i == 0 else None)
        ax.scatter(
            angles,
            np.interp(angles, grid, 10 * np.log10(spectrum)),
            marker="x",
            color="red",
            label="输出角度",
        )
        ax.set_xlabel("角度（°）")
        ax.set_ylabel("归一化谱（dB）")
        ax.grid(alpha=0.2)
    axes[1].set_xlim(75, 90)
    axes[0].legend(fontsize=9)
    fig.tight_layout()
    figures.mkdir(parents=True, exist_ok=True)
    fig.savefig(figures / "C2_peak_failure.pdf", bbox_inches="tight")
    fig.savefig(figures / "C2_peak_failure.png", bbox_inches="tight", dpi=150)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--figures", type=Path, required=True)
    parser.add_argument("--mode", choices=("data", "plot", "all"), default="all")
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        if args.mode != "plot":
            diagnose(args.input, args.output)
        if args.mode != "data":
            plot(args.output, args.figures)
