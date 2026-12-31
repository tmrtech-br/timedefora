from app.services import owner_settlements


def test_reserva_e_travada_antes_da_trava_de_venda_do_streamer(monkeypatch):
    order = []
    class Conn:
        def execute(self, query, params):
            if 'from reservations' in query and 'for update' in query.lower():
                order.append('reserva')
            return None
    monkeypatch.setattr(owner_settlements.streamer_commissions, 'refresh', lambda *a, **k: order.append('venda'))
    monkeypatch.setattr(owner_settlements, 'one', lambda *a, **k: None)
    owner_settlements.refresh(Conn(), 'reserva')
    assert order == ['reserva', 'venda']
