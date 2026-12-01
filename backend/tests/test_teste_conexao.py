"""Testes do M-002 (Fase 1): parâmetros de conexão, controle de acesso e validação ao salvar na reserva."""
import pytest

from conftest import Api, admin_api, at, login, make_user, reserve


def test_parametros_conexao_padroes_e_validacao():
    features = Api().get('/features')
    assert features.status_code == 200
    f = features.json()
    assert f['min_download_mbps'] == 50
    assert f['max_rtt_ms'] == 100
    assert f['max_jitter_ms'] == 30
    assert f['max_packet_loss_pct'] == 2

    adm, _ = admin_api()
    assert adm.put('/admin/settings/min_download_mbps', json={'value': 80, 'reason': 'calibracao'}).status_code == 200
    assert Api().get('/features').json()['min_download_mbps'] == 80

    for bad in (0, 1001, -5, '50', True):
        assert adm.put('/admin/settings/min_download_mbps', json={'value': bad, 'reason': 'invalido'}).status_code == 422

    assert adm.put('/admin/settings/max_rtt_ms', json={'value': 150, 'reason': 'provisorio'}).status_code == 200
    assert adm.put('/admin/settings/max_rtt_ms', json={'value': 10, 'reason': 'invalido'}).status_code == 422
    assert adm.put('/admin/settings/max_jitter_ms', json={'value': 40, 'reason': 'provisorio'}).status_code == 200
    assert adm.put('/admin/settings/max_jitter_ms', json={'value': 201, 'reason': 'invalido'}).status_code == 422
    assert adm.put('/admin/settings/max_packet_loss_pct', json={'value': 5, 'reason': 'provisorio'}).status_code == 200
    assert adm.put('/admin/settings/max_packet_loss_pct', json={'value': 0, 'reason': 'invalido'}).status_code == 422


def test_salvar_teste_conexao_controle_acesso_e_validacao(world, freeze):
    freeze(at(2, 8, 0))
    owner = login(make_user(email='dono_res@teste.com', username='donores'))
    other = login(make_user(email='outro@teste.com', username='outrouser'))
    adm, _ = admin_api()
    rid = reserve(owner, world, 10).json()['id']

    payload = {
        'status': 'good',
        'download_mbps': 120.5,
        'rtt_ms': 25,
        'jitter_ms': 4,
        'source': 'checkout',
    }

    # Não autenticado, outro usuário e até staff não-dono não podem gravar na reserva
    assert Api().post(f'/reservations/{rid}/network-test', json=payload).status_code == 401
    assert other.post(f'/reservations/{rid}/network-test', json=payload).status_code == 404
    assert adm.post(f'/reservations/{rid}/network-test', json=payload).status_code == 404

    # Dono da reserva grava normalmente
    ok = owner.post(f'/reservations/{rid}/network-test', json=payload)
    assert ok.status_code == 200, ok.text
    saved = ok.json()['network_test']
    assert saved['status'] == 'good'
    assert saved['download_mbps'] == 120.5
    assert saved['client_reported'] is True

    # Teste inconclusivo sem métricas numéricas é aceito
    inc = owner.post(
        f'/reservations/{rid}/network-test',
        json={'status': 'inconclusive', 'source': 'waiting_room', 'reason': 'Falha na medição'},
    )
    assert inc.status_code == 200, inc.text
    assert inc.json()['network_test']['status'] == 'inconclusive'

    # Visível na reserva para suporte/admin
    res_detail = owner.get(f'/reservations/{rid}').json()
    assert res_detail['client_network_test']['status'] == 'inconclusive'
    admin_rows = adm.get('/admin/reservations').json()
    assert any(row['id'] == rid and row['client_network_test']['status'] == 'inconclusive' for row in admin_rows)


@pytest.mark.parametrize(
    'bad_payload',
    [
        {'status': 'excellent', 'download_mbps': 100, 'rtt_ms': 10, 'jitter_ms': 2, 'source': 'checkout'},
        {'status': 'good', 'download_mbps': -1, 'rtt_ms': 10, 'jitter_ms': 2, 'source': 'checkout'},
        {'status': 'good', 'download_mbps': 10001, 'rtt_ms': 10, 'jitter_ms': 2, 'source': 'checkout'},
        {'status': 'poor', 'download_mbps': 10, 'rtt_ms': -1, 'jitter_ms': 2, 'source': 'checkout'},
        {'status': 'poor', 'download_mbps': 10, 'rtt_ms': 10, 'jitter_ms': 60001, 'source': 'checkout'},
        {'status': 'good', 'download_mbps': 100, 'rtt_ms': 10, 'jitter_ms': 2, 'source': 'other_page'},
    ],
)
def test_salvar_teste_conexao_valores_invalidos(world, freeze, bad_payload):
    freeze(at(2, 8, 0))
    owner = login(make_user())
    rid = reserve(owner, world, 10).json()['id']
    r = owner.post(f'/reservations/{rid}/network-test', json=bad_payload)
    assert r.status_code == 422
