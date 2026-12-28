"""Card 503 (A2): retira valores monetários de respostas para quem não abre o Financeiro (ver `money_visible`)."""
import re

MONEY_SETTINGS = frozenset({'booking_rate_cents_per_minute', 'owner_share_bps'})

# Chaves que carregam valor, taxa/comissão ou levam a uma página que mostra o valor.
_MONEY_KEY = re.compile(r'_cents|_bps$|amount|price|^discount_value$|^valor|^fee|_fee|^rate_unit$|^checkout_url$|^proof_url$')
_MONEY_TEXT = re.compile(r'R\$\s*-?\d+(?:\.\d{3})*(?:,\d{1,2})?')
_SUPPORT_MONEY_TEXT = re.compile(
    r'(?<!\w)(?:r\s*[$s]\s*-?\d+(?:\.\d{3})*(?:,\d{1,2})?'
    r'|-?\d+(?:\.\d{3})*(?:,\d{1,2})?\s+reais\b'
    r'|-?\d+(?:\.\d{3})*,\d{2})(?!\w)', re.IGNORECASE)
_SUPPORT_MONEY_KEY = re.compile(
    r'payment|pagamento|payout|repasse|financial|financeir|total|refund|reembolso|saldo|value|valor', re.IGNORECASE)


def scrub_money(value):
    """Cópia sem as chaves de dinheiro e com os valores escritos em texto ("R$ 10,00") mascarados."""
    if isinstance(value, dict):
        setting = value.get('key') in MONEY_SETTINGS  # linha de global_settings: {key, value}
        return {k: scrub_money(v) for k, v in value.items()
                if not _MONEY_KEY.search(str(k)) and not (setting and k == 'value')}
    if isinstance(value, list):
        return [scrub_money(v) for v in value]
    if isinstance(value, str):
        return _MONEY_TEXT.sub('R$ •••', value)
    return value


def scrub_support_money(value):
    """Redação conservadora de dados financeiros em chamados; texto livre é melhor esforço."""
    if isinstance(value, dict):
        return {k: scrub_support_money(v) for k, v in value.items()
                if not _MONEY_KEY.search(str(k)) and not _SUPPORT_MONEY_KEY.search(str(k))}
    if isinstance(value, list):
        return [scrub_support_money(v) for v in value]
    if isinstance(value, str):
        return _SUPPORT_MONEY_TEXT.sub('•••', value)
    return value


# Colunas de auditoria cujo conteúdo é livre (resposta do provedor, razão do simulador): saem inteiras.
_AUDIT_BLOBS = {'payment_simulations': ('events',), 'webhook_events': ('payload',)}


def scrub_audit_row(row: dict) -> dict:
    table = row.get('table_name')
    drop = set(_AUDIT_BLOBS.get(table, ()))
    if table == 'global_settings' and row.get('record_id') in MONEY_SETTINGS:
        drop.add('value')
    if row.get('action') == 'payment.amount_mismatch':
        drop.update(('expected', 'got'))
    out = dict(row)
    for column in ('old_data', 'new_data', 'details'):
        if isinstance(out.get(column), dict):
            out[column] = scrub_money({k: v for k, v in out[column].items() if k not in drop})
    if out.get('reason'):
        out['reason'] = scrub_money(out['reason'])
    return out
