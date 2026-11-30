"""第四批独立流形、故障、计数代价与算法公式复核；失败原样保存。"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
from pathlib import Path

import numpy as np
from analyze_algorithm_round3 import wilson
from audit_algorithm_reference import angle_error
from audit_algorithm_round3 import reference_covariance
from run_algorithm_matrix import write_json
from threadpoolctl import threadpool_limits

from arena.core.algorithms import CBF, MUSIC, MVDR
from arena.core.config import ExperimentConfig
from arena.core.rng import RNGTree
from arena.core.runner.core import build_scene
from arena.core.runner.source_count import estimate_source_count
from arena.core.signals.correlation import generate_correlated_sources
from arena_api import Observation, RunContext

KINDS = {
    "CBF": "cbf",
    "MVDR": "mvdr",
    "MUSIC": "music",
    "Root-MUSIC": "root_music",
    "LS-ESPRIT": "ls",
    "TLS-ESPRIT": "tls",
}


def counter_reference(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, float]:
    """独立累积和计算所有候选代价；与既定特征值地板保持同一语义。"""
    m, n = x.shape
    covariance = (x @ x.conj().T) / n
    eig = np.linalg.eigvalsh(covariance).real  # 升序，累积尾噪声空间
    floor = max(float(eig[-1]), 1.0) * 1e-15
    eig = np.maximum(eig, floor)
    q = np.arange(1, m + 1)
    ll = n * (q * np.log(np.cumsum(eig) / q) - np.cumsum(np.log(eig)))
    k = m - q
    penalty = k * (2 * m - k)
    mdl = (ll + penalty * np.log(n) / 2)[::-1]
    aic = (2 * ll + 2 * penalty)[::-1]
    # 逐候选的直接表达式检验代价，非只检查最终argmin。
    direct = np.array(
        [
            n * len(v) * (np.log(v.mean()) - np.log(v).mean())
            for v in (eig[:size] for size in range(m, 0, -1))
        ]
    )
    direct_mdl = direct + np.arange(m) * (2 * m - np.arange(m)) * np.log(n) / 2
    np.testing.assert_allclose(mdl, direct_mdl, atol=1e-10, rtol=1e-10)
    direct_aic = 2 * direct + 2 * np.arange(m) * (2 * m - np.arange(m))
    np.testing.assert_allclose(aic, direct_aic, atol=1e-10, rtol=1e-10)
    return mdl, aic, floor


def independent_observation(
    config: ExperimentConfig,
    trial: int,
) -> tuple[np.ndarray, np.ndarray, list[tuple]]:
    """独立应用各误差矩阵；复用已验证源因子化及随机数派生，不声称全生成器独立。"""
    scene, array = build_scene(config, trial)
    rng = RNGTree(config.scenario.seed).for_trial(trial)
    c = scene.config
    positions = np.arange(array.M, dtype=float) * 0.5
    draws = []
    mask = np.ones(array.M, bool)
    # 本批配置单误差；顺序显式与物理生成阶段一致。
    for stage in ("positions", "manifold", "signal", "output"):
        for item in scene.impairments_by_stage[stage]:
            draw = (
                item.draw
                if item.realization_mode == "fixed"
                else dict(
                    item.impairment.sample(
                        rng.for_impairment(item.impairment.id, "random"), array.M
                    )
                )
            )
            draws.append((stage, item, draw))
            if stage == "positions":
                positions += item.params.sigma * draw["z"][:, 0]
    a = np.exp(-2j * np.pi * positions[:, None] * np.sin(np.deg2rad(c.angles)))
    for stage, item, draw in draws:
        if stage != "manifold":
            continue
        p = item.params
        if item.impairment.id == "gain_phase":
            gamma = (1 + p.sigma_g * draw["z_g"]) * np.exp(
                1j * np.deg2rad(p.sigma_phi_deg) * draw["z_phi"]
            )
            a = gamma[:, None] * a
        elif item.impairment.id == "mutual_coupling":
            coupling = np.eye(array.M, dtype=complex)
            for distance, coefficient in enumerate(p.coefficients, 1):
                v = p.scale * coefficient.magnitude * np.exp(1j * np.deg2rad(coefficient.phase_deg))
                for i in range(array.M - distance):
                    coupling[i, i + distance] = coupling[i + distance, i] = v
            a = coupling @ a
        else:
            raise ValueError(item.impairment.id)
    sources = generate_correlated_sources(c.correlation, c.N, rng.for_sources(c.K))
    signal = a @ sources
    for stage, item, draw in draws:
        if stage == "signal":
            ix = draw["permutation"][: item.params.count]
            signal[ix] = 0
            if item.params.known:
                mask[ix] = False
    noise_rng = rng.for_noise()
    w = noise_rng.normal(size=(array.M, c.N)) + 1j * noise_rng.normal(size=(array.M, c.N))
    x = signal + w * np.sqrt(c.noise_power) / np.sqrt(2)
    for stage, item, draw in draws:
        if stage == "output":
            ix = draw["permutation"][: item.params.count]
            x[ix] = 0
            if item.params.known:
                mask[ix] = False
    return x, mask, draws


def masked_reference(
    x: np.ndarray,
    mask: np.ndarray,
    count: int,
    kind: str,
    grid: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """缺失阵元保留实际标称位置，不把剩余阵元压缩成新的ULA。"""
    x = x[mask]
    cov = x @ x.conj().T / x.shape[1]
    a = np.exp(-2j * np.pi * (np.arange(len(mask)) * 0.5)[mask, None] * np.sin(np.deg2rad(grid)))
    if kind == "cbf":
        power = np.einsum("ig,ij,jg->g", a.conj(), cov, a).real / mask.sum()
    elif kind == "mvdr":
        power = 1 / np.maximum(
            np.einsum("ig,ig->g", a.conj(), np.linalg.solve(cov, a)).real, np.finfo(float).tiny
        )
    else:
        u, _, _ = np.linalg.svd(cov)
        power = 1 / np.sum(abs(u[:, count:].conj().T @ a) ** 2, axis=0)
    power /= power.max()
    peaks = np.flatnonzero((power[1:-1] > power[:-2]) & (power[1:-1] > power[2:])) + 1
    return np.sort(grid[peaks[np.argsort(power[peaks])[-count:]]]), power


def audit(root: Path, output: Path) -> None:
    """逐条件核验首试验及高SNR最差值，D/E全试验复核计数。"""
    output.mkdir(parents=True, exist_ok=False)
    entries = json.loads((root / "results.json").read_text(encoding="utf-8"))
    matrices, checks, counters, pairing = [], [], [], {}
    masked_pairing, hardware = {}, []
    grid = np.linspace(-90, 90, 1801)
    for entry in entries:
        c = entry["condition"]
        directory = Path(entry["directory"])
        config = ExperimentConfig.model_validate_json(
            (directory / "config.json").read_text(encoding="utf-8")
        )
        trials = json.loads((directory / "trials.json").read_text(encoding="utf-8"))
        scene, array = build_scene(config)
        labels = [label for label in entry["metrics"] if label in KINDS]
        selected = {label: {0} for label in labels}
        for label in labels:
            if c["snr"] >= 20:
                valid = [t for t in trials if len(t["estimates"].get(label, [])) == c["K"]]
                if valid:
                    selected[label].add(
                        max(
                            valid,
                            key=lambda t: max(
                                abs(np.sort(t["estimates"][label]) - np.sort(t["truth"]))
                            ),
                        )["trial"]
                    )
            failed = [t["trial"] for t in trials if label in t["errors"]]
            if failed:
                selected[label].add(failed[0])
        indices = sorted(set.union(*selected.values()))
        stream = hashlib.sha256()
        masked_stream = hashlib.sha256()
        counter_needed = c["count_method"] != "true"
        iter_indices = (
            range(len(trials)) if counter_needed or c["case"] in ("C", "D", "E") else indices
        )
        for idx in iter_indices:
            obs = scene.generate(RNGTree(config.scenario.seed).for_trial(idx))
            stream.update(obs.X.tobytes())
            if c["known"]:
                trial_mask = scene.algorithm_array(
                    RNGTree(config.scenario.seed).for_trial(idx)
                ).element_mask
                masked_stream.update(obs.X[trial_mask].tobytes())
            t = trials[idx]
            count = int(t["source_count"])
            if counter_needed:
                mdl, aic, floor = counter_reference(obs.X)
                scores = mdl if c["count_method"] == "mdl" else aic
                ref = int(np.argmin(scores))
                gap = float(np.partition(scores, 1)[1] - scores.min())
                counters.append(
                    dict(
                        key=entry["key"],
                        trial=idx,
                        count=count,
                        reference=ref,
                        passed=count == ref,
                        floor=floor,
                        margin=gap,
                        near_tie=gap < 1e-8,
                        scores=scores.tolist(),
                    )
                )
            if idx not in indices:
                continue
            expected, mask, _draws = independent_observation(config, idx)
            if idx == 0:
                hardware.append(
                    dict(
                        key=entry["key"],
                        draws=[
                            dict(
                                stage=stage,
                                plugin=item.impairment.id,
                                params=item.params.model_dump(),
                                realization=item.realization_mode,
                                draw=draw,
                            )
                            for stage, item, draw in _draws
                        ],
                    )
                )
            algorithm_array = scene.algorithm_array(RNGTree(config.scenario.seed).for_trial(idx))
            x_error = float(np.max(abs(expected - obs.X)))
            expected_source_covariance = np.eye(c["K"], dtype=complex)
            if c["kind"] == "rho":
                expected_source_covariance += c["value"] * (
                    np.ones((c["K"], c["K"])) - np.eye(c["K"])
                )
            matrices.append(
                dict(
                    key=entry["key"],
                    trial=idx,
                    x_error=x_error,
                    data_passed=bool(np.allclose(expected, obs.X, atol=1e-10, rtol=1e-10)),
                    mask_passed=bool(np.array_equal(mask, algorithm_array.element_mask)),
                    nominal_passed=bool(np.array_equal(array.positions, algorithm_array.positions)),
                    source_covariance_passed=bool(
                        np.allclose(
                            scene.config.correlation.to_matrix(),
                            expected_source_covariance,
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
                    truth_passed=bool(
                        np.allclose(scene.config.angles, c["angles"], atol=1e-12, rtol=0)
                    ),
                )
            )
            cov = obs.X @ obs.X.conj().T / obs.N
            for label in labels:
                if idx not in selected[label]:
                    continue
                row = dict(
                    key=entry["key"],
                    trial=idx,
                    algorithm=label,
                    count=count,
                    formal=t["estimates"].get(label),
                    production_error=t["errors"].get(label),
                )
                # CBF/MVDR的寻峰在K=0时返回空集；子空间法拒绝。均不得强制改成1。
                if count == 0:
                    if label in ("CBF", "MVDR"):
                        row.update(
                            passed=label not in t["errors"] and t["estimates"].get(label) == [],
                            reference=[],
                            reason="zero_count_empty_estimate",
                        )
                    else:
                        row.update(
                            passed="正整数" in t["errors"].get(label, ""),
                            reason="zero_count_downstream_rejection",
                        )
                else:
                    try:
                        if c["known"]:
                            ref, spectrum = masked_reference(obs.X, mask, count, KINDS[label], grid)
                        else:
                            ref, spectrum = reference_covariance(
                                cov, count, KINDS[label], grid, 0.5
                            )
                        error = angle_error(np.array(t["estimates"].get(label, [])), ref)
                        row.update(
                            reference=ref.tolist(),
                            difference_deg=error,
                            passed=error is not None and error <= 1e-6 and label not in t["errors"],
                        )
                        cls = {"CBF": CBF, "MVDR": MVDR, "MUSIC": MUSIC}.get(label)
                        if cls:
                            settings = next(a for a in config.algorithms if a.get_label() == label)
                            params = cls.Params.model_validate(
                                config.search_parameters(cls, settings.params)
                            )
                            ctx = RunContext(
                                device="cpu",
                                log=logging.getLogger("audit"),
                                want_spectrum=True,
                                workspace=None,
                                rng=RNGTree(config.scenario.seed).for_scenario(),
                            )
                            algo = cls()
                            algo.configure(params, algorithm_array, ctx)
                            replay = algo.estimate(Observation(X=obs.X.copy(), K=count), ctx)
                            spectrum_error = float(np.max(abs(replay.spectrum.values - spectrum)))
                            row.update(spectrum_error=spectrum_error)
                            row["passed"] = bool(row["passed"] and spectrum_error <= 1e-8)
                            algo.close()
                    except Exception as exc:
                        row.update(passed=False, reference_exception=repr(exc))
                bad_precision = (
                    row["formal"] is None
                    or len(row["formal"]) != c["K"]
                    or max(abs(np.sort(row["formal"]) - np.sort(t["truth"]))) > 1
                )
                if not row["passed"] or bad_precision:
                    path = output / f"{entry['key']}_{idx}.npz"
                    if not path.exists():
                        temp = path.with_suffix(".tmp.npz")
                        np.savez_compressed(temp, X=obs.X, mask=mask, truth=t["truth"], count=count)
                        temp.replace(path)
                    row["observation_file"] = str(path)
                checks.append(row)
        if c["case"] in ("C", "D", "E"):
            identity = json.dumps(
                {
                    k: v
                    for k, v in c.items()
                    if k not in ("count_method", "known", "cnn", "index", "group")
                },
                sort_keys=True,
            )
            digest = stream.hexdigest()
            if identity in pairing:
                assert pairing[identity] == digest, "同一物理场景的路径观测不一致"
            pairing[identity] = digest
            if c["known"]:
                identity = json.dumps(
                    {
                        k: v
                        for k, v in c.items()
                        if k not in ("mode", "count_method", "known", "cnn", "index", "group")
                    },
                    sort_keys=True,
                )
                digest = masked_stream.hexdigest()
                if identity in masked_pairing:
                    assert (
                        masked_pairing[identity] == digest
                    ), "两故障模式剔除相同阵元后应得到相同观测"
                masked_pairing[identity] = digest
        print("audited", entry["key"], flush=True)
    write_json(output / "audit.json", dict(matrix=matrices, reference=checks))
    write_json(output / "counters.json", counters)
    write_json(output / "pairing.json", pairing)
    write_json(output / "masked_pairing.json", masked_pairing)
    write_json(output / "hardware_draws.json", hardware)
    write_json(
        output / "summary.json",
        dict(
            reference_checks=len(checks),
            reference_failures=sum(not r["passed"] for r in checks),
            matrix_checks=len(matrices),
            matrix_failures=sum(
                not all(v for k, v in r.items() if k.endswith("_passed")) for r in matrices
            ),
            counter_checks=len(counters),
            counter_failures=sum(not r["passed"] for r in counters),
            counter_near_ties=sum(r["near_tie"] for r in counters),
            paired_physical_groups=len(pairing),
            paired_known_failure_modes=len(masked_pairing),
            observations_saved=len(list(output.glob("*.npz"))),
        ),
    )


def pure_noise(output: Path) -> None:
    """K=0纯噪声诊断，不构造禁止零信源的生产实验配置，不调用测角算法。"""
    output.mkdir(parents=True, exist_ok=False)
    rows, details = [], []
    for n in (8, 16, 32, 200, 1000):
        for variance in (0.01, 1, 100):
            counts = {m: [] for m in ("mdl", "aic")}
            for trial in range(2000):
                rng = np.random.default_rng(
                    np.random.SeedSequence(2026113030000, spawn_key=(n, trial))
                )
                x = (rng.normal(size=(16, n)) + 1j * rng.normal(size=(16, n))) * np.sqrt(
                    variance / 2
                )
                mdl, aic, floor = counter_reference(x)
                for method, scores in (("mdl", mdl), ("aic", aic)):
                    count = estimate_source_count(Observation(X=x, K=None), method)
                    counts[method].append(count)
                    details.append(
                        dict(
                            N=n,
                            variance=variance,
                            trial=trial,
                            method=method,
                            count=count,
                            reference=int(np.argmin(scores)),
                            floor=floor,
                            scores=scores.tolist(),
                            passed=count == int(np.argmin(scores)),
                        )
                    )
            for method, values in counts.items():
                rows.append(
                    dict(
                        N=n,
                        variance=variance,
                        method=method,
                        n=2000,
                        false_positive=float(np.mean(np.array(values) > 0)),
                        accuracy_ci=wilson(int(np.sum(np.array(values) == 0)), 2000),
                        histogram=np.bincount(values, minlength=16).tolist(),
                    )
                )
            print("noise", n, variance, flush=True)
    write_json(output / "metrics.json", rows)
    write_json(output / "trials.json", details)
    write_json(
        output / "summary.json",
        dict(
            observations=30000,
            count_evaluations=len(details),
            failures=sum(not r["passed"] for r in details),
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--noise", action="store_true")
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        if args.noise:
            pure_noise(args.output)
        else:
            audit(args.input, args.output)
