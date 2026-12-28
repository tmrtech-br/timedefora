"""Card 569: tela "Agora" do painel, só leitura.

Nada daqui grava. O texto livre gravado no banco (mensagem do agente, descrição do incidente) nunca sai: a falha é
classificada no servidor e a tela recebe só textos fixos, códigos e horários. Não há campo de dinheiro.
"""
from datetime import timedelta

from ..core import timeutil
from . import preparation

FAILURE_WINDOW = timedelta(hours=24)
PREP_LEAD = timedelta(minutes=30)
_AGENT_UP = ('online', 'degraded')
_SUPPORT = 'Se não resolver, chame o suporte técnico com o código do console, o código da falha e o horário.'

# código -> (o que aconteceu, etapa que falhou, motivo, passo a passo)
FAILURES = {
    'limpeza_pendente': (
        'O console não pôde ser preparado porque a operação anterior não foi encerrada com confirmação.',
        'Antes de abrir o jogo: encerramento da operação anterior',
        'O computador do agente ainda não confirmou que limpou o console.',
        ('Veja em "Agentes e dispositivos" se o computador do agente deste console está online.',
         'Se estiver offline, ligue o computador, confira a internet e abra o programa do agente.',
         'Aguarde cerca de 2 minutos e veja nesta tela se o recibo de limpeza passou a "confirmada".',
         'Em "Reservas", remarque ou cancele a reserva afetada, se o horário já passou.',
         'Se o recibo continuar sem confirmação, chame o suporte técnico. Leve o código da reserva, o código do '
         'console e o número da tentativa: só o suporte pode liberar a limpeza manualmente.')),
    'perfil': (
        'Não foi possível confirmar o perfil do console.', 'Conferência do perfil do console',
        'O usuário aberto no console não pôde ser confirmado.',
        ('Veja se o console está ligado e no usuário cadastrado, sem pedir senha na tela.',
         'Em "Consoles e conexão", rode os testes do console.',
         'Em "Reservas", remarque ou cancele a reserva afetada.', _SUPPORT)),
    'tela_inicial': (
        'A tela inicial do console não foi reconhecida.', 'Reconhecimento da tela inicial',
        'O console estava em uma tela diferente da tela inicial de Jogos.',
        ('Olhe a tela do console: feche avisos, atualizações ou pedidos de senha.',
         'Deixe o console na tela inicial, na aba Jogos.',
         'Em "Consoles e conexão", rode os testes do console.',
         'Em "Reservas", remarque ou cancele a reserva afetada.', _SUPPORT)),
    'psn_nao_encontrou': (
        'A PSN não encontrou o console.', 'Conexão pela PSN', 'O console não apareceu para a conexão remota.',
        ('Confira se o console está ligado ou em modo de repouso e conectado à internet.',
         'No console, confira se o Uso Remoto (Remote Play) está ativado e a conta PSN está conectada.',
         'Em "Consoles e conexão", rode os testes do console.', _SUPPORT)),
    'console_ocupado': (
        'O console estava ocupado ou a conexão falhou.', 'Conexão com o console',
        'Outra pessoa ou aplicativo estava usando o console, ou a rede falhou.',
        ('Confira se ninguém está usando o console no local.',
         'Feche o Uso Remoto em outros aparelhos ligados à mesma conta.',
         'Confira a internet do console e do computador do agente.', _SUPPORT)),
    'abertura_suspensa': (
        'Não foi possível confirmar se o jogo abriu; as tentativas automáticas estão pausadas por segurança.',
        'Abertura do jogo no PS5', 'A tela do PS5 precisa ser conferida antes de tentar de novo.',
        ('Olhe a tela do PS5 e feche o que estiver aberto, voltando à tela inicial.',
         'Espere o horário de fim da pausa antes de tentar outra vez.',
         'Se for preciso liberar antes, um superadministrador usa "Liberar suspensão" em "Consoles e conexão".',
         _SUPPORT)),
    'prazo_esgotado': (
        'O prazo para preparar o console terminou.', 'Preparo do console (prazo)',
        'O console não ficou pronto a tempo.',
        ('Confira se o console está ligado, com internet e na tela inicial.',
         'Veja em "Agentes e dispositivos" se o computador do agente está online.',
         'Em "Reservas", remarque ou cancele a reserva afetada.', _SUPPORT)),
    'agente_offline': (
        'O computador do agente parou de responder.', 'Comunicação com o computador do agente',
        'O sistema não recebe sinal do computador que controla o console.',
        ('Ligue o computador do agente, se estiver desligado.', 'Confira o cabo de rede ou o Wi-Fi dele.',
         'Abra o programa do agente e aguarde cerca de 1 minuto.',
         'Confira nesta tela se o console saiu de "Offline".',
         'Se continuar, chame o suporte técnico com o nome do computador do agente e o horário do último sinal.')),
    'transmissao': (
        'Houve falha na transmissão do jogo.', 'Transmissão durante a sessão',
        'A imagem ou o controle pararam durante o uso.',
        ('Confira a internet do local do console.', 'Em "Sessões e incidentes", abra o incidente e veja a sessão.',
         'Depois de normalizar, marque o incidente como resolvido.', _SUPPORT)),
    'plataforma': (
        'A plataforma do console apresentou atraso ou instabilidade.', 'Plataforma (PSN)',
        'O atraso veio do serviço da plataforma.',
        ('Consulte a página de status da PlayStation.', 'Aguarde a normalização e rode os testes do console.',
         'Em "Reservas", remarque ou cancele a reserva afetada.', _SUPPORT)),
    'preparo_nao_concluido': (
        'O console não ficou pronto.', 'Preparo do console', 'O motivo exato não foi identificado automaticamente.',
        ('Confira se o console está ligado, com internet e na tela inicial.',
         'Em "Consoles e conexão", rode os testes do console.',
         'Em "Sessões e incidentes", abra o incidente para ver o registro completo.',
         'Em "Reservas", remarque ou cancele a reserva afetada.', _SUPPORT)),
}
_INCIDENT_CODES = {'agent_offline': 'agente_offline', 'stream_failure': 'transmissao', 'platform_delay': 'plataforma'}


