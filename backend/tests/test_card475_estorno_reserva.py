"""Reprodução: estorno total pelo admin não encerra a reserva.

Cada teste afirma o comportamento ESPERADO; hoje os marcados como reprodução falham.
Os testes "controle_" registram o que já funciona. Não faz parte da suíte do repositório.
"""
from datetime import timedelta

from app import worker
from app.core.db import one, tx
from app.services import payments

from conftest import admin_api, at, login, make_user, pay, reserve


def _paga(world, freeze, nome):
    freeze(at(2, 7))
    api = login(make_user(nome))
    r = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9))
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    assert pay(api, rid).status_code == 200
    with tx() as conn:
        p = one(conn, 'select * from payments where reservation_id=%s', (rid,))
    return api, rid, p


def _estorna_tudo(p, confirm=False):
    adm, _ = admin_api()
    r = adm.post(f"/admin/payments/{p['id']}/refund",
                 json={'amount_cents': p['amount_cents'], 'reason': 'Estorno total em teste',
                       'confirm_active_session': confirm})
    assert r.status_code == 200, r.text
    assert r.json()['status'] == 'completed', r.text
    return adm


def _estado(rid):
    with tx() as conn:
        return one(conn, '''select r.status, p.status payment, s.status session from reservations r
                            join payments p on p.reservation_id=r.id
                            left join game_sessions s on s.reservation_id=r.id where r.id=%s''', (rid,))


def test_reserva_futura_deixa_de_valer(world, freeze):
    _, rid, p = _paga(world, freeze, 'futura')
    _estorna_tudo(p)
    assert _estado(rid)['status'] in ('refunded', 'cancelled'), _estado(rid)


def test_horario_volta_para_a_agenda(world, freeze):
    _, rid, p = _paga(world, freeze, 'agenda1')
    _estorna_tudo(p)
    outro = login(make_user('agenda2'))
    r = reserve(outro, world, 30, mode='scheduled', start_at=at(2, 9))
    assert r.status_code == 201, r.text


def test_cliente_nao_entra_na_sessao(world, freeze):
    api, rid, p = _paga(world, freeze, 'entra')
    _estorna_tudo(p)
    freeze(at(2, 9, 1))
    r = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert r.status_code >= 400, f'join {r.status_code} {_estado(rid)}'


def test_worker_nao_libera_console(world, freeze):
    _, rid, p = _paga(world, freeze, 'worker')
    _estorna_tudo(p)
    freeze(at(2, 9, 1))
    worker.tick()
    worker.tick()
    assert _estado(rid)['session'] is None, _estado(rid)


def test_sessao_liberada_sem_jogador_e_encerrada(world, freeze):
    """Caso do teste de 21/12: sessão 'ready', reserva 'active', ninguém conectou."""
    api, rid, p = _paga(world, freeze, 'pronta')
    freeze(at(2, 9, 1))
    worker.tick()
    worker.tick()
    assert _estado(rid) == {'status': 'active', 'payment': 'approved', 'session': 'ready'}
    _estorna_tudo(p)
    r = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert r.status_code >= 400, f'join {r.status_code} {_estado(rid)}'


def test_incidente_com_estorno_total_encerra_reserva_futura(world, freeze):
    _, rid, p = _paga(world, freeze, 'incid')
    adm, _ = admin_api()
    r = adm.post('/admin/incidents', json={'reservation_id': rid, 'description': 'Falha prevista no console'})
    assert r.status_code == 201, r.text
    r = adm.post(f"/admin/incidents/{r.json()['id']}/resolve", json={'compensation': 'refund'})
    assert r.status_code == 200 and r.json()['ok'], r.text
    assert _estado(rid)['payment'] == 'refunded'
    assert _estado(rid)['status'] in ('refunded', 'cancelled'), _estado(rid)


def test_controle_estorno_feito_no_provedor_libera_reserva_futura(world, freeze):
    _, rid, p = _paga(world, freeze, 'prov')
    with tx() as conn:
        payments.apply_status(conn, p['id'], 'refunded', 'webhook')
    assert _estado(rid)['status'] == 'refunded'


