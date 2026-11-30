"""随机故障知情掩码必须对应实际观测，不能再次抽到另一套硬件。"""

import logging

import numpy as np
import pytest

from arena.core.config import ExperimentConfig
from arena.core.impairments.element_failure import ElementFailure
from arena.core.rng import RNGTree
from arena.core.runner.core import build_scene, run_trial
from arena_api import Algorithm, Estimate, RunContext


@pytest.mark.parametrize("realization", ["per_trial", "fixed"])
@pytest.mark.parametrize(
    "faults",
    [
        [("zero", True)],
        [("noise_only", True)],
        # 配置顺序与生成阶段相反，而且只允许透露其中一个实例。
        [("zero", True), ("noise_only", False)],
        [("zero", False), ("noise_only", True)],
    ],
)
def test_known_mask_matches_applied_faults_without_changing_x(monkeypatch, faults, realization):
    applied_masks = []
    original = ElementFailure.apply

    def observe_apply(self, data, draw, params):
        output = original(self, data, draw, params)
        if params.known:
            applied_masks.append(~np.all(output == 0, axis=1))
        return output

    monkeypatch.setattr(ElementFailure, "apply", observe_apply)
    config = ExperimentConfig.model_validate(
        {
            "scenario": {
                "seed": 2026113010012,
                "array": {"type": "ula", "params": {"M": 16, "d": 0.5}},
                "impairments": [
                    {
                        "type": "element_failure",
                        "realization": realization,
                        "params": {"count": 4, "mode": mode, "known": known},
                    }
                    for mode, known in faults
                ],
            }
        }
    )
    scene, _ = build_scene(config)
    expected_x = scene.generate(RNGTree(config.scenario.seed).for_trial(3)).X.copy()
    expected_mask = np.logical_and.reduce(applied_masks)

    class Probe(Algorithm):
        id = "fault_probe"
        name = "故障掩码探针"
        version = "1.0.0"

        def configure(self, params, array, ctx):
            self.mask = array.element_mask.copy()

        def estimate(self, obs, ctx):
            # 这里要求逐元素一致，容差为零：修复不允许改变生成数据。
            np.testing.assert_array_equal(obs.X, expected_x)
            np.testing.assert_array_equal(self.mask, expected_mask)
            return Estimate(np.array([-10.0, 10.0]))

    probe = Probe()
    probe._loaded_parameters = {}
    ctx = RunContext(
        device="cpu",
        log=logging.getLogger(__name__),
        want_spectrum=False,
        workspace=None,
        rng=RNGTree(config.scenario.seed).for_scenario(),
    )
    scene, _ = build_scene(config)
    result = run_trial(3, scene, {"probe": probe}, RNGTree(config.scenario.seed).for_trial(3), ctx)
    assert result.errors == {}
    assert "probe" in result.estimates
