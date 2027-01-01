"""Card 501: avisos em popup para admin e superadmin (incidente, console e jogo para aprovar, candidatura).

O painel consulta a cada 30 s só o que apareceu depois do cursor da consulta anterior. É uma única
ida ao banco (o parâmetro vem na mesma consulta) e, sem novidade, a resposta tem poucos bytes.
"""
from datetime import timedelta

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime

from ..core import timeutil
from ..core.db import one, tx
from ..core.deps import Principal, require_role
from ..core.permissions import is_allowed, menu_key
from ..services.streamer_applications import QUEUE_LINK, can_open_queue
from .common import jsonable

router = APIRouter(prefix='/admin', tags=['admin'])
ADMIN = require_role('admin')

LOOKBACK = timedelta(hours=24)    # quem ficou fora vê no máximo o último dia
OVERLAP = timedelta(minutes=2)    # linha gravada antes e confirmada depois do cursor; o painel ignora repetidas
LIMIT = 20

INCIDENT_KINDS = {'console_failure': 'Falha no console', 'stream_failure': 'Falha na transmissão',
                  'agent_offline': 'Agente desconectado', 'platform_delay': 'Atraso na plataforma', 'other': 'Ocorrência'}

# Cada fonte só entra na consulta se a pessoa tiver o menu correspondente liberado.
# Todas devolvem (kind, key, at, a, b, ref), nesta ordem (os nomes vêm do alias da união), e recebem %(since)s.
# ref = parâmetro que faz a tela de destino abrir o item.
SOURCES = {
    'sessoes': ["""
        select 'incident', i.id::text, i.created_at, i.kind, c.name, 'incidente=' || i.id::text
        from service_incidents i left join consoles c on c.id=i.console_id
        where i.created_at > %(since)s"""],
    # Só o que o proprietário ENVIOU: período novo em console aprovado fica parado até ele enviar o console
    # para análise; nesse envio sai o aviso do jogo (e o do console só quando não há jogo novo).
    'aprovacoes': ["""
        select 'console', c.id::text || ':' || extract(epoch from c.owner_submitted_at)::bigint,
               c.owner_submitted_at, c.name, null::text, 'console=' || c.id::text
        from consoles c
        where c.owner_review_status='submitted' and c.deleted_at is null and c.owner_submitted_at > %(since)s
          and not exists (select 1 from console_game_assignments a where a.console_id=c.id and a.status='pending_review')""", """
        select distinct 'game', c.id::text || ':' || g.id::text || ':' || extract(epoch from c.owner_submitted_at)::bigint,
               c.owner_submitted_at, g.title, c.name, 'aba=games&console=' || c.id::text
        from consoles c
        join console_game_assignments a on a.console_id=c.id and a.status='pending_review'
        join games g on g.id=a.game_id
        where c.owner_review_status='submitted' and c.deleted_at is null and g.deleted_at is null
          and c.owner_submitted_at > %(since)s""", """
        select 'game', r.id::text || ':' || extract(epoch from r.submitted_at)::bigint, r.submitted_at, g.title, c.name, 'jogo=' || r.game_id::text
        from owner_game_revisions r join games g on g.id=r.game_id join consoles c on c.id=r.console_id
        where r.status='pending' and r.submitted_at > %(since)s and c.deleted_at is null and g.deleted_at is null""", """
        select 'game', s.console_id::text || ':' || s.game_id::text || ':' || extract(epoch from s.detection_submitted_at)::bigint,
               s.detection_submitted_at, g.title, c.name, 'reconhecimento=' || s.console_id::text
        from game_launch_scripts s join consoles c on c.id=s.console_id join games g on g.id=s.game_id
        where s.detection_submitted_at > %(since)s and s.detection_approved_at is null and s.title_id is not null
          and c.owner_user_id is not null and c.deleted_at is null and g.deleted_at is null"""],
}

# Card 685: só candidatura confirmada e nova (duplicada automática fica de fora). Nada do candidato é lido.
# A permissão é a mesma da fila, por isso fica fora de SOURCES (não depende só de um menu).
STREAMER_SOURCE = """
        select 'streamer_application', s.id::text, s.email_confirmed_at, null::text, null::text, null::text
        from streamer_applications s
        where s.status='new' and not s.duplicate_auto and s.email_confirmed_at > %(since)s"""


def _alert(row: dict) -> dict:
    kind, a, b = row['kind'], row['a'], row['b']
    if kind == 'incident':
        title, link = 'Novo incidente', f'/admin/sessoes?{row["ref"]}#incidentes'
        text = INCIDENT_KINDS.get(a, 'Ocorrência') + (f' em {b}' if b else '')
    elif kind == 'console':
        title, link, text = 'Console para aprovar', f'/admin/aprovacoes?{row["ref"]}', a
    elif kind == 'streamer_application':
        # `aviso` deixa o endereço único: com a fila já aberta o clique ainda navega e a tela remonta.
        title, text = 'Nova candidatura de streamer', 'Aguardando análise.'
        link = f'{QUEUE_LINK}&aviso={row["key"]}'
    else:
        title, link, text = 'Jogo para aprovar', f'/admin/aprovacoes?{row["ref"]}', f'{a} em {b}'
    return {'id': f'{kind}:{row["key"]}', 'kind': kind, 'title': title, 'text': text, 'link': link, 'at': row['at']}


@router.get('/popup-alerts')
def popup_alerts(since: AwareDatetime | None = Query(None), p: Principal = Depends(ADMIN)):
    now = timeutil.now()
    parts = []
    # Sem cursor (primeiro acesso neste navegador) nada antigo é despejado na tela.
    if since is not None:
        since = max(min(since, now), now - LOOKBACK) - OVERLAP
        for section, queries in SOURCES.items():
            if p.has('superadmin') or is_allowed(p.permissions, menu_key(section)):
                parts.extend(queries)
        if can_open_queue(p.permissions, p.has('superadmin')):
            parts.append(STREAMER_SOURCE)
    items = (f"""(select coalesce(jsonb_agg(x order by x."at"), '[]'::jsonb)
                  from (select * from ({' union all '.join(parts)}) u(kind, "key", "at", a, b, ref)
                        order by "at" desc limit {LIMIT}) x)"""
             if parts else "'[]'::jsonb")
    with tx() as conn:
        row = one(conn, f"""select {items} items,
                            (select value from global_settings where key='admin_popup_sticky') sticky""",
                  {'since': since} if parts else None)
    return jsonable({'now': now, 'sticky': row['sticky'] is True, 'items': [_alert(r) for r in row['items']]})
