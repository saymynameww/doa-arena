"""研究成本记录落盘异常的回归，不运行实际性能计时。"""

import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from scripts import benchmark_algorithm_closeout as benchmark


def test_transient_replace_denial_retries_without_changing_payload(monkeypatch, tmp_path):
    """Windows短时共享拒绝后重试，数据和目标不变。"""
    writer = Mock(side_effect=[PermissionError("WinError 5"), None])
    monkeypatch.setitem(sys.modules, "run_algorithm_matrix", SimpleNamespace(write_json=writer))
    sleeper = Mock()
    monkeypatch.setattr(benchmark.time, "sleep", sleeper)
    path, payload = tmp_path / "含中文证据.json", {"failure": "retained", "ms": 1.25}
    benchmark.write_json(path, payload)
    assert writer.call_count == 2
    assert all(c.args == (path, payload) for c in writer.call_args_list)
    sleeper.assert_called_once_with(0.1)


def test_persistent_replace_denial_remains_failure(monkeypatch, tmp_path):
    """永久拒绝不能无限重试或报告成功。"""
    writer = Mock(side_effect=PermissionError("WinError 5"))
    monkeypatch.setitem(sys.modules, "run_algorithm_matrix", SimpleNamespace(write_json=writer))
    sleeper = Mock()
    monkeypatch.setattr(benchmark.time, "sleep", sleeper)
    with pytest.raises(PermissionError):
        benchmark.write_json(tmp_path / "record.json", {"ms": 1.25})
    assert writer.call_count == 10
    assert sleeper.call_count == 9


def test_nonsharing_error_is_not_silenced(monkeypatch, tmp_path):
    """磁盘等其他错误立即传播，避免把失败当成缓存冲突。"""
    writer = Mock(side_effect=OSError("disk full"))
    monkeypatch.setitem(sys.modules, "run_algorithm_matrix", SimpleNamespace(write_json=writer))
    with pytest.raises(OSError, match="disk full"):
        benchmark.write_json(tmp_path / "record.json", {"ms": 1.25})
    assert writer.call_count == 1
