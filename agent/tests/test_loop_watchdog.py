"""Offline tests for the diagnostic event-loop watchdog; no console, no network, no production config."""
import asyncio
import json
import threading
import time

import pytest

from consoleagent.config import ConfigError, load
from consoleagent.loop_watchdog import FILE_NAME, LoopWatchdog


def quick(tmp_path, **kw):
    opts = dict(threshold=.1, heartbeat=.02, poll=.02, extra_dump_at=(.3, .6), cooldown=0.0)
    opts.update(kw)
    return LoopWatchdog(tmp_path, **opts)


def records(tmp_path):
    out = []
    for line in (tmp_path / FILE_NAME).read_bytes().decode('utf-8', 'replace').splitlines():
        if line.startswith('{'):
            out.append(json.loads(line))
    return out


def text(tmp_path):
    return (tmp_path / FILE_NAME).read_bytes().decode('utf-8', 'replace')


def run(coro):
    return asyncio.run(coro)


def blocker_sleep(seconds):
    time.sleep(seconds)


def test_healthy_loop_has_no_incident(tmp_path):
    async def main():
        w = quick(tmp_path).start(asyncio.get_running_loop())
        for _ in range(15):
            await asyncio.sleep(.04)
        w.stop()
        return w
    w = run(main())
    assert w.incidents == 0
    assert [r['ev'] for r in records(tmp_path)] == ['start', 'stop']
    assert 'Thread ' not in text(tmp_path)


@pytest.mark.parametrize('seconds', [.5, 1.0])
def test_simulated_block_is_captured_while_blocked(tmp_path, seconds):
    async def main():
        w = quick(tmp_path).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        blocker_sleep(seconds)          # bloqueia o proprio loop
        await asyncio.sleep(.2)
        w.stop()
        return w
    w = run(main())
    recs = records(tmp_path)
    assert w.incidents == 1
    start = next(r for r in recs if r['ev'] == 'incidente_inicio')
    end = next(r for r in recs if r['ev'] == 'incidente_fim')
    assert start['idade_heartbeat_ms'] < seconds * 1000
    assert seconds * 1000 * .8 <= end['duracao_ms'] <= seconds * 1000 + 600
    # a pilha capturada durante a interrupcao aponta a funcao responsavel
    assert 'blocker_sleep' in text(tmp_path)
    assert len([r for r in recs if r['ev'] == 'dump']) <= 3
    assert 'vigia_atrasada_ms' in start


def test_lock_wait_is_visible_in_stack(tmp_path):
    lock = threading.Lock()
    lock.acquire()
    threading.Timer(.7, lock.release).start()

    def wait_for_lock():
        lock.acquire(timeout=2)

    async def main():
        w = quick(tmp_path).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        wait_for_lock()
        await asyncio.sleep(.2)
        w.stop()
    run(main())
    assert 'wait_for_lock' in text(tmp_path)


def test_recovery_and_limits(tmp_path):
    async def main():
        w = quick(tmp_path, max_incidents=2).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        for _ in range(4):
            blocker_sleep(.3)
            await asyncio.sleep(.15)
        w.stop()
        return w
    w = run(main())
    assert w.incidents == 2
    assert len([r for r in records(tmp_path) if r['ev'] == 'incidente_fim']) == 2
    assert w.total == 4 and w.suppressed == 2
    sup = [r for r in records(tmp_path) if r['ev'] == 'incidente_suprimido']
    assert len(sup) == 2 and all(r['motivo'] == 'limite' for r in sup)


def test_cooldown_suppresses_new_incident(tmp_path):
    async def main():
        w = quick(tmp_path, cooldown=30.0).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        blocker_sleep(.3)
        await asyncio.sleep(.15)
        blocker_sleep(.3)
        await asyncio.sleep(.15)
        w.stop()
        return w
    assert run(main()).incidents == 1


