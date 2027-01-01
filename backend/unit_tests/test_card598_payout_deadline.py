from datetime import timedelta
from unittest.mock import patch

import pytest

from app.services import payout_deadline, legal


@pytest.fixture(autouse=True)
def fake_streamer_terms_for_unit_connections(monkeypatch):
    from app.services import streamer_terms
    monkeypatch.setattr(streamer_terms, 'lock_shared', lambda conn: None)
    monkeypatch.setattr(streamer_terms, 'promote', lambda conn: None)
    monkeypatch.setattr(streamer_terms, 'pending', lambda conn: None)


@pytest.mark.parametrize("days", [1, 7, 30])
def test_prazo_compartilhado_e_texto(days):
    with patch.object(payout_deadline, "get_settings", return_value={"payout_delay_days": days}):
        assert payout_deadline.delay(None) == timedelta(days=days)
    assert f"{days} {'dia' if days == 1 else 'dias'} depois da aprovação" in legal.streamer_payout_rule({"payout_delay_days": days})


@pytest.mark.parametrize("value", [0, 31, True, "7", None])
def test_prazo_invalido_bloqueia(value):
    with patch.object(payout_deadline, "get_settings", return_value={"payout_delay_days": value}):
        with pytest.raises(ValueError):
            payout_deadline.delay(None)


def test_aviso_inicial_exige_as_duas_publicacoes_e_eh_idempotente(monkeypatch):
    from app.core import db
    from app.services import notifications
    sent = []
    state = {'ready': 1, 'marked': False}
    monkeypatch.setattr(payout_deadline, 'lock', lambda conn, exclusive=False: None)
    monkeypatch.setattr(payout_deadline, 'delay', lambda conn: timedelta(days=7))
    def one(conn, sql, args=()):
        assert 'card665_rollout_notified' in sql
        if state['marked']:
            return None
        state['marked'] = True
        return {'key': 'card665_rollout_notified'}
    def all_(conn, sql):
        if 'policy_documents' in sql:
            return [{'kind': 'owner_terms', 'version': '2.5'},
                    *([{'kind': 'streamer_terms', 'version': '1.5', 'body': payout_deadline.STREAMER_PAYOUT_CLAUSE}] if state['ready'] == 2 else [{'kind': 'streamer_terms', 'version': '1.4', 'body': 'Termo vigente anterior'}] if state['ready'] == 3 else [])]
        return [{'user_id': 'owner' if 'role_assignments' in sql else 'streamer'}]
    monkeypatch.setattr(db, 'one', one)
    monkeypatch.setattr(db, 'all_', all_)
    monkeypatch.setattr(notifications, 'notify', lambda conn, uid, event, data, **kwargs: sent.append((uid, event, data)))
    payout_deadline.notify_terms_rollout(None)
    assert sent == [] and not state['marked']
    state['ready'] = 3
    payout_deadline.notify_terms_rollout(None)
    assert sent == [] and not state['marked']
    state['ready'] = 2
    payout_deadline.notify_terms_rollout(None)
    payout_deadline.notify_terms_rollout(None)
    assert [item[0] for item in sent] == ['owner', 'streamer']
    assert all('prazo vigente se aplica aos repasses pendentes' in item[2]['aviso'].lower() for item in sent)


@pytest.mark.parametrize(('owner_accepted', 'streamer_accepted', 'expected'), [
    (False, False, (None, None)), (True, False, (12, None)),
    (False, True, (None, 12)), (True, True, (12, 12)),
])
def test_prazo_congelado_por_recebedor_exige_aceite(monkeypatch, owner_accepted, streamer_accepted, expected):
    from types import SimpleNamespace
    from app.services import legal, owner_terms
    settings = {'payout_delay_days': 12}
    monkeypatch.setattr(payout_deadline, 'get_settings', lambda conn: settings)
    monkeypatch.setattr(payout_deadline, 'lock', lambda conn: None)
    monkeypatch.setattr(owner_terms, 'document', lambda conn: {'id': 'owner-v24', 'version': '2.4'})
    def execute(query, args):
        accepted = owner_accepted if args[-1] == 'owner_terms' else streamer_accepted
        clause = payout_deadline.OWNER_PAYOUT_CLAUSE if args[-1] == 'owner_terms' else payout_deadline.STREAMER_PAYOUT_CLAUSE
        return SimpleNamespace(fetchall=lambda: [{'version': '2.4', 'policy_body': clause, 'body': '12 dias após a aprovação do pagamento ' + clause}] if accepted else [])
    result = payout_deadline.sale_snapshot(SimpleNamespace(execute=execute), 'owner', 'streamer')
    assert (result['owner_payout_days'], result['streamer_payout_days']) == expected


