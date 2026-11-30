"""成本研究汇总与图表，原始失败和漂移不删除。"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from matplotlib.ticker import NullLocator
from run_algorithm_matrix import write_json


def summarize(root: Path) -> dict:
    """以运行块统计漂移，调用分位数不混作端到端分位数。"""
    grouped = defaultdict(list)
    raw = json.loads((root / "steady.json").read_text(encoding="utf-8"))
    for row in raw:
        grouped[tuple(row[k] for k in ("label", "m", "n", "step", "device", "cache"))].append(row)
    rows = []
    for key, blocks in grouped.items():
        values = np.array([call["ms"] for block in blocks for call in block["calls"]])
        medians = [float(np.median([c["ms"] for c in b["calls"]])) for b in blocks]
        means = np.array([np.mean([c["ms"] for c in b["calls"]]) for b in blocks])
        covariance = [v for b in blocks for v in b["covariance_ms"] if v is not None]
        rows.append(
            dict(zip(("label", "m", "n", "step", "device", "cache"), key))
            | dict(
                count=len(values),
                errors=sum(bool(c["error"]) for b in blocks for c in b["calls"]),
                mean_ms=float(values.mean()),
                median_ms=float(np.median(values)),
                p95_ms=float(np.percentile(values, 95)),
                block_medians_ms=medians,
                block_means_ms=means.tolist(),
                mean_t95_halfwidth_ms=float(2.776445 * means.std(ddof=1) / np.sqrt(len(means))),
                drift=float(max(medians) / min(medians) - 1),
                covariance_mean_ms=float(np.mean(covariance)) if covariance else None,
                configure_mean_ms=float(np.mean([b["init_ms"] for b in blocks])),
                output_identical=all(b["output_identical"] for b in blocks),
            )
        )
    assert len(rows) == 116 and all(r["count"] == 1000 for r in rows)
    startup = json.loads((root / "startup.json").read_text(encoding="utf-8"))
    e2e = json.loads((root / "end_to_end.json").read_text(encoding="utf-8"))
    assert len(startup) == 40 and len(e2e) == 95 and sum(r["trials"] for r in e2e) == 1900
    return dict(
        rows=rows, drift_count=sum(r["drift"] > 0.2 for r in rows), startup=startup, end_to_end=e2e
    )


def figures(summary: dict, output: Path) -> None:
    """固定绘图规则，均值与中位数共用颜色、线型区分。"""
    output.mkdir(parents=True, exist_ok=True)
    plt.rcParams.update({"font.size": 10, "pdf.fonttype": 42, "savefig.bbox": "tight"})
    rows = summary["rows"]
    labels = ["CBF", "MVDR", "MUSIC", "Root-MUSIC", "LS-ESPRIT", "TLS-ESPRIT"]
    for factor, xlabel in (("m", "M"), ("n", "N"), ("step", "Grid step (deg)")):
        fig, axes = plt.subplots(1, 2, figsize=(11, 4), layout="constrained")
        for ax, cache in zip(axes, ("cold", "warm")):
            for color, label in enumerate(labels if factor != "step" else labels[:3]):
                selected = [
                    r
                    for r in rows
                    if r["label"] == label
                    and r["cache"] == cache
                    and (factor == "m" or r["m"] == 16)
                    and (factor == "n" or r["n"] == 200)
                    and (factor == "step" or r["step"] == 0.1)
                ]
                selected.sort(key=lambda r: r[factor])
                for metric, style in (("mean_ms", "-"), ("median_ms", "--")):
                    ax.plot(
                        [r[factor] for r in selected],
                        [r[metric] for r in selected],
                        style,
                        color=f"C{color}",
                        marker="o",
                        ms=3,
                        label=label if metric == "mean_ms" else None,
                    )
            ax.set(
                xlabel=xlabel,
                ylabel="Estimate time (ms) ↓",
                yscale="log",
                xscale="log",
                title=f"{cache} covariance; solid mean / dashed median",
            )
            ax.grid(alpha=0.2)
            ticks = sorted({r[factor] for r in selected})
            ax.set_xticks(ticks, [f"{v:g}" for v in ticks])
            ax.xaxis.set_minor_locator(NullLocator())
        axes[1].legend(fontsize=8)
        for suffix in ("png", "pdf"):
            fig.savefig(output / f"cost_{factor}.{suffix}", dpi=180)
        plt.close(fig)
    fig, ax = plt.subplots(figsize=(7, 4), layout="constrained")
    for color, device in enumerate(("cpu", "cuda")):
        selected = sorted(
            [r for r in rows if r["label"] == "CNN" and r["device"] == device], key=lambda r: r["n"]
        )
        for metric, style in (("mean_ms", "-"), ("median_ms", "--"), ("p95_ms", ":")):
            ax.plot(
                [r["n"] for r in selected],
                [r[metric] for r in selected],
                style,
                marker="o",
                color=f"C{color}",
                label=f"{device.upper()} {metric.removesuffix('_ms')}",
            )
    ax.set(
        xlabel="N",
        ylabel="CNN batch=1 time (ms) ↓",
        xscale="log",
        title="Original feature + transfer + FP32 inference + decode",
    )
    ax.legend(fontsize=8)
    ax.grid(alpha=0.2)
    ax.set_xticks([32, 200, 1000, 4096], ["32", "200", "1000", "4096"])
    ax.xaxis.set_minor_locator(NullLocator())
    for suffix in ("png", "pdf"):
        fig.savefig(output / f"cost_cnn.{suffix}", dpi=180)
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    result = summarize(args.input)
    write_json(args.output / "summary.json", result)
    figures(result, args.output)
    print(json.dumps(dict(drift_count=result["drift_count"], rows=len(result["rows"]))))