def test_controle_estorno_parcial_mantem_reserva(world, freeze):
    _, rid, p = _paga(world, freeze, 'parcial')
    with tx() as conn:
        payments.create_refund(conn, p['id'], p['amount_cents'] // 2, 'Cortesia em teste', None)
    assert _estado(rid)['status'] == 'confirmed'


import pytest


@pytest.mark.parametrize('status', ['refunded', 'charged_back'])
def test_reversao_no_provedor_com_sessao_liberada_sem_jogador(world, freeze, status):
    api, rid, p = _paga(world, freeze, 'prov' + status[:4])
    freeze(at(2, 9, 1))
    worker.tick()
    worker.tick()
    with tx() as conn:
        payments.apply_status(conn, p['id'], status, 'webhook')
    r = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert r.status_code >= 400, f'join {r.status_code} {_estado(rid)}'


def test_admin_nao_estorna_duas_vezes(world, freeze):
    _, rid, p = _paga(world, freeze, 'contorno')
    adm = _estorna_tudo(p)
    r = adm.post(f'/admin/reservations/{rid}/cancel', json={'reason': 'Reserva já estornada', 'refund': True})
    assert r.status_code >= 400, r.text
    assert _estado(rid)['status'] == 'refunded'
    with tx() as conn:
        assert one(conn, 'select count(*) n from refunds where payment_id=%s', (p['id'],))['n'] == 1


def test_estorno_pendente_bloqueia_e_recusa_restaura_acesso(world, freeze):
    api, rid, p = _paga(world, freeze, 'pendente')
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Teste pendente', None)
    freeze(at(2, 9, 1))
    result = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert result.status_code == 409 and result.json()['code'] == 'refund_in_progress'
    with tx() as conn:
        conn.execute("update refunds set status='failed' where id=%s", (rf['id'],))
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200


def test_sessao_conectada_ganha_um_minuto_e_equipe_avisada(world, freeze, monkeypatch):
    api, rid, p = _paga(world, freeze, 'jogando')
    freeze(at(2, 9, 1))
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200
    alerts = []
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: alerts.append((a, kw)))
    _estorna_tudo(p, confirm=True)
    assert _estado(rid)['status'] == 'active'
    assert _estado(rid)['session'] == 'active'
    assert any('sessão em andamento' in a[2]['incidente'] for a, _ in alerts)


def test_reconexao_com_estorno_total_pendente(world, freeze):
    api, rid, p = _paga(world, freeze, 'recon475')
    freeze(at(2, 9, 1))
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 200
    with tx() as conn:
        payments._request_refund(conn, p['id'], p['amount_cents'], 'Estorno pendente', None)
    freeze(at(2, 9, 1) + timedelta(seconds=30))
    response = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 200, response.text


@pytest.mark.parametrize('liberada', [False, True])
def test_estorno_pendente_ao_termino_nao_e_ausencia(world, freeze, liberada):
    _, rid, p = _paga(world, freeze, 'fimrefund' + str(liberada))
    freeze(at(2, 9, 1))
    if liberada:
        worker.tick()
        worker.tick()
        assert _estado(rid)['session'] == 'ready'
    with tx() as conn:
        payments._request_refund(conn, p['id'], p['amount_cents'], 'Pendente', None)
    if not liberada:
        worker._start_due_sessions(at(2, 9, 1))
        assert _estado(rid)['session'] is None
    freeze(at(2, 9, 45))
    with tx() as conn:
        worker._end_expired_sessions(conn, at(2, 9, 45))
    assert _estado(rid)['status'] == 'needs_resolution', _estado(rid)