def test_stripe_preserva_prazos_distintos_por_parcela():
    from datetime import datetime, timezone
    from app.services import stripe_splits
    approved = datetime(2026, 12, 1, tzinfo=timezone.utc)
    sale = {'approved_at': approved, 'owner_payout_days': 2, 'streamer_payout_days': 9}
    assert stripe_splits._mature_roles(sale, approved + timedelta(days=1)) == set()
    assert stripe_splits._mature_roles(sale, approved + timedelta(days=2)) == set()
    assert stripe_splits._mature_roles(sale, approved + timedelta(days=7)) == {'owner', 'streamer'}
    assert stripe_splits._mature_roles(sale, approved + timedelta(days=9)) == {'owner', 'streamer'}
    legacy = {'approved_at': approved, 'owner_payout_days': None, 'streamer_payout_days': None}
    assert stripe_splits._mature_roles(legacy, approved + timedelta(days=6)) == set()
    assert stripe_splits._mature_roles(legacy, approved + timedelta(days=7)) == {'owner', 'streamer'}


def test_snapshot_le_termo_aceito_nao_parametro_atual():
    assert payout_deadline._accepted_days('Liberada 7 dias depois da aprovação do pagamento', owner=False) == 7
    assert payout_deadline._accepted_days('1 dia após a aprovação do pagamento', owner=True) == 1
    assert payout_deadline._accepted_days('sem prazo definido', owner=True) is None
    assert payout_deadline._accepted_days('99 dias após a aprovação do pagamento', owner=True) is None


def test_alteracao_do_parametro_cria_minutas_sem_publicar(monkeypatch):
    from app.core import db
    owner_clause = legal.variables_from_settings({'payout_delay_days': 7})['{prazo_repasse_novo}']
    monkeypatch.setattr(payout_deadline, 'get_settings', lambda conn: {'payout_delay_days': 7})
    streamer_clause = payout_deadline.freeze_policy_body(None, 'streamer_terms', '1.5', '{prazo_streamer} ' + payout_deadline.STREAMER_PAYOUT_CLAUSE)
    docs = {'owner_terms': {'version': '2.4', 'title': 'Proprietário', 'body': owner_clause},
            'streamer_terms': {'version': '1.5', 'title': 'Streamer', 'body': streamer_clause}}
    made = []
    monkeypatch.setattr(db, 'one', lambda conn, sql, args: docs[args[0]])
    monkeypatch.setattr(db, 'all_', lambda conn, sql, args: [{'version': docs[args[0]]['version']}])
    monkeypatch.setattr(db, 'insert', lambda conn, table, data: made.append(data))
    payout_deadline.prepare_revised_terms(None)
    assert [item['version'] for item in made] == ['2.5', '1.6']
    assert all(item['is_current'] is False and item['requires_legal_review'] is True for item in made)
    assert made[0]['body'] == '{prazo_repasse_novo}'
    assert made[1]['body'] == '{prazo_streamer} ' + payout_deadline.STREAMER_PAYOUT_CLAUSE


def test_snapshot_usa_aceite_em_vez_do_parametro_modificado(monkeypatch):
    from types import SimpleNamespace
    from app.services import owner_terms
    monkeypatch.setattr(payout_deadline, 'lock', lambda conn: None)
    monkeypatch.setattr(payout_deadline, 'get_settings', lambda conn: {'payout_delay_days': 30})
    monkeypatch.setattr(owner_terms, 'document', lambda conn: {'id': 'v24', 'version': '2.4'})
    conn = SimpleNamespace(execute=lambda sql, args: SimpleNamespace(
        fetchall=lambda: [{'policy_body': payout_deadline.OWNER_PAYOUT_CLAUSE, 'body': '7 dias após a aprovação do pagamento ' + payout_deadline.OWNER_PAYOUT_CLAUSE}]))
    snapshot = payout_deadline.sale_snapshot(conn, 'owner', None)
    assert snapshot == {'owner_payout_days': 7, 'streamer_payout_days': None}


@pytest.mark.parametrize(('version', 'is_new'), [('2.1', False), ('2.3', False), ('2.4', True), ('2.5', True), ('3.0', True), ('2.x', False)])
def test_termos_de_repasse_sem_trava_nao_dependem_de_versao_literal(version, is_new):
    from app.services import owner_terms
    assert owner_terms.is_payout_terms(version) is is_new


def test_stripe_mesmo_destinatario_quita_papeis_em_prazos_distintos():
    from app.services.stripe_splits import _partition_roles
    parts = {'owner_cents': 300, 'streamer_cents': 100}
    waiting, ready = _partition_roles(parts, set(), {'owner'})
    assert waiting == ['streamer']
    assert ready == {'owner_cents': 300, 'streamer_cents': 0}
    waiting, ready = _partition_roles(parts, {'owner'}, {'owner', 'streamer'})
    assert waiting == []
    assert ready == {'owner_cents': 0, 'streamer_cents': 100}


