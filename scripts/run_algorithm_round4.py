"""执行已批准第四批：阵列失配、故障与未知K。"""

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
from run_algorithm_round2 import records as base_records
from threadpoolctl import threadpool_limits

from arena.core.config import ExperimentConfig
from arena.core.metrics.summary import point_metrics
from arena.core.runner.core import run_experiment
from arena.core.storage import ResultWriter


def matrix(phase: str) -> list[dict]:
    """展开获批场景、设备与流水线；共享seed_slot显式表示配对。"""
    items = []
    angles_list = [[-10.35, 10.35], [-1.35, 1.65], [60.35, 63.35]]
    strengths = {
        "gain": [0.025, 0.05, 0.1, 0.2],
        "phase": [1, 3, 5, 10],
        "position": [0.005, 0.01, 0.025, 0.05],
        "coupling": [0.25, 0.5, 0.75, 1],
    }
    for ai, angles in enumerate(angles_list):
        for si, snr in enumerate((0, 10, 20)):
            for kind, value in [
                ("none", 0),
                *[(k, v) for k, values in strengths.items() for v in values],
            ]:
                items.append(
                    dict(
                        case="A",
                        angles=angles,
                        snr=snr,
                        kind=kind,
                        value=value,
                        seed_slot=ai * 10 + si,
                        n=500,
                        cnn=True,
                    )
                )
    assert len(items) == 153
    for ai, angles in enumerate(angles_list[:2]):
        for snr in (10, 20):
            for kind, value in (("none", 0), ("gain", 0.1), ("phase", 5), ("position", 0.025)):
                for device in range(20):
                    items.append(
                        dict(
                            case="B",
                            angles=angles,
                            snr=snr,
                            kind=kind,
                            value=value,
                            device=device,
                            seed_slot=100 + device,
                            realization="fixed",
                            n=100,
                            cnn=True,
                        )
                    )
    for ai, angles in enumerate(angles_list[:2]):
        for si, snr in enumerate((0, 10, 20)):
            for value in (1, 2, 4):
                for mode in ("zero", "noise_only"):
                    for known in (False, True):
                        items.append(
                            dict(
                                case="C",
                                angles=angles,
                                snr=snr,
                                kind="failure",
                                value=value,
                                mode=mode,
                                known=known,
                                seed_slot=ai * 10 + si,
                                n=500,
                                cnn=not known,
                            )
                        )
    order = [-3.35, 3.65, -10.35, 10.65, -17.35, 17.65, -24.35, 24.65]
    physical = 0
    for k in (1, 2, 4, 8):
        for n in (8, 16, 32, 200, 1000):
            for snr in (-5, 0, 10, 20):
                for method in ("true", "mdl", "aic"):
                    items.append(
                        dict(
                            case="D",
                            angles=sorted(order[:k]),
                            K=k,
                            N=n,
                            snr=snr,
                            kind="none",
                            value=0,
                            count_method=method,
                            seed_slot=1000 + physical,
                            n=500,
                            cnn=False,
                        )
                    )
                physical += 1
    for ai, angles in enumerate(angles_list[:2]):
        for si, snr in enumerate((0, 20)):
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
            for kind, value in states:
                for method in ("true", "mdl", "aic"):
                    items.append(
                        dict(
                            case="E",
                            angles=angles,
                            snr=snr,
                            kind=kind,
                            value=value,
                            count_method=method,
                            seed_slot=2000 + ai * 10 + si,
                            n=500,
                            cnn=False,
                        )
                    )
    items = [
        dict(
            M=16,
            d=0.5,
            N=200,
            K=2,
            realization="per_trial",
            count_method="true",
            known=False,
            mode="noise_only",
        )
        | c
        | {"index": i, "group": c["case"]}
        for i, c in enumerate(items)
    ]
    assert len(items) == 893
    if phase == "confirm":
        selected = []
        for c in items:
            near = c["angles"] == angles_list[1]
            chosen = (
                (
                    c["case"] == "A"
                    and near
                    and c["snr"] == 20
                    and (c["kind"], c["value"])
                    in (("phase", 5), ("position", 0.025), ("coupling", 0.5))
                )
                or (c["case"] == "B" and near and c["snr"] == 20 and c["kind"] == "phase")
                or (c["case"] == "C" and near and c["snr"] == 20 and c["value"] == 4)
                or (c["case"] == "D" and (c["K"], c["N"], c["snr"]) in ((8, 32, 0), (2, 8, 10)))
                or (
                    c["case"] == "E"
                    and c["snr"] == 20
                    and (
                        (near and (c["kind"], c["value"]) in (("rho", 1), ("zero", 2)))
                        or (not near and c["kind"] == "phase")
                    )
                )
            )
            if chosen:
                selected.append(dict(c, n=100 if c["case"] == "B" else 2000))
        items = selected
        assert len(items) == 42
    if phase == "pilot":
        # 十二个场景块覆盖K0压力、相干、密集故障与全部误差类别。
        selected = []
        for c in items:
            chosen = (
                (
                    c["case"] == "A"
                    and c["angles"] == angles_list[0]
                    and c["snr"] == 10
                    and (c["kind"], c["value"])
                    in (
                        ("none", 0),
                        ("gain", 0.1),
                        ("phase", 5),
                        ("position", 0.025),
                        ("coupling", 0.5),
                    )
                )
                or (
                    c["case"] == "B"
                    and c["angles"] == angles_list[1]
                    and c["snr"] == 20
                    and c["kind"] == "phase"
                    and c["device"] == 0
                )
                or (
                    c["case"] == "C"
                    and c["angles"] == angles_list[1]
                    and c["snr"] == 0
                    and c["value"] == 4
                )
                or (c["case"] == "D" and (c["K"], c["N"], c["snr"]) in ((8, 32, 0), (2, 8, 10)))
                or (
                    c["case"] == "E"
                    and c["angles"] == angles_list[1]
                    and c["snr"] == 20
                    and (c["kind"], c["value"]) in (("rho", 1), ("zero", 2))
                )
            )
            if chosen:
                selected.append(dict(c, n=50))
        items = selected
        assert len(items) == 22
    return items


