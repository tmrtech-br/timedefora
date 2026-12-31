"""Card 656 (pacote 2): tela "Valor retido" e avisos de 30, 180 e 335 dias, sem repetição."""
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app import worker
from app.main import app
from app.core.db import all_, one, tx
from app.services import account_deletion, retained_values

from conftest import admin_api, at, link_streamers, login, make_user
from test_card499_streamers import _buy, _coupon, _play, _streamer
from test_card584_repasse_teste import _enable
from test_repasses import _console_do_dono

START = at(12, 9)                # passado o prazo do streamer (7 dias): os dois já são pagáveis
PIX = {'kind': 'pix', 'pix_key': 'dono@exemplo.com', 'current_password': 'SenhaForte123'}


def _sql(query, *args):
    with tx() as conn:
        conn.execute(query, args)


def _mails(user_id=None):
    with tx() as conn:
        return all_(conn, "select * from notification_deliveries where event_code='retained_value' "
                          'and channel=\'email\' and (%s::uuid is null or user_id=%s) order by dedupe_key',
                    (user_id, user_id))


@pytest.fixture
def sale(world, freeze, monkeypatch):
    """Venda com cupom num console de proprietário, jogada, com os dois sem chave Pix."""
    freeze(at(2, 7))
    owner = make_user('dono_656', roles=('client', 'owner'))
    owner_api = _console_do_dono(world, owner, with_destination=False)
    person = make_user('streamer_656')
    admin, _ = admin_api('chefe_656')
    streamer = _streamer(admin, email=person['email'])
    link_streamers()
    assert _coupon(admin, streamer).status_code == 201
    player, rid, _ = _buy(world, freeze)
    _play(freeze, player, rid)
    _sql('update streamers set destination_enc=null, destination_masked=null, pix_key_type=null')
    _enable(monkeypatch, owner['id'], streamer['id'])        # o pagamento simulado só conta para quem está na lista
    freeze(START)
    return {'owner': owner, 'owner_api': owner_api, 'person': person, 'streamer': streamer}


def test_avisos_de_30_180_e_335_dias_sem_duplicar(sale, freeze):
    assert retained_values.run() == 0 and _mails() == []
    expected = 0
    for days, sends in ((29, 0), (30, 1), (31, 0), (180, 1), (335, 1), (366, 0), (800, 0)):
        freeze(START + timedelta(days=days))
        assert retained_values.run() == sends * 2, days      # proprietário e streamer
        assert retained_values.run() == 0, days
        expected += sends
        for who in ('owner', 'person'):
            assert len(_mails(sale[who]['id'])) == expected, (days, who)
    texts = [m['payload']['assunto'] for m in _mails(sale['owner']['id'])]
    assert any('R$' in t and 'Faltam 30 dias' in t for t in texts)
    with tx() as conn:
        assert one(conn, 'select status from streamer_commissions')['status'] == 'eligible'
        assert one(conn, 'select status from owner_settlements')['status'] == 'eligible'


def test_tela_do_proprietario_e_do_streamer(sale, freeze):
    retained_values.run()
    freeze(START + timedelta(days=40))
    for api, path, cents in ((login(sale['owner']), '/owner/retained', 300),
                             (login(sale['person']), '/streamer/retained', 100)):
        body = api.get(path).json()
        assert body['situacao'] == 'd30', body
        assert body['totais'] == {'credito': cents, 'analise': 0, 'liberado': 0}
        [item] = body['itens']
        assert item['situacao'] == 'credito' and item['codigo'] and item['jogo'] and item['referencia']
        assert body['mais_antigo']['dias'] == 40
        assert datetime.fromisoformat(item['garantido_ate']) - datetime.fromisoformat(item['desde']) == timedelta(days=365)


def test_cadastro_completo_libera_para_os_avisos_e_faltar_de_novo_reinicia(sale, freeze):
    retained_values.run()
    assert sale['owner_api'].put('/owner/payout-destination', json=PIX).status_code == 200
    freeze(START + timedelta(days=30))
    retained_values.run()
    assert _mails(sale['owner']['id']) == []
    owner_api = login(sale['owner'])                         # a sessão antiga venceu com o salto do relógio
    body = owner_api.get('/owner/retained').json()
    assert body['situacao'] == 'reclamado' and body['totais']['liberado'] == 300
    _sql('delete from owner_payout_destinations')
    freeze(START + timedelta(days=200))
    retained_values.run()
    assert _mails(sale['owner']['id']) == []                 # ciclo novo conta de agora
    assert login(sale['owner']).get('/owner/retained').json()['mais_antigo']['dias'] == 0


def test_em_analise_e_sem_valor(sale, freeze):
    _sql("update owner_settlements set status='held'")
    body = sale['owner_api'].get('/owner/retained').json()
    assert body['situacao'] == 'analise' and body['totais'] == {'credito': 0, 'analise': 300, 'liberado': 0}
    _sql("update owner_settlements set status='paid'")
    assert sale['owner_api'].get('/owner/retained').json()['situacao'] == 'vazio'


