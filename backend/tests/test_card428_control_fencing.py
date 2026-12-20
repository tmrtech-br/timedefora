"""Card 428: a reativação no agente não pode ressuscitar um controle revogado (interleavings)."""
import threading
from concurrent.futures import Future
from datetime import timedelta

import pytest

from app import worker
from app.core import security, timeutil
from app.core.db import insert, one, tx
from app.core.errors import AppError
from app.gamebridge.contract import AdapterError, AdapterResult
from app.gamebridge.simulated import SimulatedAdapter
from app.services import console_reconnect as reconnect, sessions
from conftest import at, login, make_user, pay, reserve
from test_console_profiles import owned  # noqa: F401
from test_profile_guard_f3b import guarded, check  # noqa: F401
from test_profile_recovery_f4 import playing  # noqa: F401

OFFER = {'type': 'offer', 'sdp': 'v=0'}
PRESS = {'type': 'button', 'name': 'cross', 'pressed': True}
CALLS = {'input': lambda sid, token: sessions.send_input(sid, token, PRESS),
         'video': lambda sid, token: sessions.webrtc_offer(sid, token, OFFER)}
METHOD = {'input': 'send_input', 'video': 'webrtc_offer'}


def joined(world, freeze):
    freeze(at(2, 8))
    api = login(make_user('jogador1'))
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9)).json()
    pay(api, r['id'])
    freeze(at(2, 9))
    j = api.post(f"/reservations/{r['id']}/join", json={'input_device': 'gamepad'})
    assert j.status_code == 200, j.text
    return api, r, j.json()['session_id'], j.json()['input_token']


class _Caller:
    def __init__(self, user_id):
        self.user_id, self.is_staff = user_id, False


def owner(sid):
    with tx() as conn:
        return _Caller(str(one(conn, 'select user_id from game_sessions where id=%s', (sid,))['user_id']))


def agent_lost_session(monkeypatch, kind, before_reactivation=lambda: None):
    """Primeira chamada ao agente responde input_revoked; o evento concorrente acontece nesse intervalo."""
    log = []
    method = METHOD[kind]
    real_start = SimulatedAdapter.start_stream

    def refused_once(adapter, ref, session_id, *args, **kwargs):
        if 'refused' not in log:
            log.append('refused')
            before_reactivation()
            log.append('revalidate')
            raise AdapterError('input_revoked', 'agente sem a sessão')
        log.append('retry')
        if kind == 'video':
            return AdapterResult(ok=True, simulated=True, data={'answer': {'type': 'answer', 'sdp': 'v=0'}})
        return SimulatedAdapter._r(adapter, 'ok', accepted=True)

    def start(adapter, ref, session_id):
        log.append('start')
        return real_start(adapter, ref, session_id)

    monkeypatch.setattr(SimulatedAdapter, method, refused_once, raising=False)
    monkeypatch.setattr(SimulatedAdapter, 'start_stream', start)
    return log


def rejoin(api, reservation):
    response = api.post(f"/reservations/{reservation['id']}/join", json={'input_device': 'gamepad'})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize('kind', ['input', 'video'])
@pytest.mark.parametrize('event', ['end', 'disconnect', 'rejoin'])
def test_revogacao_entre_validacao_e_reativacao_nao_reativa(world, freeze, monkeypatch, kind, event):
    api, r, sid, token = joined(world, freeze)
    user = owner(sid)
    started_by_rejoin = []

    def interleave():
        if event == 'end':
            sessions.user_end(user, sid)
        elif event == 'disconnect':
            sessions.disconnect(user, sid)
        else:
            rejoin(api, r)
            started_by_rejoin.append(log.count('start'))

    log = agent_lost_session(monkeypatch, kind, interleave)
    with pytest.raises(AppError) as error:
        CALLS[kind](sid, token)
    assert error.value.code == 'input_revoked'
    assert log.count('start') == sum(started_by_rejoin)
    assert 'retry' not in log