@pytest.mark.parametrize('code', ['mp_refund_unknown', 'mp_unreachable'])
def test_estorno_sem_resposta_encaminhado_ao_suporte(world, freeze, monkeypatch, code):
    from app.core.errors import AppError
    from app.services import payment_providers
    api, rid, p = _paga(world, freeze, 'retido' + code)
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Pendente', None)
        conn.execute("update refunds set created_at=clock_timestamp()-interval '20 minutes' where id=%s", (rf['id'],))
    def falha(*args, **kwargs):
        raise AppError(502, code, 'Sem resposta')
    alerts = []
    monkeypatch.setattr(payment_providers.SimulatedProvider, 'refund', falha)
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: alerts.append(a))
    payments.dispatch_refunds()
    with tx() as conn:
        refund = one(conn, 'select * from refunds where id=%s', (rf['id'],))
    assert refund['status'] == 'processing'
    assert (refund['attempt_until'] is None) == (code == 'mp_refund_unknown')
    assert _estado(rid)['status'] == 'needs_resolution'
    assert len(alerts) == 2
    detalhes = [a[2]['detalhe'].lower() for a in alerts]
    if code == 'mp_unreachable':
        for detalhe in detalhes:
            assert 'continua tentando' in detalhe and 'queda do mercado pago' in detalhe
            assert 'não estorne manualmente' in detalhe and 'duas vezes' in detalhe
            assert 'estorne manualmente no mercado pago' not in detalhe
    else:
        for detalhe in detalhes:
            assert 'sem retentativa automática' in detalhe
            assert 'mercado pago' in detalhe and 'verifique todos os movimentos' in detalhe
            assert 'não envie outro reembolso' in detalhe and 'estorne manualmente' not in detalhe
    freeze(at(2, 9, 1))
    response = api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
    assert response.status_code == 409 and 'suporte' in response.json()['detail'].lower()


def test_estorno_ja_retido_e_encaminhado_sem_reenvio(world, freeze, monkeypatch):
    from app.services import payment_providers
    _, rid, p = _paga(world, freeze, 'retidoantigo')
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Pendente', None)
        conn.execute("update refunds set status='processing', attempt_until=null where id=%s", (rf['id'],))
    def nao_reenviar(*args, **kwargs):
        pytest.fail('Estorno retido não pode ser reenviado')
    monkeypatch.setattr(payment_providers.SimulatedProvider, 'refund', nao_reenviar)
    payments.dispatch_refunds()
    assert _estado(rid)['status'] == 'needs_resolution'


@pytest.mark.parametrize('cancelada,parcial', [(True, False), (False, True)])
def test_indisponibilidade_prolongada_retomada(world, freeze, monkeypatch, cancelada, parcial):
    from app.core.errors import AppError
    from app.services import payment_providers

    _, rid, p = _paga(world, freeze, f'retomada{cancelada}{parcial}')
    with tx() as conn:
        if cancelada:
            conn.execute("update reservations set status='cancelled' where id=%s", (rid,))
        valor = p['amount_cents'] // 2 if parcial else p['amount_cents']
        rf = payments._request_refund(conn, p['id'], valor, 'Teste de indisponibilidade', None)
        conn.execute("update refunds set created_at=clock_timestamp()-interval '20 minutes' where id=%s", (rf['id'],))
    chamadas, avisos = [], []

    def provedor(_self, payment_id, amount, key):
        chamadas.append((payment_id, amount, key))
        if len(chamadas) == 1:
            raise AppError(502, 'mp_unreachable', 'Sem resposta')
        return 'retomado'

    monkeypatch.setattr(payment_providers.SimulatedProvider, 'refund', provedor)
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: avisos.append((a, kw)))
    payments.dispatch_refunds(p['id'])
    with tx() as conn:
        refund = one(conn, 'select * from refunds where id=%s', (rf['id'],))
        assert refund['status'] == 'processing' and refund['attempt_until'] is not None
        conn.execute("update refunds set attempt_until=clock_timestamp()-interval '1 second' where id=%s", (rf['id'],))
    assert avisos
    detalhe_aviso = avisos[0][0][2]['detalhe'].lower()
    assert 'continua tentando' in detalhe_aviso and 'queda do mercado pago' in detalhe_aviso
    assert 'não estorne manualmente' in detalhe_aviso and 'duas vezes' in detalhe_aviso
    payments.dispatch_refunds(p['id'])
    with tx() as conn:
        refund = one(conn, 'select * from refunds where id=%s', (rf['id'],))
    assert refund['status'] == 'completed'
    assert len(chamadas) == 2 and chamadas[0] == chamadas[1]


