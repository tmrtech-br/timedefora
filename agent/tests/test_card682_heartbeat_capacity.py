import httpx
from types import SimpleNamespace

from consoleagent import heartbeat
from consoleagent.n12_slots import NvencSlots
from consoleagent.n12_policy import initial_admission


def test_heartbeat_aplica_capacidade_e_ignora_valores_invalidos(monkeypatch):
    slots = NvencSlots()
    monkeypatch.setattr('consoleagent.n12_slots.NVENC_SLOTS', slots)
    responses = iter([{'max_simultaneous_consoles': 6}, {'max_simultaneous_consoles': 0}, {}, {'max_simultaneous_consoles': True}])
    cfg = SimpleNamespace(api_url='http://api.invalid', agent_token='synthetic')
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=next(responses)))) as client:
        for _ in range(4):
            assert heartbeat.send_once(cfg, client)[0]
            assert slots.capacity == 6


def test_admissao_respeita_capacidade_atualizada():
    config = SimpleNamespace(cpu_limit=70, nvenc_limit=60, bad_seconds=10, good_seconds=30, cooldown_seconds=60, max_sample_gap=2)
    slots = NvencSlots(6)
    args = dict(compatible=False, fps=60, cpu_percent=90, nvenc_percent=10, slots=slots, config=config, now=0)
    held = [initial_admission(**args)[2] for _ in range(3)]
    assert all(held)
    assert initial_admission(**args)[0].mode == 'reject'
    slots.set_capacity(8)
    assert initial_admission(**args)[2] is not None


def test_capacidade_impar_permita_60_fps_com_espaco_exato():
    config = SimpleNamespace(cpu_limit=70, nvenc_limit=60, bad_seconds=10, good_seconds=30, cooldown_seconds=60, max_sample_gap=2)
    slots = NvencSlots(5)
    held = [slots.try_acquire(30) for _ in range(3)]
    state, _, slot = initial_admission(compatible=False, fps=60, cpu_percent=90, nvenc_percent=10, slots=slots, config=config, now=0)
    assert state.mode == 'nvenc' and slot is not None and slots.used() == 5
