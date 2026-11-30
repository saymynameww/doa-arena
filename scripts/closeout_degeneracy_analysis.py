"""对44项保留失败增加坐标子空间解析对照，所有输出另存。"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
from run_algorithm_matrix import write_json
from threadpoolctl import threadpool_limits

from arena.core.config import ExperimentConfig
from arena.core.rng import RNGTree
from arena.core.runner.core import build_scene
from arena_api import kit


def main(root: Path, output: Path) -> None:
    """逐行索引与逐观测解析证据分开，保留正式与复核来源。"""
    output.mkdir(parents=True, exist_ok=False)
    unique, failures = {}, []
    for phase in ("formal", "confirm"):
        entries = {
            r["key"]: r
            for r in json.loads((root / phase / "results.json").read_text(encoding="utf-8"))
        }
        rows = json.loads((root / f"{phase}_diagnostic/cases.json").read_text(encoding="utf-8"))
        for row in rows:
            config = ExperimentConfig.model_validate_json(
                (Path(entries[row["key"]]["directory"]) / "config.json").read_text(encoding="utf-8")
            )
            scene, _ = build_scene(config, row["trial"])
            obs = scene.generate(RNGTree(config.scenario.seed).for_trial(row["trial"]))
            digest = hashlib.sha256(obs.X.tobytes()).hexdigest()
            failures.append(dict(phase=phase, observation_sha256=digest, **row))
            if digest in unique:
                continue
            r = obs.covariance()
            _, u = np.linalg.eigh(r)
            k = row["count"]
            s, noise = u[:, ::-1][:, :k], u[:, ::-1][:, k:]
            first, second = s[:-1], s[1:]
            phi = np.linalg.lstsq(first, second, rcond=None)[0]
            healthy = np.flatnonzero(~np.all(obs.X == 0, axis=1))
            h = np.eye(obs.M)[:, healthy]
            phi0 = np.linalg.lstsq(h[:-1], h[1:], rcond=None)[0]
            q = h.conj().T @ s
            projection = noise @ noise.conj().T
            coefficients = np.array(
                [np.trace(projection, offset=i) for i in range(1 - obs.M, obs.M)]
            )
            off = np.delete(coefficients, obs.M - 1)
            _, singular, vh = np.linalg.svd(np.column_stack((first, second)), full_matrices=True)
            exact_singular = np.linalg.svd(np.column_stack((h[:-1], h[1:])), compute_uv=False)
            # 对原始正常K=2使用同一观测，记录对照，不替换K=14结果。
            control = {}
            for method in ("ls", "tls"):
                try:
                    control[method] = kit.esprit(r, 2, 0.5, method).tolist()
                except Exception as exc:
                    control[method] = repr(exc)
            unique[digest] = dict(
                representative=[phase, row["key"], row["trial"]],
                fault_indices=np.flatnonzero(np.all(obs.X == 0, axis=1)),
                covariance_rank=np.linalg.matrix_rank(r),
                shift_rank=np.linalg.matrix_rank(first),
                shift_condition=np.linalg.cond(first),
                ls_coordinate_equivalence_norm=np.linalg.norm(phi - q.conj().T @ phi0 @ q),
                ideal_shift_power14_norm=np.linalg.norm(np.linalg.matrix_power(phi0, 14)),
                actual_eigenvalue_radii=np.abs(np.linalg.eigvals(phi)),
                root_center=coefficients[obs.M - 1].real,
                root_off_center_max=np.max(abs(off)),
                projector_coordinate_error=np.linalg.norm(projection - (np.eye(obs.M) - h @ h.T)),
                augmented_singular=singular,
                coordinate_augmented_singular=exact_singular,
                v22_condition=np.linalg.cond(vh.conj().T[k:, k:]),
                true_k_control=control,
            )
    assert len(failures) == 44 and len(unique) == 7
    write_json(output / "failures.json", failures)
    write_json(output / "observations.json", unique)
    # 一份明确反例即可否定“FB自动长度对任意相干相位都保证满秩”。
    angles = np.array([-10.35, 10.35])
    a = kit.ula_steering(angles, 16)
    phases = -np.pi * 15 * 0.5 * np.sin(np.deg2rad(angles))
    signal = a @ np.exp(-1j * phases)
    covariance = np.outer(signal, signal.conj())
    fb = kit.spatial_smoothing(covariance, 16, True)
    fss = kit.spatial_smoothing(covariance, 12, False)
    write_json(
        output / "fb_counterexample.json",
        dict(
            angles=angles,
            source_coefficient_phases_deg=np.rad2deg(-phases),
            original_rank=np.linalg.matrix_rank(covariance),
            fb_auto_rank=np.linalg.matrix_rank(fb),
            forward12_rank=np.linalg.matrix_rank(fss),
            fb_eigenvalues=np.linalg.eigvalsh(fb),
            note="仅解析构造反例；不修改默认值，不加入正式精度排名",
        ),
    )
    print(f"保留 {len(failures)} 项失败，完成 {len(unique)} 份观测解析对照")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        main(args.root, args.output)