def test_mensagem_de_conciliacao_e_orientacao_equipe(world, freeze, monkeypatch):
    from app.services import notifications
    _, rid, p = _paga(world, freeze, 'mensagem475')
    avisos = []
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: avisos.append(a[2]))
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Retido', None)
        conn.execute("update refunds set status='processing', attempt_until=null where id=%s", (rf['id'],))
        r = one(conn, 'select * from reservations where id=%s', (rid,))
        payments.resolve_pending_refund_reservation(conn, r)
        delivery = one(conn, "select * from notification_deliveries where user_id=%s and template_code='refund_resolution'", (p['user_id'],))
        template = notifications._template(conn, delivery['template_code'], 'email')
        texto = notifications.render(template['body_text'], delivery['payload'], False)
    assert 'suporte' in texto.lower() and r['code'] in texto
    assert 'expiração' not in texto.lower()
    detalhe_retido = avisos[0]['detalhe'].lower()
    assert 'sem retentativa automática' in detalhe_retido
    assert 'mercado pago' in detalhe_retido and 'verifique todos os movimentos' in detalhe_retido
    assert 'não envie outro reembolso' in detalhe_retido and 'estorne manualmente' not in detalhe_retido

    # Com retentativa ativa (ex.: queda do Mercado Pago), o aviso proíbe estorno manual.
    api2 = login(make_user('mensagem475retry'))
    res2 = reserve(api2, world, 30, mode='scheduled', start_at=at(2, 9, 30))
    assert res2.status_code == 201 and pay(api2, res2.json()['id']).status_code == 200
    rid2 = res2.json()['id']
    with tx() as conn:
        p2 = one(conn, 'select * from payments where reservation_id=%s', (rid2,))
        rf2 = payments._request_refund(conn, p2['id'], p2['amount_cents'], 'Indisponível', None)
        conn.execute("update refunds set status='processing', attempt_until=clock_timestamp()+interval '5 minutes' where id=%s", (rf2['id'],))
        r2 = one(conn, 'select * from reservations where id=%s', (rid2,))
        payments.resolve_pending_refund_reservation(conn, r2)
    detalhe_retry = avisos[1]['detalhe'].lower()
    assert 'continua tentando' in detalhe_retry and 'queda do mercado pago' in detalhe_retry
    assert 'não estorne manualmente' in detalhe_retry and 'duas vezes' in detalhe_retry
    assert 'estorne manualmente no mercado pago' not in detalhe_retry


def test_webhook_refunded_resolve_reserva_e_estorno(world, freeze):
    _, rid, p = _paga(world, freeze, 'webhook475')
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Pendente', None)
        conn.execute("update refunds set status='processing', attempt_until=null where id=%s", (rf['id'],))
        conn.execute("update reservations set status='needs_resolution' where id=%s", (rid,))
        payments.apply_status(conn, p['id'], 'refunded', 'webhook')
    with tx() as conn:
        refund = one(conn, 'select * from refunds where id=%s', (rf['id'],))
    assert _estado(rid)['status'] == 'refunded'
    assert refund['status'] == 'completed' and refund['completed_at'] is not None


def test_recusa_apos_encaminhamento_atualiza_nota_e_avisa(world, freeze, monkeypatch):
    from app.core.errors import AppError
    from app.services import payment_providers
    _, rid, p = _paga(world, freeze, 'recusa475')
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Pendente', None)
        conn.execute("update reservations set status='needs_resolution', resolution_notes='em análise' where id=%s", (rid,))
    def recusa(*args):
        raise AppError(400, 'mp_refund_error', 'Recusado')
    avisos = []
    monkeypatch.setattr(payment_providers.SimulatedProvider, 'refund', recusa)
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: avisos.append(a[2]))
    payments.dispatch_refunds(p['id'])
    with tx() as conn:
        reserva = one(conn, 'select resolution_notes from reservations where id=%s', (rid,))
        refund = one(conn, 'select status from refunds where id=%s', (rf['id'],))
    assert refund['status'] == 'failed' and 'recusado' in reserva['resolution_notes']
    assert any('recusado' in aviso['incidente'] for aviso in avisos)


