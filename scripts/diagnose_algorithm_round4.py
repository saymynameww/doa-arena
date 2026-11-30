"""对第四批独立公式超差作数值诊断；原失败判定和容差不变。"""

from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path

import numpy as np
from audit_algorithm_reference import angle_error
from run_algorithm_matrix import write_json
from threadpoolctl import threadpool_limits

from arena.core.algorithms import CBF, ESPRIT, MUSIC, MVDR, RootMUSIC
from arena.core.config import ExperimentConfig
from arena.core.rng import RNGTree
from arena.core.runner.core import build_scene
from arena_api import Observation, RunContext


def diagnose(root: Path, audit: Path, output: Path) -> None:
    """重放生产实现、检查秩和谱平坦度，将数值敏感与已知实现错误分开。"""
    entries = {r["key"]: r for r in json.loads((root / "results.json").read_text(encoding="utf-8"))}
    failures = [
        r
        for r in json.loads((audit / "audit.json").read_text(encoding="utf-8"))["reference"]
        if not r["passed"]
    ]
    rows = []
    for failure in failures:
        key, label, idx, count = (failure[k] for k in ("key", "algorithm", "trial", "count"))
        if count == 0:
            rows.append(
                dict(failure, diagnosis="zero_count_contract_mismatch", replay_passed=False)
            )
            continue
        directory = Path(entries[key]["directory"])
        config = ExperimentConfig.model_validate_json(
            (directory / "config.json").read_text(encoding="utf-8")
        )
        scene, _ = build_scene(config, idx)
        obs = scene.generate(RNGTree(config.scenario.seed).for_trial(idx))
        array = scene.algorithm_array(RNGTree(config.scenario.seed).for_trial(idx))
        cov = obs.covariance()
        eigenvalues, eigenvectors = np.linalg.eigh(cov)
        vectors = eigenvectors[:, ::-1]
        signal, noise = vectors[:, :count], vectors[:, count:]
        first, second = signal[:-1], signal[1:]
        augmented = np.column_stack((first, second))
        projector = noise @ noise.conj().T
        a = np.exp(
            -2j
            * np.pi
            * np.arange(16)[:, None]
            * 0.5
            * np.sin(np.deg2rad(np.linspace(-90, 90, 1801)))
        )
        denominator = np.sum(abs(noise.conj().T @ a) ** 2, axis=0)
        _, singular, vh = np.linalg.svd(augmented, full_matrices=True)
        v22 = vh.conj().T[count:, count:]
        trace = dict(
            **failure,
            covariance_rank=int(np.linalg.matrix_rank(cov)),
            eigenvalues=eigenvalues.tolist(),
            signal_shift_rank=int(np.linalg.matrix_rank(first)),
            signal_shift_columns=count,
            signal_shift_condition=float(np.linalg.cond(first)),
            augmented_shape=list(augmented.shape),
            augmented_rank=int(np.linalg.matrix_rank(augmented)),
            augmented_singular_values=singular.tolist(),
            tls_v22_condition=float(np.linalg.cond(v22)),
            noise_projector_off_diagonal_norm=float(
                np.linalg.norm(projector - np.diag(np.diag(projector)))
            ),
            music_denominator_relative_range=float(
                np.ptp(denominator) / max(np.mean(denominator), np.finfo(float).tiny)
            ),
        )
        cls = {
            "CBF": CBF,
            "MVDR": MVDR,
            "MUSIC": MUSIC,
            "Root-MUSIC": RootMUSIC,
            "LS-ESPRIT": ESPRIT,
            "TLS-ESPRIT": ESPRIT,
        }[label]
        setting = next(a for a in config.algorithms if a.get_label() == label)
        params = cls.Params.model_validate(config.search_parameters(cls, setting.params))
        ctx = RunContext(
            device="cpu",
            log=logging.getLogger("diagnostic"),
            want_spectrum=True,
            workspace=None,
            rng=RNGTree(config.scenario.seed).for_scenario(),
        )
        algo = cls()
        try:
            algo.configure(params, array, ctx)
            replay = algo.estimate(Observation(X=obs.X.copy(), K=count), ctx)
            error = angle_error(np.array(failure["formal"] or []), replay.angles)
            trace.update(
                production_replay=replay.angles.tolist(),
                replay_error_deg=error,
                replay_passed=error is not None and error <= 1e-6,
            )
        except Exception as exc:
            trace.update(
                replay_exception=repr(exc),
                replay_passed=failure.get("production_error") == str(exc),
            )
        finally:
            algo.close()
        if trace["music_denominator_relative_range"] < 1e-10:
            trace["diagnosis"] = "flat_music_spectrum_and_degenerate_fault_subspace"
        elif trace["signal_shift_rank"] < count or trace["tls_v22_condition"] > 1e12:
            trace["diagnosis"] = "rank_deficient_or_ill_conditioned_rotation"
        else:
            trace["diagnosis"] = "requires_case_review"
        # 不将诊断分类改写成独立角度对照通过。
        rows.append(trace)
    output.mkdir(parents=True, exist_ok=False)
    write_json(output / "cases.json", rows)
    write_json(
        output / "summary.json",
        dict(
            failures_retained=len(rows),
            production_replay_failures=sum(not r["replay_passed"] for r in rows),
            diagnoses={
                name: sum(r["diagnosis"] == name for r in rows)
                for name in sorted({r["diagnosis"] for r in rows})
            },
        ),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--audit", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        diagnose(args.input, args.audit, args.output)