def test_publicacao_congela_texto_e_mudanca_posterior_nao_o_altera(monkeypatch):
    state = {'payout_delay_days': 7}
    monkeypatch.setattr(payout_deadline, 'get_settings', lambda conn: state)
    frozen = payout_deadline.freeze_policy_body(None, 'owner_terms', '2.4', '{prazo_repasse_novo}')
    state['payout_delay_days'] = 30
    assert '7 dias após a aprovação' in frozen
    assert payout_deadline.freeze_policy_body(None, 'owner_terms', '2.4', frozen) == frozen


def test_publicacao_rejeita_prazo_incompreensivel(monkeypatch):
    from app.core.errors import AppError
    monkeypatch.setattr(payout_deadline, 'get_settings', lambda conn: {'payout_delay_days': 7})
    with pytest.raises(AppError) as error:
        payout_deadline.freeze_policy_body(None, 'owner_terms', '2.4', 'Cláusula sem prazo legível.')
    assert error.value.code == 'payout_terms_invalid'


def test_sql_proprietario_usa_prazo_vigente_e_preserva_cupom():
    import sqlite3
    from app.services import owner_payouts, payout_deadline
    db = sqlite3.connect(':memory:')
    db.executescript("""
      create table owner_settlements(id text, reservation_id text);
      create table owner_payouts(settlement_id text, created_at text, status text);
      create table payments(reservation_id text, is_duplicate boolean, status text, approved_at text);
      insert into owner_settlements values ('antiga','antiga'),('nova','nova'),('cupom','cupom'),('sem_data','sem_data'),('repasse','repasse'),('cancelado','cancelado');
      insert into payments values ('antiga',false,'approved','2026-12-02T08:00:00+00:00');
      insert into payments values ('nova',false,'approved','2026-12-02T08:00:00+00:00');
      insert into payments values ('sem_data',false,'approved',null),('repasse',false,'approved',null),('cancelado',false,'approved',null);
      insert into owner_payouts values ('repasse','2026-12-02T08:00:00+00:00','scheduled'),('cancelado','2026-12-02T08:00:00+00:00','cancelled');
    """)
    expr = owner_payouts.MATURE_PAYMENT.replace(payout_deadline.DAYS_SQL, '7')
    start = "coalesce(pmaturity.approved_at, (select po.created_at from owner_payouts po\n          where po.settlement_id=st.id and po.status not in ('paid','cancelled')))"
    expr = expr.replace(start + " + 7 * interval '1 day' > %s", 'julianday(' + start + ') + 7 > julianday(?)')
    query = f'select st.id from owner_settlements st where {expr} order by st.id'
    assert [r[0] for r in db.execute(query, ('2026-12-08T08:00:00+00:00',))] == ['cupom']
    assert [r[0] for r in db.execute(query, ('2026-12-09T08:00:00+00:00',))] == ['antiga', 'cupom', 'nova', 'repasse']
    db.close()


def test_termo_congela_dias_e_preserva_horario_operacional_dinamico(monkeypatch):
    state = {'payout_delay_days': 7, 'stripe_payout_weekday': 0, 'stripe_payout_hour': 10}
    monkeypatch.setattr(payout_deadline, 'get_settings', lambda conn: state)
    frozen = payout_deadline.freeze_policy_body(None, 'streamer_terms', '1.5', '{prazo_streamer} ' + payout_deadline.STREAMER_PAYOUT_CLAUSE)
    state.update(payout_delay_days=30, stripe_payout_weekday=5, stripe_payout_hour=18)
    rendered = legal.render_from_settings(state, frozen)
    assert '7 dias depois da aprovação' in rendered
    assert 'sábado, 18h' in rendered


def test_termo_streamer_14_legado_nao_aplica_novo_prazo(monkeypatch):
    from types import SimpleNamespace
    monkeypatch.setattr(payout_deadline, 'lock', lambda conn: None)
    legacy = 'Liberada 7 dias depois da aprovação do pagamento'
    conn = SimpleNamespace(execute=lambda sql, args: SimpleNamespace(fetchall=lambda: [{
        'version': '1.4', 'policy_body': legacy, 'body': legacy}]))
    assert payout_deadline.sale_snapshot(conn, None, 'streamer')['streamer_payout_days'] is None
    assert payout_deadline.freeze_policy_body(None, 'streamer_terms', '1.4', legacy) == legacy


