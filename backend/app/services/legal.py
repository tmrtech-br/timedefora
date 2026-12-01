"""Documentos legais: troca os marcadores do texto pelos Parâmetros atuais (empresa, percentuais e prazos)."""
from .owner_payouts import PAYOUT_DELAY
from .settings_store import get_settings


def _pct(bps: int) -> str:
    value = bps / 100
    return (f'{value:.0f}' if value == int(value) else f'{value:.2f}'.replace('.', ',')) + '%'


def variables(conn) -> dict[str, str]:
    st = get_settings(conn)
    share = int(st.get('owner_share_bps') or 0)
    doc = str(st.get('company_document') or '').strip()
    address = str(st.get('company_address') or '').strip()
    minutes = int(PAYOUT_DELAY.total_seconds() // 60)
    return {
        '{empresa}': str(st.get('company_legal_name') or 'timedefora').strip(),
        '{empresa_documento}': f', inscrita no CNPJ/CPF {doc}' if doc else '',
        '{empresa_endereco}': f', com sede em {address}' if address else '',
        '{email_suporte}': str(st.get('support_email') or '').strip() or 'o Suporte do site (timedefora.com.br/suporte)',
        '{parcela_proprietario}': _pct(share),
        '{parcela_plataforma}': _pct(10000 - share),
        '{prazo_repasse}': f'{minutes} minutos',
        '{antecedencia_reembolso}': str(st.get('cancel_full_refund_min_minutes_before')),
        '{tempo_pagamento}': str(st.get('hold_minutes')),
        '{min_download_mbps}': f"{int(st.get('min_download_mbps') or 50)} Mbps",
    }


def render(conn, text: str) -> str:
    for key, value in variables(conn).items():
        text = text.replace(key, value)
    return text.strip()


def sections(body: str) -> list[str]:
    """Títulos das cláusulas ("## ...") — no termo do proprietário, cada uma exige aceite."""
    return [line[3:].strip() for line in body.splitlines() if line.startswith('## ')]
