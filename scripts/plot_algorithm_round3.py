"""第三批图谱：从冻结统计重建各组曲线，不运行或修改算法。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

BASE = ["CBF", "MVDR", "MUSIC", "Root-MUSIC", "LS-ESPRIT", "TLS-ESPRIT", "CNN"]
ANGLES = [[-10.35, 10.35], [-1.35, 1.65]]
NAMES = {
    "rmse": "RMSE（°） ↓",
    "success": "全源成功率（%） ↑",
    "weak_success": "弱源定位成功率（%） ↑",
    "strong_success": "强源定位成功率（%） ↑",
    "p95_max_error": "最大角误差 P95（°） ↓",
}


def draw(output: Path, name: str, panels: list, metric: str, labels: list[str]) -> None:
    """每个子图保留独立物理条件，概率与误差使用不同纵轴。"""
    import matplotlib.pyplot as plt

    fig, axes = plt.subplots(len(panels) // 2, 2, figsize=(12, 3.1 * len(panels) // 2))
    for ax, (title, xlabel, data) in zip(axes.ravel(), panels):
        for j, label in enumerate(labels):
            selected = sorted((r for r in data if r["algorithm"] == label), key=lambda r: r["x"])
            x = [r["x"] for r in selected]
            y = [r[metric] if r[metric] is not None else np.nan for r in selected]
            (line,) = ax.plot(
                x,
                y,
                marker=["o", "s", "^", "v", "D", "P", "X"][j],
                linestyle=["-", "--", "-.", ":", "--", "-.", "-"][j],
                markersize=3.5,
                label=label,
            )
            if selected and metric + "_ci" in selected[0]:
                bounds = np.array([r[metric + "_ci"] for r in selected], dtype=float)
                ax.fill_between(x, bounds[:, 0], bounds[:, 1], color=line.get_color(), alpha=0.1)
        ax.set_title(title, fontsize=10)
        ax.set_xlabel(xlabel)
        ax.set_ylabel(NAMES[metric])
        ax.set_xticks(sorted({r["x"] for r in data}))
        if metric in ("rmse", "p95_max_error"):
            ax.set_yscale("symlog", linthresh=0.01)
            ax.set_ylim(bottom=0)
        else:
            ax.set_ylim(-3, 103)
        ax.grid(alpha=0.2)
    fig.legend(
        *axes.ravel()[0].get_legend_handles_labels(),
        loc="upper center",
        ncol=len(labels),
        frameon=False,
    )
    fig.tight_layout(rect=(0, 0, 1, 0.965))
    output.mkdir(parents=True, exist_ok=True)
    fig.savefig(output / f"{name}.pdf", bbox_inches="tight")
    fig.savefig(output / f"{name}.png", bbox_inches="tight", dpi=150)
    plt.close(fig)


def generate(source: Path, output: Path, family: str) -> None:
    """允许逐组重绘；复用的等功率、K=2和M=8/16对照不增加样本数。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update(
        {
            "font.family": ["Microsoft YaHei", "DejaVu Sans"],
            "font.size": 10,
            "pdf.fonttype": 42,
            "axes.spines.top": False,
            "axes.spines.right": False,
        }
    )
    rows = json.loads(source.read_text(encoding="utf-8"))
    if family in ("all", "A"):
        for anchor in ("strong", "weak"):
            for strong in (0, 1):
                panels = []
                for snr in (-5, 5, 15, 25):
                    for angles in ANGLES:
                        data = []
                        for r in rows:
                            if (
                                r["case"] != "A"
                                or r["angles"] != angles
                                or r["snr"] != snr
                                or not (
                                    r["delta"] == 0
                                    or (r["group"] == anchor and r["strong"] == strong)
                                )
                            ):
                                continue
                            data.append(
                                dict(
                                    r,
                                    x=r["delta"],
                                    strong_success=r["source_success"][strong],
                                    strong_success_ci=r["source_success_ci"][strong],
                                    weak_success=r["source_success"][1 - strong],
                                    weak_success_ci=r["source_success_ci"][1 - strong],
                                )
                            )
                        title = f"{angles}° · 参考 SNR={snr} dB"
                        panels.append((title, "强弱功率差 Δ（dB）", data))
                for metric in ("rmse", "success", "strong_success", "weak_success"):
                    draw(output, f"A_{anchor}_{strong}_{metric}", panels, metric, BASE)
    if family in ("all", "B"):
        for budget in ("per_source", "total"):
            panels = []
            for snr in (0, 10, 20):
                for n in (32, 200):
                    data = [
                        dict(r, x=r["K"])
                        for r in rows
                        if r["case"] == "B"
                        and r["snr"] == snr
                        and r["N"] == n
                        and (r["group"] == budget or r["K"] == 2)
                        and r["algorithm"] != "CNN"
                    ]
                    panels.append((f"N={n} · 参考 SNR={snr} dB", "信源数 K", data))
            for metric in ("rmse", "success"):
                draw(output, f"B_{budget}_{metric}", panels, metric, BASE[:-1])
    if family in ("all", "C"):
        for geometry in ("spacing", "aperture"):
            panels = []
            for snr in (-5, 5, 15, 25):
                for angles in ANGLES:
                    data = [
                        dict(r, x=r["M"])
                        for r in rows
                        if r.get("angles") == angles
                        and r["snr"] == snr
                        and r["algorithm"] != "CNN"
                        and (
                            (r["case"] == "C" and (r["group"] == geometry or r["M"] == 8))
                            or (geometry == "spacing" and r["case"] == "A" and r["delta"] == 0)
                        )
                    ]
                    panels.append((f"{angles}° · 每源 SNR={snr} dB", "阵元数 M", data))
            for metric in ("rmse", "success"):
                draw(output, f"C_{geometry}_{metric}", panels, metric, BASE[:-1])
    if family in ("all", "D"):
        panels = []
        for region, title in (
            ("central", "中心角域 [−60,60]°"),
            ("wide", "宽角域 [−85,85]°"),
            ("positive", "正端射角域 [60,85]°"),
            ("negative", "负端射角域 [−85,−60]°"),
        ):
            data = [dict(r, x=r["snr"]) for r in rows if r["case"] == "D" and r["group"] == region]
            panels.append((title, "每源 SNR（dB）", data))
        for metric in ("rmse", "success", "p95_max_error"):
            draw(output, f"D_{metric}", panels, metric, BASE)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--family", choices=["all", "A", "B", "C", "D"], default="all")
    args = parser.parse_args()
    generate(args.input, args.output, args.family)
