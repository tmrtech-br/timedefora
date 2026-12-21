"""Repasse ao proprietário: agenda e envia o valor para a chave Pix cadastrada no portal (destinos bancários legados já gravados continuam pagáveis pelo admin).

- Agendado `PAYOUT_DELAY` após o fim de uma sessão concluída sem problemas (apuração "eligible").
- Enviado por um provedor configurável (parâmetro `payout_provider`). Hoje só existe "manual": o repasse fica
  "aguardando pagamento manual" no admin, que mostra o destino completo; a equipe paga pelo banco e marca como pago
  (com comprovante). Um provedor com API de envio de Pix (Efí, Asaas, Inter, Stark Bank…) entra implementando
  `send(payout, destination)`, sem mudar o restante.
"""
from __future__ import annotations

import json
import logging
from datetime import timedelta

from ..config import settings
from ..core import security, timeutil
from ..core.db import audit_event, insert
from ..core.errors import conflict, not_found
from . import notifications
from .settings_store import get_settings

log = logging.getLogger('locaplay.payouts')
PAYOUT_DELAY = timedelta(hours=24)

# Proveniência comprovada e data de corte são obrigatórias em todos os caminhos.
REAL_SETTLEMENT = """exists (select 1 from payments pm
    where pm.reservation_id=st.reservation_id and not pm.is_duplicate
      and pm.provider='mercadopago' and pm.provider_environment='live'
      and pm.status in ('approved','refunded','charged_back')
      and pm.created_at >= coalesce((select (value #>> '{}')::timestamptz
          from global_settings where key='payments_real_since'), 'infinity'::timestamptz))"""
REAL_PAYABLE_SETTLEMENT = REAL_SETTLEMENT.replace("pm.status in ('approved','refunded','charged_back')", "pm.status='approved'")
# Cancelar um repasse já existente não significa classificar a venda como real:
# pode haver reversão para estado não pagável antes da atualização da apuração.
LIVE_ORIGIN_SETTLEMENT = REAL_SETTLEMENT.replace("      and pm.status in ('approved','refunded','charged_back')\n", '')
# Só excluímos de obrigações quando todas as origens são comprovadamente de teste.
# Ausência de pagamento ou ambiente desconhecido continua conservadora.
TEST_ONLY_SETTLEMENT = """(exists (select 1 from payments pt where pt.reservation_id=st.reservation_id)
    and not exists (select 1 from payments pt where pt.reservation_id=st.reservation_id
        and not (pt.provider='simulated' or
                 (pt.provider='mercadopago' and coalesce(pt.provider_environment='test', false)))))"""
# Cupom integral não tem pagamento no provedor: a plataforma custeia o repasse. Não é "pagamento real";
# só vira obrigação por liberação humana auditada (card 467), que já recusou teste e simulação.
COUPON_FUNDED_SETTLEMENT = """(exists (select 1 from owner_settlement_decisions dc where dc.settlement_id=st.id
    and dc.action='release' and dc.origin_classification='coupon')
    and not exists (select 1 from payments pc where pc.reservation_id=st.reservation_id))"""
FUNDED_SETTLEMENT = f'(({REAL_SETTLEMENT}) or {COUPON_FUNDED_SETTLEMENT})'
PAYABLE_SETTLEMENT = f'(({REAL_PAYABLE_SETTLEMENT}) or {COUPON_FUNDED_SETTLEMENT})'
CANCELLABLE_SETTLEMENT = f'(({LIVE_ORIGIN_SETTLEMENT}) or {COUPON_FUNDED_SETTLEMENT})'


class ManualProvider:
    """Sem API de envio: a equipe paga pelo banco e confirma no admin."""
    name = 'manual'

    def send(self, payout: dict, destination: dict) -> tuple[str, str | None]:
        return 'awaiting_manual', None


