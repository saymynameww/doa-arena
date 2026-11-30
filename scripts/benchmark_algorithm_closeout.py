"""独立成本协议：保留全部调用、冷启动和端到端结果，不修改算法。"""

from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import logging
import os
import platform
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

BOOT = time.perf_counter()


def write_json(path: Path, data: Any) -> None:
    """研究记录有限重试Windows临时共享冲突，保持原子写入。"""
    from run_algorithm_matrix import write_json as atomic_write

    for attempt in range(10):
        try:
            atomic_write(path, data)
            return
        except PermissionError:
            if attempt == 9:
                raise
            time.sleep(0.1)


def setup(cnn_root: Path) -> tuple[type, Any]:
    """在工作进程显式装载依赖，冻结线程和推理精度。"""
    import torch

    torch.set_num_threads(1)
    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    sys.path.insert(0, str(cnn_root.resolve()))
    cnn = importlib.import_module("algorithms.cnn_nb.arena_plugin").CnnNbKnownK
    return cnn, torch


def configuration(
    cnn_root: Path,
    label: str,
    m: int = 16,
    n: int = 200,
    step: float = 0.1,
    device: str = "cpu",
) -> Any:
    """建立公开基线的单算法配置。"""
    from run_algorithm_matrix import make_config

    from arena.core.config import ExperimentConfig

    data = make_config(
        cnn_root / "runs/20261125_formal01_model",
        "training_scale",
        "off_grid",
        20,
        20,
        2026113007,
    ).model_dump(mode="json")
    data["scenario"]["array"]["params"]["M"] = m
    data["scenario"]["snapshots"] = n
    data["search_grid"]["grid_step"] = step
    data["algorithms"] = [a for a in data["algorithms"] if a["label"] == label]
    if label == "CNN":
        data["algorithms"][0]["params"]["device"] = device
    return ExperimentConfig.model_validate(data)


def prepare(config: Any, cnn: type) -> tuple[Any, Any, Any, float]:
    """准备算法，保留配置/网格/模型初始化的独立成本。"""
    from arena.core.algorithms import CBF, ESPRIT, MUSIC, MVDR, RootMUSIC
    from arena.core.rng import RNGTree
    from arena.core.runner.core import build_scene
    from arena_api import RunContext

    setting = config.algorithms[0]
    cls = {
        "CBF": CBF,
        "MVDR": MVDR,
        "MUSIC": MUSIC,
        "Root-MUSIC": RootMUSIC,
        "LS-ESPRIT": ESPRIT,
        "TLS-ESPRIT": ESPRIT,
        "CNN": cnn,
    }[setting.label]
    scene, array = build_scene(config)
    ctx = RunContext(
        device=setting.params.get("device", "cpu"),
        log=logging.getLogger("cost"),
        want_spectrum=False,
        workspace=None,
        rng=RNGTree(config.scenario.seed).for_scenario(),
    )
    alg = cls()
    start = time.perf_counter()
    params = cls.Params.model_validate(config.search_parameters(cls, setting.params))
    if setting.label == "CNN":
        alg.load(params, ctx)
    alg.configure(params, array, ctx)
    return alg, ctx, scene, (time.perf_counter() - start) * 1000


def timed_call(alg: Any, ctx: Any, obs: Any, torch: Any) -> tuple[float, Any, str | None]:
    """同步边界包围完整estimate，失败调用也记录时间。"""
    if ctx.device == "cuda":
        torch.cuda.synchronize()
    start = time.perf_counter()
    result, error = None, None
    try:
        result = alg.estimate(obs, ctx)
    except Exception as exc:
        error = repr(exc)
    finally:
        if ctx.device == "cuda":
            torch.cuda.synchronize()
    return (time.perf_counter() - start) * 1000, result, error


def matrix() -> list[dict]:
    """54传统条件×2缓存策略及8个CNN条件，不重复基础条件。"""
    labels = ["CBF", "MVDR", "MUSIC", "Root-MUSIC", "LS-ESPRIT", "TLS-ESPRIT"]
    rows = []
    for label in labels:
        factors = [(16, 200, 0.1)]
        factors += [(m, 200, 0.1) for m in (8, 32, 64)]
        factors += [(16, n, 0.1) for n in (32, 1000, 4096)]
        if label in labels[:3]:
            factors += [(16, 200, s) for s in (0.5, 0.2, 0.05, 0.02)]
        for m, n, step in factors:
            for cache in ("cold", "warm"):
                rows.append(dict(label=label, m=m, n=n, step=step, device="cpu", cache=cache))
    rows += [
        dict(label="CNN", m=16, n=n, step=0.1, device=device, cache="plugin")
        for device in ("cpu", "cuda")
        for n in (32, 200, 1000, 4096)
    ]
    assert len(rows) == 116
    return rows