def test_alteracao_antes_de_novo_termo_streamer_nao_cria_minuta_legada(monkeypatch):
    from app.core import db
    docs = {'owner_terms': None, 'streamer_terms': {'version': '1.4', 'body': '{prazo_streamer}'}}
    monkeypatch.setattr(db, 'one', lambda conn, sql, args: docs[args[0]])
    monkeypatch.setattr(db, 'insert', lambda *args: pytest.fail('não deve gerar minuta para termo legado'))
    payout_deadline.prepare_revised_terms(None)


def test_snapshot_usa_ultimo_aceite_de_repasse_mesmo_apos_nova_publicacao(monkeypatch):
    from types import SimpleNamespace
    from app.services import owner_terms
    monkeypatch.setattr(owner_terms, 'document', lambda conn: {'id': 'v25', 'version': '2.5'})
    monkeypatch.setattr(payout_deadline, 'lock', lambda conn: None)
    owner = 'Para vendas realizadas após o aceite deste termo, o repasse é liberado 7 dias após a aprovação do pagamento.'
    streamer = 'Liberada 9 dias depois da aprovação do pagamento. ' + payout_deadline.STREAMER_PAYOUT_CLAUSE
    def execute(sql, args):
        assert 'd.is_current' not in sql
        assert 'order by a.accepted_at desc' in sql
        kind = args[-1]
        rows = ([{'version': '2.5', 'policy_body': 'termo antigo', 'body': 'termo antigo'},
                 {'version': '2.4', 'policy_body': owner, 'body': owner}] if kind == 'owner_terms' else
                [{'version': '1.6', 'policy_body': 'termo antigo', 'body': 'termo antigo'},
                 {'version': '1.5', 'policy_body': streamer, 'body': streamer}])
        return SimpleNamespace(fetchall=lambda: rows)
    assert payout_deadline.sale_snapshot(SimpleNamespace(execute=execute), 'owner', 'streamer') == {
        'owner_payout_days': 7, 'streamer_payout_days': 9}


def test_snapshot_promove_antes_da_trava_de_repasse(monkeypatch):
    from types import SimpleNamespace
    from app.services import streamer_terms
    steps = []
    monkeypatch.setattr(streamer_terms, 'lock_shared', lambda conn: steps.append('streamer compartilhada'))
    monkeypatch.setattr(streamer_terms, 'promote', lambda conn: steps.append('promove'))
    monkeypatch.setattr(payout_deadline, 'lock', lambda conn: steps.append('repasse'))
    conn = SimpleNamespace(execute=lambda sql, args: SimpleNamespace(fetchall=lambda: []))
    payout_deadline.sale_snapshot(conn, None, 'streamer')
    assert steps == ['promove', 'streamer compartilhada', 'repasse']


def test_minuta_de_repasse_preserva_retencao_agendada(monkeypatch):
    from app.core import db
    from app.services import streamer_terms
    monkeypatch.setattr(payout_deadline, 'get_settings', lambda conn: {'payout_delay_days': 7})
    clause = payout_deadline.freeze_policy_body(None, 'streamer_terms', '1.5', '{prazo_streamer} ' + payout_deadline.STREAMER_PAYOUT_CLAUSE)
    current = {'version': '1.5', 'title': 'vigente', 'body': clause}
    pending = {'version': '1.6', 'title': 'agendada', 'body': clause + ' retencao agendada'}
    made = []
    monkeypatch.setattr(streamer_terms, 'pending', lambda conn: pending)
    monkeypatch.setattr(db, 'one', lambda conn, sql, args: current if args[0] == 'streamer_terms' else None)
    monkeypatch.setattr(db, 'all_', lambda conn, sql, args: [{'version': '1.5'}, {'version': '1.6'}])
    monkeypatch.setattr(db, 'insert', lambda conn, table, data: made.append(data))
    payout_deadline.prepare_revised_terms(None)
    assert len(made) == 1 and made[0]['version'] == '1.7'
    assert 'retencao agendada' in made[0]['body'] and '{prazo_streamer}' in made[0]['body']


def test_render_legado_congela_repasse_e_retencao_nao_expira(monkeypatch):
    from app.services import streamer_terms
    monkeypatch.setattr(streamer_terms, 'get_settings', lambda conn: {
        'payout_delay_days': 30, 'streamer_retained_expiry_days': 90})
    monkeypatch.setattr(legal, '_ai_retention_days', lambda conn: 30)
    text = streamer_terms.render(None, {'body': '{prazo_streamer} {retencao_streamer}', 'frozen_retention_days': 15})
    assert '7 dias depois da aprovação' in text
    # Card 656: nem o parâmetro nem o prazo congelado antigo trazem a perda de volta.
    assert legal.STREAMER_RETENTION_RULE in text and '15 dias' not in text and '90 dias' not in text
