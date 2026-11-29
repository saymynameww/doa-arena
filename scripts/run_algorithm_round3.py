"""执行已批准第三批：功率差、多源、阵列几何和随机角域。"""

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
from run_algorithm_matrix import MODEL_HASH, clean, make_config, write_json
from run_algorithm_round2 import records
from threadpoolctl import threadpool_limits

from arena.core.config import ExperimentConfig
from arena.core.metrics.summary import point_metrics
from arena.core.runner.core import run_experiment
from arena.core.storage import ResultWriter


def matrix(phase: str) -> list[dict]:
    """显式列出314个新条件；C对照通过A标签复用。"""
    items = []
    for angles in ([-10.35, 10.35], [-1.35, 1.65]):
        for snr in (-5, 5, 15, 25):
            for delta in (0, 3, 6, 10, 15, 20):
                for anchor in ("equal",) if delta == 0 else ("strong", "weak"):
                    for strong in (1,) if delta == 0 else (0, 1):
                        powers = [1.0, 1.0]
                        if anchor == "strong":
                            powers[1 - strong] = 10 ** (-delta / 10)
                        elif anchor == "weak":
                            powers[strong] = 10 ** (delta / 10)
                        items.append(
                            dict(
                                case="A",
                                group=anchor,
                                angles=angles,
                                snr=snr,
                                delta=delta,
                                strong=strong,
                                powers=powers,
                                M=16,
                                d=0.5,
                                N=200,
                                K=2,
                                cnn=True,
                            )
                        )
    assert len(items) == 168
    order = [-3.35, 3.65, -10.35, 10.65, -17.35, 17.65, -24.35, 24.65]
    for k in (1, 2, 3, 4, 6, 8):
        for n in (32, 200):
            for snr in (0, 10, 20):
                for budget in ("per_source",) if k == 2 else ("per_source", "total"):
                    items.append(
                        dict(
                            case="B",
                            group=budget,
                            angles=sorted(order[:k]),
                            snr=snr,
                            powers=[1.0 if budget == "per_source" else 2 / k] * k,
                            M=16,
                            d=0.5,
                            N=n,
                            K=k,
                            cnn=k == 2,
                        )
                    )
    assert len(items) == 234
    for m in (8, 12, 16, 24, 32):
        for geometry in ("spacing",) if m == 8 else ("spacing", "aperture"):
            if m == 16 and geometry == "spacing":
                continue
            for angles in ([-10.35, 10.35], [-1.35, 1.65]):
                for snr in (-5, 5, 15, 25):
                    items.append(
                        dict(
                            case="C",
                            group=geometry,
                            angles=angles,
                            snr=snr,
                            powers=[1.0, 1.0],
                            M=m,
                            d=0.5 if geometry == "spacing" else 3.5 / (m - 1),
                            N=200,
                            K=2,
                            cnn=False,
                        )
                    )
    assert len(items) == 298
    for region, bounds in (
        ("central", [-60, 60]),
        ("wide", [-85, 85]),
        ("positive", [60, 85]),
        ("negative", [-85, -60]),
    ):
        for snr in (-5, 5, 15, 25):
            items.append(
                dict(
                    case="D",
                    group=region,
                    bounds=bounds,
                    snr=snr,
                    powers=[1.0, 1.0],
                    M=16,
                    d=0.5,
                    N=200,
                    K=2,
                    cnn=True,
                )
            )
    assert len(items) == 314
    items = [dict(c, index=i) for i, c in enumerate(items)]
    if phase == "confirm":
        items = [
            c
            for c in items
            if (c["case"] == "A" and c["delta"] == 15 and c["snr"] == 15 and c["strong"] == 1)
            or (c["case"] == "B" and c["K"] == 8 and c["N"] == 200 and c["snr"] == 10)
            or (
                c["case"] == "C"
                and c["M"] == 32
                and c["angles"] == [-1.35, 1.65]
                and c["snr"] == 15
            )
        ]
        assert len(items) == 8
    if phase == "pilot":
        items = [items[i] for i in (0, 17, 20, 83, 167, 168, 178, 233, 234, 290, 298, 313)]
    return items


def condition_config(model: Path, c: dict, trials: int, seed: int) -> ExperimentConfig:
    """仅映射已批准的场景参数，保持原算法参数与执行选项。"""
    data = make_config(model, "training_scale", "on_grid", c["snr"], trials, seed).model_dump(
        mode="json"
    )
    data["name"] = f"ROUND3_{c['case']}_{c['index']}"
    data["metrics"]["scoring_version"] = 2
    scenario = data["scenario"]
    scenario["array"]["params"] = {"M": c["M"], "d": c["d"]}
    scenario["snapshots"] = c["N"]
    scenario["sources"]["K"] = c["K"]
    scenario["sources"]["snr_db"] = [c["snr"] + 10 * np.log10(p) for p in c["powers"]]
    scenario["sources"]["angles"] = (
        {"mode": "random", "range_deg": c["bounds"], "min_separation": 3, "values": None}
        if c["case"] == "D"
        else {"mode": "fixed", "values": c["angles"]}
    )
    if not c["cnn"]:
        data["algorithms"] = [a for a in data["algorithms"] if a["label"] != "CNN"]
    return ExperimentConfig.model_validate(data)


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
    trials = None
    protocol = {
        "version": "matrix_round3_v1",
        "scoring_version": 2,
        "phase": args.phase,
        "conditions": conditions,
        "trials": trials,
        "statistical_protocol": (
            "95% Wilson; 2000 trial-level paired bootstrap; pointwise intervals"
        ),
        "seed_base": {"pilot": 2026112902000, "formal": 2026112901000, "confirm": 2026112903000}[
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
                Path("scripts/run_algorithm_round2.py"),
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
            trials = (
                50
                if args.phase == "pilot"
                else 2000
                if args.phase == "confirm" or case == "D"
                else 500
            )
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