def test_file_size_cap_stops_writing(tmp_path):
    async def main():
        w = quick(tmp_path, max_bytes=400).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        for _ in range(3):
            blocker_sleep(.4)
            await asyncio.sleep(.15)
        w.stop()
        return w
    w = run(main())
    assert w.capped is True
    assert 'arquivo_cheio' in text(tmp_path)
    # depois do limite nada mais e escrito pelo watchdog (so uma captura nativa ja em andamento pode exceder)
    size = (tmp_path / FILE_NAME).stat().st_size
    time.sleep(.5)
    assert (tmp_path / FILE_NAME).stat().st_size == size


def test_stop_leaves_no_thread_and_stops_writing(tmp_path):
    before = {t.name for t in threading.enumerate()}

    async def main():
        w = quick(tmp_path).start(asyncio.get_running_loop())
        await asyncio.sleep(.2)
        assert 'loop-watchdog' in {t.name for t in threading.enumerate()}
        w.stop()
        w.stop()                      # idempotente
    run(main())
    assert 'loop-watchdog' not in {t.name for t in threading.enumerate()}
    assert {t.name for t in threading.enumerate()} - before == set()
    # nada e escrito depois do stop
    size = (tmp_path / FILE_NAME).stat().st_size
    time.sleep(.5)
    assert (tmp_path / FILE_NAME).stat().st_size == size


def test_gc_pause_is_recorded_in_buffer(tmp_path):
    import gc

    async def main():
        w = quick(tmp_path).start(asyncio.get_running_loop())
        await asyncio.sleep(.05)
        gc.collect()
        await asyncio.sleep(.05)
        events = list(w._gc)
        w.stop()
        assert gc.callbacks.count(w._on_gc) == 0
        return events
    events = run(main())
    assert events and events[-1][1] == 2 and events[-1][2] >= 0


def test_config_default_is_off_and_validates(tmp_path):
    base = dict(api_url='https://example.invalid', agent_token='t', api_to_agent_token='u')
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(base), encoding='utf-8')
    cfg = load(str(path))
    assert cfg.loop_watchdog_enabled is False and cfg.loop_watchdog_dir is None
    path.write_text(json.dumps({**base, 'loop_watchdog_enabled': True}), encoding='utf-8')
    assert load(str(path)).loop_watchdog_dir == str(tmp_path.resolve() / 'diagnostics')
    path.write_text(json.dumps({**base, 'loop_watchdog_enabled': 'sim'}), encoding='utf-8')
    with pytest.raises(ConfigError):
        load(str(path))


def test_disabled_app_starts_no_watchdog(tmp_path):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent.server import create_app
    cfg = AgentConfig(api_url='https://example.invalid', agent_token='t', api_to_agent_token='u')
    with TestClient(create_app(cfg)):
        assert 'loop-watchdog' not in {t.name for t in threading.enumerate()}
    assert not (tmp_path / FILE_NAME).exists()


def test_context_fn_success_and_failure(tmp_path):
    calls = []

    def ok():
        calls.append(1)
        return {'sessoes': 2}

    async def main(fn, directory):
        w = quick(directory, context_fn=fn).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        blocker_sleep(.3)
        await asyncio.sleep(.15)
        w.stop()
    first, second = tmp_path / 'a', tmp_path / 'b'
    run(main(ok, first))
    assert next(r for r in records(first) if r['ev'] == 'incidente_inicio')['contexto'] == {'sessoes': 2}

    def boom():
        raise RuntimeError('x')
    run(main(boom, second))
    assert next(r for r in records(second) if r['ev'] == 'incidente_inicio')['contexto'] == 'erro'


def test_gc_pause_inside_incident_is_reported(tmp_path):
    import gc

    def block_and_collect():
        time.sleep(.3)
        gc.collect()
        time.sleep(.05)

    async def main():
        w = quick(tmp_path).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        block_and_collect()
        await asyncio.sleep(.15)
        w.stop()
    run(main())
    end = next(r for r in records(tmp_path) if r['ev'] == 'incidente_fim')
    assert end['gc_no_periodo'] and end['gc_no_periodo'][0][1] == 2


def test_oversized_previous_file_is_rotated(tmp_path):
    (tmp_path / FILE_NAME).write_bytes(b'x' * 600)

    async def main():
        w = quick(tmp_path, max_bytes=500).start(asyncio.get_running_loop())
        await asyncio.sleep(.05)
        w.stop()
    run(main())
    assert (tmp_path / (FILE_NAME + '.1')).read_bytes() == b'x' * 600
    assert records(tmp_path)[0]['ev'] == 'start'