@pytest.mark.parametrize('kind', ['input', 'video'])
def test_agente_reiniciado_reativa_sessao_ainda_valida(world, freeze, monkeypatch, kind):
    _, _, sid, token = joined(world, freeze)
    log = agent_lost_session(monkeypatch, kind)
    CALLS[kind](sid, token)
    assert log == ['refused', 'revalidate', 'start', 'retry']


def test_token_antigo_nao_reativa_sessao_sucessora(world, freeze, monkeypatch):
    freeze(at(2, 8))
    first, second = login(make_user('jogador1')), login(make_user('jogador2'))
    r1 = reserve(first, world, 10).json()
    pay(first, r1['id'])
    worker.tick()
    old = first.post(f"/reservations/{r1['id']}/join", json={'input_device': 'gamepad'}).json()
    r2 = reserve(second, world, 10).json()
    pay(second, r2['id'])
    freeze(at(2, 8, 10))
    worker.tick()
    rejoin(second, r2)
    log = agent_lost_session(monkeypatch, 'input')
    with pytest.raises(AppError):
        sessions.send_input(old['session_id'], old['input_token'], PRESS)
    assert log.count('start') == 0 and 'retry' not in log


@pytest.mark.parametrize('event', ['end', 'disconnect'])
def test_revogacao_espera_a_reativacao_em_andamento_e_vem_depois(world, freeze, monkeypatch, event):
    _, _, sid, token = joined(world, freeze)
    user = owner(sid)
    order, threads = [], []
    log = agent_lost_session(monkeypatch, 'input')
    traced_start, real_revoke = SimulatedAdapter.start_stream, SimulatedAdapter.revoke_input

    def revoke(adapter, ref, session_id):
        order.append('revoke')
        return real_revoke(adapter, ref, session_id)

    def slow_start(adapter, ref, session_id):
        action = sessions.user_end if event == 'end' else sessions.disconnect
        thread = threading.Thread(target=action, args=(user, sid))
        threads.append(thread)
        thread.start()
        thread.join(timeout=1.0)
        assert thread.is_alive(), 'revogação atravessou a reativação em andamento'
        order.append('start')
        return traced_start(adapter, ref, session_id)

    monkeypatch.setattr(SimulatedAdapter, 'revoke_input', revoke)
    monkeypatch.setattr(SimulatedAdapter, 'start_stream', slow_start)
    try:
        sessions.send_input(sid, token, PRESS)
    except AppError:
        pass  # a revogação pode vencer a repetição do comando
    for thread in threads:
        thread.join(timeout=10)
    assert order[:2] == ['start', 'revoke']
    assert log.count('start') == 1


def test_geracao_de_controle_acompanha_cada_entrada_e_revogacao(world, freeze, monkeypatch):
    seen = []
    for name in ('start_stream', 'revoke_input'):
        real = getattr(SimulatedAdapter, name)

        def spy(adapter, ref, session_id, _real=real, _name=name):
            seen.append((_name, ref.settings.get('control_epoch')))
            return _real(adapter, ref, session_id)

        monkeypatch.setattr(SimulatedAdapter, name, spy)
    api, r, sid, _ = joined(world, freeze)
    user = owner(sid)
    sessions.disconnect(user, sid)
    rejoin(api, r)
    sessions.user_end(user, sid)
    # o encerramento revoga um nível acima da entrada atual (cerca também a recuperação do worker)
    assert seen == [('start_stream', 1), ('revoke_input', 1), ('start_stream', 2), ('revoke_input', 3)]


def test_quem_nao_obtem_o_lock_falha_na_hora_sem_chamar_o_agente(world, freeze, monkeypatch):
    _, _, sid, token = joined(world, freeze)
    log = agent_lost_session(monkeypatch, 'input')
    with tx() as holder:
        holder.execute('select id from game_sessions where id=%s for update', (sid,))
        with pytest.raises(AppError) as error:
            sessions.send_input(sid, token, PRESS)
    assert error.value.code == 'console_reconnecting'
    assert log.count('start') == 0


