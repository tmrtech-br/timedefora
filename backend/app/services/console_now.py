"""Card 569: tela "Agora" do painel, só leitura.

Nada daqui grava. O texto livre gravado no banco (mensagem do agente, descrição do incidente) nunca sai: a falha é
classificada no servidor e a tela recebe só textos fixos, códigos e horários. Não há campo de dinheiro.
"""
from datetime import timedelta

from ..core import timeutil
from . import console_reconnect, preparation, scheduling

FAILURE_WINDOW = timedelta(hours=24)
PREP_LEAD = timedelta(minutes=30)
_AGENT_UP = ('online', 'degraded')
_SUPPORT = 'Se não resolver, chame o suporte técnico com o código do console, o código da falha e o horário.'
_RESERVA = 'Se a reserva afetada ainda estiver pendente, remarque ou cancele em "Reservas".'
# Com sessão ou preparo no aparelho, nenhum passo pode mexer no console nem na reserva: só estes.
BUSY_STEPS = (
    'Há sessão ou preparo em andamento neste aparelho: não mexa no console, não reinicie, não feche nada e não '
    'altere reservas.',
    'Aguarde a sessão ou o preparo terminar e volte a esta tela para ver o passo a passo.',
    'Se for urgente, acione o suporte técnico levando o código do console, o código da falha, o horário e o código '
    'da reserva, se aparecer.')

# código -> (o que aconteceu, etapa que falhou, motivo, passo a passo)
FAILURES = {
    'limpeza_pendente': (
        'O console não pôde ser preparado porque a operação anterior não foi encerrada com confirmação.',
        'Antes de abrir o jogo: encerramento da operação anterior',
        'O computador do agente ainda não confirmou que limpou o console.',
        ('Veja em "Agentes e dispositivos" se o computador do agente deste console está online.',
         'Se estiver offline, ligue o computador, confira a internet e abra o programa do agente.',
         'Aguarde cerca de 2 minutos e veja nesta tela se o recibo de limpeza passou a "confirmada".',
         _RESERVA,
         'Se o recibo continuar sem confirmação, chame o suporte técnico. Leve o código da reserva, o código do '
         'console e o número da tentativa: só o suporte pode liberar a limpeza manualmente.')),
    'perfil': (
        'Não foi possível confirmar o perfil do console.', 'Conferência do perfil do console',
        'O usuário aberto no console não pôde ser confirmado.',
        ('Veja se o console está ligado e no usuário cadastrado, sem pedir senha na tela.',
         'Em "Consoles e conexão", rode os testes do console.',
         _RESERVA, _SUPPORT)),
    'tela_inicial': (
        'A tela inicial do console não foi reconhecida.', 'Reconhecimento da tela inicial',
        'O console estava em uma tela diferente da tela inicial de Jogos.',
        ('Olhe a tela do console: feche avisos, atualizações ou pedidos de senha.',
         'Deixe o console na tela inicial, na aba Jogos.',
         'Em "Consoles e conexão", rode os testes do console.',
         _RESERVA, _SUPPORT)),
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
         _RESERVA, _SUPPORT)),
    'agente_offline': (
        'O computador do agente parou de responder.', 'Comunicação com o computador do agente',
        'O sistema não recebe sinal do computador que controla o console.',
        ('Ligue o computador do agente, se estiver desligado.', 'Confira o cabo de rede ou o Wi-Fi dele.',
         'Abra o programa do agente e aguarde cerca de 1 minuto.',
         'Confira nesta tela se o console saiu de "Offline".',
         'Se continuar, chame o suporte técnico com o nome do computador do agente e o horário do último sinal.')),
    'transmissao': (
        'Houve falha na transmissão do jogo.', 'Transmissão durante a sessão',
        'A transmissão não começou ou parou durante o uso.',
        ('Confira a internet do local do console.', 'Em "Sessões e incidentes", abra o incidente e veja a sessão.',
         'Depois de normalizar, marque o incidente como resolvido.', _SUPPORT)),
    'plataforma': (
        'A plataforma do console apresentou atraso ou instabilidade.', 'Plataforma (PSN)',
        'O atraso veio do serviço da plataforma.',
        ('Consulte a página de status da PlayStation.', 'Aguarde a normalização e rode os testes do console.',
         _SUPPORT)),
    'preparo_nao_concluido': (
        'O console não ficou pronto.', 'Preparo do console', 'O motivo exato não foi identificado automaticamente.',
        ('Confira se o console está ligado, com internet e na tela inicial.',
         'Em "Consoles e conexão", rode os testes do console.',
         'Em "Sessões e incidentes", abra o incidente para ver o registro completo.',
         _RESERVA, _SUPPORT)),
    'vinculo_psapp': (
        'O PS5 está sem o vínculo do PlayStation App.', 'Conferência do cadastro antes do preparo',
        'A conta PSN deste console não foi vinculada.',
        ('Em "Consoles e conexão", abra o cadastro do console e conclua o vínculo PlayStation App.',
         _RESERVA, _SUPPORT)),
    'codigo_divergente': (
        'O jogo encontrado no console não confere com o cadastrado; a liberação foi bloqueada.',
        'Abertura do jogo', 'O reconhecimento do jogo neste console precisa ser refeito e revisado.',
        ('Refaça o reconhecimento deste jogo neste console e envie para revisão.', _RESERVA, _SUPPORT)),
    'manutencao_programada': (
        'O preparo não aconteceu por causa de uma manutenção programada.', 'Preparo do console',
        'A manutenção coincidiu com o horário da reserva. O console não apresentou defeito.',
        (_RESERVA, 'O tempo do cliente não foi consumido.')),
    'agente_incompativel': (
        'O programa do agente não é compatível com a proteção exigida.', 'Conversa com o computador do agente',
        'A versão do programa no computador do agente não confirma a limpeza do console.',
        ('Não tente liberar o console pelo painel.',
         'Chame o suporte técnico para atualizar o agente. Leve o nome do computador do agente, o código do console '
         'e o horário.')),
    'console_sem_resposta': (
        'O console não respondeu.', 'Conexão com o console', 'O console demorou a responder ou não ligou.',
        ('Confira se o console está ligado ou em repouso e conectado à internet.',
         'Veja em "Agentes e dispositivos" se o computador do agente está online.', _RESERVA, _SUPPORT)),
    'abertura_recusada': (
        'A abertura do jogo pela nuvem foi recusada várias vezes.', 'Abertura do jogo no PS5',
        'A conferência de segurança da abertura não passou.',
        ('Olhe a tela do PS5 antes de qualquer nova tentativa.', _RESERVA, _SUPPORT)),
    'jogo_errado': (
        'A sessão foi encerrada porque o jogo no console não era o contratado.', 'Durante a sessão',
        'O jogo aberto não conferia e não foi possível corrigir.',
        ('Confira qual jogo está instalado e cadastrado neste console.',
         'Em "Reservas", confira se a devolução ao cliente foi registrada.', _SUPPORT)),
    'registro_manual': (
        'Falha registrada manualmente.', 'Não informada pelo sistema',
        'O registro foi feito pela equipe; o sistema não classifica a causa.',
        ('Em "Sessões e incidentes", abra o incidente e leia o registro.',
         'Depois de tratado, marque o incidente como resolvido.')),
}
_INCIDENT_CODES = {'agent_offline': 'agente_offline', 'stream_failure': 'transmissao'}


