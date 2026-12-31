"""Card 656: a comissão retida não expira; os textos dos termos não prometem perda, correção nem juros."""
from pathlib import Path
import re

import pytest

from app.services import legal, payout_deadline, streamer_retention

TERMS = Path(__file__).resolve().parents[2] / 'docs' / 'termos'
STREAMER = (TERMS / 'streamer-1.6.md').read_text(encoding='utf-8')
OWNER = (TERMS / 'proprietario-2.5-clausula-repasse.md').read_text(encoding='utf-8')
SETTINGS = {'payout_delay_days': 7, 'streamer_retained_expiry_days': 90}


def test_nao_ha_job_de_expiracao():
    for name in ('run', 'run_due', '_expire', 'at_risk'):
        assert not hasattr(streamer_retention, name), name


@pytest.mark.parametrize('text', [STREAMER, OWNER, legal.STREAMER_RETENTION_RULE])
def test_texto_sem_perda_correcao_ou_juros_prometidos(text):
    assert 'IPCA' not in text and 'juros legais' not in text
    assert 'deixa de ser devido' not in text and '90 dias' not in text


def test_regra_nao_depende_do_parametro_antigo():
    rule = legal.variables_from_settings(SETTINGS)['{retencao_streamer}']
    assert rule == legal.STREAMER_RETENTION_RULE and '12 meses' in rule and 'prescrição' in rule


@pytest.mark.parametrize('kind,version,body,field', [
    ('streamer_terms', '1.6', STREAMER, False), ('owner_terms', '2.5', OWNER, True)])
def test_texto_registra_o_prazo_de_repasse_da_venda(monkeypatch, kind, version, body, field):
    monkeypatch.setattr(payout_deadline, 'get_settings', lambda conn: SETTINGS)
    frozen = payout_deadline.freeze_policy_body(None, kind, version, body)
    clause = payout_deadline.OWNER_PAYOUT_CLAUSE if field else payout_deadline.STREAMER_PAYOUT_CLAUSE
    assert clause in frozen and payout_deadline._accepted_days(frozen, owner=field) == 7


def test_termo_do_streamer_mantem_maioridade_e_pode_ser_publicado():
    assert streamer_retention.ADULT_CLAUSE in STREAMER
    assert legal.unresolved_markers(STREAMER) == [] and legal.unresolved_markers(OWNER) == []
    assert '{empresa}{empresa_documento}{empresa_endereco}' in STREAMER and '{encarregado_lgpd}' in STREAMER


@pytest.mark.parametrize('owner_bps,owner,platform', [(3000, '30%', '70%'), (4550, '45,50%', '54,50%')])
def test_clausula_do_proprietario_segue_o_parametro_da_divisao(owner_bps, owner, platform):
    assert not re.search(r'\d+\s*%', OWNER)          # nenhum percentual fixo no texto
    text = legal.render_from_settings({**SETTINGS, 'owner_share_bps': owner_bps}, OWNER)
    assert f'O proprietário recebe {owner} do preço' in text
    assert f'A comissão da Plataforma é de {platform} sobre' in text and '{parcela' not in text
