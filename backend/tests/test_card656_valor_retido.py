"""Card 656 (pacote 2): tela "Valor retido" e avisos de 30, 180 e 335 dias, sem repetição."""
from datetime import datetime, timedelta
from uuid import uuid4

import pytest

from app import worker
from app.core.db import all_, one, tx
from app.services import retained_values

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
