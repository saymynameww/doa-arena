"""执行已批准的七算法、双功率协议正式矩阵，保存失败和中断证据。"""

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
from threadpoolctl import threadpool_limits

from arena.core.config import ExperimentConfig
from arena.core.metrics.summary import point_metrics
from arena.core.runner.core import run_experiment
from arena.core.storage import ResultWriter

CASES = {
    "on_grid": [-10.0, 10.0],
    "off_grid": [-10.35, 10.35],
    "close": [-1.5, 1.5],
    "endfire": [-85.0, 85.0],
    "close_endfire": [80.0, 83.0],
}
LABELS = ["CBF", "MVDR", "MUSIC", "Root-MUSIC", "LS-ESPRIT", "TLS-ESPRIT", "CNN"]
MODEL_HASH = "80c3a782c9100251bfb75a9fd6dd95ecf4baa6b3174ae4c1780ad0670d36f816"


def clean(value: Any) -> Any:
    """JSON 用 null 保留不可定义值，而不是删除失败行。"""
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [clean(item) for item in value]
    if isinstance(value, np.ndarray):
        return clean(value.tolist())
    if isinstance(value, np.generic):
        return clean(value.item())
    if isinstance(value, float) and not np.isfinite(value):
        return None
    return value


def write_json(path: Path, value: Any) -> None:
    """在目标目录中原子写入证据。"""
    temporary = path.with_suffix(".tmp")
    temporary.write_text(
        json.dumps(clean(value), ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def trial_records(result: Any) -> list[dict]:
    """保存原始角度、耗时、错误和真值，供独立重算与异常定位。"""
    return (
        [
            {
                "trial": t.trial_idx,
                "truth": t.truth_angles,
                "estimates": {label: estimate.angles for label, estimate in t.estimates.items()},
                "times_ms": t.times_ms,
                "errors": t.errors,
                "error_details": t.error_details,
            }
            for t in result.points[0].trials
        ]
        if result.points
        else []
    )


def make_config(
    model: Path, group: str, case: str, snr: int, trials: int, seed: int
) -> ExperimentConfig:
    """明确冻结基线，避免继承用户草稿或历史缺省语义。"""
    algorithms = []
    for name, label in [
        ("cbf", "CBF"),
        ("mvdr", "MVDR"),
        ("music", "MUSIC"),
        ("root_music", "Root-MUSIC"),
    ]:
        params: dict[str, Any] = {}
        if name in ("cbf", "mvdr", "music"):
            params.update(grid_mode="shared", peak_refinement="none", grid_step=0.1)
        algorithms.append({"id": name, "label": label, "params": params})
    algorithms.extend(
        [
            {"id": "esprit", "label": "LS-ESPRIT", "params": {"method": "ls"}},
            {"id": "esprit", "label": "TLS-ESPRIT", "params": {"method": "tls"}},
            {
                "id": "cnn_nb_known_k",
                "label": "CNN",
                "params": {"model": str(model), "device": "cuda", "batch_size": 1},
            },
        ]
    )
    return ExperimentConfig.model_validate(
        {
            "name": f"MATRIX_{group}_{case}_{snr:+d}",
            "type": "monte_carlo",
            "trials": trials,
            "scenario": {
                "seed": seed,
                "array": {"type": "ula", "params": {"M": 16, "d": 0.5}},
                "snapshots": 200,
                "noise_power": 1 if group == "arena_default" else 10 ** (-snr / 10),
                "sources": {
                    "K": 2,
                    "snr_db": snr,
                    "angles": {"values": CASES[case]},
                    "correlation": {"mode": "none"},
                },
            },
            "search_grid": {"scan_min": -90, "scan_max": 90, "grid_step": 0.1},
            "algorithms": algorithms,
            "metrics": {
                "include": [
                    "rmse",
                    "bias",
                    "success_rate",
                    "resolution_prob",
                    "detection_accuracy",
                    "time",
                    "crb",
                ],
                "params": {"success_rate": {"threshold_deg": 1}},
            },
            "options": {
                "chunk_size": 1,
                "workers": 1,
                "warmup": True,
                "source_count": "true",
                "max_consecutive_errors": trials,
                "save_spectra": "none",
                "save_observations": "none",
            },
        }
    )


def main() -> None:
    """按条件断点保存；有失败仍保留整批证据，返回非零退出码。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cnn-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pilot", action="store_true")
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
    conditions = [
        (group, case, snr)
        for group in ("arena_default", "training_scale")
        for case in CASES
        for snr in range(-10, 21, 5)
    ]
    if args.pilot:
        conditions = [("arena_default", "on_grid", 0), ("training_scale", "endfire", 20)]
    trials = 50 if args.pilot else 500
    protocol = {
        "version": "matrix_v1",
        "pilot": args.pilot,
        "conditions": conditions,
        "trials": trials,
        "cases": CASES,
        "seed_base": 2026112900 if not args.pilot else 2026112950,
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
    manifest = args.output / "results.json"
    rows = json.loads(manifest.read_text(encoding="utf-8")) if manifest.exists() else []
    completed = {row["key"] for row in rows if row["status"] == "completed"}
    with threadpool_limits(limits=1):
        for group, case, snr in conditions:
            key = f"{group}_{case}_{snr:+d}"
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
            seed = protocol["seed_base"] + list(CASES).index(case)
            config = make_config(model, group, case, snr, trials, seed)
            write_json(directory / "requested_config.json", config.to_document())
            write_json(directory / "status.json", {"status": "running"})
            last_checkpoint = 0

            def checkpoint(result: Any) -> None:
                nonlocal last_checkpoint
                count = sum(len(point.trials) for point in result.points)
                if count - last_checkpoint >= 100:
                    write_json(directory / "partial_trials.json", trial_records(result))
                    last_checkpoint = count

            started = time.perf_counter()
            row = {
                "key": key,
                "group": group,
                "case": case,
                "snr_db": snr,
                "seed": seed,
                "directory": str(directory),
            }
            try:
                result = run_experiment(
                    config, checkpoint_callback=checkpoint, algorithm_classes={"CNN": cnn}
                )
                ResultWriter(directory).write_experiment(result)
                write_json(directory / "trials.json", trial_records(result))
                row.update(
                    status="completed",
                    metrics={
                        label: point_metrics(result, result.points[0], label) for label in LABELS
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
