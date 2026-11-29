"""版本化评分匹配；算法输出保持不变。"""

import numpy as np

from arena_api import kit


def match_angles(
    estimates: np.ndarray, truth: np.ndarray, scoring_version: int = 2
) -> tuple[np.ndarray, np.ndarray]:
    """一维等数量 v2 按升序匹配；v1 和数量不等保留原 L1 规则。

    返回索引仍指向原数组，保留原真值列的逐源语义。
    """
    if scoring_version not in (1, 2):
        raise ValueError("不支持的评分版本，请使用 1 或 2")
    estimates = np.asarray(estimates)
    truth = np.asarray(truth)
    if estimates.ndim != 1 or truth.ndim != 1:
        raise ValueError("当前评分仅支持一维角度，请使用一维估计与真值")
    if scoring_version == 1 or len(estimates) != len(truth):
        return kit.hungarian_matching(estimates, truth)
    pairs = np.column_stack(
        (np.argsort(estimates, kind="stable"), np.argsort(truth, kind="stable"))
    )
    errors = np.abs(estimates[pairs[:, 0]] - truth[pairs[:, 1]])
    return pairs, errors