def test_requires_directory_and_rolls_back_failed_start(tmp_path, monkeypatch):
    import builtins
    import gc
    with pytest.raises(ValueError):
        LoopWatchdog(None)
    before = len(gc.callbacks)
    real_open = builtins.open

    def fail(path, *a, **k):
        if str(path).endswith(FILE_NAME):
            raise OSError('sem espaco')
        return real_open(path, *a, **k)
    monkeypatch.setattr(builtins, 'open', fail)

    async def main():
        w = quick(tmp_path)
        with pytest.raises(OSError):
            w.start(asyncio.get_running_loop())
    run(main())
    assert len(gc.callbacks) == before
    assert 'loop-watchdog' not in {t.name for t in threading.enumerate()}


def test_beat_survives_closed_loop(tmp_path):
    loop = asyncio.new_event_loop()
    w = quick(tmp_path)
    w._loop = loop
    loop.close()
    w._beat()                         # nao levanta RuntimeError
    assert w._handle is None


def test_invalid_dir_in_config(tmp_path):
    base = dict(api_url='https://example.invalid', agent_token='t', api_to_agent_token='u')
    path = tmp_path / 'config.json'
    for bad in ('', '   ', 5):
        path.write_text(json.dumps({**base, 'loop_watchdog_dir': bad}), encoding='utf-8')
        with pytest.raises(ConfigError):
            load(str(path))


def test_enabled_app_starts_and_stops_watchdog(tmp_path):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent.server import create_app
    cfg = AgentConfig(api_url='https://example.invalid', agent_token='t', api_to_agent_token='u',
                      loop_watchdog_enabled=True, loop_watchdog_dir=str(tmp_path))
    with TestClient(create_app(cfg)):
        assert 'loop-watchdog' in {t.name for t in threading.enumerate()}
    assert 'loop-watchdog' not in {t.name for t in threading.enumerate()}
    assert [r['ev'] for r in records(tmp_path)] == ['start', 'stop']


def test_cooldown_counts_suppressed_incident_and_dumps_severe_one(tmp_path):
    async def main():
        w = quick(tmp_path, cooldown=30.0).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        blocker_sleep(.3)                 # capturado (incidente 1)
        await asyncio.sleep(.15)
        blocker_sleep(1.2)                # dentro do cooldown: contado, suprimido, 1 captura a 1 s
        await asyncio.sleep(.15)
        w.stop()
        return w
    w = run(main())
    assert w.incidents == 1
    assert w.total == 2 and w.suppressed == 1
    assert w.max_duration_ms >= 1000
    recs = records(tmp_path)
    sup = [r for r in recs if r['ev'] == 'incidente_suprimido']
    assert len(sup) == 1 and sup[0]['motivo'] == 'cooldown' and sup[0]['duracao_ms'] >= 1000
    assert [r for r in recs if r['ev'] == 'dump' and r['alvo_ms'] == 1000]
    stop = [r for r in recs if r['ev'] == 'stop'][0]
    assert stop['total'] == 2 and stop['suppressed'] == 1 and stop['max_duration_ms'] >= 1000


def test_suppressed_incident_does_not_extend_cooldown(tmp_path):
    async def main():
        w = quick(tmp_path, cooldown=1.0).start(asyncio.get_running_loop())
        await asyncio.sleep(.1)
        blocker_sleep(.3)                 # capturado (t=0 ao terminar)
        await asyncio.sleep(.1)
        blocker_sleep(.3)                 # suprimido (~.1 s depois do fim do capturado)
        # Terceiro bloco ~1,15 s apos o capturado (> cooldown) mas ~.75 s apos o suprimido (< cooldown):
        # so e capturado se o suprimido NAO estender o cooldown.
        await asyncio.sleep(.75)
        blocker_sleep(.3)                 # volta a ser capturado
        await asyncio.sleep(.15)
        w.stop()
        return w
    w = run(main())
    assert w.total == 3 and w.incidents == 2 and w.suppressed == 1
