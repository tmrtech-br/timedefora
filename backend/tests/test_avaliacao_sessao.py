"""Avaliação da partida: 1 a 5 estrelas e comentário opcional, uma por sessão, visível para a equipe."""
from app import worker
from app.core.db import one, tx

from conftest import admin_api, at, login, make_user, pay, reserve


def playing(world, freeze, user='avaliador'):
    freeze(at(2, 8))
    api = login(make_user(user))
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9)).json()
    pay(api, r['id'])
    freeze(at(2, 9, 0))
    joined = api.post(f"/reservations/{r['id']}/join", json={'input_device': 'gamepad'})
    assert joined.status_code == 200, joined.text
    return api, joined.json()['session_id']


def finished(world, freeze, user='avaliador'):
    api, sid = playing(world, freeze, user)
    freeze(at(2, 9, 10))
    assert api.post(f'/sessions/{sid}/end').status_code == 200
    return api, sid


def send(api, sid, rating=5, **extra):
    return api.post(f'/sessions/{sid}/feedback', json={'rating': rating, **extra})


def test_nao_avalia_partida_em_andamento(world, freeze):
    api, sid = playing(world, freeze)
    assert api.get(f'/sessions/{sid}/feedback').json() == {'can_rate': False, 'feedback': None}
    refused = send(api, sid)
    assert refused.status_code == 409 and refused.json()['code'] == 'session_not_finished'


def test_avalia_uma_vez_depois_do_fim(world, freeze):
    api, sid = finished(world, freeze)
    assert api.get(f'/sessions/{sid}/feedback').json() == {'can_rate': True, 'feedback': None}

    created = send(api, sid, 4, comment='  O vídeo travou uma vez.  ')

    assert created.status_code == 201, created.text
    state = api.get(f'/sessions/{sid}/feedback').json()
    assert state['can_rate'] is False
    assert state['feedback']['rating'] == 4 and state['feedback']['comment'] == 'O vídeo travou uma vez.'
    again = send(api, sid, 1)
    assert again.status_code == 409 and again.json()['code'] == 'already_rated'


def test_comentario_e_opcional(world, freeze):
    api, sid = finished(world, freeze)
    assert send(api, sid, 5).status_code == 201
    assert api.get(f'/sessions/{sid}/feedback').json()['feedback']['comment'] == ''


def test_nota_e_comentario_tem_limites(world, freeze):
    api, sid = finished(world, freeze)
    assert send(api, sid, 0).status_code == 422
    assert send(api, sid, 6).status_code == 422
    assert send(api, sid, 3, comment='x' * 1001).status_code == 422


def test_quando_o_tempo_acaba_ja_pode_avaliar_sem_esperar_o_servidor_encerrar(world, freeze):
    api, sid = playing(world, freeze)
    freeze(at(2, 9, 31))
    assert api.get(f'/sessions/{sid}/feedback').json()['can_rate'] is True
    assert send(api, sid).status_code == 201


def test_so_quem_jogou_avalia(world, freeze):
    _, sid = finished(world, freeze)
    other = login(make_user('intruso'))
    assert other.get(f'/sessions/{sid}/feedback').status_code == 404
    assert send(other, sid).status_code == 404


def test_ausencia_nao_pede_avaliacao(world, freeze):
    freeze(at(2, 8))
    api = login(make_user('ausente'))
    r = reserve(api, world, 10, mode='scheduled', start_at=at(2, 9)).json()
    pay(api, r['id'])
    freeze(at(2, 9, 0))
    worker.tick()
    freeze(at(2, 9, 20))
    worker.tick()
    with tx() as conn:
        session = one(conn, 'select id, end_reason from game_sessions where reservation_id=%s', (r['id'],))
    assert session['end_reason'] == 'no_show'
    assert api.get(f"/sessions/{session['id']}/feedback").json()['can_rate'] is False
    assert send(api, session['id']).status_code == 409


def test_equipe_ve_resumo_e_filtra(world, freeze):
    api, sid = finished(world, freeze)
    send(api, sid, 2, comment='Atraso no controle.')
    staff, _ = admin_api('equipe')

    data = staff.get('/admin/feedback').json()

    assert data['summary'] == {'total': 1, 'average': 2.0, 'with_comment': 1, 'by_rating': {'1': 0, '2': 1, '3': 0, '4': 0, '5': 0}}
    item = data['items'][0]
    assert (item['rating'], item['comment'], item['username']) == (2, 'Atraso no controle.', 'avaliador')
    assert item['game'] and item['console'] and item['reservation_code']
    assert staff.get('/admin/feedback?rating=5').json()['items'] == []
    assert len(staff.get('/admin/feedback?rating=2&with_comment=true').json()['items']) == 1
    assert api.get('/admin/feedback').status_code == 403


def test_dados_do_jogador_exportam_e_anonimizam_a_avaliacao(world, freeze):
    api, sid = finished(world, freeze)
    send(api, sid, 3, comment='Meu telefone é 85 99999-0000.')
    assert api.get('/me/export').json()['avaliacoes'][0]['rating'] == 3

    asked = api.post('/me/data-requests', json={'request_type': 'deletion', 'details': ''}).json()
    staff, _ = admin_api('lgpd')
    done = staff.post(f"/admin/data-requests/{asked['id']}/resolve", json={'status': 'completed', 'resolution': 'Conta excluída.'})

    assert done.status_code == 200, done.text
    with tx() as conn:
        row = one(conn, 'select rating, comment from session_feedback where session_id=%s', (sid,))
    assert (row['rating'], row['comment']) == (3, '')
