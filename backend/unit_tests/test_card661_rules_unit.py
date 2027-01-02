"""Card 661: regras puras de prazo, retenção e compensação dos descontos no repasse (sem banco)."""
from datetime import date, datetime

from app.services import payout_discount_rules as rules
from app.services.streamer_review_deadline import BRASILIA

HOLIDAYS = {date(2027, 1, 1), date(2027, 2, 9), date(2027, 12, 25), date(2028, 1, 1)}


def _at(month, day, hour=10, year=2027):
    return datetime(year, month, day, hour, tzinfo=BRASILIA)


def _item(status='open', amount=1000, applied=0, approved=None, contest_due=None, decision_due=None, item_id='a'):
    return {'id': item_id, 'status': status, 'amount_cents': amount, 'applied_cents': applied,
            'approved_cents': approved, 'contest_due': contest_due, 'decision_due': decision_due}


def test_prazo_conta_do_ultimo_entre_portal_e_email():
    # Portal na segunda 04/01, e-mail só na quarta 06/01: conta de quinta a quarta seguinte.
    assert rules.contest_due(_at(1, 4), _at(1, 6), HOLIDAYS) == date(2027, 1, 13)
    assert rules.contest_due(_at(1, 6), _at(1, 4), HOLIDAYS) == date(2027, 1, 13)


def test_sem_um_dos_avisos_nao_ha_prazo():
    assert rules.contest_due(_at(1, 4), None, HOLIDAYS) is None
    assert rules.contest_due(None, _at(1, 4), HOLIDAYS) is None


def test_prazo_pula_fim_de_semana_e_feriado():
    # Sexta 05/02: 08, (09 feriado), 10, 11, 12, 15.
    assert rules.contest_due(_at(2, 5), _at(2, 5), HOLIDAYS) == date(2027, 2, 15)


def test_calendario_sem_cobertura_do_ano_nao_gera_prazo():
    assert rules.contest_due(_at(12, 30), _at(12, 30), {date(2027, 1, 1)}) is None
    assert rules.contest_due(_at(1, 4), _at(1, 4), set()) is None


def test_decisao_em_dez_dias_uteis():
    assert rules.decision_due(_at(1, 4), HOLIDAYS) == date(2027, 1, 18)


def test_contesta_ate_as_2359_do_ultimo_dia():
    item = _item(contest_due=date(2027, 1, 13))
    assert rules.can_contest(item, _at(1, 13, 23))
    assert not rules.can_contest(item, _at(1, 14, 0))
    assert not rules.can_contest(_item('contested'), _at(1, 5))


def test_situacao_avanca_so_pelos_prazos():
    item = _item(contest_due=date(2027, 1, 13))
    assert rules.next_status(item, _at(1, 13, 23), blocked=False) == 'open'
    assert rules.next_status(item, _at(1, 14, 0), blocked=False) == 'confirmed'
    contested = _item('contested', decision_due=date(2027, 1, 18))
    assert rules.next_status(contested, _at(1, 18, 23), blocked=False) == 'contested'
    assert rules.next_status(contested, _at(1, 19, 0), blocked=False) == 'released'
    # Incidente, cancelamento ou remarcação em aberto: continua retido.
    assert rules.next_status(contested, _at(1, 19, 0), blocked=True) == 'contested'
    assert rules.next_status(_item('contested'), _at(3, 1), blocked=False) == 'contested'


def test_valor_a_reter_por_situacao():
    assert rules.target_cents(_item('pending_notice')) == 0
    assert rules.target_cents(_item('open')) == 0
    assert rules.target_cents(_item('contested')) == 1000
    assert rules.target_cents(_item('confirmed')) == 1000
    assert rules.target_cents(_item('decided', approved=400)) == 400
    assert rules.target_cents(_item('decided', approved=0)) == 0
    assert rules.target_cents(_item('released')) == 0


def test_varios_descontos_somam_em_centavos():
    items = [_item('confirmed', 333, item_id='a'), _item('confirmed', 334, item_id='b')]
    assert rules.plan(items, 1000) == [('a', 333), ('b', 334)]


def test_saldo_insuficiente_vira_saldo_a_compensar():
    items = [_item('confirmed', 700, item_id='a'), _item('confirmed', 500, item_id='b')]
    assert rules.plan(items, 1000) == [('a', 700), ('b', 300)]
    # No repasse seguinte desconta só o que faltou.
    items = [_item('confirmed', 700, applied=700, item_id='a'), _item('confirmed', 500, applied=300, item_id='b')]
    assert rules.plan(items, 1000) == [('b', 200)]
    assert rules.plan([_item('confirmed', 700)], 0) == []


def test_decisao_parcial_devolve_o_excedente_retido():
    assert rules.plan([_item('decided', 1000, applied=1000, approved=400)], 500) == [('a', -600)]


def test_valor_liberado_volta_e_pode_cobrir_outro_desconto():
    items = [_item('confirmed', 900, item_id='b'), _item('released', 500, applied=500, item_id='a')]
    assert rules.plan(items, 100) == [('a', -500), ('b', 600)]


def test_plano_repetido_depois_de_aplicado_e_vazio():
    assert rules.plan([_item('confirmed', 500, applied=500)], 1000) == []