class SandboxProvider:
    """Ambiente de testes: simula o envio por Pix (como a API de transferência de um banco/credenciadora) e confirma na hora,
    com um identificador fim a fim fictício. Nenhum dinheiro é movimentado."""
    name = 'sandbox'

    def send(self, payout: dict, destination: dict) -> tuple[str, str | None]:
        if not destination:
            return 'waiting_destination', None
        return 'paid', 'E' + security.new_token(12).upper().replace('-', '').replace('_', '')[:31]


PROVIDERS = {'manual': ManualProvider(), 'sandbox': SandboxProvider()}


def provider(conn):
    name = str(get_settings(conn).get('payout_provider') or 'manual')
    if name == 'sandbox' and settings.is_production:
        # AUD-0004: o sandbox marca o repasse como pago sem movimentar dinheiro; nunca em produção.
        log.error('payout_provider=sandbox ignorado em produção; usando repasse manual.')
        name = 'manual'
    return PROVIDERS.get(name, PROVIDERS['manual'])


def destination(conn, owner_user_id) -> dict | None:
    d = conn.execute('select kind, masked, destination_enc from owner_payout_destinations where user_id=%s', (owner_user_id,)).fetchone()
    if not d:
        return None
    return {'kind': d['kind'], 'masked': d['masked'], 'data': json.loads(security.decrypt(d['destination_enc']))}


def has_pix_key(conn, owner_user_id) -> bool:
    """Os repasses são por Pix: conta bancária não basta para publicar. A trava de leitura impede trocar o
    destino enquanto a publicação é gravada."""
    return conn.execute("select 1 from owner_payout_destinations where user_id=%s and kind='pix' for share",
                        (owner_user_id,)).fetchone() is not None


def schedule_due(conn, n=None) -> int:
    """Cria o repasse das apurações liberadas cujo atraso já passou (uma vez por apuração)."""
    n = n or timeutil.now()
    rows = conn.execute(f'''
        select st.id, st.owner_user_id, st.owner_cents, s.ended_at from owner_settlements st
        join game_sessions s on s.id=st.session_id
        where st.status='eligible' and st.owner_cents > 0 and s.ended_at <= %s
          and {PAYABLE_SETTLEMENT}
          and not exists (select 1 from owner_payouts p where p.settlement_id=st.id)
        for update of st skip locked''', (n - PAYOUT_DELAY,)).fetchall()
    for st in rows:
        d = destination(conn, st['owner_user_id'])
        insert(conn, 'owner_payouts', {
            'settlement_id': st['id'], 'owner_user_id': st['owner_user_id'], 'amount_cents': st['owner_cents'],
            'destination_kind': d['kind'] if d else None, 'destination_masked': d['masked'] if d else None,
            'status': 'scheduled' if d else 'waiting_destination', 'scheduled_for': n, 'provider': provider(conn).name})
    return len(rows)


def cancel_stale(conn, n=None, *, settlement_id=None) -> int:
    """AUD-0003: mantém o repasse ainda não pago igual à apuração atual.
    - apuração não elegível (estorno, incidente, retida): cancela o repasse;
    - apuração elegível com outro valor: ajusta o valor do repasse;
    - repasse cancelado cuja apuração voltou a ser elegível: reativa com o valor atual."""
    n = n or timeutil.now()
    changed = 0
    cancelled = conn.execute(f"""
        update owner_payouts p set status='cancelled', updated_at=%s,
               last_error='Apuração alterada depois do agendamento; repasse cancelado.'
        from owner_settlements st
        where st.id=p.settlement_id and (%s::uuid is null or st.id=%s)
          and p.status in ('scheduled','waiting_destination','awaiting_manual','failed')
          and (st.status<>'eligible' or st.owner_cents<=0) and {CANCELLABLE_SETTLEMENT}
        returning p.id, p.amount_cents, p.settlement_id""", (n, settlement_id, settlement_id)).fetchall()
    for r in cancelled:
        audit_event(conn, 'owner.payout_cancelled', 'owner_payouts', r['id'],
                    details={'amount_cents': r['amount_cents'], 'settlement_id': str(r['settlement_id'])})
    adjusted = conn.execute(f"""
        update owner_payouts p set amount_cents=st.owner_cents, updated_at=%s,
               status=case when p.status='cancelled' then
                      (case when exists (select 1 from owner_payout_destinations d where d.user_id=p.owner_user_id)
                            then 'scheduled' else 'waiting_destination' end)
                      else p.status end,
               scheduled_for=case when p.status='cancelled' then %s else p.scheduled_for end,
               last_error=null
        from owner_settlements st
        where st.id=p.settlement_id and (%s::uuid is null or st.id=%s)
          and st.status='eligible' and st.owner_cents>0
          and p.status in ('scheduled','waiting_destination','awaiting_manual','failed','cancelled')
          and (p.amount_cents<>st.owner_cents or p.status='cancelled') and {FUNDED_SETTLEMENT}
        returning p.id, p.amount_cents, p.status""", (n, n, settlement_id, settlement_id)).fetchall()
    for r in adjusted:
        audit_event(conn, 'owner.payout_adjusted', 'owner_payouts', r['id'],
                    details={'amount_cents': r['amount_cents'], 'status': r['status']})
    return len(cancelled) + len(adjusted)


