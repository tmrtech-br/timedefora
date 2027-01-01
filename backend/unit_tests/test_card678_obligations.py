"""Regras puras de liberação do crédito de uma obrigação de estorno."""
import pytest

from app.services.refund_obligations import may_release


def test_falha_sem_cobertura_permanece_bloqueada():
    assert not may_release(100, [{'status': 'failed', 'amount_cents': 100}], False, False)


def test_confirmacoes_parciais_distintas_cobrem_valor_devido():
    attempts = [{'status': 'completed', 'amount_cents': 40, 'provider_refund_id': 'a'},
                {'status': 'completed', 'amount_cents': 60, 'provider_refund_id': 'b'},
                {'status': 'failed', 'amount_cents': 100}]
    assert may_release(100, attempts, False, False)


@pytest.mark.parametrize('status', ['requested', 'processing', 'uncertain'])
def test_pendencia_ou_incerteza_prevalece_sobre_confirmacao_e_resolucao_manual(status):
    attempts = [{'status': 'completed', 'amount_cents': 100, 'provider_refund_id': 'a'},
                {'status': status, 'amount_cents': 1}]
    assert not may_release(100, attempts, True, False)


def test_confirmacao_duplicada_ou_sem_identificador_nao_soma():
    attempts = [{'status': 'completed', 'amount_cents': 60, 'provider_refund_id': 'a'},
                {'status': 'completed', 'amount_cents': 60, 'provider_refund_id': 'a'},
                {'status': 'completed', 'amount_cents': 50, 'provider_refund_id': None}]
    assert not may_release(100, attempts, False, False)


def test_reversao_ativa_prevalece_sobre_resolucao_manual():
    assert not may_release(100, [{'status': 'failed', 'amount_cents': 100}], True, True)


def test_estado_desconhecido_e_valor_devido_invalido_bloqueiam():
    assert not may_release(100, [{'status': 'misterio', 'amount_cents': 100}], True, False)
    assert not may_release(0, [], True, False)


def test_prova_duplicada_com_valores_divergentes_bloqueia():
    attempts = [{'status': 'completed', 'amount_cents': 100, 'provider_refund_id': 'a'},
                {'status': 'completed', 'amount_cents': 101, 'provider_refund_id': 'a'}]
    assert not may_release(100, attempts, True, False)


def test_estado_de_reversao_ou_resolucao_nao_confirmado_bloqueia():
    attempts = [{'status': 'failed', 'amount_cents': 100}]
    assert not may_release(100, attempts, 'sim', False)
    assert not may_release(100, attempts, True, None)