def classify(message: str | None) -> str:
    """Só devolve um código fixo; o texto recebido nunca é repassado."""
    text = (message or '').casefold()
    if preparation.CLOUD_PAUSED.casefold() in text:
        return 'abertura_suspensa'
    if preparation.CLEANUP_BLOCKED.casefold() in text or 'limpeza' in text:
        return 'limpeza_pendente'
    if 'tela não reconhecida' in text or 'tela inicial não reconhecida' in text:
        return 'tela_inicial'
    if 'perfil' in text:
        return 'perfil'
    if 'psn não encontrou' in text:
        return 'psn_nao_encontrou'
    if 'ocupado' in text:
        return 'console_ocupado'
    if 'prazo' in text or 'esgotado' in text:
        return 'prazo_esgotado'
    return 'preparo_nao_concluido'


def mask_name(name: str | None) -> str:
    name = (name or '').strip()
    if not name:
        return 'não informado'
    return name[:2] + '••••' + name[-1] if len(name) > 3 else name[0] + '••••'


def console_state(console: dict, *, in_session: bool, preparing: bool) -> str:
    if in_session:
        return 'sessao'
    if console['status'] == 'offline' or (console.get('agent_id') and console.get('agent_status') not in _AGENT_UP):
        return 'offline'
    if console['status'] not in ('online', 'degraded'):
        return 'manutencao'
    return 'preparando' if preparing else 'livre'


def _receipts(conn, preparation_ids: list) -> dict:
    out: dict = {}
    if not preparation_ids:
        return out
    rows = conn.execute('''select c.preparation_id, c.attempt, c.requested_at, c.not_dispatched_at,
          coalesce(c.confirmed_at, c.unleased_confirmed_at) confirmed_at, ur.resolved_at
        from preparation_cleanup_receipts c
        left join preparation_unleased_resolutions ur on ur.preparation_id=c.preparation_id and ur.attempt=c.attempt
        where c.preparation_id = any(%s) order by c.preparation_id, c.attempt''', (preparation_ids,)).fetchall()
    for r in rows:
        if r['confirmed_at']:
            status, at = 'confirmada', r['confirmed_at']
        elif r['not_dispatched_at']:
            status, at = 'sem_envio', r['not_dispatched_at']
        elif r['resolved_at']:
            status, at = 'liberada_manualmente', r['resolved_at']
        else:
            status, at = 'aguardando', r['requested_at']
        out.setdefault(r['preparation_id'], []).append({'attempt': r['attempt'], 'status': status, 'at': at})
    return out


def _failure(code: str, *, at, open_: bool, **extra) -> dict:
    what, stage, reason, steps = FAILURES[code]
    return {'code': code, 'what': what, 'stage': stage, 'reason': reason, 'steps': list(steps), 'at': at,
            'open': open_, 'attempts': 0, 'receipts': [], 'tried': [], 'reservation_code': None, 'game': None, **extra}


def _tried(prep: dict, receipts: list) -> list[str]:
    tried = []
    if prep['attempts']:
        tried.append(f"{prep['attempts']} tentativa(s) automática(s) de preparo.")
    if any(r['status'] == 'confirmada' for r in receipts):
        tried.append('Limpeza do console confirmada em pelo menos uma tentativa.')
    if prep['incident_id']:
        tried.append('Incidente aberto e equipe avisada.')
    if prep['reservation_status'] == 'needs_resolution':
        tried.append('Reserva separada para remarcar ou reembolsar; o tempo do cliente não foi consumido.')
    return tried


