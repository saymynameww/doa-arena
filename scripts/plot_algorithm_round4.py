"""第四批性能图谱：误差强度、设备层级区间、故障知情与计数流水线。"""

from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import numpy as np

LABELS = ["CBF", "MVDR", "MUSIC", "Root-MUSIC", "LS-ESPRIT", "TLS-ESPRIT", "CNN"]
ANGLES = [[-10.35, 10.35], [-1.35, 1.65], [60.35, 63.35]]
NAMES = {
    "rmse": "条件 RMSE（°） ↓",
    "success": "全源成功率（%） ↑",
    "accuracy": "计数正确率（%） ↑",
}
ERRORS = {
    "gain": "增益标准差",
    "phase": "相位标准差（°）",
    "position": "位置标准差（λ）",
    "coupling": "互耦强度",
}


def save(fig: Any, output: Path, name: str) -> None:
    """同时输出可嵌入Markdown的PNG与矢量PDF。"""
    import matplotlib.pyplot as plt

    output.mkdir(parents=True, exist_ok=True)
    fig.savefig(output / f"{name}.pdf", bbox_inches="tight")
    fig.savefig(output / f"{name}.png", bbox_inches="tight", dpi=180)
    plt.close(fig)


def lines(
    output: Path,
    name: str,
    panels: list[tuple],
    metric: str,
    labels: list[str],
    columns: int = 2,
    categorical: bool = False,
) -> None:
    """使用固定算法颜色、线型及点型；类别横轴只画点与区间。"""
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(
        math.ceil(len(panels) / columns),
        columns,
        figsize=(5.4 * columns, 3.1 * math.ceil(len(panels) / columns)),
        squeeze=False,
    )
    for ax, (caption, xlabel, records, ticks) in zip(axes.ravel(), panels):
        for j, label in enumerate(labels):
            selected = sorted([r for r in records if r["algorithm"] == label], key=lambda r: r["x"])
            x = np.array([r["x"] for r in selected], float)
            if categorical:
                x += (j - (len(labels) - 1) / 2) * 0.07
            y = np.array([r[metric] for r in selected], float)
            color = plt.get_cmap("tab10")(
                LABELS.index(label.split(" / ")[0]) if label.split(" / ")[0] in LABELS else j
            )
            if "已知" in label:
                style = "--"
            elif any("已知" in item for item in labels):
                style = "-"
            else:
                style = ["-", "--", "-.", ":"][j % 4]
            ax.plot(
                x,
                y,
                color=color,
                linestyle="none" if categorical else style,
                marker=["o", "s", "^", "v", "D", "P", "X"][j % 7],
                markersize=3,
                markerfacecolor="white" if "已知" in label else color,
                label=label,
            )
            if selected and metric + "_ci" in selected[0]:
                bounds = np.array([r[metric + "_ci"] for r in selected], float)
                if categorical:
                    ax.vlines(x, bounds[:, 0], bounds[:, 1], color=color, alpha=0.6, linewidth=0.8)
                else:
                    ax.fill_between(x, bounds[:, 0], bounds[:, 1], color=color, alpha=0.08)
        ax.set_xlabel(caption + "\n" + xlabel)
        ax.set_ylabel(NAMES[metric])
        if ticks:
            ax.set_xticks(range(len(ticks)), ticks, rotation=20 if len(ticks) > 5 else 0)
        else:
            ax.set_xticks(sorted({r["x"] for r in records}))
        if metric == "rmse":
            ax.set_yscale("symlog", linthresh=0.01)
            ax.set_ylim(bottom=0)
        else:
            ax.set_ylim(-3, 103)
        ax.grid(alpha=0.18)
    for ax in axes.ravel()[len(panels) :]:
        ax.set_visible(False)
    handles, legend = axes.ravel()[0].get_legend_handles_labels()
    fig.legend(
        handles, legend, loc="upper center", ncol=min(7, len(labels)), frameon=False, fontsize=8
    )
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    save(fig, output, name)