def dispatch(conn, n=None) -> int:
    """Envia os repasses agendados pelo provedor configurado (ou deixa para pagamento manual).

    RESTRIÇÃO: `prov.send()` é chamada de rede em loop dentro da transação do chamador. O chamador deve abrir
    `tx(idle_timeout_ms=0)` (worker.py): um timeout de ociosidade derrubaria a sessão depois de um envio já
    feito, desfazendo o registro e permitindo reenvio (pagamento duplicado)."""
    n = n or timeutil.now()
    cancel_stale(conn, n)
    # Proprietário cadastrou o destino depois: o repasse volta para a fila de envio.
    conn.execute(f'''update owner_payouts p set status='scheduled', destination_kind=d.kind, destination_masked=d.masked, updated_at=%s
                    from owner_payout_destinations d, owner_settlements st where d.user_id=p.owner_user_id
                    and st.id=p.settlement_id and p.status='waiting_destination' and {FUNDED_SETTLEMENT}''', (n,))
    rows = conn.execute(f"""select p.* from owner_payouts p
        join owner_settlements st on st.id=p.settlement_id
        join game_sessions s on s.id=st.session_id
        where p.status='scheduled' and p.scheduled_for <= %s and s.ended_at <= %s and {PAYABLE_SETTLEMENT}
        for update of p skip locked""", (n, n - PAYOUT_DELAY)).fetchall()
    prov = provider(conn)
    for p in rows:
        # Uma conciliação iniciada antes do commit do estorno pode ter lido
        # a apuração antiga. Revalida sob os dois locks antes de chamar o banco.
        st = conn.execute('select status, owner_cents from owner_settlements where id=%s for update',
                          (p['settlement_id'],)).fetchone()
        if not st or st['status'] != 'eligible' or st['owner_cents'] != p['amount_cents']:
            cancel_stale(conn, n, settlement_id=p['settlement_id'])
            continue
        d = destination(conn, p['owner_user_id'])
        try:
            status, ref = prov.send(p, d)
        except Exception as e:  # provedor fora do ar: tenta de novo no próximo ciclo
            conn.execute('''update owner_payouts set attempts=attempts+1, last_error=%s, status=case when attempts >= 5 then 'failed' else status end,
                            updated_at=%s where id=%s''', (str(e)[:300], n, p['id']))
            continue
        conn.execute('update owner_payouts set status=%s, provider=%s, provider_ref=%s, attempts=attempts+1, updated_at=%s where id=%s',
                     (status, prov.name, ref, n, p['id']))
        if status == 'paid':
            _settle(conn, p, n, None)
    return len(rows)


