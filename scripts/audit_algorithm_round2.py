"""第二批独立矩阵/公式审计，保留原容差失败及对应观测。"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import numpy as np
from audit_algorithm_reference import angle_error, steering
from run_algorithm_matrix import write_json
from threadpoolctl import threadpool_limits

from arena.core.algorithms import CBF, MUSIC, MVDR
from arena.core.config import ExperimentConfig
from arena.core.rng import RNGTree
from arena.core.runner.core import build_scene
from arena_api import Observation, RunContext, kit


def smooth(covariance: np.ndarray, length: int, fb: bool) -> np.ndarray:
    """用逐元素平均构造参考，不调用生产平滑函数。"""
    size = len(covariance)
    result = np.asarray(
        [
            [
                np.mean([covariance[i + s, j + s] for s in range(size - length + 1)])
                for j in range(length)
            ]
            for i in range(length)
        ]
    )
    return (result + result[::-1, ::-1].conj()) / 2 if fb else result


def reference_covariance(
    covariance: np.ndarray, count: int, kind: str, grid: np.ndarray
) -> tuple[np.ndarray, np.ndarray | None]:
    """独立求解，参考侧不调用 Arena 工具箱、阵列或寻峰实现。"""
    # SVD 与生产协方差 Hermitian 特征分解采用不同路径。
    vectors, _, _ = np.linalg.svd(covariance)
    signal = vectors[:, :count]
    noise = vectors[:, count:]
    scan = steering(grid, len(covariance))
    spectrum = None
    if kind == "cbf":
        spectrum = np.einsum("ig,ij,jg->g", scan.conj(), covariance, scan).real
        spectrum /= len(covariance)
    elif kind == "mvdr":
        eigenvalues, eigenvectors = np.linalg.eigh(covariance)
        threshold = len(covariance) * np.finfo(float).eps * np.max(np.abs(eigenvalues))
        singular = np.sum(np.abs(eigenvalues) > threshold) < len(covariance)
        if singular:
            inverse = np.divide(
                1,
                eigenvalues,
                out=np.zeros_like(eigenvalues),
                where=np.abs(eigenvalues) > 1e-15 * np.max(np.abs(eigenvalues)),
            )
            solved = (eigenvectors * inverse) @ (eigenvectors.conj().T @ scan)
        else:
            solved = np.linalg.solve(covariance, scan)
        spectrum = 1 / np.maximum(
            np.einsum("ig,ig->g", scan.conj(), solved).real, np.finfo(float).tiny
        )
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


def audit(root: Path, output: Path) -> None:
    """每条件首试验核验全传统配置，高 SNR 追加各算法最差样本。"""
    manifest = json.loads((root / "results.json").read_text(encoding="utf-8"))
    output.mkdir(parents=True, exist_ok=False)
    matrix_checks, reference_checks, scale_checks = [], [], []
    population = []
    indexed = {(r["group"], r["condition"]["index"]): r for r in manifest}
    for entry in manifest:
        c = entry["condition"]
        config = ExperimentConfig.model_validate_json(
            (Path(entry["directory"]) / "config.json").read_text(encoding="utf-8")
        )
        scene, array = build_scene(config)
        context = RunContext(
            device="cpu",
            log=logging.getLogger("round2_audit"),
            want_spectrum=True,
            workspace=None,
            rng=RNGTree(config.scenario.seed).for_scenario(),
        )
        trials = json.loads((Path(entry["directory"]) / "trials.json").read_text(encoding="utf-8"))
        p = config.scenario.noise_power * 10 ** (c["snr"] / 10)
        rho = c.get("rho", 0) * np.exp(1j * np.deg2rad(c.get("phase_deg", 0)))
        expected_p = p * np.array([[1, rho], [rho.conjugate(), 1]])
        actual_p = scene.config.correlation.to_matrix()
        passed_p = bool(np.allclose(actual_p, expected_p, atol=1e-10, rtol=1e-10))
        a = steering(np.array(c["angles"]))
        sine_angles = np.sin(np.deg2rad(c["angles"]))
        delta_sin = float(abs(sine_angles[1] - sine_angles[0]))
        clean_cov = a @ expected_p @ a.conj().T
        ranks = {"raw": int(np.linalg.matrix_rank(clean_cov))}
        if c["case"] == "D":
            for name, length, fb in [
                ("FSS-L12", 12, False),
                ("FBSS-L12", 12, True),
                ("FB-auto-L16", 16, True),
            ]:
                ranks[name] = int(np.linalg.matrix_rank(smooth(clean_cov, length, fb)))
        population.append(
            {
                "key": entry["key"],
                "source_covariance_passed": passed_p,
                "ranks": ranks,
                "steering_correlation": float(abs(np.vdot(a[:, 0], a[:, 1])) / 16),
                "delta_sin": delta_sin,
                "delta_sin_modulo_two": min(delta_sin, 2 - delta_sin),
                "steering_condition_number": float(np.linalg.cond(a)),
            }
        )
        reference_map = {
            "CBF": "cbf",
            "MVDR": "mvdr",
            "MUSIC": "music",
            "Root-MUSIC": "root_music",
            "LS-ESPRIT": "ls",
            "TLS-ESPRIT": "tls",
        }
        cache = {}
        for label in entry["metrics"]:
            if label == "CNN":
                continue
            spectral_algorithm = None
            spectral_class = {"CBF": CBF, "MVDR": MVDR, "MUSIC": MUSIC}.get(label.split("/")[0])
            if spectral_class is not None:
                settings = next(a for a in config.algorithms if a.get_label() == label)
                parameters = spectral_class.Params.model_validate(
                    config.search_parameters(spectral_class, settings.params)
                )
                spectral_algorithm = spectral_class()
                spectral_algorithm.configure(parameters, array, context)
            selected = {0}
            if c["snr"] >= 20:
                candidates = [t for t in trials if len(t["estimates"].get(label, [])) == 2]
                if candidates:
                    selected.add(
                        max(
                            candidates,
                            key=lambda t: np.max(
                                np.abs(np.sort(t["estimates"][label]) - np.sort(t["truth"]))
                            ),
                        )["trial"]
                    )
            for index in sorted(selected):
                if index not in cache:
                    obs = scene.generate(RNGTree(config.scenario.seed).for_trial(index))
                    cov = np.einsum("in,jn->ij", obs.X, obs.X.conj()) / c["N"]
                    eigen = np.linalg.eigvalsh(cov)
                    scale = max(1, float(np.linalg.norm(cov, 2)))
                    matrix_checks.append(
                        {
                            "key": entry["key"],
                            "trial": index,
                            "covariance_passed": bool(
                                np.allclose(obs.covariance(), cov, atol=1e-10, rtol=1e-10)
                            ),
                            "hermitian_passed": bool(
                                np.allclose(cov, cov.conj().T, atol=1e-10, rtol=1e-10)
                            ),
                            "psd_passed": bool(eigen.min() >= -1e-10 * scale),
                            "rank_passed": bool(np.linalg.matrix_rank(cov) <= min(16, c["N"])),
                            "condition_number": float(np.linalg.cond(cov)),
                            "mvdr_used_pinv": trials[index]
                            .get("info", {})
                            .get("MVDR", {})
                            .get("used_pinv"),
                        }
                    )
                    cache[index] = (obs.X, cov)
                x, cov = cache[index]
                smooth_pass = True
                if "/" in label:
                    suffix = label.split("/")[1]
                    length = 16 if suffix == "FB-auto-L16" else 12
                    fb = suffix != "FSS-L12"
                    reference_r = smooth(cov, length, fb)
                    smooth_pass = bool(
                        np.allclose(
                            reference_r,
                            kit.spatial_smoothing(cov, length, fb),
                            atol=1e-10,
                            rtol=1e-10,
                        )
                    )
                else:
                    reference_r = cov
                record = {
                    "key": entry["key"],
                    "algorithm": label,
                    "trial": index,
                    "smoothing_passed": smooth_pass,
                    "condition_number": float(np.linalg.cond(reference_r)),
                    "formal_angles": trials[index]["estimates"].get(label, []),
                }
                try:
                    angles, spectrum = reference_covariance(
                        reference_r,
                        2,
                        reference_map[label.split("/")[0]],
                        np.linspace(-90, 90, 1801),
                    )
                    difference = angle_error(np.asarray(record["formal_angles"]), angles)
                    record.update(
                        reference_angles=angles.tolist(),
                        difference_deg=difference,
                        passed=difference is not None and difference <= 1e-6,
                    )
                    if spectral_algorithm is not None:
                        replay = spectral_algorithm.estimate(Observation(X=x.copy(), K=2), context)
                        spectral_error = float(np.max(np.abs(replay.spectrum.values - spectrum)))
                        replay_error = angle_error(
                            np.asarray(record["formal_angles"]), replay.angles
                        )
                        record.update(
                            spectrum_max_error=spectral_error,
                            spectrum_passed=spectral_error <= 1e-8,
                            replay_error_deg=replay_error,
                        )
                        record["passed"] = bool(
                            record["passed"]
                            and spectral_error <= 1e-8
                            and replay_error is not None
                            and replay_error <= 1e-6
                        )
                except Exception as exc:
                    record.update(passed=False, reference_error=repr(exc))
                if not record["passed"] or not smooth_pass:
                    path = output / f"{entry['key']}_{index}.npz"
                    if not path.exists():
                        temporary = path.with_suffix(".tmp.npz")
                        np.savez_compressed(temporary, X=x, covariance=cov)
                        temporary.replace(path)
                    record["observation_file"] = str(path)
                reference_checks.append(record)
            if spectral_algorithm is not None:
                spectral_algorithm.close()
        if c["group"] == "arena_default" and ("training_scale", c["index"]) in indexed:
            other = indexed["training_scale", c["index"]]
            second = ExperimentConfig.model_validate_json(
                (Path(other["directory"]) / "config.json").read_text(encoding="utf-8")
            )
            second_scene, _ = build_scene(second)
            for index in (0, len(trials) - 1):
                first = scene.generate(RNGTree(config.scenario.seed).for_trial(index)).X
                second_x = second_scene.generate(RNGTree(second.scenario.seed).for_trial(index)).X
                expected = first * 10 ** (-c["snr"] / 20)
                scale_checks.append(
                    {
                        "key": entry["key"],
                        "trial": index,
                        "passed": bool(np.allclose(second_x, expected, atol=1e-12, rtol=1e-12)),
                        "max_error": float(np.max(abs(second_x - expected))),
                    }
                )
        print(f"audited {entry['key']}", flush=True)
    write_json(
        output / "audit.json",
        {
            "matrix": matrix_checks,
            "population": population,
            "reference": reference_checks,
            "scale": scale_checks,
        },
    )
    write_json(
        output / "summary.json",
        {
            "matrix_checks": len(matrix_checks),
            "matrix_failures": sum(
                not all(
                    r[k]
                    for k in ["covariance_passed", "hermitian_passed", "psd_passed", "rank_passed"]
                )
                for r in matrix_checks
            ),
            "source_failures": sum(not r["source_covariance_passed"] for r in population),
            "scale_checks": len(scale_checks),
            "scale_failures": sum(not r["passed"] for r in scale_checks),
            "reference_checks": len(reference_checks),
            "reference_failures": sum(not r["passed"] for r in reference_checks),
            "smoothing_failures": sum(not r["smoothing_passed"] for r in reference_checks),
        },
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        audit(args.input, args.output)
