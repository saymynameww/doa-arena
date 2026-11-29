"""首轮独立公式核验；不改生产算法，不将有限诊断样本用作性能排名。"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import platform
import subprocess
from pathlib import Path

import numpy as np
from threadpoolctl import threadpool_limits

from arena.core.algorithms import CBF, ESPRIT, MUSIC, MVDR, RootMUSIC
from arena_api import ArrayDescriptor, Observation, RunContext

# 先登记浮点核验容差：角度远小于 0.1° 网格，谱采用绝对误差避免谱谷相对误差。
# 只适用于本脚本非退化双精度样例，不是性能门限或病态问题误差上界。
ANGLE_ATOL = 1e-6
SPECTRUM_ATOL = 1e-8


def steering(angles: np.ndarray, count: int = 16) -> np.ndarray:
    """按规范的负相位约定独立构造半波长 ULA。"""
    return np.exp(-1j * np.pi * np.arange(count)[:, None] * np.sin(np.deg2rad(angles)))


def reference(
    received: np.ndarray, count: int, kind: str, grid: np.ndarray
) -> tuple[np.ndarray, np.ndarray | None]:
    """独立求解，参考侧不调用 Arena 工具箱、阵列或寻峰实现。"""
    covariance = np.einsum("in,jn->ij", received, received.conj()) / received.shape[1]
    # SVD 与生产协方差 Hermitian 特征分解采用不同路径。
    vectors, _, _ = np.linalg.svd(covariance)
    signal = vectors[:, :count]
    noise = vectors[:, count:]
    scan = steering(grid, received.shape[0])
    spectrum = None
    if kind == "cbf":
        spectrum = np.einsum("ig,ij,jg->g", scan.conj(), covariance, scan).real
        spectrum /= received.shape[0]
    elif kind == "mvdr":
        solved = np.linalg.solve(covariance, scan)
        spectrum = 1 / np.einsum("ig,ig->g", scan.conj(), solved).real
    elif kind == "music":
        projected = noise @ (noise.conj().T @ scan)
        spectrum = 1 / np.sum(np.abs(projected) ** 2, axis=0)
    if spectrum is not None:
        spectrum /= spectrum.max()
        # 本轮样例无平台峰；直接比较相邻值，独立于生产 scipy 寻峰路径。
        peaks = (
            np.flatnonzero((spectrum[1:-1] > spectrum[:-2]) & (spectrum[1:-1] > spectrum[2:])) + 1
        )
        selected = peaks[np.argsort(spectrum[peaks])[-count:]]
        return np.sort(grid[selected]), spectrum
    if kind == "root_music":
        projector = noise @ noise.conj().T
        size = len(projector)
        coefficients = np.zeros(2 * size - 1, dtype=complex)
        for row in range(size):
            for col in range(size):
                coefficients[col - row + size - 1] += projector[row, col]
        # 升幂 Polynomial 的伴随矩阵路径不同于生产 np.roots 的降幂构造。
        roots = np.polynomial.Polynomial(coefficients).roots()
        inside = roots[np.abs(roots) < 1]
        selected = inside[np.argsort(-np.abs(inside))[:count]]
    else:
        first, second = signal[:-1], signal[1:]
        if kind == "ls":
            rotation = np.linalg.solve(first.conj().T @ first, first.conj().T @ second)
        else:
            augmented = np.column_stack([first, second])
            _, gram_vectors = np.linalg.eigh(augmented.conj().T @ augmented)
            nullspace = gram_vectors[:, :count]
            rotation = np.linalg.solve(nullspace[count:].T, -nullspace[:count].T).T
        selected = np.linalg.eigvals(rotation)
    sine = -np.angle(selected) / np.pi
    return np.sort(np.rad2deg(np.arcsin(sine[np.abs(sine) <= 1]))), None


def angle_error(first: np.ndarray, second: np.ndarray) -> float | None:
    """数量不一致时显式返回缺失，不能用截断掩盖错误。"""
    if len(first) != len(second):
        return None
    return float(np.max(np.abs(np.sort(first) - np.sort(second)))) if len(first) else 0.0


def run(output: Path) -> dict:
    """核验三组角度、两个 SNR、四个种子，共 24 份独立生成观测。"""
    output.mkdir(parents=True, exist_ok=False)
    grid = np.linspace(-90, 90, 1801)
    descriptor = ArrayDescriptor(
        "ula", {"M": 16, "d": 0.5}, np.column_stack([np.arange(16) / 2, np.zeros((16, 2))])
    )
    ctx = RunContext(
        device="cpu",
        log=logging.getLogger("reference_audit"),
        want_spectrum=True,
        workspace=None,
        rng=np.random.default_rng(20261129),
    )
    algorithms = {}
    params = {}
    for name, cls in [
        ("cbf", CBF),
        ("mvdr", MVDR),
        ("music", MUSIC),
        ("root_music", RootMUSIC),
        ("ls", ESPRIT),
        ("tls", ESPRIT),
    ]:
        config = {"method": name} if cls is ESPRIT else {}
        if cls in (CBF, MVDR, MUSIC):
            config.update(grid_mode="shared", peak_refinement="none", grid_step=0.1)
        algorithm = cls()
        settings = cls.Params.model_validate(config)
        algorithm.configure(settings, descriptor, ctx)
        algorithms[name] = algorithm
        params[name] = settings.model_dump()
    rows = []
    observations = {}
    try:
        for truth in ([20.0], [-10.0, 10.0], [-25.35, 0.25, 32.45]):
            for snr in (5, 20):
                for seed in range(4):
                    case = f"k{len(truth)}_snr{snr}_seed{seed}"
                    rng = np.random.default_rng(
                        np.random.SeedSequence([20261129, len(truth), snr, seed])
                    )
                    sources = rng.standard_normal((len(truth), 500)) + 1j * rng.standard_normal(
                        (len(truth), 500)
                    )
                    sources *= np.sqrt(10 ** (snr / 10) / 2)
                    noise = (
                        rng.standard_normal((16, 500)) + 1j * rng.standard_normal((16, 500))
                    ) / np.sqrt(2)
                    received = steering(np.array(truth)) @ sources + noise
                    observations[case] = received
                    covariance = received @ received.conj().T / 500
                    obs = Observation(X=received.copy(), K=len(truth))
                    covariance_error = float(np.max(np.abs(obs.covariance() - covariance)))
                    steering_error = float(
                        np.max(np.abs(descriptor.steering(grid) - steering(grid)))
                    )
                    for name, algorithm in algorithms.items():
                        expected, spectrum = reference(received, len(truth), name, grid)
                        estimate = algorithm.estimate(obs, ctx)
                        difference = angle_error(estimate.angles, expected)
                        spectral_error = (
                            float(np.max(np.abs(estimate.spectrum.values - spectrum)))
                            if spectrum is not None and estimate.spectrum is not None
                            else None
                        )
                        scaled = algorithm.estimate(Observation(X=received * 10, K=len(truth)), ctx)
                        mirrored = algorithm.estimate(
                            Observation(X=received.conj(), K=len(truth)), ctx
                        )
                        scale_error = angle_error(estimate.angles, scaled.angles)
                        mirror_error = angle_error(-estimate.angles, mirrored.angles)
                        repeat = algorithm.estimate(obs, ctx)
                        passed = (
                            all(
                                value is not None and value <= ANGLE_ATOL
                                for value in (difference, scale_error, mirror_error)
                            )
                            and ((spectrum is None) == (estimate.spectrum is None))
                            and (spectral_error is None or spectral_error <= SPECTRUM_ATOL)
                            and len(expected) == len(truth)
                            and covariance_error <= 1e-10
                            and steering_error <= 1e-12
                            and np.array_equal(obs.X, received)
                            and np.array_equal(estimate.angles, repeat.angles)
                        )
                        rows.append(
                            {
                                "case": case,
                                "algorithm": name,
                                "truth": truth,
                                "estimate": estimate.angles.tolist(),
                                "reference": expected.tolist(),
                                "angle_error_deg": difference,
                                "spectrum_max_abs_error": spectral_error,
                                "scale_error_deg": scale_error,
                                "mirror_error_deg": mirror_error,
                                "covariance_error": covariance_error,
                                "steering_error": steering_error,
                                "input_unchanged": bool(np.array_equal(obs.X, received)),
                                "repeat_identical": bool(
                                    np.array_equal(estimate.angles, repeat.angles)
                                ),
                                "passed": bool(passed),
                            }
                        )
    finally:
        for algorithm in algorithms.values():
            algorithm.close()
    archive = output / "observations.npz"
    temporary = output / "observations.tmp.npz"
    np.savez_compressed(temporary, **observations)
    temporary.replace(archive)
    result = {
        "protocol": "independent_formula_diagnostic_v1",
        "python": platform.python_version(),
        "numpy": np.__version__,
        "threads": 1,
        "commit": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "production_sha256": {
            str(path.relative_to(Path.cwd())): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(Path.cwd().joinpath("packages").rglob("*.py"))
            if "build" not in path.parts
        },
        "observations_sha256": hashlib.sha256(archive.read_bytes()).hexdigest(),
        "angle_atol": ANGLE_ATOL,
        "spectrum_atol": SPECTRUM_ATOL,
        "params": params,
        "cases": len(observations),
        "rows": rows,
        "passed": all(row["passed"] for row in rows),
    }
    temporary_json = output / "results.tmp.json"
    temporary_json.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8"
    )
    temporary_json.replace(output / "results.json")
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="新的诊断输出目录")
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        result = run(args.output)
    print(
        json.dumps(
            {
                "cases": result["cases"],
                "checks": len(result["rows"]),
                "passed": result["passed"],
                "output": str(args.output),
            },
            ensure_ascii=False,
        )
    )
    raise SystemExit(0 if result["passed"] else 1)