def classify(message: str | None) -> str:
    """Só devolve um código fixo; o texto recebido nunca é repassado. A ordem importa: o mais específico primeiro."""
    text = (message or '').casefold()
    for code, needles in _MESSAGE_CODES:
        if any(needle in text for needle in needles):
            return code
    return 'preparo_nao_concluido'


_MESSAGE_CODES = (
    ('abertura_suspensa', (preparation.CLOUD_PAUSED.casefold(),)),
    ('abertura_recusada', ('abertura cloud falhou',)),
    ('agente_incompativel', ('sem recibo de limpeza compatível', 'sem suporte à proteção')),
    ('vinculo_psapp', ('vínculo do playstation app',)),
    ('codigo_divergente', ('código do jogo divergente',)),
    ('manutencao_programada', ('a manutenção impediu a preparação',)),
    ('limpeza_pendente', (preparation.CLEANUP_BLOCKED.casefold(), 'limpeza')),
    ('agente_offline', ('não foi possível falar com o computador que controla o console',)),
    ('console_sem_resposta', ('o console demorou para responder', 'console não respondeu',
                              'console não ligou após o comando de acordar')),
    ('tela_inicial', ('tela não reconhecida', 'tela inicial não reconhecida')),
    ('perfil', ('perfil',)),
    ('psn_nao_encontrou', ('psn não encontrou',)),
    ('console_ocupado', ('ocupado',)),
    ('prazo_esgotado', ('prazo', 'esgotado')),
)


def classify_incident(kind: str, *, manual: bool, description: str | None) -> str:
    """Só o que o dado comprova: tipo "outro", registro manual ou tipo sem causa conhecida ficam neutros."""
    if kind == 'platform_delay':
        return 'plataforma'
    if manual or kind not in _INCIDENT_CODES:
        return 'registro_manual'
    if kind == 'stream_failure' and description == console_reconnect.WRONG_GAME_REASON:
        return 'jogo_errado'
    return _INCIDENT_CODES[kind]


def mask_name(name: str | None) -> str:
    name = (name or '').strip()
    if not name:
        return 'não informado'
    return name[:2] + '••••' + name[-1] if len(name) > 4 else name[0] + '••••'


