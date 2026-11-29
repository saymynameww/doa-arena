"""评分并列解、版本兼容及原始证据保留回归。"""

from itertools import permutations

import numpy as np
import pytest

from arena.core.config import ExperimentConfig
from arena.core.metrics.compute import compute_metrics
from arena.core.metrics.matching import match_angles
from arena_api import Estimate, kit


def test_sorted_assignment_is_permutation_invariant_and_squared_optimal():
    truth = np.array([-85.0, 85.0, 0.0])
    estimates = np.array([86.0, 89.0, 20.0])
    optimum = min(np.sum((np.array(p) - truth) ** 2) for p in permutations(estimates))
    for p in permutations(estimates):
        for q in permutations(truth):
            _, errors = match_angles(np.array(p), np.array(q))
            # 整数角度可精确表达，容差仅防汇总浮点舍入。
            np.testing.assert_allclose(np.sum(errors**2), optimum, atol=1e-12, rtol=0)


def test_tie_and_small_perturbation():
    truth = np.array([-85.0, 85.0])
    for delta in (0, 1e-10, -1e-10):
        _, errors = match_angles(np.array([89.0, 86.0 + delta]), truth)
        np.testing.assert_allclose(errors, [171 + delta, 4], atol=1e-12, rtol=0)
    value = compute_metrics([Estimate.from_angles([89, 86])], truth)["rmse_mean"]
    assert value == pytest.approx(np.sqrt((171**2 + 4**2) / 2))


def test_legacy_and_unequal_keep_original_matching():
    for estimates in (np.array([89, 86]), np.array([89]), np.array([])):
        truth = np.array([-85, 85])
        legacy = kit.hungarian_matching(estimates, truth)
        actual = match_angles(estimates, truth, 1)
        for x, y in zip(legacy, actual):
            np.testing.assert_array_equal(x, y)
        if len(estimates) != len(truth):
            for x, y in zip(legacy, match_angles(estimates, truth, 2)):
                np.testing.assert_array_equal(x, y)
    assert match_angles(np.array([]), np.array([]))[0].shape == (0, 2)


def test_config_version_defaults_and_rejection():
    assert ExperimentConfig().metrics.scoring_version == 2
    assert ExperimentConfig.model_validate({"metrics": {}}).metrics.scoring_version == 1
    assert (
        ExperimentConfig.model_validate({"metrics": {"scoring_version": 2}}).metrics.scoring_version
        == 2
    )
    with pytest.raises(ValueError):
        ExperimentConfig.model_validate({"metrics": {"scoring_version": 3}})
    with pytest.raises(ValueError):
        match_angles(np.array([[1]]), np.array([[1]]))


def test_version_recompute_archives_old_files_and_keeps_raw(tmp_path):
    import json

    import arena
    from arena.core.storage.reader import read_result

    directory_root = tmp_path / "中文评分回归"
    result = arena.run(
        {"type": "single", "algorithms": [{"id": "music"}], "metrics": {"scoring_version": 1}},
        workspace=directory_root,
    )
    directory = directory_root / "experiments" / result.metadata["experiment_id"]
    originals = {
        name: (directory / name).read_bytes()
        for name in ("config.json", "summary.json", "results.npz", "meta.json")
    }
    with np.load(directory / "results.npz", allow_pickle=False) as data:
        estimates = data["estimates"].copy()
    arena.recompute_metrics(directory, {"scoring_version": 2})
    archive = next((directory / "scoring_history").iterdir())
    for name, data in originals.items():
        assert (archive / name).read_bytes() == data
    assert read_result(archive).config["metrics"]["scoring_version"] == 1
    assert read_result(directory).config["metrics"]["scoring_version"] == 2
    with np.load(directory / "results.npz", allow_pickle=False) as data:
        np.testing.assert_array_equal(data["estimates"], estimates)
    assert (
        json.loads((directory / "summary.json").read_text(encoding="utf-8"))["scoring_version"] == 2
    )


def test_shared_matching_metrics_arrays_and_legacy_reader(tmp_path):
    import json

    from arena.core.metrics.summary import point_metrics
    from arena.core.runner.results import ExperimentResult, SweepPointResult, TrialResult
    from arena.core.storage import ResultWriter
    from arena.core.storage.reader import read_result

    config = ExperimentConfig.model_validate(
        {
            "type": "single",
            "algorithms": [{"id": "music"}],
            "metrics": {
                "scoring_version": 2,
                "include": ["rmse", "success_rate", "resolution", "time"],
            },
        }
    )
    trial = TrialResult(
        0,
        {"music": Estimate.from_angles([89, 86])},
        {},
        {"music": 1},
        truth_angles=np.array([85, -85]),
    )
    result = ExperimentResult(
        config.model_dump(mode="json"),
        [SweepPointResult(0, None, [trial])],
        {"status": "completed"},
    )
    expected = np.sqrt((171**2 + 4**2) / 2)
    assert point_metrics(result, result.points[0], "music")["rmse_mean"] == pytest.approx(expected)
    ResultWriter(tmp_path).write_experiment(result)
    with np.load(tmp_path / "results.npz", allow_pickle=False) as saved:
        np.testing.assert_array_equal(saved["matched"][0, 0, 0], [89, 86])
        np.testing.assert_allclose(
            saved["metric__rmse__per_source"][0, 0], [4, 171], atol=1e-12, rtol=0
        )
    document = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    document["metrics"].pop("scoring_version")
    (tmp_path / "config.json").write_text(json.dumps(document), encoding="utf-8")
    before = (tmp_path / "config.json").read_bytes()
    assert read_result(tmp_path).config["metrics"]["scoring_version"] == 1
    assert (tmp_path / "config.json").read_bytes() == before


def test_comparison_rejects_mixed_scoring_versions():
    from arena.core.figures.compare import comparison_figure
    from arena.core.runner.results import ExperimentResult

    results = [
        ExperimentResult(
            {
                "type": "sweep",
                "sweep": {"path": "scenario.sources.snr_db"},
                "metrics": {"scoring_version": version},
            },
            [],
            {},
        )
        for version in (1, 2)
    ]
    with pytest.raises(ValueError, match="评分版本不同"):
        comparison_figure(results, "rmse")