def heatmaps(
    output: Path,
    name: str,
    panels: list[tuple],
    metric: str,
    xticks: list[int],
    yticks: list[int],
    columns: int = 4,
) -> None:
    """固定概率色标，条件RMSE采用对数归一化，缺失值明确留白。"""
    import matplotlib.pyplot as plt
    from matplotlib.colors import LogNorm, Normalize

    rows = math.ceil(len(panels) / columns)
    fig, axes = plt.subplots(rows, columns, figsize=(3.3 * columns, 2.8 * rows), squeeze=False)
    norm = LogNorm(0.001, 180) if metric == "rmse" else Normalize(0, 100)
    cmap = "viridis_r" if metric == "rmse" else "viridis"
    for ax, (caption, values) in zip(axes.ravel(), panels):
        values = np.array(values, float)
        im = ax.imshow(values, norm=norm, cmap=cmap, aspect="auto")
        for iy, ix in np.ndindex(values.shape):
            if not np.isfinite(values[iy, ix]):
                ax.text(ix, iy, "—", ha="center", va="center", fontsize=8, color="gray")
            else:
                v = values[iy, ix]
                ax.text(
                    ix,
                    iy,
                    f"{v:.2g}" if metric == "rmse" else f"{v:.0f}",
                    ha="center",
                    va="center",
                    fontsize=8,
                    color="white"
                    if (float(norm(v)) > 0.55 if metric == "rmse" else float(norm(v)) < 0.45)
                    else "black",
                )
        ax.set_xticks(range(len(xticks)), xticks)
        ax.set_yticks(range(len(yticks)), yticks)
        ax.set_xlabel(caption + "\n快拍数 N")
        ax.set_ylabel("参考 SNR（dB）")
    for ax in axes.ravel()[len(panels) :]:
        ax.set_visible(False)
    fig.tight_layout(rect=(0, 0, 0.94, 1))
    bar = fig.colorbar(im, ax=axes.ravel().tolist(), fraction=0.018, pad=0.02)
    bar.set_label(NAMES[metric])
    save(fig, output, name)