def console_state(console: dict, *, in_session: bool, preparing: bool, cleaning: bool) -> str:
    """Nunca "livre" com sessão, preparo, teste ou limpeza pendente no aparelho físico."""
    if in_session:
        return 'sessao'
    if console['status'] == 'disabled':
        return 'desativado'
    if console['status'] == 'maintenance':
        return 'manutencao'
    if console['status'] == 'offline' or (console.get('agent_id') and console.get('agent_status') not in _AGENT_UP):
        return 'offline'
    if console['status'] not in ('online', 'degraded'):
        return 'manutencao'
    if cleaning:
        return 'limpeza'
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


def _first(by_console: dict, ids: list):
    """Primeiro valor entre os cadastros do mesmo aparelho (o próprio console vem antes)."""
    return next(((i, by_console[i]) for i in ids if i in by_console), (None, None))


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
    consoles = conn.execute('''select c.id, c.code, c.name, c.status, p.code platform, c.owner_user_id,
          nullif(btrim(ou.username), '') owner_username, ag.id agent_id, ag.name agent_name,
          ag.status agent_status, ag.last_heartbeat_at
        from consoles c join platforms p on p.id=c.platform_id
        left join users ou on ou.id=c.owner_user_id and ou.deleted_at is null
        left join console_connection_configs cfg on cfg.console_id=c.id
        left join console_agents ag on ag.id=coalesce(cfg.agent_id, c.agent_id)
        where c.deleted_at is null order by c.code''').fetchall()
    twins = {c['id']: [c['id']] for c in consoles}
    for r in conn.execute('''select c.id, t.id twin from consoles c
            cross join lateral public.physical_console_ids(c.id) as t(id) where c.deleted_at is null''').fetchall():
        if r['twin'] != r['id']:
            twins[r['id']].append(r['twin'])
    sessions = {r['console_id']: r for r in conn.execute('''select s.console_id, s.contract_ends_at, g.title, u.username,
          r.code from game_sessions s join reservations r on r.id=s.reservation_id join games g on g.id=r.game_id
          join users u on u.id=s.user_id where s.status in ('ready','active')''').fetchall()}
    preps = {r['console_id']: r for r in conn.execute('''select distinct on (p.console_id) p.id, p.console_id, p.status,
          p.attempts, p.last_message, r.starts_at, r.code, g.title, u.username from console_preparations p
          join reservations r on r.id=p.reservation_id join games g on g.id=r.game_id join users u on u.id=r.user_id
          where not exists (select 1 from game_sessions s where s.reservation_id=r.id)
            and ((p.status in ('pending','ready') and r.status in ('confirmed','active')
                  and (r.starts_at <= %s or p.attempts > 0) and r.ends_at > %s)
              or (p.status='pending' and p.attempt_until > clock_timestamp()))
          order by p.console_id, r.starts_at''', (now + PREP_LEAD, now)).fetchall()}
    testing = {r['console_id'] for r in conn.execute('''select console_id from console_diagnostic_runs
          where status in ('running','cancelling')''').fetchall()}
    # Mesmas travas que seguram o próximo preparo: sessão sem limpeza confirmada e preparo antigo sem recibo.
    pending_cleanup = {r['console_id']: r['ended_at'] for r in conn.execute('''select console_id, min(ended_at) ended_at
          from game_sessions where agent_cleanup_pending and status not in ('ready','active')
          group by console_id''').fetchall()}
    unproven = {r['console_id'] for r in conn.execute('''select distinct old.console_id from console_preparations old
          join reservations prior on prior.id=old.reservation_id
          left join preparation_cleanup_cutovers cut on cut.preparation_id=old.id
          where old.attempts>0 ''' + preparation.CLEANUP_UNPROVEN).fetchall()}
    upcoming = {r['console_id']: r['starts_at'] for r in conn.execute('''select console_id, min(starts_at) starts_at
          from reservations where status='confirmed' and starts_at > %s and starts_at <= %s group by console_id''',
        (now, now + FAILURE_WINDOW)).fetchall()}
    failed = {r['console_id']: r for r in conn.execute('''select distinct on (console_id) * from (
          select p.id, p.console_id, p.attempts, p.last_message, p.failed_at, p.incident_id,
            r.status reservation_status, r.code, g.title,
            case when i.id is null then r.status in ('confirmed','needs_resolution')
                 else i.resolved_at is null end is_open
          from console_preparations p join reservations r on r.id=p.reservation_id
          join games g on g.id=r.game_id left join service_incidents i on i.id=p.incident_id
          where p.status='failed' and p.failed_at >= %s) f
          order by console_id, is_open desc, failed_at desc''', (since,)).fetchall()}
    incidents = {r['console_id']: r for r in conn.execute('''select distinct on (i.console_id) i.console_id, i.kind,
          i.description, i.created_by, i.started_at, i.resolved_at, r.code, g.title from service_incidents i
          left join reservations r on r.id=i.reservation_id left join games g on g.id=r.game_id
          where i.console_id is not null and (i.started_at >= %s or i.resolved_at is null and i.kind='agent_offline')
            and not exists (select 1 from console_preparations p where p.incident_id=i.id)
          order by i.console_id, (i.resolved_at is null) desc, i.started_at desc''', (since,)).fetchall()}
    receipts = _receipts(conn, [p['id'] for p in [*preps.values(), *failed.values()]])

    cards = []
    codes = {c['id']: c['code'] for c in consoles}
    for console in consoles:
        ids = twins[console['id']]
        session_at, session = _first(sessions, ids)
        prep_at, prep = _first(preps, ids)
        test_at = next((i for i in ids if i in testing), None)
        cleanup_at, ended_at = _first(pending_cleanup, ids)
        blocked = bool(prep and prep['last_message'] == preparation.CLEANUP_BLOCKED)
        cleaning = cleanup_at is not None or blocked or any(i in unproven for i in ids)
        busy = bool(session or prep or test_at)
        state = console_state(console, in_session=bool(session), preparing=bool(prep or test_at), cleaning=cleaning)
        other = next((i for i in (session_at, prep_at, test_at) if i and i != console['id']), None)
        note = None
        if other:
            note = f'O mesmo aparelho está em uso pelo cadastro {codes.get(other, "desativado ou excluído")}.'
        elif state == 'limpeza':
            note = 'Aguardando a confirmação de limpeza da operação anterior; novos preparos ficam parados.'
        elif test_at and not prep:
            note = 'Teste do console em andamento.'
        elif blocked:
            note = 'Preparo parado: aguardando a confirmação de limpeza da operação anterior.'
        card = {'id': console['id'], 'code': console['code'], 'name': console['name'], 'platform': console['platform'],
                'state': state, 'status': console['status'], 'note': note, 'agent_name': console['agent_name'],
                'owner_name': scheduling.console_owner_label(console),
                'last_signal_at': console['last_heartbeat_at'],
                'next_reservation_at': upcoming.get(console['id']) if show_sessions else None,
                'session': None, 'preparation': None, 'failure': None}
        if show_sessions and session and session_at == console['id']:
            card['session'] = {'client': mask_name(session['username']), 'game': session['title'],
                               'reservation_code': session['code'], 'ends_at': session['contract_ends_at']}
        if show_sessions and prep and prep_at == console['id']:
            card['preparation'] = {'ready': prep['status'] == 'ready', 'attempts': prep['attempts'],
                                   'client': mask_name(prep['username']), 'game': prep['title'],
                                   'reservation_code': prep['code'], 'starts_at': prep['starts_at'],
                                   'receipts': receipts.get(prep['id'], [])}
        found = []
        if row := failed.get(console['id']):
            tries = receipts.get(row['id'], [])
            found.append(_failure(classify(row['last_message']), at=row['failed_at'], open_=row['is_open'],
                                  attempts=row['attempts'], receipts=tries, tried=_tried(row, tries),
                                  reservation_code=row['code'], game=row['title']))
        if row := incidents.get(console['id']):
            code = classify_incident(row['kind'], manual=row['created_by'] is not None, description=row['description'])
            found.append(_failure(code, at=row['started_at'], open_=row['resolved_at'] is None,
                                  reservation_code=row['code'], game=row['title']))
        heartbeat = console['last_heartbeat_at']
        if state == 'offline' and console['agent_status'] not in _AGENT_UP and heartbeat:
            found.append(_failure('agente_offline', at=heartbeat, open_=True))
        stuck = ended_at and ended_at <= now - preparation.CLEANUP_ALERT_AFTER
        if blocked or stuck:
            found.append(_failure('limpeza_pendente', at=ended_at or now, open_=True))
        # Console retirado de propósito não é falha.
        if console['status'] == 'disabled':
            found = []
        elif console['status'] == 'maintenance':
            found = [f for f in found if f['code'] != 'agente_offline']
        if found:
            failure = max(found, key=lambda f: (f['open'], f['at']))
            if busy:
                failure['steps'] = list(BUSY_STEPS)
            if not show_sessions:
                failure.update(reservation_code=None, game=None, attempts=0, receipts=[], tried=[])
            card['failure'] = failure
        elif state == 'limpeza':
            # Sem falha recente para explicar (recibo antigo): o operador precisa saber a quem recorrer.
            card['note'] = f'{note} Acione o suporte técnico com o código do console.'
        cards.append(card)
    return {'now': now, 'sessions_visible': show_sessions, 'consoles': cards}