def condition_config(model: Path, c: dict, trials: int, seed: int) -> ExperimentConfig:
    """冻结场景映射，不替算法补偿失配或修正估计K。"""
    data = make_config(model, "training_scale", "on_grid", c["snr"], trials, seed).model_dump(
        mode="json"
    )
    data["name"] = f"ROUND4_{c['index']}"
    data["metrics"]["scoring_version"] = 2
    sc = data["scenario"]
    sc["snapshots"] = c["N"]
    sc["sources"]["K"] = c["K"]
    sc["sources"]["angles"] = {"mode": "fixed", "values": c["angles"]}
    kind, value = c["kind"], c["value"]
    imp = None
    if kind in ("gain", "phase"):
        imp = {
            "type": "gain_phase",
            "params": {
                "sigma_g": value if kind == "gain" else 0,
                "sigma_phi_deg": value if kind == "phase" else 0,
            },
        }
    elif kind == "position":
        imp = {"type": "position", "params": {"sigma": value, "axes": "x"}}
    elif kind == "coupling":
        imp = {
            "type": "mutual_coupling",
            "params": {
                "scale": value,
                "coefficients": [
                    {"magnitude": 0.3, "phase_deg": 30},
                    {"magnitude": 0.1, "phase_deg": -20},
                ],
            },
        }
    elif kind in ("failure", "zero", "noise_only"):
        imp = {
            "type": "element_failure",
            "params": {
                "count": value,
                "mode": c["mode"] if kind == "failure" else kind,
                "known": c["known"],
            },
        }
    elif kind == "rho":
        sc["sources"]["correlation"] = (
            {"mode": "coherent", "phases_deg": [0]}
            if value == 1
            else {"mode": "partial", "rho_mag": value, "rho_phase_deg": 0}
        )
    if imp:
        imp["realization"] = c["realization"]
        sc["impairments"] = [imp]
    if not c["cnn"]:
        data["algorithms"] = [a for a in data["algorithms"] if a["label"] != "CNN"]
    if c["known"]:
        data["algorithms"] = [
            a for a in data["algorithms"] if a["label"] in ("CBF", "MVDR", "MUSIC")
        ]
    data["options"]["source_count"] = c["count_method"]
    return ExperimentConfig.model_validate(data)


def records(result: Any) -> list[dict]:
    """原始计数器输出与最终角度数分别保留，包括下游失败。"""
    rows = base_records(result)
    for row, trial in zip(rows, result.points[0].trials):
        row["source_count"] = trial.source_count
    return rows


def main() -> None:
    """按条件断点保存；条件运行失败返回非零，逐算法错误保留供科学分析。"""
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
        "version": "matrix_round4_v1",
        "scoring_version": 2,
        "phase": args.phase,
        "conditions": conditions,
        "trials": trials,
        "statistical_protocol": (
            "95% Wilson; 2000 trial-level paired bootstrap; pointwise intervals"
        ),
        "seed_base": {"pilot": 2026113010000, "formal": 2026113000000, "confirm": 2026113020000}[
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
            trials = condition["n"]
            knowledge = "known" if condition["known"] else "blind"
            key = f"{case}_{condition['index']:03d}_{condition['count_method']}_{knowledge}"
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
            seed = protocol["seed_base"] + condition["seed_slot"]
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
    raise SystemExit(0 if all(row["status"] == "completed" for row in rows) else 1)


if __name__ == "__main__":
    main()
