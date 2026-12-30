from datetime import timedelta
from unittest.mock import patch

import pytest

from app.services import payout_deadline, legal


@pytest.mark.parametrize("days", [1, 7, 30])
def test_prazo_compartilhado_e_texto(days):
    with patch.object(payout_deadline, "get_settings", return_value={"payout_delay_days": days}):
        assert payout_deadline.delay(None) == timedelta(days=days)
    assert f"{days} dias depois da aprovação" in legal.streamer_payout_rule({"payout_delay_days": days})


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
        if sql.lstrip().startswith('select count'):
            return {'n': state['ready']}
        assert 'card598_rollout_notified' in sql
        if state['marked']:
            return None
        state['marked'] = True
        return {'key': 'card598_rollout_notified'}
    monkeypatch.setattr(db, 'one', one)
    monkeypatch.setattr(db, 'all_', lambda *args: [{'user_id': 'owner'}, {'user_id': 'streamer'}])
    monkeypatch.setattr(notifications, 'notify', lambda conn, uid, event, data, **kwargs: sent.append((uid, event, data)))
    payout_deadline.notify_terms_rollout(None)
    assert sent == [] and not state['marked']
    state['ready'] = 2
    payout_deadline.notify_terms_rollout(None)
    payout_deadline.notify_terms_rollout(None)
    assert [item[0] for item in sent] == ['owner', 'streamer']
    assert all('7 dias' in item[2]['aviso'] and 'repasses pendentes' in item[2]['aviso'].lower() for item in sent)
