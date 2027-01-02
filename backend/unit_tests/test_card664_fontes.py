"""Card 664: regras de negócio não leem a auditoria, que tem prazo de descarte."""
import inspect

import pytest

from app.routers import psn_accounts
from app.services import refund_policy, streamers, stripe_statement


@pytest.mark.parametrize('source,proof', [
    (psn_accounts.disabled_by_team_sql, 'psn_account_disable_proofs'),
    (refund_policy.load, 'reservation_purchase_facts'),
    (streamers._changes_holder, 'streamer_release_proofs'),
    (stripe_statement.account_details, 'activated_at from stripe_accounts'),
], ids=['psn', 'devolucao', 'cadastro', 'stripe'])
def test_regra_le_a_prova_propria(source, proof):
    text = inspect.getsource(source)
    assert proof in text
    assert 'audit_logs' not in text
