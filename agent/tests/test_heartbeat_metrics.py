"""Card 547: métricas do PC no heartbeat. Sem rede, console ou configuração real."""
import json
from types import SimpleNamespace

import httpx

from consoleagent import heartbeat, host_metrics
from consoleagent.config import AgentConfig
from consoleagent.n12_slots import NvencSlots


def send(metrics=None):
    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json={'ok': True})

    cfg = AgentConfig('http://api.invalid', 'token-teste', 'comando-teste')
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        ok, _ = heartbeat.send_once(cfg, client, metrics)
    assert ok
    return seen[0]


def test_heartbeat_envia_metricas_coletadas():
    assert send(lambda: {'cpu_pct': 12.5, 'sessions': 2})['metrics'] == {'cpu_pct': 12.5, 'sessions': 2}


def test_heartbeat_sem_coletor_ou_com_falha_continua_sem_o_campo():
    def broken():
        raise RuntimeError('psutil quebrado')

    assert 'metrics' not in send()
    assert 'metrics' not in send(broken)
    assert 'metrics' not in send(dict)


def fake_psutil(monkeypatch, cpu=(0.0, 37.0)):
    values = iter(cpu)
    monkeypatch.setattr(host_metrics, 'psutil', SimpleNamespace(
        cpu_percent=lambda interval=None: next(values),
        virtual_memory=lambda: SimpleNamespace(percent=61.5)))


def test_coleta_descarta_primeira_cpu_e_conta_sessoes_sem_duplicar(monkeypatch):
    fake_psutil(monkeypatch)
    slots = NvencSlots(capacity=4)
    slots.try_acquire(60)
    monkeypatch.setattr(host_metrics, 'NVENC_SLOTS', slots)
    runtime = SimpleNamespace(session_id='s1')
    state = SimpleNamespace(runtimes={'a': runtime, 'alias': runtime, 'b': SimpleNamespace(session_id=None)},
                            loop_watchdog=SimpleNamespace(total=3))
    collector = host_metrics.Collector(state)
    expected = {'ram_pct': 61.5, 'nvenc_used': 2, 'nvenc_total': 4, 'sessions': 1, 'loop_stalls': 3}
    assert collector() == expected  # a primeira leitura de CPU do psutil não significa nada
    assert collector() == {**expected, 'cpu_pct': 37.0}


def test_coleta_sem_watchdog_nem_psutil_nao_inventa_valores(monkeypatch):
    monkeypatch.setattr(host_metrics, 'psutil', None)
    monkeypatch.setattr(host_metrics, 'NVENC_SLOTS', NvencSlots(capacity=4))
    collected = host_metrics.Collector(SimpleNamespace(runtimes={}))()
    assert collected == {'nvenc_used': 0, 'nvenc_total': 4, 'sessions': 0}


def test_coletor_funciona_com_o_estado_do_servidor_real(monkeypatch):
    from consoleagent.server import create_app

    fake_psutil(monkeypatch)
    cfg = AgentConfig('http://api.invalid', 'token-teste', 'comando-teste')
    collected = host_metrics.Collector(create_app(cfg).state)()
    assert collected['sessions'] == 0 and collected['nvenc_total'] >= 1 and 'loop_stalls' not in collected


def test_falha_do_psutil_nao_descarta_nvenc_e_sessoes(monkeypatch):
    def broken(**_):
        raise OSError('contador indisponível')

    monkeypatch.setattr(host_metrics, 'psutil', SimpleNamespace(cpu_percent=broken))
    monkeypatch.setattr(host_metrics, 'NVENC_SLOTS', NvencSlots(capacity=4))
    collected = host_metrics.Collector(SimpleNamespace(runtimes={}))()
    assert collected == {'nvenc_used': 0, 'nvenc_total': 4, 'sessions': 0}


def test_thread_do_heartbeat_repassa_o_coletor(monkeypatch):
    seen = []
    hb = heartbeat.Heartbeat(AgentConfig('http://api.invalid', 'token-teste', 'comando-teste'))
    hb.metrics = lambda: {'sessions': 1}

    def fake_send(cfg, client, metrics):
        seen.append(metrics)
        hb.stop()
        return True, 'ok'

    monkeypatch.setattr(heartbeat, 'send_once', fake_send)
    hb.run()
    assert seen == [hb.metrics]
