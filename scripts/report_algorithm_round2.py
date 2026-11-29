"""从第二批统计产物生成可追溯数值表和图谱索引。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from plot_algorithm_round2 import BASE, GROUPS


def value(row: dict, metric: str = "rmse") -> str:
    """点估计和逐点区间同时展示。"""
    if row[metric] is None:
        return "不可定义"
    low, high = row[metric + "_ci"]
    return (
        f"{row[metric]:.3f} [{low:.3f}, {high:.3f}]"
        if low is not None
        else f"{row[metric]:.3f} [不可定义]"
    )


def write_report(root: Path, figures: Path, destination: Path) -> None:
    """所有数值均来自冻结结果，不以经验预期填表。"""
    formal = json.loads((root / "formal_stats/metrics.json").read_text(encoding="utf-8"))
    confirm = json.loads((root / "confirm_stats/metrics.json").read_text(encoding="utf-8"))
    summary = json.loads((root / "formal_stats/summary.json").read_text(encoding="utf-8"))
    independent = json.loads((root / "formal_audit/summary.json").read_text(encoding="utf-8"))
    prefix = "figures/" + figures.name + "/"
    text = f"""# 第二批算法性能图谱：有限快拍、分辨、角域与相关性

日期：2026-11-29。
评分 v2。
正式矩阵 {summary["conditions"]} 条件，每条件 500 次；
另有 8 条件各 2,000 次独立复核。
两批不合并，不替换首批结果。
协议见 [第二批报告](milestones/ALGORITHM_ROUND2_20261129.md)。

本批完成了有限快拍、分辨边界、网格/角域及相关性矩阵。
传统配置的独立公式核验通过，同时保留近端射、相干和小样本下的精度失效。
CNN 的功率尺度敏感和部分长尾错误仍然存在。
具体数值、配对区间及解释见 [验证报告第 3 节](milestones/ALGORITHM_ROUND2_20261129.md)。

## 如何读图

RMSE ↓、成功率 ↑、分辨概率 ↑。
曲线阴影为逐点 95% 区间：概率用 Wilson，RMSE 用 2,000 次试验级 bootstrap。
RMSE 使用 symlog（0.01°内线性），保留真实零值；
零宽 bootstrap 区间不等于证明总体误差为零。
分辨概率基于半间隔判据，近端射大角间隔时可能过于宽松，必须结合成功率/RMSE。

同条件算法共享观测；
arena_default 为噪声功率固定 1，training_scale 为信源功率固定 1。
图中训练范围外条件并未被剔除。
CNN 训练元信息为 N=200、SNR −10～20 dB、整数角网格、间隔至少 3°；
快拍数变化、亚网格、近源及相关信源须带限制解释。

本批执行错误 {summary["execution_errors"]}，
数量错误 {summary["count_errors"]}，
输出网格违规 {summary["grid_violations"]}。
这是执行/接口检查，不等于所有条件精度达标。
独立公式检查 {independent["reference_checks"]} 项，
原容差未通过 {independent["reference_failures"]} 项；
具体分类见验证报告，未把超差自动算作算法缺陷。

## A：有限快拍

N 横轴使用对数位置，但显示真实 N。两个角度组均离 0.1°网格，避免网格真值零误差掩盖快拍效应。

"""
    for group in GROUPS:
        text += f"""### {group}

![A RMSE]({prefix}A_{group}_rmse.png)

[成功率图]({prefix}A_{group}_success.png) · [RMSE PDF]({prefix}A_{group}_rmse.pdf)

"""
    text += """20 dB、[−10.35,10.35]°、训练尺度协议：每格为 RMSE 及 95% 区间。

| 配置 | N=8 | N=16 | N=200 | N=1000 |
|---|---:|---:|---:|---:|
"""
    for label in BASE:
        selected = [
            next(
                r
                for r in formal
                if r["case"] == "A"
                and r["group"] == "training_scale"
                and r["angles"] == [-10.35, 10.35]
                and r["snr"] == 20
                and r["N"] == n
                and r["algorithm"] == label
            )
            for n in [8, 16, 200, 1000]
        ]
        text += "| " + label + " | " + " | ".join(value(r) for r in selected) + " |\n"
    text += """
## B：分辨边界

同一角度间隔在不同中心角不具有同样的空间频率间隔。曲线非单调时保留原点，不强制拟合单调边界。

"""
    for group in GROUPS:
        text += f"""![B 分辨概率]({prefix}B_{group}_resolution.png)

[成功率图]({prefix}B_{group}_success.png) · [分辨概率 PDF]({prefix}B_{group}_resolution.pdf)

"""
    for threshold in (50, 90):
        text += f"""25 dB、训练尺度协议下，
**实际扫描点**中分辨概率≥{threshold}%的间隔集合（°）。
这是描述性阈值，不是正确性通过标准；空集不外推成无限大分辨阈值。

