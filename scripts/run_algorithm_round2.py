"""执行已批准第二批矩阵：有限快拍、分辨、网格/角域、相关性。"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import platform
import subprocess
import sys
import time
import traceback
from pathlib import Path
from typing import Any

import numpy as np
from run_algorithm_matrix import MODEL_HASH, clean, make_config, trial_records, write_json
from threadpoolctl import threadpool_limits

from arena.core.config import ExperimentConfig
from arena.core.metrics.summary import point_metrics
from arena.core.runner.core import run_experiment
from arena.core.storage import ResultWriter


def matrix(phase: str) -> list[dict]:
    """显式冻结 195 个物理条件；双功率为 390 条件。"""
    items = []
    for angles in ([-10.35, 10.35], [-1.35, 1.65]):
        for n in (8, 16, 32, 64, 128, 200, 500, 1000):
            for snr in (-10, 0, 10, 20):
                items.append(dict(case="A", angles=angles, N=n, snr=snr))
    for center in (0.25, 60.25, 80.25):
        for gap in (0.5, 1, 2, 3, 5, 10):
            for snr in (-5, 5, 15, 25):
                items.append(
                    dict(
                        case="B",
                        angles=[center - gap / 2, center + gap / 2],
                        center=center,
                        gap=gap,
                        N=200,
                        snr=snr,
                    )
                )
    for offset in (0, 0.025, 0.05, 0.075):
        for snr in (10, 20, 30):
            items.append(
                dict(case="C1", angles=[-10 + offset, 10 + offset], offset=offset, N=200, snr=snr)
            )
    for alpha in (60, 70, 80, 85, 88):
        for snr in (0, 10, 20, 30):
            items.append(dict(case="C2", angles=[-alpha, alpha], alpha=alpha, N=200, snr=snr))
    for rho in (0, 0.5, 0.9, 0.99, 1):
        for phase_deg in (0,) if rho == 0 else (0, 90):
            for snr in (0, 10, 20):
                items.append(
                    dict(
                        case="D",
                        angles=[-10.35, 10.35],
                        rho=rho,
                        phase_deg=phase_deg,
                        N=200,
                        snr=snr,
                    )
                )
    assert len(items) == 195
    items = [{**c, "index": i} for i, c in enumerate(items)]
    if phase == "confirm":
        selected = [
            c
            for c in items
            if (
                c["case"] == "A"
                and c["angles"] == [-10.35, 10.35]
                and c["N"] in (16, 1000)
                and c["snr"] in (0, 20)
            )
            or (c["case"] == "D" and c["rho"] == 1 and c["snr"] in (0, 20))
        ]
        assert len(selected) == 8
        return [{**c, "group": "training_scale"} for c in selected]
    if phase == "pilot":
        # 覆盖小样本、最大 N、近源、网格、两侧端射及相干变体。
        items = [items[i] for i in (0, 31, 64, 136, 164, 194)]
    return [{**c, "group": group} for group in ("arena_default", "training_scale") for c in items]


def condition_config(model: Path, condition: dict, trials: int, seed: int) -> ExperimentConfig:
    """复用冻结原基线，仅设置获批的场景维度与显式变体。"""
    c = condition
    data = make_config(model, c["group"], "on_grid", c["snr"], trials, seed).model_dump(mode="json")
    data["name"] = f"ROUND2_{c['case']}_{c['index']}_{c['group']}"
    data["metrics"]["scoring_version"] = 2
    data["scenario"]["snapshots"] = c["N"]
    data["scenario"]["sources"]["angles"]["values"] = c["angles"]
    if c["case"] == "D":
        rho, phase = c["rho"], c["phase_deg"]
        data["scenario"]["sources"]["correlation"] = (
            {"mode": "coherent", "phases_deg": [-phase]}
            if rho == 1
            else {"mode": "partial", "rho_mag": rho, "rho_phase_deg": phase}
            if rho
            else {"mode": "none"}
        )
        for suffix, smoothing, length in (
            ("FSS-L12", "forward", 12),
            ("FBSS-L12", "fb", 12),
            ("FB-auto-L16", "fb", None),
        ):
            for base in data["algorithms"][2:6]:
                data["algorithms"].append(
                    {
                        **base,
                        "label": base["label"] + "/" + suffix,
                        "params": {**base["params"], "smoothing": smoothing, "subarray": length},
                    }
                )
        assert len(data["algorithms"]) == 19
    return ExperimentConfig.model_validate(data)


def records(result: Any) -> list[dict]:
    """附加保存算法 info，包括已声明的回退标记。"""
    rows = trial_records(result)
    for row, trial in zip(rows, result.points[0].trials):
        row["info"] = {label: e.info for label, e in trial.estimates.items()}
    return rows


def main() -> None:
    """按条件断点保存；有失败仍保留整批证据，返回非零退出码。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cnn-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--phase", choices=["pilot", "formal", "confirm"], required=True)
    args = parser.parse_args()
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("正式协议需要 CUDA，不能回退到 CPU")
    torch.set_num_threads(1)
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    sys.path.insert(0, str(args.cnn_root.resolve()))
    cnn = importlib.import_module("algorithms.cnn_nb.arena_plugin").CnnNbKnownK
    model = args.cnn_root.resolve() / "runs/20261125_formal01_model"
    if hashlib.sha256((model / "model.pt").read_bytes()).hexdigest() != MODEL_HASH:
        raise RuntimeError("正式模型权重哈希不一致，停止运行")
    args.output.mkdir(parents=True, exist_ok=True)
    conditions = matrix(args.phase)
    trials = {"pilot": 50, "formal": 500, "confirm": 2000}[args.phase]
    protocol = {
        "version": "matrix_round2_v1",
        "scoring_version": 2,
        "phase": args.phase,
        "conditions": conditions,
        "trials": trials,
        "statistical_protocol": (
            "95% Wilson; 2000 trial-level paired bootstrap; pointwise intervals"
        ),
        "seed_base": {"pilot": 202611292000, "formal": 202611291000, "confirm": 202611293000}[
            args.phase
        ],
        "model_sha256": MODEL_HASH,
        "python": platform.python_version(),
        "numpy": np.__version__,
        "torch": str(torch.__version__),
        "cuda": torch.version.cuda,
        "gpu": torch.cuda.get_device_name(0),
        "driver": subprocess.check_output(
            ["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], text=True
        ).strip(),
        "device": "cuda",
        "forward": "FP32",
        "amp": False,
        "tf32": False,
        "eval": True,
        "batch_size": 1,
        "torch_threads": 1,
        "blas_threads": 1,
        "warmup": True,
        "timing": (
            "Runner estimate including CUDA synchronization; excludes initialization, "
            "generation and saving; CPU classical versus GPU CNN"
        ),
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "source_hashes": {
            str(path): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in [
                *Path("packages").rglob("*.py"),
                Path("scripts/run_algorithm_matrix.py"),
                args.cnn_root / "algorithms/cnn_nb/arena_plugin.py",
                args.cnn_root / "scripts/src/model.py",
            ]
            if "build" not in path.parts
        },
    }
    protocol = clean(protocol)
    protocol_path = args.output / "protocol.json"
    if protocol_path.exists() and json.loads(protocol_path.read_text(encoding="utf-8")) != protocol:
        raise RuntimeError("运行协议/源码/环境已变化，请使用新目录，不能覆盖历史结果")
    write_json(protocol_path, protocol)
    (args.output / "runner_source.py").write_text(
        Path(__file__).read_text(encoding="utf-8"), encoding="utf-8"
    )
    manifest = args.output / "results.json"
    rows = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []
    completed = {row["key"] for row in rows if row["status"] == "completed"}
    with threadpool_limits(limits=1):
        for condition in conditions:
            group, case, snr = condition["group"], condition["case"], condition["snr"]
            key = f"{group}_{condition['index']:03d}_{case}_{snr:+d}"
            if key in completed:
                continue
            directory = (
                args.output
                / "experiments"
                / f"{key}_attempt{1 + sum(row['key'] == key for row in rows)}"
            )
            # 中断目录保留，新尝试绝不覆盖。
            while directory.exists():
                directory = directory.with_name(directory.name + "_retry")
            directory.mkdir(parents=True)
            seed = protocol["seed_base"] + condition["index"]
            config = condition_config(model, condition, trials, seed)
            labels = [a.get_label() for a in config.algorithms]
            write_json(directory / "requested_config.json", config.to_document())
            write_json(directory / "status.json", {"status": "running"})
            last_checkpoint = 0

            def checkpoint(result: Any) -> None:
                nonlocal last_checkpoint
                count = sum(len(point.trials) for point in result.points)
                if count - last_checkpoint >= 100:
                    write_json(directory / "partial_trials.json", records(result))
                    last_checkpoint = count

            started = time.perf_counter()
            row = {
                "key": key,
                "group": group,
                "case": case,
                "snr_db": snr,
                "seed": seed,
                "condition": condition,
                "directory": str(directory),
            }
            try:
                result = run_experiment(
                    config, checkpoint_callback=checkpoint, algorithm_classes={"CNN": cnn}
                )
                ResultWriter(directory).write_experiment(result)
                write_json(directory / "trials.json", records(result))
                row.update(
                    status="completed",
                    metrics={
                        label: point_metrics(result, result.points[0], label) for label in labels
                    },
                    actual_trials=len(result.points[0].trials),
                    execution_errors=sum(len(t.errors) for t in result.points[0].trials),
                )
                if row["actual_trials"] != trials:
                    raise RuntimeError("实际试验次数不满足冻结协议")
            except Exception:
                (directory / "failure.txt").write_text(traceback.format_exc(), encoding="utf-8")
                row["status"] = "failed"
            row["wall_seconds"] = time.perf_counter() - started
            write_json(directory / "status.json", {"status": row["status"]})
            row["files_sha256"] = {
                p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in directory.iterdir()
                if p.is_file()
            }
            rows.append(clean(row))
            write_json(manifest, rows)
            print(
                f"{len(rows)}/{len(conditions)} {key} {row['status']} {row['wall_seconds']:.2f}s",
                flush=True,
            )
    raise SystemExit(
        0
        if all(row["status"] == "completed" and not row["execution_errors"] for row in rows)
        else 1
    )


if __name__ == "__main__":
    main()
