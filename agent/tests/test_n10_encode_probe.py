import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('n10', Path(__file__).parents[1] / 'tools' / 'n10_encode_probe.py')
n10 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(n10)


def test_percentile_nearest_rank_and_empty():
    assert n10.percentile([], .95) is None
    assert n10.percentile([3, 1, 2, 4], .95) == 4
    assert n10.percentile([3, 1, 2, 4], .5) == 2


def test_saturation_limits_and_missing_capacity():
    assert not n10.saturated(79, 84, 100)
    assert n10.saturated(80, 0, 100)
    assert n10.saturated(40, 85, 100)
    assert n10.saturated(40, 0, 0)


def test_guard_encoder_attribution():
    assert n10.only_own_encoders([101, 102], {100, 101, 102})
    assert not n10.only_own_encoders([101, 999], {100, 101, 102})
    assert not n10.only_own_encoders([0], {0, 100})


def test_open_agent_session_blocks():
    assert n10.agent_log_active('event=connection.start\n')
    assert not n10.agent_log_active('event=connection.start\nevent=stop.finished\n')
    assert n10.agent_log_active('event=connection.start\nevent=stop.finished result=failed\n')


def test_stage_findings_detects_low_fps_and_encode_over_budget():
    result = {'fps': 60, 'workers': [{'frames': 40, 'elapsed_s': 1, 'encode_ms_p95': 20}]}
    assert len(n10.stage_findings(result)) == 2