def test_estorno_retido_por_pagamento_revertido_avisa_equipe(world, freeze, monkeypatch):
    _, _, p = _paga(world, freeze, 'reversoretido475')
    avisos = []
    monkeypatch.setattr(payments.preparation, 'notify_staff', lambda *a, **kw: avisos.append(a[2]))
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Pendente', None)
        conn.execute("update refunds set status='processing' where id=%s", (rf['id'],))
        rf = one(conn, 'select * from refunds where id=%s', (rf['id'],))
        payments._hold_reversed_refund(conn, {**p, 'status': 'charged_back'}, rf)
        resultado = one(conn, 'select status, attempt_until from refunds where id=%s', (rf['id'],))
    assert resultado['status'] == 'processing' and resultado['attempt_until'] is None
    assert any('retido' in aviso['incidente'] for aviso in avisos)


def test_falha_em_retido_nao_impede_envio_dos_demais(world, freeze, monkeypatch):
    _, _, p = _paga(world, freeze, 'retidofalha475')
    with tx() as conn:
        rf = payments._request_refund(conn, p['id'], p['amount_cents'], 'Retido', None)
        conn.execute("update refunds set status='processing', attempt_until=null where id=%s", (rf['id'],))
    api = login(make_user('retidoseguinte475'))
    reserva = reserve(api, world, 30, mode='scheduled', start_at=at(2, 9, 30))
    assert reserva.status_code == 201
    assert pay(api, reserva.json()['id']).status_code == 200
    with tx() as conn:
        outro = one(conn, 'select * from payments where reservation_id=%s', (reserva.json()['id'],))
        pendente = payments._request_refund(conn, outro['id'], outro['amount_cents'], 'Enviar', None)
    def falha(*args):
        raise RuntimeError('falha no encaminhamento')
    monkeypatch.setattr(payments, '_resolve_held_reservation', falha)
    payments.dispatch_refunds()
    with tx() as conn:
        estado = one(conn, 'select status from refunds where id=%s', (pendente['id'],))
    assert estado['status'] == 'completed'


