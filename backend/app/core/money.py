"""Card 503 (A2): retira valores monetários de respostas para quem não abre o Financeiro (ver `money_visible`)."""
import re

MONEY_SETTINGS = frozenset({'booking_rate_cents_per_minute', 'owner_share_bps'})

# Chaves que carregam valor, taxa/comissão ou levam a uma página que mostra o valor.
_MONEY_KEY = re.compile(r'_cents|_bps$|amount|price|^discount_value$|^valor|^fee|_fee|^rate_unit$|^checkout_url$|^proof_url$')
_MONEY_TEXT = re.compile(r'R\$\s*-?\d+(?:\.\d{3})*(?:,\d{1,2})?')
_SUPPORT_NUMBER = r'-?\d+(?:[.,]\d+)*'
_SUPPORT_MONEY_TEXT = re.compile(
    rf'(?P<explicit>(?i:r\s*\$|rs\s*\$|us\s*\$|brl|\$)\s*:?\s*{_SUPPORT_NUMBER}(?:(?i:reais|real|mil|k)\b)?'
    rf'|(?<![^\W\d_])(?i:rs)\s*:?\s*(?:\d{{1,3}}(?:\.\d{{3}})+(?:,\d{{1,2}})?|\d{{1,3}}(?:,\d{{3}})+(?:\.\d{{1,2}})?|\d{{1,3}}(?:[.,]\d{{1,2}})?)(?!\d|[.,]\d|-\d)(?!\s+(?i:vezes|vez)\b)'
    rf'|(?<![^\W_]){_SUPPORT_NUMBER}\s*(?:(?i:mil\s+reais|reais|real)\b|(?i:r\s*\$)(?!\s*:?\s*-?\d)))'
    r'|(?<![\w.,])(?P<decimal>\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2}|\d{2,}\.\d{2})(?!\w|[.,]\d)')
_SUPPORT_TECH_PREFIX = re.compile(r'(?i)\b(?:fps|ping|versão|versao|firmware|ios|build|bitrate|dia|às|as)\s*:?\s*$')
_SUPPORT_TECH_SUFFIX = re.compile(r'(?i)^\s*(?:%|ms\b|gb\b|mbps\b|mb\b|fps\b|ghz\b|hz\b)')
_SUPPORT_IDENTIFIER = re.compile(r'(?i:\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b)|(?i:\brs\d{4,}\b)')
_SUPPORT_MONEY_PREFIX = re.compile(r'(?i)\b(?:valor|cobrou|paguei|pagou|preço|preco|total)\s*(?::\s*|é\s*)?$')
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
        return {k: (v if str(k).lower() in ('username', 'email', 'author') else scrub_support_money(v)) for k, v in value.items()
                if not _MONEY_KEY.search(str(k)) and not _SUPPORT_MONEY_KEY.search(str(k))}
    if isinstance(value, list):
        return [scrub_support_money(v) for v in value]
    if isinstance(value, str):
        protected = [m.span() for m in _SUPPORT_IDENTIFIER.finditer(value)]
        def redact(match):
            start, end = match.span()
            if any(start < stop and end > begin for begin, stop in protected):
                return match.group()
            if match.group('decimal') and (_SUPPORT_TECH_PREFIX.search(value[:start]) or _SUPPORT_TECH_SUFFIX.match(value[end:])):
                return match.group()
            # Sem contexto monetário, preservar frações como 3,14 pode deixar valores como 5,27 visíveis.
            if (match.group('decimal') and re.fullmatch(r'\d,\d[1-9]', match.group())
                    and not _SUPPORT_MONEY_PREFIX.search(value[:start])):
                return match.group()
            return '•••'
        return _SUPPORT_MONEY_TEXT.sub(redact, value)
    return value


# Colunas de auditoria cujo conteúdo é livre (resposta do provedor, razão do simulador): saem inteiras.
_AUDIT_BLOBS = {'payment_simulations': ('events',), 'webhook_events': ('payload',)}


def scrub_audit_row(row: dict) -> dict:
    table = row.get('table_name')
    scrub = scrub_support_money if table == 'support_tickets' else scrub_money
    drop = set(_AUDIT_BLOBS.get(table, ()))
    if table == 'global_settings' and row.get('record_id') in MONEY_SETTINGS:
        drop.add('value')
    if row.get('action') == 'payment.amount_mismatch':
        drop.update(('expected', 'got'))
    out = dict(row)
    for column in ('old_data', 'new_data', 'details'):
        if isinstance(out.get(column), dict):
            out[column] = scrub({k: v for k, v in out[column].items() if k not in drop})
    if out.get('reason'):
        out['reason'] = scrub(out['reason'])
    return out
