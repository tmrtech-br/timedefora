"""Card 593: console sem método de conexão responde erro tratado, nunca 500, e não consome o tempo do cliente."""
from app.core.db import tx

from conftest import one
from test_avaliacao_sessao import playing
from test_card587_sessao_console_desativado import unconfigure

OFFER = {'offer': {'type': 'offer', 'sdp': 'v=0\r\n'}}


def state(sid):
    with tx() as conn:
        return one(conn, '''select s.status, s.first_connected_at, s.contract_ends_at, r.ends_at, r.status r_status,
            (select count(*) from session_input_tokens t where t.session_id=s.id and t.revoked_at is null) tokens
            from game_sessions s join reservations r on r.id=s.reservation_id where s.id=%s''', (sid,))


def rejoin(api, sid):
    with tx() as conn:
        rid = one(conn, 'select reservation_id from game_sessions where id=%s', (sid,))['reservation_id']
    return api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})


def test_entrar_video_e_controle_respondem_erro_tratado(world, freeze):
    api, sid = playing(world, freeze)
    token = rejoin(api, sid).json()['input_token']
    headers = {'X-Input-Token': token}
    unconfigure(world['console']['id'])
    before = state(sid)

    calls = [rejoin(api, sid),
             api.post(f'/sessions/{sid}/webrtc', json=OFFER, headers=headers),
             api.post(f'/sessions/{sid}/input', json={'command': {'type': 'button', 'name': 'cross', 'pressed': True}},
                      headers=headers)]

    for res in calls:
        assert res.status_code == 503, res.text
        assert res.json()['code'] == 'console_unconfigured' and 'suporte' in res.json()['detail']
    # A entrada recusada não muda nada: tempo, reserva e o controle que já existia.
    assert state(sid) == before


def test_token_invalido_continua_recusado(world, freeze):
    api, sid = playing(world, freeze)
    unconfigure(world['console']['id'])

    res = api.post(f'/sessions/{sid}/webrtc', json=OFFER, headers={'X-Input-Token': 'x'})

    assert res.status_code == 403 and res.json()['code'] == 'invalid_input_token'


def test_encerrar_e_sair_nao_quebram(world, freeze):
    api, sid = playing(world, freeze)
    unconfigure(world['console']['id'])

    assert api.post(f'/sessions/{sid}/disconnect').status_code == 200
    res = api.post(f'/sessions/{sid}/end')
    assert res.status_code < 500, res.text
