"""第二批性能图谱；从独立统计生成曲线与逐点区间。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

BASE = ["CBF", "MVDR", "MUSIC", "Root-MUSIC", "LS-ESPRIT", "TLS-ESPRIT", "CNN"]
GROUPS = ["arena_default", "training_scale"]
NAMES = {"rmse": "RMSE（°） ↓", "success": "成功率（%） ↑", "resolution": "分辨概率（%） ↑"}


def draw(
    rows: list[dict],
    output: Path,
    name: str,
    panels: list[list[dict]],
    labels: list[str],
    metric: str,
    columns: int,
) -> None:
    """各子图显示同一指标，阴影为逐点 95% 区间。"""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    count = len(panels) // columns
    fig, axes = plt.subplots(count, columns, figsize=(6 * columns, 3.1 * count), squeeze=False)
    for panel, ax in zip(panels, axes.ravel()):
        specification = panel[0]
        selected = panel[1:]
        x_values = sorted({r["x"] for r in selected})
        for j, label in enumerate(labels):
            data = sorted([r for r in selected if r["algorithm"] == label], key=lambda r: r["x"])
            x = [r["x"] for r in data]
            y = [r[metric] if r[metric] is not None else np.nan for r in data]
            lo = [
                r[metric + "_ci"][0] if r[metric + "_ci"][0] is not None else np.nan for r in data
            ]
            hi = [
                r[metric + "_ci"][1] if r[metric + "_ci"][1] is not None else np.nan for r in data
            ]
            (line,) = ax.plot(
                x,
                y,
                marker=["o", "s", "^", "v", "D", "P", "X"][j % 7],
                linestyle=["-", "--", "-.", ":", "--", "-.", "-"][j % 7],
                markersize=3.5,
                label=label,
            )
            ax.fill_between(x, lo, hi, color=line.get_color(), alpha=0.10, linewidth=0)
        ax.set_title(specification["title"], fontsize=10)
        ax.set_xlabel(specification["xlabel"])
        ax.set_ylabel(NAMES[metric])
        if specification.get("logx"):
            ax.set_xscale("log", base=2)
        ax.set_xticks(x_values)
        ax.set_xticklabels(specification.get("ticks", [f"{v:g}" for v in x_values]))
        if metric == "rmse":
            ax.set_yscale("symlog", linthresh=0.01)
            ax.set_ylim(bottom=0)
        else:
            ax.set_ylim(-3, 103)
        ax.grid(alpha=0.2)
    fig.legend(
        *axes[0, 0].get_legend_handles_labels(),
        loc="upper center",
        ncol=min(7, len(labels)),
        frameon=False,
        bbox_to_anchor=(0.5, 1),
    )
    fig.tight_layout(rect=(0, 0, 1, 0.965))
    output.mkdir(parents=True, exist_ok=True)
    fig.savefig(output / (name + ".pdf"), bbox_inches="tight")
    fig.savefig(output / (name + ".png"), bbox_inches="tight", dpi=150)
    plt.close(fig)


def generate(source: Path, output: Path, family: str) -> None:
    """可按 A/B/C/D 单独重建，不重新运行算法。"""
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
        for group in GROUPS:
            panels = []
            for snr in (-10, 0, 10, 20):
                for angles in ([-10.35, 10.35], [-1.35, 1.65]):
                    data = [
                        dict(r, x=r["N"])
                        for r in rows
                        if r["case"] == "A"
                        and r["group"] == group
                        and r["snr"] == snr
                        and r["angles"] == angles
                    ]
                    panels.append(
                        [
                            {
                                "title": f"{angles}° · SNR={snr} dB",
                                "xlabel": "快拍数 N",
                                "logx": True,
                            },
                            *data,
                        ]
                    )
            for metric in ("rmse", "success"):
                draw(rows, output, f"A_{group}_{metric}", panels, BASE, metric, 2)
    if family in ("all", "B"):
        for group in GROUPS:
            panels = []
            for snr in (-5, 5, 15, 25):
                for center in (0.25, 60.25, 80.25):
                    data = [
                        dict(r, x=r["gap"])
                        for r in rows
                        if r["case"] == "B"
                        and r["group"] == group
                        and r["snr"] == snr
                        and r["center"] == center
                    ]
                    panels.append(
                        [
                            {
                                "title": f"中心 {center}° · SNR={snr} dB",
                                "xlabel": "角度间隔 Δθ（°）",
                            },
                            *data,
                        ]
                    )
            for metric in ("resolution", "success"):
                draw(rows, output, f"B_{group}_{metric}", panels, BASE, metric, 3)
    if family in ("all", "C"):
        for case, snrs, variable in [
            ("C1", (10, 20, 30), "offset"),
            ("C2", (0, 10, 20, 30), "alpha"),
        ]:
            panels = []
            for snr in snrs:
                for group in GROUPS:
                    data = [
                        dict(r, x=r[variable])
                        for r in rows
                        if r["case"] == case and r["group"] == group and r["snr"] == snr
                    ]
                    panels.append(
                        [
                            {
                                "title": f"{group} · SNR={snr} dB",
                                "xlabel": "共同偏移（°）"
                                if case == "C1"
                                else "真值 [−α,+α] 的 α（°）",
                            },
                            *data,
                        ]
                    )
            for metric in ("rmse",) if case == "C1" else ("rmse", "success"):
                draw(rows, output, f"{case}_{metric}", panels, BASE, metric, 2)
    if family in ("all", "D"):
        for base in ("MUSIC", "Root-MUSIC", "LS-ESPRIT", "TLS-ESPRIT"):
            panels = []
            labels = [
                base,
                *[base + "/" + suffix for suffix in ("FSS-L12", "FBSS-L12", "FB-auto-L16")],
            ]
            for snr in (0, 10, 20):
                for phase in (0, 90):
                    for group in GROUPS:
                        data = [
                            dict(r, x=[0, 0.5, 0.9, 0.99, 1].index(r["rho"]))
                            for r in rows
                            if r["case"] == "D"
                            and r["group"] == group
                            and r["snr"] == snr
                            and (r["phase_deg"] == phase or r["rho"] == 0)
                            and r["algorithm"] in labels
                        ]
                        panels.append(
                            [
                                {
                                    "title": f"{group} · {snr} dB · φ={phase}°",
                                    "xlabel": "相关幅度 ρ（类别间距）",
                                    "ticks": ["0", ".5", ".9", ".99", "1"],
                                },
                                *data,
                            ]
                        )
            for metric in ("rmse", "success"):
                draw(rows, output, f"D_{base}_{metric}", panels, labels, metric, 2)
        panels = []
        pairs = [
            (0, 0),
            (0.5, 0),
            (0.5, 90),
            (0.9, 0),
            (0.9, 90),
            (0.99, 0),
            (0.99, 90),
            (1, 0),
            (1, 90),
        ]
        for snr in (0, 10, 20):
            for group in GROUPS:
                data = [
                    dict(r, x=pairs.index((r["rho"], r["phase_deg"])))
                    for r in rows
                    if r["case"] == "D"
                    and r["group"] == group
                    and r["snr"] == snr
                    and r["algorithm"] in BASE
                ]
                panels.append(
                    [
                        {
                            "title": f"{group} · SNR={snr} dB",
                            "xlabel": "(ρ, φ°)",
                            "ticks": [f"{a:g}\n{b}" for a, b in pairs],
                        },
                        *data,
                    ]
                )
        for metric in ("rmse", "success"):
            draw(rows, output, f"D_baselines_{metric}", panels, BASE, metric, 2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--family", choices=["all", "A", "B", "C", "D"], default="all")
    args = parser.parse_args()
    generate(args.input, args.output, args.family)