def test_valores_novos_nao_viram_um_email_por_semana(world, freeze):
    """Um aviso cobre os valores que chegariam ao mesmo marco nos 30 dias seguintes."""
    user = make_user('muitos_656')
    ids = [uuid4() for _ in range(8)]
    items = [{'item_id': i, 'user_id': user['id'], 'cents': 100, 'missing': True} for i in ids]
    for week, item_id in enumerate(ids):
        _sql("insert into retained_values(role, item_id, user_id, since) values ('owner',%s,%s,%s)",
             item_id, user['id'], START + timedelta(weeks=week))
    sent_on = []
    for day in range(0, 450):
        now = freeze(START + timedelta(days=day))
        with tx() as conn:
            visible = [i for i, key in enumerate(ids) if START + timedelta(weeks=i) <= now]
            if retained_values._warn(conn, 'owner', [items[i] for i in visible], now):
                sent_on.append(day)
    assert len(sent_on) <= 9, sent_on
    assert all(b - a >= 7 for a, b in zip(sent_on, sent_on[1:]))
    with tx() as conn:
        rows = all_(conn, 'select * from retained_values')
    for row in rows:
        for mark in retained_values.MARKS:
            assert row[f'notice_{mark}_at'] <= row['since'] + timedelta(days=mark), mark


def test_worker_roda_o_aviso(sale, freeze, monkeypatch):
    monkeypatch.setattr(retained_values, '_checked_at', None)
    worker.tick()
    with tx() as conn:
        assert len(all_(conn, 'select * from retained_values')) == 2


def _seed(user_id, *ages, now=START):
    """Valores de proprietário parados há `ages` dias (registro e item, sem venda)."""
    items = []
    for index, age in enumerate(ages):
        item_id = uuid4()
        _sql("insert into retained_values(role, item_id, user_id, since) values ('owner',%s,%s,%s)",
             item_id, user_id, now - timedelta(days=age))
        items.append({'item_id': item_id, 'user_id': user_id, 'cents': 100 * (index + 1), 'missing': True})
    return items


@pytest.mark.parametrize(('old', 'new'), [(400, 30), (400, 180), (300, 30), (300, 180)])
def test_aviso_usa_o_prazo_de_cada_valor(world, freeze, old, new):
    """O valor antigo (já avisado) não empresta o prazo ao novo; prazo vencido não aparece como futuro."""
    user = make_user('prazos_656')
    freeze(START)
    items = _seed(user['id'], old, new)
    _sql('''update retained_values set notice_30_at=now(), notice_180_at=now(),
            notice_335_at=case when %s >= 335 then now() end where item_id=%s''', old, items[0]['item_id'])
    with tx() as conn:
        assert retained_values._warn(conn, 'owner', items, START) == 1
    [mail] = _mails(user['id'])
    text = f"{mail['payload']['frase']} {mail['payload']['prazo']}"
    day = lambda age: (START + timedelta(days=365 - age)).strftime('%d/%m/%Y')   # noqa: E731
    assert f'Há {new} dias' in mail['payload']['frase'] and day(new) in mail['payload']['frase'], text
    assert 'cerca de 6 meses' not in text
    if old >= 365:
        assert day(old) not in text and 'já passaram dos 12 meses' in text, text
    else:
        assert f'vai até {day(old)} (faltam {365 - old} dias)' in mail['payload']['prazo'], text


def test_tela_separa_o_que_passou_de_12_meses(sale, freeze):
    retained_values.run()
    _sql("update retained_values set since=%s where role='owner'", START - timedelta(days=400))
    body = login(sale['owner']).get('/owner/retained').json()
    assert body['situacao'] == 'apos' and body['vencido_centavos'] == 300 and body['vencendo'] is None
    assert body['falta_pix'] is True


def test_valor_travado_pela_plataforma_aparece_em_analise_e_nao_e_avisado(sale, freeze):
    _sql('''insert into refunds(payment_id, reservation_id, amount_cents, reason, status)
            select id, reservation_id, 100, 'teste', 'requested' from payments''')
    retained_values.run()
    for who, path in (('owner', '/owner/retained'), ('person', '/streamer/retained')):
        body = login(sale[who]).get(path).json()
        assert body['situacao'] == 'analise' and body['totais']['credito'] == 0 and body['totais']['analise'], body
    freeze(START + timedelta(days=40))
    retained_values.run()
    assert _mails() == []


def test_erro_em_uma_pessoa_nao_derruba_os_outros_avisos(sale, freeze, monkeypatch):
    retained_values.run()
    freeze(START + timedelta(days=30))
    real = retained_values.notifications.notify

    def notify(conn, user_id, *args, **kwargs):
        if str(user_id) == str(sale['owner']['id']):
            raise RuntimeError('cadastro quebrado')
        real(conn, user_id, *args, **kwargs)

    monkeypatch.setattr(retained_values.notifications, 'notify', notify)
    assert retained_values.run() == 1
    assert len(_mails(sale['person']['id'])) == 1 and _mails(sale['owner']['id']) == []


def test_cada_pessoa_so_ve_o_proprio_valor(sale, freeze):
    other = make_user('outro_656', roles=('client', 'owner'))
    intruder = login(other)
    for path in ('/owner/retained', '/streamer/retained'):
        answer = intruder.get(path)
        assert answer.status_code == 403 or answer.json()['itens'] == [], answer.text
        assert TestClient(app).get(path).status_code == 401


def test_exclusao_de_conta_apaga_o_registro(world, freeze):
    user = make_user('some_656')
    _seed(user['id'], 40)
    with tx() as conn:
        account_deletion._minimize(conn, one(conn, 'select * from users where id=%s', (user['id'],)), None)
        assert not one(conn, 'select 1 from retained_values where user_id=%s', (user['id'],))