| 配置 | 中心 0.25° | 中心 60.25° | 中心 80.25° |
|---|---|---|---|
"""
        for label in BASE:
            cells = []
            for center in [0.25, 60.25, 80.25]:
                gaps = sorted(
                    r["gap"]
                    for r in formal
                    if r["case"] == "B"
                    and r["group"] == "training_scale"
                    and r["snr"] == 25
                    and r["center"] == center
                    and r["algorithm"] == label
                    and r["resolution"] >= threshold
                )
                cells.append(", ".join(f"{g:g}" for g in gaps) or "无")
            text += "| " + label + " | " + " | ".join(cells) + " |\n"
        text += "\n"
    text += f"""
## C：网格与两侧近端射

![网格偏移]({prefix}C1_rmse.png)

![近端射 RMSE]({prefix}C2_rmse.png)

[近端射成功率]({prefix}C2_success.png)。
普通角度差和评分 v2 均未折叠 ±90°；
阵列流形接近只用于解释困难，
不给错误减免。

![近端射内部峰失效样例]({prefix}C2_peak_failure.png)

上图是训练尺度、±85°、30 dB 的第 10 次试验。
右图放大正角度区域，没有内部局部峰，区域最大值在 90°边界；
既定内部峰规则选入了弱旁瓣。独立谱复现了该现象，未更改原输出。
此图是谱形诊断，不是新增性能试验。

"""
    text += """## D：相关性与显式平滑变体

ρ 横轴按类别等距显示，不能将图上间距解释为数值差。
ρ=0 对照在两个相位面板重复显示，但只统计一次。
FSS-L12/FBSS-L12 使用 5 个子阵；
自动前后向 L16 只有一个子阵，实际没有前向子阵平均带来的孔径缩减。

"""
    text += f"""![无平滑基线]({prefix}D_baselines_success.png)

[无平滑基线 RMSE]({prefix}D_baselines_rmse.png)

"""
    for label in BASE[2:6]:
        text += f"""- {label}：[RMSE ↓]({prefix}D_{label}_rmse.png)
 · [成功率 ↑]({prefix}D_{label}_success.png)
 · [矢量 PDF]({prefix}D_{label}_rmse.pdf)
"""
    text += """
## 独立复核

主批 500 次与新种子 2,000 次分列。
每格为 RMSE [95% 区间]；
不以区间重叠作为严格等价检验。
完整 104 行复核和配对差值在本地 confirm_stats/。

| 条件 | 配置 | 主批 500 次 | 独立 2000 次 |
|---|---|---:|---:|
"""
    for r in confirm:
        if r["algorithm"] not in [
            "MUSIC",
            "Root-MUSIC",
            "TLS-ESPRIT",
            "CNN",
            "MUSIC/FSS-L12",
            "MUSIC/FBSS-L12",
            "MUSIC/FB-auto-L16",
        ]:
            continue
        earlier = next(
            x
            for x in formal
            if x["group"] == r["group"]
            and x["index"] == r["index"]
            and x["algorithm"] == r["algorithm"]
        )
        condition = (
            f"A N={r['N']}, {r['snr']} dB"
            if r["case"] == "A"
            else f"D ρ=1, φ={r['phase_deg']}°, {r['snr']} dB"
        )
        text += f"""| {condition} | {r["algorithm"]} | {value(earlier)} | {value(r)} |
"""
    text += """
## 耗时边界

平均值与中位数保留在每行 metrics.json。
传统算法共享 Observation 协方差缓存，固定顺序通常由 CBF 承担首次构造；
CNN 为独立 batch=1 路径。
计时含 CUDA 同步，不含初始化、生成和保存；
CPU/GPU 不构成同硬件排名。
本批不重新定义冷缓存成本，也不把执行墙钟当作估计耗时。

"""
    text += "| 场景 | 配置 | 设备 | 平均 ms | 中位 ms |\n|---|---|---|---:|---:|\n"
    for row in formal:
        if row["group"] != "training_scale" or row["snr"] != 20:
            continue
        selected_a = row["case"] == "A" and row["N"] == 200 and row["angles"] == [-10.35, 10.35]
        selected_d = row["case"] == "D" and row["rho"] == 1 and row["phase_deg"] == 0
        if selected_a or selected_d:
            device = "CUDA" if row["algorithm"] == "CNN" else "CPU"
            text += (
                f"| {row['case']} | {row['algorithm']} | {device} | "
                f"{row['mean_ms']:.4f} | {row['median_ms']:.4f} |\n"
            )
    text += "\n"
    text += """## 证据与限制

本地 `runs/algorithm_round2_20261129/` 中 formal/confirm 保留原始估计、配置、错误、info 和哈希；
formal_stats/confirm_stats 保留全部指标、区间、配对差值和失败索引；
formal_audit/confirm_audit 保存独立参考及超差观测。
原失败 pilot 与修正后 pilot_v2 均保留。
所有研究脚本可复现，原始实验和模型不提交。

尚未覆盖多源数、功率差、阵列规模/孔径、失配、未知 K、随机角域和原论文全链条核验；
曲线符合经验不能单独证明所有实现正确。
"""
    destination.write_text(
        text,
        encoding="utf-8",
        newline="\n",
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--figures", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    write_report(args.input, args.figures, args.output)
