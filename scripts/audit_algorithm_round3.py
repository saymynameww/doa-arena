"""第三批独立公式与场景核验，显式使用实际M、d、K并保留失败。"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import numpy as np
from audit_algorithm_reference import angle_error
from run_algorithm_matrix import write_json
from threadpoolctl import threadpool_limits

from arena.core.algorithms import CBF, MUSIC, MVDR
from arena.core.config import ExperimentConfig
from arena.core.rng import RNGTree
from arena.core.runner.core import build_scene
from arena_api import Observation, RunContext


def steering(angles: np.ndarray, m: int, d: float) -> np.ndarray:
    """独立指数公式，位置以波长为单位。"""
    return np.exp(-2j * np.pi * d * np.arange(m)[:, None] * np.sin(np.deg2rad(angles)))


def reference_covariance(
    covariance: np.ndarray,
    count: int,
    kind: str,
    grid: np.ndarray,
    d: float,
    trace: dict | None = None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """独立求解，参考侧不调用 Arena 工具箱、阵列或寻峰实现。"""
    # SVD 与生产协方差 Hermitian 特征分解采用不同路径。
    vectors, _, _ = np.linalg.svd(covariance)
    signal = vectors[:, :count]
    noise = vectors[:, count:]
    scan = steering(grid, len(covariance), d)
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
        if trace is not None:
            trace["internal_peak_count"] = len(peaks)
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
    sine = -np.angle(selected) / (2 * np.pi * d)
    if trace is not None:
        trace["mapped_sines"] = sine.tolist()
        trace["outside_physical_range"] = int(np.sum(np.abs(sine) > 1))
    return np.sort(np.rad2deg(np.arcsin(sine[np.abs(sine) <= 1]))), None


def audit_counts(root: Path, output: Path) -> None:
    """逐一复核全部数量不足样本；不修改原角度或评分。"""
    output.mkdir(parents=True, exist_ok=False)
    entries = json.loads((root / "results.json").read_text(encoding="utf-8"))
    kinds = {
        "CBF": "cbf",
        "MVDR": "mvdr",
        "MUSIC": "music",
        "Root-MUSIC": "root_music",
        "LS-ESPRIT": "ls",
        "TLS-ESPRIT": "tls",
    }
    checks = []
    examples = set()
    for entry in entries:
        c = entry["condition"]
        config = ExperimentConfig.model_validate_json(
            (Path(entry["directory"]) / "config.json").read_text(encoding="utf-8")
        )
        trials = json.loads((Path(entry["directory"]) / "trials.json").read_text(encoding="utf-8"))
        for trial in trials:
            failed = [
                label
                for label in kinds
                if label not in trial["errors"] and len(trial["estimates"].get(label, [])) != c["K"]
            ]
            if not failed:
                continue
            scene, _ = build_scene(config, trial["trial"])
            obs = scene.generate(RNGTree(config.scenario.seed).for_trial(trial["trial"]))
            cov = np.einsum("in,jn->ij", obs.X, obs.X.conj()) / c["N"]
            for label in failed:
                trace = {}
                reference, _ = reference_covariance(
                    cov, c["K"], kinds[label], np.linspace(-90, 90, 1801), c["d"], trace
                )
                formal = np.asarray(trial["estimates"].get(label, []))
                difference = angle_error(formal, reference)
                cause = (
                    "insufficient_internal_peaks"
                    if "internal_peak_count" in trace
                    else "outside_physical_range"
                )
                check = dict(
                    key=entry["key"],
                    algorithm=label,
                    trial=trial["trial"],
                    K=c["K"],
                    d=c["d"],
                    truth=trial["truth"],
                    formal_angles=formal.tolist(),
                    reference_angles=reference.tolist(),
                    difference_deg=difference,
                    trace=trace,
                    cause=cause,
                    passed=difference is not None and difference <= 1e-6,
                )
                identity = (entry["key"], label)
                if identity not in examples or not check["passed"]:
                    path = output / f"{entry['key']}_{trial['trial']}.npz"
                    if not path.exists():
                        temporary = path.with_suffix(".tmp.npz")
                        np.savez_compressed(
                            temporary, X=obs.X, covariance=cov, truth=trial["truth"]
                        )
                        temporary.replace(path)
                    check["observation_file"] = str(path)
                    examples.add(identity)
                checks.append(check)
        print("count-audited", entry["key"], flush=True)
    write_json(output / "checks.json", checks)
    write_json(
        output / "summary.json",
        dict(
            checks=len(checks),
            failures=sum(not r["passed"] for r in checks),
            insufficient_internal_peaks=sum(
                r["cause"] == "insufficient_internal_peaks" for r in checks
            ),
            outside_physical_range=sum(r["cause"] == "outside_physical_range" for r in checks),
            observations_saved=len(list(output.glob("*.npz"))),
        ),
    )


def audit(root: Path, output: Path) -> None:
    """核验首试验与高SNR最差样本，保存精度失效及数值超差观测。"""
    output.mkdir(parents=True, exist_ok=False)
    entries = json.loads((root / "results.json").read_text(encoding="utf-8"))
    checks = []
    matrices = []
    failures = []
    kinds = {
        "CBF": "cbf",
        "MVDR": "mvdr",
        "MUSIC": "music",
        "Root-MUSIC": "root_music",
        "LS-ESPRIT": "ls",
        "TLS-ESPRIT": "tls",
    }
    for entry in entries:
        c = entry["condition"]
        config = ExperimentConfig.model_validate_json(
            (Path(entry["directory"]) / "config.json").read_text(encoding="utf-8")
        )
        trials = json.loads((Path(entry["directory"]) / "trials.json").read_text(encoding="utf-8"))
        context = RunContext(
            device="cpu",
            log=logging.getLogger("audit"),
            want_spectrum=True,
            workspace=None,
            rng=RNGTree(config.scenario.seed).for_scenario(),
        )
        cache = {}
        for label in kinds:
            selected = {0}
            if c["snr"] >= 20:
                candidates = [t for t in trials if len(t["estimates"].get(label, [])) == c["K"]]
                if candidates:
                    selected.add(
                        max(
                            candidates,
                            key=lambda t: np.max(
                                abs(np.sort(t["estimates"][label]) - np.sort(t["truth"]))
                            ),
                        )["trial"]
                    )
            for trial in sorted(selected):
                if trial not in cache:
                    scene, array = build_scene(config, trial)
                    obs = scene.generate(RNGTree(config.scenario.seed).for_trial(trial))
                    cov = np.einsum("in,jn->ij", obs.X, obs.X.conj()) / c["N"]
                    truth = np.sort(trials[trial]["truth"])
                    a = steering(truth, c["M"], c["d"])
                    expected_p = np.diag(c["powers"])
                    scale = max(1, float(np.linalg.norm(cov, 2)))
                    matrices.append(
                        dict(
                            key=entry["key"],
                            trial=trial,
                            covariance_passed=bool(
                                np.allclose(obs.covariance(), cov, atol=1e-10, rtol=1e-10)
                            ),
                            steering_passed=bool(
                                np.allclose(array.steering(truth), a, atol=1e-10, rtol=1e-10)
                            ),
                            source_passed=bool(
                                np.allclose(
                                    scene.config.correlation.to_matrix(),
                                    expected_p,
                                    atol=1e-10,
                                    rtol=1e-10,
                                )
                            ),
                            noise_passed=bool(
                                np.isclose(
                                    config.scenario.noise_power,
                                    10 ** (-c["snr"] / 10),
                                    atol=1e-12,
                                    rtol=1e-12,
                                )
                            ),
                            hermitian_passed=bool(
                                np.allclose(cov, cov.conj().T, atol=1e-10, rtol=1e-10)
                            ),
                            psd_passed=bool(np.linalg.eigvalsh(cov).min() >= -1e-10 * scale),
                            rank_passed=bool(np.linalg.matrix_rank(cov) <= min(c["M"], c["N"])),
                            condition_number=float(np.linalg.cond(cov)),
                        )
                    )
                    # 随机角度必须按相同试验路径重建，不能沿用首试验角度。
                    np.testing.assert_allclose(scene.config.angles, truth, rtol=0, atol=1e-12)
                    cache[trial] = (obs, cov, array, truth)
                obs, cov, array, truth = cache[trial]
                formal = np.sort(trials[trial]["estimates"].get(label, []))
                record = dict(
                    key=entry["key"],
                    algorithm=label,
                    trial=trial,
                    formal_angles=formal.tolist(),
                    truth=truth.tolist(),
                    condition_number=float(np.linalg.cond(cov)),
                )
                try:
                    angles, spectrum = reference_covariance(
                        cov, c["K"], kinds[label], np.linspace(-90, 90, 1801), c["d"]
                    )
                    error = angle_error(formal, angles)
                    record.update(
                        reference_angles=angles.tolist(),
                        difference_deg=error,
                        passed=error is not None and error <= 1e-6,
                    )
                    cls = {"CBF": CBF, "MVDR": MVDR, "MUSIC": MUSIC}.get(label)
                    if cls:
                        algorithm = cls()
                        settings = next(a for a in config.algorithms if a.get_label() == label)
                        params = cls.Params.model_validate(
                            config.search_parameters(cls, settings.params)
                        )
                        algorithm.configure(params, array, context)
                        replay = algorithm.estimate(Observation(X=obs.X.copy(), K=c["K"]), context)
                        error_s = float(np.max(abs(replay.spectrum.values - spectrum)))
                        replay_error = angle_error(formal, replay.angles)
                        algorithm.close()
                        record.update(spectrum_error=error_s, replay_error=replay_error)
                        record["passed"] = bool(
                            record["passed"]
                            and error_s <= 1e-8
                            and replay_error is not None
                            and replay_error <= 1e-6
                        )
                except Exception as exc:
                    record.update(passed=False, exception=repr(exc))
                bad_precision = len(formal) != len(truth) or np.max(abs(formal - truth)) > 1
                if not record["passed"] or bad_precision:
                    path = output / f"{entry['key']}_{trial}.npz"
                    if not path.exists():
                        temporary = path.with_suffix(".tmp.npz")
                        np.savez_compressed(temporary, X=obs.X, covariance=cov, truth=truth)
                        temporary.replace(path)
                    record["observation_file"] = str(path)
                if not record["passed"]:
                    failures.append(record)
                checks.append(record)
        print("audited", entry["key"], flush=True)
    write_json(output / "audit.json", dict(matrix=matrices, reference=checks))
    write_json(output / "failures.json", failures)
    write_json(
        output / "summary.json",
        dict(
            reference_checks=len(checks),
            reference_failures=len(failures),
            matrix_checks=len(matrices),
            matrix_failures=sum(
                not all(v for k, v in r.items() if k.endswith("_passed")) for r in matrices
            ),
            observations_saved=len(list(output.glob("*.npz"))),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--counts", action="store_true")
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        if args.counts:
            audit_counts(args.input, args.output)
        else:
            audit(args.input, args.output)