def snapshot(conn, *, show_sessions: bool) -> dict:
    """Número fixo de consultas. `show_sessions` libera sessão, preparo, cliente, jogo e reserva."""
    now = timeutil.now()
    since = now - FAILURE_WINDOW
    consoles = conn.execute('''select c.id, c.code, c.name, c.status, p.code platform, ag.id agent_id,
          ag.name agent_name, ag.status agent_status, ag.last_heartbeat_at
        from consoles c join platforms p on p.id=c.platform_id
        left join console_connection_configs cfg on cfg.console_id=c.id
        left join console_agents ag on ag.id=coalesce(cfg.agent_id, c.agent_id)
        where c.deleted_at is null order by c.code''').fetchall()
    sessions = {r['console_id']: r for r in conn.execute('''select s.console_id, s.contract_ends_at, g.title, u.username,
          r.code from game_sessions s join reservations r on r.id=s.reservation_id join games g on g.id=r.game_id
          join users u on u.id=s.user_id where s.status in ('ready','active')''').fetchall()}
    preps = {r['console_id']: r for r in conn.execute('''select distinct on (p.console_id) p.id, p.console_id, p.status,
          p.attempts, r.starts_at, r.code, g.title, u.username from console_preparations p
          join reservations r on r.id=p.reservation_id join games g on g.id=r.game_id join users u on u.id=r.user_id
          where p.status in ('pending','ready') and r.status in ('confirmed','active') and r.starts_at <= %s
            and r.ends_at > %s and not exists (select 1 from game_sessions s where s.reservation_id=r.id)
          order by p.console_id, r.starts_at''', (now + PREP_LEAD, now)).fetchall()}
    upcoming = {r['console_id']: r['starts_at'] for r in conn.execute('''select console_id, min(starts_at) starts_at
          from reservations where status='confirmed' and starts_at > %s and starts_at <= %s group by console_id''',
        (now, now + FAILURE_WINDOW)).fetchall()}
    failed = {r['console_id']: r for r in conn.execute('''select distinct on (p.console_id) p.id, p.console_id,
          p.attempts, p.last_message, p.failed_at, p.incident_id, r.status reservation_status, r.code, g.title,
          i.resolved_at from console_preparations p join reservations r on r.id=p.reservation_id
          join games g on g.id=r.game_id left join service_incidents i on i.id=p.incident_id
          where p.status='failed' and p.failed_at >= %s order by p.console_id, p.failed_at desc''', (since,)).fetchall()}
    incidents = {r['console_id']: r for r in conn.execute('''select distinct on (i.console_id) i.console_id, i.kind,
          i.started_at, i.resolved_at, r.code, g.title from service_incidents i
          left join reservations r on r.id=i.reservation_id left join games g on g.id=r.game_id
          where i.console_id is not null and i.started_at >= %s
            and not exists (select 1 from console_preparations p where p.incident_id=i.id)
          order by i.console_id, i.started_at desc''', (since,)).fetchall()}
    receipts = _receipts(conn, [p['id'] for p in [*preps.values(), *failed.values()]])

    cards = []
    for console in consoles:
        session, prep = sessions.get(console['id']), preps.get(console['id'])
        state = console_state(console, in_session=bool(session), preparing=bool(prep))
        card = {'id': console['id'], 'code': console['code'], 'name': console['name'], 'platform': console['platform'],
                'state': state, 'status': console['status'], 'agent_name': console['agent_name'],
                'last_signal_at': console['last_heartbeat_at'], 'next_reservation_at': upcoming.get(console['id']),
                'session': None, 'preparation': None, 'failure': None}
        if show_sessions and session:
            card['session'] = {'client': mask_name(session['username']), 'game': session['title'],
                               'reservation_code': session['code'], 'ends_at': session['contract_ends_at']}
        if show_sessions and prep:
            card['preparation'] = {'ready': prep['status'] == 'ready', 'attempts': prep['attempts'],
                                   'client': mask_name(prep['username']), 'game': prep['title'],
                                   'reservation_code': prep['code'], 'starts_at': prep['starts_at'],
                                   'receipts': receipts.get(prep['id'], [])}
        found = []
        if row := failed.get(console['id']):
            tries = receipts.get(row['id'], [])
            found.append(_failure(classify(row['last_message']), at=row['failed_at'],
                                  open_=row['resolved_at'] is None and row['reservation_status'] in ('confirmed', 'needs_resolution'),
                                  attempts=row['attempts'], receipts=tries, tried=_tried(row, tries),
                                  reservation_code=row['code'], game=row['title']))
        if row := incidents.get(console['id']):
            found.append(_failure(_INCIDENT_CODES.get(row['kind'], 'preparo_nao_concluido'), at=row['started_at'],
                                  open_=row['resolved_at'] is None, reservation_code=row['code'], game=row['title']))
        heartbeat = console['last_heartbeat_at']
        if state == 'offline' and console['agent_status'] not in _AGENT_UP and heartbeat and heartbeat >= since:
            found.append(_failure('agente_offline', at=heartbeat, open_=True))
        if found:
            failure = max(found, key=lambda f: (f['open'], f['at']))
            if not show_sessions:
                failure.update(reservation_code=None, game=None)
            card['failure'] = failure
        cards.append(card)
    return {'now': now, 'sessions_visible': show_sessions, 'consoles': cards}
