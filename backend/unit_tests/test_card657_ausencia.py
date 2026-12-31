from app.services import owner_settlements, streamer_commissions


def test_ausencia_paga_proprietario_e_metade_streamer_com_cupom():
    reserva = {'price_cents': 20000, 'total_cents': 18000, 'coupon_id': 'cupom', 'owner_share_bps': 3000}
    sessao = {'end_reason': 'no_show', 'reservation_id': 'venda', 'absence_policy_657': True}
    assert owner_settlements._compute_outcome(reserva, sessao, [], False, True, 0, set())[1:3] == (6000, 'eligible')
    fatos = {'refunded': 0, 'incidents': [], 'statuses': {'approved'}, 'replacement': None, 'pending_cancel': False}
    assert streamer_commissions._outcome(reserva, sessao, fatos, 1000, set(), False) == (1000, 'eligible', None)


def test_ausencia_preserva_revisoes_e_proporcao_de_estorno():
    reserva = {'price_cents': 20000, 'total_cents': 18000, 'coupon_id': 'cupom', 'owner_share_bps': 3000}
    sessao = {'end_reason': 'no_show', 'reservation_id': 'venda', 'absence_policy_657': True}
    fatos = {'refunded': 9000, 'incidents': [], 'statuses': {'approved'}, 'replacement': None, 'pending_cancel': False}
    assert owner_settlements._compute_outcome(reserva, sessao, [], False, True, 9000, set())[1:3] == (3000, 'eligible')
    assert streamer_commissions._outcome(reserva, sessao, fatos, 1000, set(), False) == (500, 'eligible', None)
    fatos['pending_cancel'] = True
    assert owner_settlements._compute_outcome(reserva, sessao, [], True, True, 9000, set())[2] == 'held'
    assert streamer_commissions._outcome(reserva, sessao, fatos, 1000, set(), False)[1:] == ('held', 'pending_cancellation')
    fatos['pending_cancel'] = False
    fatos['statuses'] = {'charged_back'}
    assert streamer_commissions._outcome(reserva, sessao, fatos, 1000, set(), False)[1:] == ('held', 'chargeback')
    fatos['statuses'] = {'approved'}
    fatos['refunded'] = 18000
    assert streamer_commissions._outcome(reserva, sessao, fatos, 1000, set(), False) == (0, 'cancelled', None)
    assert owner_settlements._compute_outcome(reserva, sessao, [], False, True, 18000, set())[1:3] == (0, 'cancelled')


def test_ausencia_arredonda_para_plataforma_e_aguarda_reposicao():
    reserva = {'price_cents': 100, 'total_cents': 100}
    sessao = {'end_reason': 'no_show', 'reservation_id': 'venda', 'absence_policy_657': True}
    fatos = {'refunded': 0, 'incidents': [], 'statuses': {'approved'}, 'replacement': None, 'pending_cancel': False}
    assert streamer_commissions._outcome(reserva, sessao, fatos, 100, set(), False) == (0, 'cancelled', None)
    fatos['replacement'] = 'awaiting'
    assert streamer_commissions._outcome(reserva, sessao, fatos, 100, set(), False) == (1, 'held', 'awaiting_replacement')


def test_ausencia_anterior_conserva_regras_e_nova_sem_cupom_paga_dono():
    reserva = {'price_cents': 10000, 'total_cents': 10000, 'coupon_id': None, 'owner_share_bps': 3000}
    sessao = {'end_reason': 'no_show', 'reservation_id': 'venda', 'absence_policy_657': False}
    fatos = {'refunded': 0, 'incidents': [], 'statuses': {'approved'}, 'replacement': None, 'pending_cancel': False}
    assert owner_settlements._compute_outcome(reserva, sessao, [], False, True, 0, set())[1:3] == (3000, 'held')
    assert streamer_commissions._outcome(reserva, sessao, fatos, 1000, set(), False) == (0, 'cancelled', None)
    sessao['absence_policy_657'] = True
    assert owner_settlements._compute_outcome(reserva, sessao, [], False, True, 0, set())[1:3] == (3000, 'eligible')


def test_metade_da_comissao_sem_arredondamento_duplo():
    reserva = {'price_cents': 250, 'total_cents': 250}
    sessao = {'end_reason': 'no_show', 'reservation_id': 'venda', 'absence_policy_657': True}
    fatos = {'refunded': 0, 'incidents': [], 'statuses': {'approved'}, 'replacement': None, 'pending_cancel': False}
    assert streamer_commissions._outcome(reserva, sessao, fatos, 100, set(), False) == (1, 'eligible', None)


def test_ausencia_aplica_metade_ao_teto_do_incidente_sem_arredondamento_duplo():
    reserva = {'price_cents': 10000, 'total_cents': 10000}
    sessao = {'end_reason': 'no_show', 'reservation_id': 'venda', 'absence_policy_657': True}
    incidente = {'reservation_id': 'venda', 'resolved_at': True, 'owner_fault': 'console',
                 'owner_approved_cents': 1, 'owner_share_bps': 3000}
    fatos = {'refunded': 0, 'incidents': [incidente], 'statuses': {'approved'}, 'replacement': None, 'pending_cancel': False}
    assert streamer_commissions._outcome(reserva, sessao, fatos, 1000, set(), False) == (0, 'cancelled', None)