# --- Worker de recuperação de perfil: sair, queda e recuperação -------------------------------------------------

class _FencedAgent:
    """Reproduz a cerca do ConsoleAgent (`start_stream`/`revoke`) e um preparo seguro que confirma o perfil."""
    simulated = False
    timeout = 1.0

    def __init__(self, sid, proof):
        self.sid, self.proof, self.revoked, self.active, self.ref = sid, proof, 0, False, None

    def _ok(self, data=None):
        return AdapterResult(ok=True, simulated=False, data=data or {})

    def get_stream_status(self, ref, session_id):
        confirmed = self.proof['status'] == 'confirmado'
        return self._ok({'session_id': session_id, 'session_active': True, 'streaming': self.active,
                         'screen_state': 'confirmada' if confirmed else 'interrompida',
                         'video_generation': self.proof['generation'], 'profile_check': self.proof})

    def prepare_console(self, ref, game):
        self.proof = {**self.proof, 'status': 'confirmado', 'generation': self.proof['generation'] + 1,
                      'at': timeutil.now().isoformat()}
        return self._ok({'profile_check': self.proof})

    def start_stream(self, ref, session_id):
        self.ref = ref
        epoch = ref.settings.get('control_epoch')
        self.active = epoch is None or epoch > self.revoked
        return self._ok()

    def revoke_input(self, ref, session_id):
        self.revoked, self.active = max(self.revoked, ref.settings.get('control_epoch') or 0), False
        return self._ok()

    def stop_stream(self, ref, session_id, standby=False, keep_connected=False):
        return self._ok()


class _NowPool:
    def submit(self, function, *args):
        future = Future()
        future.set_result(function(*args))
        return future


@pytest.fixture
def outage(playing, freeze, monkeypatch):
    sid = playing['session']['id']
    with tx() as conn:
        s = one(conn, 'select * from game_sessions where id=%s', (sid,))
        insert(conn, 'session_input_tokens', {'session_id': sid, 'user_id': s['user_id'],
               'reservation_id': s['reservation_id'], 'console_id': s['console_id'],
               'token_hash': security.sha256('card428'), 'expires_at': s['contract_ends_at']})
    n = freeze(timeutil.now() + timedelta(minutes=5))
    agent = _FencedAgent(str(sid), check(playing, generation=8, status='divergente', at=n.isoformat()))
    monkeypatch.setattr(reconnect, 'get_adapter', lambda method: agent)
    monkeypatch.setattr(sessions, 'get_adapter', lambda method: agent)
    monkeypatch.setattr(reconnect, '_pool', _NowPool())
    user = _Caller(str(s['user_id']))

    def poll():
        with tx() as conn:
            conn.execute('update game_sessions set console_status_checked_at=null where id=%s', (sid,))
        reconnect.poll_console_sessions(timeutil.now())

    def drop():
        reconnect.apply_console_status(sid, agent.get_stream_status(None, str(sid)).data, n)
        freeze(n + timedelta(seconds=30))

    return agent, user, sid, drop, poll


def test_sair_queda_e_recuperacao_reativa_o_agente(outage):
    agent, user, sid, drop, poll = outage
    sessions.disconnect(user, sid)
    assert agent.revoked == 1
    drop()
    poll()
    assert agent.active, 'a saída voluntária não pode barrar a recuperação automática do perfil'


def test_recuperacao_atrasada_nao_reativa_sessao_encerrada(outage):
    agent, user, sid, drop, poll = outage
    drop()
    poll()
    assert agent.active
    sessions.user_end(user, sid)
    assert not agent.active
    agent.start_stream(agent.ref, str(sid))   # pedido do worker que chegou depois do encerramento
    assert not agent.active
