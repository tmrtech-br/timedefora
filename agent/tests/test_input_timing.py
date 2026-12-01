import logging
import threading
from types import SimpleNamespace

from consoleagent.input_timing import InputTiming
from consoleagent.runtime import ConsoleRuntime, Deps
from consoleagent.config import AgentConfig
from remoteplay.media.webrtc_control import ControlChannel
from test_bug003_controls import state


def test_bounded_summary_percentiles_and_no_identifiers(caplog):
    timing = InputTiming('receive_interval', capacity=4)
    with caplog.at_level(logging.INFO, logger='consoleagent.lifecycle'):
        for i, value in enumerate([100, 1, 2, 3, 4, 5]):
            timing.observe(value, now=i)
        timing.observe(20, now=11)
    assert len(timing.samples) == 0
    assert len(caplog.records) == 1
    message = caplog.records[0].getMessage()
    assert 'samples=4 count=7' in message
    assert 'p50_ms=4.000 p95_ms=20.000 max_ms=100.000' in message
    assert 'session' not in message and 'axes' not in message


def test_receive_interval_counts_only_accepted_states():
    channel = ControlChannel(lambda _: None)
    assert channel.submit(state(1))
    assert not channel.submit(state(1))
    assert not channel.submit('invalid')
    assert channel.submit(state(2))
    assert len(channel.receive_timing.samples) == 1


def test_runtime_measures_lock_wait_without_changing_access_check():
    rt = ConsoleRuntime(AgentConfig(api_url='', agent_token='', api_to_agent_token=''),
                        Deps(link=SimpleNamespace(running=True)))
    rt.session_id = 'active'
    rt.pad = SimpleNamespace(apply=lambda _: None)
    started, done = threading.Event(), threading.Event()
    real_lock = rt._lock
    class ObservedLock:
        def __enter__(self):
            started.set()  # input já tomou o instante inicial da espera
            return real_lock.__enter__()
        def __exit__(self, *args):
            return real_lock.__exit__(*args)
    rt._lock = ObservedLock()
    def command():
        rt.input('active', {'type': 'axis', 'name': 'right_x', 'value': .5})
        done.set()
    with real_lock:
        worker = threading.Thread(target=command)
        worker.start()
        assert started.wait(1)
        assert not done.wait(.025)
    worker.join(1)
    assert done.is_set()
    assert rt.input_lock_timing.samples[-1] >= 20


def test_timing_reaches_the_existing_filtered_log(tmp_path):
    from consoleagent.telemetry import configure_file_logging
    handler = configure_file_logging(tmp_path)
    try:
        timing = InputTiming('console_send_interval')
        timing.interval(0)
        timing.interval(.2)
        timing.interval(10.3)
        handler.flush()
        text = (tmp_path / 'agent.log').read_text(encoding='utf-8')
        assert 'event=input.timing metric=console_send_interval' in text
        assert 'count=2' in text
    finally:
        logging.getLogger().removeHandler(handler)
        handler.close()