def generate(root: Path, output: Path, family: str) -> None:
    """从冻结统计文件生成全套或指定组图，避免重新计算实验。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update(
        {
            "font.family": ["Microsoft YaHei", "DejaVu Sans"],
            "font.size": 9,
            "pdf.fonttype": 42,
            "axes.spines.top": False,
            "axes.spines.right": False,
        }
    )
    stats = root / "formal_stats"
    data = json.loads((stats / "metrics.json").read_text(encoding="utf-8"))
    counters = json.loads((stats / "counter_metrics.json").read_text(encoding="utf-8"))
    if family in ("all", "A"):
        for kind, xlabel in ERRORS.items():
            panels = []
            for snr in (0, 10, 20):
                for angles in ANGLES:
                    chosen = [
                        dict(r, x=r["value"])
                        for r in data
                        if r["case"] == "A"
                        and r["kind"] in ("none", kind)
                        and r["snr"] == snr
                        and r["angles"] == angles
                    ]
                    panels.append((f"{angles}° · SNR={snr} dB", xlabel, chosen, None))
            for metric in ("rmse", "success"):
                lines(output, f"A_{kind}_{metric}", panels, metric, LABELS, 3)
    if family in ("all", "B"):
        hardware = json.loads((stats / "hardware_metrics.json").read_text(encoding="utf-8"))
        kinds = ["none", "gain", "phase", "position"]
        panels = [
            (
                f"{angles}° · SNR={snr} dB",
                "硬件误差",
                [
                    dict(r, x=kinds.index(r["kind"]))
                    for r in hardware
                    if r["snr"] == snr and r["angles"] == angles
                ],
                ["无误差", "增益0.1", "相位5°", "位置0.025λ"],
            )
            for snr in (10, 20)
            for angles in ANGLES[:2]
        ]
        for metric in ("rmse", "success"):
            lines(output, f"B_hardware_{metric}", panels, metric, LABELS, categorical=True)
    if family in ("all", "C"):
        for mode in ("zero", "noise_only"):
            panels = []
            for snr in (0, 10, 20):
                for angles in ANGLES[:2]:
                    chosen = [
                        dict(
                            r,
                            x=r["value"],
                            algorithm=r["algorithm"] + (" / 已知" if r["known"] else ""),
                        )
                        for r in data
                        if r["case"] == "C"
                        and r["mode"] == mode
                        and r["snr"] == snr
                        and r["angles"] == angles
                    ]
                    baseline = [
                        dict(r, x=0)
                        for r in data
                        if r["case"] == "A"
                        and r["kind"] == "none"
                        and r["snr"] == snr
                        and r["angles"] == angles
                    ]
                    chosen += baseline + [
                        dict(r, algorithm=r["algorithm"] + " / 已知")
                        for r in baseline
                        if r["algorithm"] in LABELS[:3]
                    ]
                    panels.append((f"{angles}° · SNR={snr} dB", "故障阵元数", chosen, None))
            for metric in ("rmse", "success"):
                lines(
                    output,
                    f"C_{mode}_{metric}",
                    panels,
                    metric,
                    LABELS + [s + " / 已知" for s in LABELS[:3]],
                )
    if family in ("all", "D"):
        ns, snrs = [8, 16, 32, 200, 1000], [-5, 0, 10, 20]
        panels = []
        for method in ("mdl", "aic"):
            for k in (1, 2, 4, 8):
                values = [
                    [
                        next(
                            r["accuracy"]
                            for r in counters
                            if r["case"] == "D"
                            and r["K"] == k
                            and r["count_method"] == method
                            and r["N"] == n
                            and r["snr"] == snr
                        )
                        for n in ns
                    ]
                    for snr in snrs
                ]
                panels.append((f"K={k} · {method.upper()}", values))
        heatmaps(output, "D_counter", panels, "accuracy", ns, snrs)
        for k in (1, 2, 4, 8):
            for metric in ("rmse", "success"):
                panels = []
                for method in ("true", "mdl", "aic"):
                    for label in LABELS[:6]:
                        values = [
                            [
                                next(
                                    r[metric]
                                    for r in data
                                    if r["case"] == "D"
                                    and r["K"] == k
                                    and r["count_method"] == method
                                    and r["algorithm"] == label
                                    and r["N"] == n
                                    and r["snr"] == snr
                                )
                                for n in ns
                            ]
                            for snr in snrs
                        ]
                        panels.append((f"{label} · {method.upper()}", values))
                heatmaps(output, f"D_K{k}_{metric}", panels, metric, ns, snrs, 6)
    if family in ("all", "E"):
        states = [
            ("none", 0),
            ("phase", 5),
            ("position", 0.025),
            ("coupling", 0.5),
            ("zero", 2),
            ("noise_only", 2),
            ("rho", 0.5),
            ("rho", 0.9),
            ("rho", 1),
        ]
        ticks = ["理想", "相位5°", "位置误差", "互耦", "置零2", "仅噪声2", "ρ=.5", "ρ=.9", "ρ=1"]
        panels = [
            (
                f"{angles}° · SNR={snr} dB",
                "场景",
                [
                    dict(
                        r,
                        x=states.index((r["kind"], r["value"])),
                        algorithm=r["count_method"].upper(),
                    )
                    for r in counters
                    if r["case"] == "E"
                    and r["count_method"] != "true"
                    and r["snr"] == snr
                    and r["angles"] == angles
                ],
                ticks,
            )
            for snr in (0, 20)
            for angles in ANGLES[:2]
        ]
        lines(output, "E_counter", panels, "accuracy", ["MDL", "AIC"], categorical=True)
        for method in ("true", "mdl", "aic"):
            panels = [
                (
                    f"{angles}° · SNR={snr} dB",
                    "场景",
                    [
                        dict(r, x=states.index((r["kind"], r["value"])))
                        for r in data
                        if r["case"] == "E"
                        and r["count_method"] == method
                        and r["snr"] == snr
                        and r["angles"] == angles
                    ],
                    ticks,
                )
                for snr in (0, 20)
                for angles in ANGLES[:2]
            ]
            for metric in ("rmse", "success"):
                lines(output, f"E_{method}_{metric}", panels, metric, LABELS[:6], categorical=True)
    if family in ("all", "F"):
        noise = json.loads((root / "noise" / "metrics.json").read_text(encoding="utf-8"))
        panels = [
            (
                f"纯噪声 K=0 · 方差={v}",
                "快拍数 N",
                [
                    dict(
                        r,
                        algorithm=r["method"].upper(),
                        x=[8, 16, 32, 200, 1000].index(r["N"]),
                        accuracy=100 * (1 - r["false_positive"]),
                    )
                    for r in noise
                    if r["variance"] == v
                ],
                [8, 16, 32, 200, 1000],
            )
            for v in (0.01, 1, 100)
        ]
        lines(output, "F_noise", panels, "accuracy", ["MDL", "AIC"], 3, categorical=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--family", default="all", choices=["all", "A", "B", "C", "D", "E", "F"])
    args = parser.parse_args()
    generate(args.input, args.output, args.family)