def test_dois_joins_sobrepostos_falham_sem_marcar_conexao(world, freeze, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock
    from app.gamebridge import AdapterError
    from app.services import sessions
    api, rid, p = _paga(world, freeze, 'doisjoins475')
    freeze(at(2, 9, 1))
    worker.tick()
    worker.tick()
    iniciado, liberar = Event(), Event()
    trava, chamadas = Lock(), []
    real = sessions.get_adapter
    def adaptador(method):
        base = real(method)
        class Falho:
            def __getattr__(self, name):
                return getattr(base, name)
            def start_stream(self, ref, sid):
                with trava:
                    chamadas.append(sid)
                    primeira = len(chamadas) == 1
                if primeira:
                    iniciado.set()
                    assert liberar.wait(10)
                raise AdapterError('media_unconfirmed', 'falha')
        return Falho()
    monkeypatch.setattr(sessions, 'get_adapter', adaptador)
    with ThreadPoolExecutor(max_workers=2) as pool:
        primeira = pool.submit(api.post, f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
        try:
            assert iniciado.wait(10)
            with tx() as conn:
                payments._request_refund(conn, p['id'], p['amount_cents'], 'Pendente durante entrada', None)
            segunda = pool.submit(api.post, f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
            assert segunda.result(timeout=10).status_code == 503
        finally:
            liberar.set()
        assert primeira.result(timeout=10).status_code == 503
    with tx() as conn:
        sessao = one(conn, 'select status, first_connected_at from game_sessions where reservation_id=%s', (rid,))
    assert sessao['status'] == 'ready' and sessao['first_connected_at'] is None


def test_join_substituto_bem_sucedido_sobrevive_a_falha_anterior(world, freeze, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, Lock
    from app.gamebridge import AdapterError
    from app.services import sessions
    api, rid, _ = _paga(world, freeze, 'joinseguro475')
    freeze(at(2, 9, 1))
    worker.tick()
    worker.tick()
    iniciado, liberar = Event(), Event()
    trava, chamadas = Lock(), []
    real = sessions.get_adapter
    def adaptador(method):
        base = real(method)
        class Intercalado:
            def __getattr__(self, name):
                return getattr(base, name)
            def start_stream(self, ref, sid):
                with trava:
                    chamadas.append(sid)
                    primeira = len(chamadas) == 1
                if primeira:
                    iniciado.set()
                    assert liberar.wait(10)
                    raise AdapterError('media_unconfirmed', 'falha')
                return base.start_stream(ref, sid)
        return Intercalado()
    monkeypatch.setattr(sessions, 'get_adapter', adaptador)
    with ThreadPoolExecutor(max_workers=2) as pool:
        primeira = pool.submit(api.post, f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
        try:
            assert iniciado.wait(10)
            segunda = pool.submit(api.post, f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
            assert segunda.result(timeout=10).status_code == 200
        finally:
            liberar.set()
        assert primeira.result(timeout=10).status_code == 503
    with tx() as conn:
        sessao = one(conn, 'select status, first_connected_at from game_sessions where reservation_id=%s', (rid,))
    assert sessao['status'] == 'active' and sessao['first_connected_at'] is not None


def test_estorno_durante_join_que_falha_nao_libera_entrada(world, freeze, monkeypatch):
    from app.gamebridge import AdapterError
    from app.services import sessions
    api, rid, p = _paga(world, freeze, 'streamfalha')
    freeze(at(2, 9, 1))
    worker.tick()
    worker.tick()
    real = sessions.get_adapter
    def falho(method):
        adapter = real(method)
        class Wrapper:
            def __getattr__(self, name):
                return getattr(adapter, name)
            def start_stream(self, ref, sid):
                _estorna_tudo(p, confirm=True)
                raise AdapterError('media_unconfirmed', 'falha')
        return Wrapper()
    monkeypatch.setattr(sessions, 'get_adapter', falho)
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code == 503
    monkeypatch.setattr(sessions, 'get_adapter', real)
    assert _estado(rid)['status'] == 'refunded'
    assert api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'}).status_code >= 400


def test_sessao_liberada_solicita_repouso(world, freeze, monkeypatch):
    from app.services import console_power
    _, rid, p = _paga(world, freeze, 'repouso')
    freeze(at(2, 9, 1))
    worker.tick()
    worker.tick()
    calls = []
    monkeypatch.setattr(console_power, 'standby_after_cancel', lambda *a: calls.append(a))
    _estorna_tudo(p)
    assert _estado(rid)['session'] == 'ended'
    assert any(str(args[1]) == rid for args in calls)


def test_join_aguarda_estorno_concorrente(world, freeze):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    import time
    api, rid, p = _paga(world, freeze, 'corrida')
    freeze(at(2, 9, 1))
    worker.tick()
    worker.tick()
    started = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with tx() as conn:
            payments._request_refund(conn, p['id'], p['amount_cents'], 'Teste de corrida', None)
            def join():
                started.set()
                return api.post(f'/reservations/{rid}/join', json={'input_device': 'gamepad'})
            future = pool.submit(join)
            assert started.wait(5)
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                conn.execute('select pg_stat_clear_snapshot()')
                waiting = one(conn, """select 1 from pg_stat_activity where pid <> pg_backend_pid() and datname=current_database()
                    and wait_event_type='Lock' and query ilike 'select * from reservations where id=%for update%'""")
                if waiting:
                    break
                time.sleep(0.02)
            assert waiting, 'A entrada não ficou aguardando a trava da reserva'
        result = future.result(timeout=10)
    assert result.status_code == 409 and result.json()['code'] == 'refund_in_progress'

