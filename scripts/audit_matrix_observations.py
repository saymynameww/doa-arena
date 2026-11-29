"""复核双协议观测缩放，并对高 SNR 最差试验作独立公式诊断。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np
from audit_algorithm_reference import ANGLE_ATOL, angle_error, reference
from run_algorithm_matrix import CASES, write_json
from threadpoolctl import threadpool_limits

from arena.core.config import ExperimentConfig
from arena.core.rng import RNGTree
from arena.core.runner.core import build_scene


def audit(root: Path) -> dict:
    """保留输入、条件数和原容差失败，不对病态样例放宽比较门限。"""
    rows = json.loads((root / "results.json").read_text(encoding="utf-8"))
    indexed = {(row["group"], row["case"], row["snr_db"]): row for row in rows}
    scale_checks = []
    outliers = []
    observations = {}
    configs = {}
    for key, row in indexed.items():
        document = json.loads((Path(row["directory"]) / "config.json").read_text(encoding="utf-8"))
        configs[key] = ExperimentConfig.model_validate(document)
    for case in CASES:
        for snr in range(-10, 21, 5):
            first = configs["arena_default", case, snr]
            second = configs["training_scale", case, snr]
            scene1, _ = build_scene(first)
            scene2, _ = build_scene(second)
            for index in (0, 249, 499):
                a = scene1.generate(RNGTree(first.scenario.seed).for_trial(index)).X
                b = scene2.generate(RNGTree(second.scenario.seed).for_trial(index)).X
                expected = a * 10 ** (-snr / 20)
                scale_checks.append(
                    {
                        "case": case,
                        "snr_db": snr,
                        "trial": index,
                        "max_abs_error": float(np.max(np.abs(b - expected))),
                        "passed": bool(np.allclose(b, expected, atol=1e-12, rtol=1e-12)),
                    }
                )
    for key, row in indexed.items():
        if key[2] != 20:
            continue
        config = configs[key]
        scene, _ = build_scene(config)
        trials = json.loads((Path(row["directory"]) / "trials.json").read_text(encoding="utf-8"))
        for label, kind in [
            ("CBF", "cbf"),
            ("MVDR", "mvdr"),
            ("MUSIC", "music"),
            ("Root-MUSIC", "root_music"),
            ("LS-ESPRIT", "ls"),
            ("TLS-ESPRIT", "tls"),
        ]:
            candidates = [trial for trial in trials if len(trial["estimates"].get(label, [])) == 2]
            if not candidates:
                outliers.append(
                    {"key": row["key"], "algorithm": label, "status": "no_valid_estimate"}
                )
                continue
            worst = max(
                candidates,
                key=lambda t: np.max(np.abs(np.sort(t["estimates"][label]) - np.sort(t["truth"]))),
            )
            obs = scene.generate(RNGTree(config.scenario.seed).for_trial(worst["trial"]))
            observations[f"{row['key']}_{kind}_{worst['trial']}"] = obs.X
            expected, _ = reference(obs.X, 2, kind, np.linspace(-90, 90, 1801))
            difference = angle_error(np.array(worst["estimates"][label]), expected)
            outliers.append(
                {
                    "key": row["key"],
                    "algorithm": label,
                    "trial": worst["trial"],
                    "truth": worst["truth"],
                    "formal_estimate": worst["estimates"][label],
                    "independent_estimate": expected.tolist(),
                    "reference_difference_deg": difference,
                    "covariance_condition": float(np.linalg.cond(obs.X @ obs.X.conj().T)),
                    "angle_atol": ANGLE_ATOL,
                    "passed": difference is not None and difference <= ANGLE_ATOL,
                }
            )
    temporary = root / "outlier_observations.tmp.npz"
    np.savez_compressed(temporary, **observations)
    temporary.replace(root / "outlier_observations.npz")
    result = {
        "scale_checks": scale_checks,
        "outliers": outliers,
        "scale_passed": all(item["passed"] for item in scale_checks),
        "outlier_reference_failures": sum(not item.get("passed", False) for item in outliers),
    }
    write_json(root / "observation_audit.json", result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    args = parser.parse_args()
    with threadpool_limits(limits=1):
        result = audit(args.input)
    print(
        json.dumps(
            {
                "scale_passed": result["scale_passed"],
                "outlier_reference_failures": result["outlier_reference_failures"],
            }
        )
    )