def _settle(conn, p: dict, n, by_user) -> None:
    conn.execute("update owner_payouts set status='paid', paid_at=%s, paid_by=%s, updated_at=%s where id=%s", (n, by_user, n, p['id']))
    conn.execute("update owner_settlements set status='paid', updated_at=%s where id=%s", (n, p['settlement_id']))
    sale = conn.execute('''select g.title, c.name console, r.code, r.starts_at, r.ends_at, r.minutes, r.total_cents, st.owner_share_bps
                           from owner_settlements st join reservations r on r.id=st.reservation_id
                           join games g on g.id=r.game_id left join consoles c on c.id=r.console_id where st.id=%s''',
                        (p['settlement_id'],)).fetchone()
    variables = {'valor': timeutil.money(p['amount_cents']), 'destino': p['destination_masked'] or 'sua conta',
                 'jogo': sale['title'] if sale else ''}
    if sale and get_settings(conn).get('owner_sale_email_enabled', True):
        # E-mail completo da venda concluída (valor, sessão e confirmação do envio); o aviso curto fica só no site.
        notifications.notify(conn, str(p['owner_user_id']), 'owner_sale_completed', {
            **variables, 'codigo': sale['code'], 'console': sale['console'] or '—',
            'inicio': timeutil.fmt(sale['starts_at']), 'fim': timeutil.fmt(sale['ends_at']), 'duracao': f"{sale['minutes']} min",
            'valor_venda': timeutil.money(sale['total_cents']), 'percentual': f"{sale['owner_share_bps'] / 100:g}%".replace('.', ','),
            'enviado_em': timeutil.fmt(n)}, dedupe=f"owner_sale_completed:{p['id']}", link='/proprietario#recebimento', in_app=False)
        notifications.notify(conn, str(p['owner_user_id']), 'owner_payout_paid', variables,
                             dedupe=f"owner_payout_paid:{p['id']}", link='/proprietario#recebimento', email=False)
    else:
        notifications.notify(conn, str(p['owner_user_id']), 'owner_payout_paid', variables,
                             dedupe=f"owner_payout_paid:{p['id']}", link='/proprietario#recebimento')


def mark_paid(conn, payout_id, by_user, proof_url: str | None, notes: str) -> dict:
    p = conn.execute('select * from owner_payouts where id=%s for update', (payout_id,)).fetchone()
    if not p:
        raise not_found('Repasse não encontrado.')
    if p['status'] == 'paid':
        raise conflict('already_paid', 'Este repasse já foi pago.')
    if p['status'] == 'waiting_destination':
        raise conflict('no_destination', 'O proprietário ainda não cadastrou uma chave Pix.')
    if p['status'] == 'cancelled':
        raise conflict('payout_cancelled', 'Este repasse foi cancelado porque a apuração mudou.')
    ready = conn.execute(f'''select 1 from owner_settlements st join game_sessions s on s.id=st.session_id
                            where st.id=%s and s.ended_at <= %s and {PAYABLE_SETTLEMENT}''', (p['settlement_id'], timeutil.now() - PAYOUT_DELAY)).fetchone()
    if not ready:
        raise conflict('payout_unavailable', 'Repasse indisponível: confira a origem do pagamento e o prazo de 24 horas.')
    st = conn.execute('select status, owner_cents from owner_settlements where id=%s for update', (p['settlement_id'],)).fetchone()
    if not st or st['status'] != 'eligible' or st['owner_cents'] != p['amount_cents']:
        # Não paga um valor desatualizado; o próximo ciclo do worker cancela o repasse e gera o novo, se couber.
        raise conflict('settlement_changed', 'A apuração mudou depois do agendamento (estorno, incidente ou valor). Atualize a lista.')
    n = timeutil.now()
    conn.execute('update owner_payouts set proof_url=%s, notes=%s where id=%s', (proof_url, notes, p['id']))
    _settle(conn, p, n, by_user)
    audit_event(conn, 'owner.payout_paid', 'owner_payouts', p['id'], reason=notes,
                details={'amount_cents': p['amount_cents'], 'proof_url': proof_url})
    return {**p, 'status': 'paid'}
