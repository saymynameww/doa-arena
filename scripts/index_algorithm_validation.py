"""生成四批实验的轻量索引，只提交定位/哈希，不复制实验数据。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from run_algorithm_matrix import write_json


def main() -> None:
    """核对每个已完成配置存在，索引来源与原始证据保持只读。"""
    output = Path("docs/data/algorithm_closeout_20261130")
    output.mkdir(parents=True, exist_ok=True)
    batches = []
    roots = [
        "algorithm_matrix_20261129",
        "algorithm_round2_20261129",
        "algorithm_round3_20261129",
        "algorithm_round4_20261130",
    ]
    for number, root in enumerate(roots, 1):
        for phase in ["formal"] if number == 1 else ["formal", "confirm"]:
            directory = Path("runs") / root / phase
            manifest = directory / "results.json"
            rows = json.loads(manifest.read_text(encoding="utf-8"))
            cases = []
            for row in rows:
                config = Path(row["directory"]) / "config.json"
                assert config.is_file() and row["status"] == "completed"
                cases.append(
                    dict(
                        key=row["key"],
                        directory=Path(row["directory"]).as_posix(),
                        seed=row["seed"],
                        config_sha256=hashlib.sha256(config.read_bytes()).hexdigest(),
                    )
                )
            record = dict(
                round=number,
                phase=phase,
                manifest=manifest.as_posix(),
                manifest_sha256=hashlib.sha256(manifest.read_bytes()).hexdigest(),
                protocol=(directory / "protocol.json").as_posix(),
                scoring_version=1 if number == 1 else 2,
                cases=cases,
            )
            write_json(output / f"round{number}_{phase}.json", record)
            batches.append(
                {k: v for k, v in record.items() if k != "cases"}
                | dict(index=f"round{number}_{phase}.json", conditions=len(cases))
            )
    root = Path("runs/algorithm_closeout_20261130/degeneracy")
    failures = json.loads((root / "failures.json").read_text(encoding="utf-8"))
    write_json(
        output / "retained_failures.json",
        [
            dict(
                phase=r["phase"],
                key=r["key"],
                algorithm=r["algorithm"],
                trial=r["trial"],
                count=r["count"],
                observation_sha256=r["observation_sha256"],
                passed=False,
                production_error=r.get("production_error"),
                diagnosis=r["diagnosis"],
            )
            for r in failures
        ],
    )
    observations = json.loads((root / "observations.json").read_text(encoding="utf-8"))
    write_json(output / "degeneracy_summary.json", observations)
    rescoring = Path("runs/algorithm_matrix_20261129/scoring_v2")
    write_json(
        output / "index.json",
        dict(
            date="2026-11-30",
            batches=batches,
            first_round_rescoring="runs/algorithm_matrix_20261129/scoring_v2",
            first_round_current_scoring_version=2,
            rescoring_hashes={
                (rescoring / name).as_posix(): hashlib.sha256(
                    (rescoring / name).read_bytes()
                ).hexdigest()
                for name in ("summary.json", "comparison.json", "comparison.csv")
            },
            cost="runs/algorithm_closeout_20261130/formal",
            cost_repeat="runs/algorithm_closeout_20261130/repeat",
            cost_summaries=[
                f"docs/figures/algorithm_closeout_20261130/{phase}/summary.json"
                for phase in ("formal", "repeat")
            ],
            failures="retained_failures.json",
            raw_data_committed=False,
        ),
    )
    print(f"完成 {len(batches)} 批清单，共 {sum(b['conditions'] for b in batches)} 个配置")


if __name__ == "__main__":
    main()