def child(args: argparse.Namespace) -> None:
    """新解释器首次加载成本；文件系统缓存不清空。"""
    from arena.core.rng import RNGTree

    cnn, torch = setup(args.cnn_root)
    imported_ms = (time.perf_counter() - BOOT) * 1000
    config = configuration(args.cnn_root, args.label, device=args.device)
    alg, ctx, scene, configure_ms = prepare(config, cnn)
    obs = scene.generate(RNGTree(config.scenario.seed).for_trial(0))
    elapsed, result, error = timed_call(alg, ctx, obs, torch)
    alg.close()
    write_json(
        args.output,
        dict(
            import_ms=imported_ms,
            configure_ms=configure_ms,
            first_ms=elapsed,
            error=error,
            angles=None if result is None else result.angles,
        ),
    )


def main(args: argparse.Namespace) -> None:
    """按固定块顺序执行并逐块落盘，输出目录必须不存在。"""
    import numpy as np
    from run_algorithm_matrix import MODEL_HASH
    from threadpoolctl import threadpool_info, threadpool_limits

    from arena.core.rng import RNGTree
    from arena.core.runner.core import run_experiment
    from arena.core.storage import ResultWriter
    from arena_api import Observation

    args.output.mkdir(parents=True, exist_ok=args.resume)
    cnn, torch = setup(args.cnn_root)
    model = args.cnn_root / "runs/20261125_formal01_model/model.pt"
    assert hashlib.sha256(model.read_bytes()).hexdigest() == MODEL_HASH
    blocks, count = (1, 3) if args.smoke else (5, 200)
    protocol = dict(
        seed=2026113007,
        blocks=blocks,
        calls_per_block=count,
        warmups=10,
        matrix=matrix(),
        python=platform.python_version(),
        numpy=np.__version__,
        torch=str(torch.__version__),
        gpu=torch.cuda.get_device_name(0),
        model_sha256=MODEL_HASH,
        cpu=platform.processor(),
        commit=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        source_hashes={
            str(p): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in Path("packages").rglob("*.py")
            if "build" not in p.parts
        },
        script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        threadpools=threadpool_info(),
        amp=False,
        tf32=False,
        batch_size=1,
    )
    records = []
    if args.resume:
        old = json.loads((args.output / "protocol.json").read_text(encoding="utf-8"))
        for key in (
            "seed",
            "blocks",
            "calls_per_block",
            "warmups",
            "matrix",
            "python",
            "numpy",
            "torch",
            "gpu",
            "model_sha256",
            "source_hashes",
            "amp",
            "tf32",
            "batch_size",
        ):
            if old[key] != protocol[key]:
                raise ValueError(f"恢复协议不一致：{key}")
        if (args.output / "startup.json").exists():
            raise ValueError("本恢复入口仅接受稳定估计阶段中断，不能重复已完成启动测试")
        records = json.loads((args.output / "steady.json").read_text(encoding="utf-8"))
        temporary = args.output / "steady.tmp"
        if temporary.exists():
            recovered = json.loads(temporary.read_text(encoding="utf-8"))
            if recovered[: len(records)] != records:
                raise ValueError("临时文件与已提交记录前缀不一致，保留证据并停止")
            backup = args.output / "interrupted_steady.tmp.json"
            backup_temporary = backup.with_suffix(".tmp")
            backup_temporary.write_bytes(temporary.read_bytes())
            backup_temporary.replace(backup)
            records = recovered
        expected = []
        for block in range(blocks):
            order = np.random.default_rng(np.random.SeedSequence(2026113007, spawn_key=(1, block)))
            expected.extend(
                dict(**matrix()[i], block=block) for i in order.permutation(len(matrix()))
            )
        for record, specification in zip(records, expected, strict=False):
            if (
                any(record[k] != v for k, v in specification.items())
                or len(record["calls"]) != count
            ):
                raise ValueError("恢复记录不符合冻结块序或样本数")
        if len(records) > len(expected):
            raise ValueError("恢复记录数量超过协议")
        write_json(
            args.output / "resume_protocol.json",
            dict(
                **protocol,
                recovered_records=len(records),
                previous_script_sha256=old["script_sha256"],
                reason="WinError5原子替换失败；只增加研究记录重试/恢复，计时段与算法不变",
            ),
        )
    else:
        write_json(args.output / "protocol.json", protocol)
    completed = {
        tuple(r[k] for k in ("block", "label", "m", "n", "step", "device", "cache"))
        for r in records
    }
    with threadpool_limits(limits=1):
        for block in range(blocks):
            order = np.random.default_rng(np.random.SeedSequence(2026113007, spawn_key=(1, block)))
            for index in order.permutation(len(matrix())):
                row = matrix()[index]
                if (
                    block,
                    *(row[k] for k in ("label", "m", "n", "step", "device", "cache")),
                ) in completed:
                    continue
                config = configuration(
                    args.cnn_root, **{k: v for k, v in row.items() if k != "cache"}
                )
                alg, ctx, scene, init_ms = prepare(config, cnn)
                # 所有算法、缓存策略及设备的相同场景使用同一随机数据。
                rng = RNGTree(2026113007 + block)
                for trial in range(10):
                    obs = scene.generate(rng.for_trial(100000 + trial))
                    timed_call(alg, ctx, obs, torch)
                calls, cov_times = [], []
                validation = None
                for trial in range(count):
                    x = scene.generate(rng.for_trial(trial)).X
                    obs = Observation(X=x.copy(), K=2)
                    cov_start = time.perf_counter()
                    if row["cache"] == "warm":
                        obs.covariance()
                    cov_ms = (
                        (time.perf_counter() - cov_start) * 1000 if row["cache"] == "warm" else None
                    )
                    elapsed, result, error = timed_call(alg, ctx, obs, torch)
                    calls.append(dict(trial=trial, ms=elapsed, error=error))
                    cov_times.append(cov_ms)
                    if trial == 0:
                        direct = alg.estimate(Observation(X=x.copy(), K=2), ctx)
                        if ctx.device == "cuda":
                            torch.cuda.synchronize()
                        validation = bool(
                            result is not None and np.array_equal(result.angles, direct.angles)
                        )
                alg.close()
                record = dict(
                    **row,
                    block=block,
                    init_ms=init_ms,
                    calls=calls,
                    covariance_ms=cov_times,
                    output_identical=validation,
                )
                records.append(record)
                write_json(args.output / "steady.json", records)
            print(f"完成稳定成本块 {block + 1}/{blocks}", flush=True)
        startup = []
        configurations = [
            (r["label"], r["device"])
            for r in matrix()
            if r["m"] == 16 and r["n"] == 200 and r["step"] == 0.1 and r["cache"] != "warm"
        ]
        for block in range(1 if args.smoke else 5):
            for label, device in configurations:
                file = args.output / f"startup_{block}_{label}_{device}.json"
                start = time.perf_counter()
                completed = subprocess.run(
                    [
                        sys.executable,
                        str(Path(__file__).resolve()),
                        "--cnn-root",
                        str(args.cnn_root),
                        "--output",
                        str(file),
                        "--child",
                        "--label",
                        label,
                        "--device",
                        device,
                    ],
                    capture_output=True,
                    text=True,
                )
                wall_ms = (time.perf_counter() - start) * 1000
                data = json.loads(file.read_text(encoding="utf-8")) if file.exists() else {}
                startup.append(
                    dict(
                        label=label,
                        device=device,
                        block=block,
                        wall_ms=wall_ms,
                        returncode=completed.returncode,
                        stderr=completed.stderr,
                        **data,
                    )
                )
                write_json(args.output / "startup.json", startup)
        end_to_end = []
        for block in range(1 if args.smoke else 5):
            for label, device in configurations:
                if label == "CNN" and device == "cpu":
                    continue
                for counter in ["true"] if label == "CNN" else ["true", "mdl", "aic"]:
                    config = configuration(args.cnn_root, label, device=device)
                    config.options.source_count = counter
                    config.scenario.seed = 2026113007 + block
                    directory = args.output / f"e2e_{block}_{label}_{counter}"
                    start = time.perf_counter()
                    result = run_experiment(config, algorithm_classes={"CNN": cnn})
                    ResultWriter(directory).write_experiment(result)
                    wall_ms = (time.perf_counter() - start) * 1000
                    errors = sum(len(t.errors) for p in result.points for t in p.trials)
                    trials = sum(len(p.trials) for p in result.points)
                    end_to_end.append(
                        dict(
                            label=label,
                            device=device,
                            block=block,
                            counter=counter,
                            wall_ms=wall_ms,
                            trials=trials,
                            errors=errors,
                        )
                    )
                    write_json(args.output / "end_to_end.json", end_to_end)
            print(f"完成端到端块 {block + 1}", flush=True)


if __name__ == "__main__":
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
        os.environ[name] = "1"
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cnn-root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--child", action="store_true")
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--label", default="CBF")
    parser.add_argument("--device", default="cpu")
    arguments = parser.parse_args()
    if arguments.child:
        child(arguments)
    else:
        main(arguments)
