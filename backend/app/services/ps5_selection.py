"""Seleção privada PS5. Sem endpoints, aplicação de conexão ou acesso Sony.

O chamador deve autorizar o papel e o destino; proprietário usa apenas proposal.
physical_device_id vem exclusivamente do inventário já conferido. Não unimos
cadastros por nome, conta ou config local; divergências exigem conferência física.
"""
from psycopg import IntegrityError
from psycopg.errors import DeadlockDetected, SerializationFailure

from ..core import security
from ..core.db import one, tx
from ..core.errors import conflict
from .ps5_discovery import resolve_option


GENERIC_CONFLICT = ('ps5_selection_conflict',
                    'Não foi possível salvar o console PS5 agora por conflito com outro cadastro. Tente novamente; '
                    'se persistir, fale com o suporte.')
# Nomes gerados pelo PostgreSQL para as EXCLUDE de 075 (tabela_colunas_excl).
_CONSTRAINT_CODES = {
    'ps5_console_selections_device_hmac_coalesce_excl': 'ps5_device_other_holder',
    'ps5_console_selections_physical_device_id_coalesce_excl': 'ps5_device_other_holder',
    'ps5_console_selections_device_hmac_physical_device_id_excl': 'ps5_device_identity_mismatch',
    'ps5_console_selections_physical_device_id_device_hmac_excl': 'ps5_device_identity_mismatch',
}
_MESSAGES = {
    'ps5_console_unavailable': 'Este console foi removido ou está indisponível. Atualize a página e escolha outro.',
    'ps5_console_not_ps5': 'Este cadastro não é de um PS5. A seleção PSN só vale para PS5.',
    'ps5_config_missing': 'Este console ainda não tem configuração de conexão salva. Salve a conexão do console e tente de novo.',
    'ps5_account_unavailable': 'A conta PSN não está vinculada ou está em verificação. Conclua o vínculo da conta e tente de novo.',
    'ps5_account_owner_mismatch': 'A conta PSN escolhida pertence a outro titular. Escolha uma conta PSN deste cadastro.',
    'ps5_account_mismatch': 'A conta PSN escolhida é diferente da conta pedida para este console. Escolha a conta PSN indicada no cadastro.',
    'ps5_agent_mismatch': 'A conta PSN está vinculada a um agente diferente do agente deste console. Use o mesmo agente da conta.',
    'ps5_device_alias_conflict': 'Este aparelho físico já tem outro cadastro de titular ou plataforma diferente. Fale com o suporte para conferir os cadastros.',
    'ps5_device_platform_owned': 'Este PS5 já está em uso como console da plataforma (laboratório/equipe). '
                                 'Um aparelho não pode ser da plataforma e de um titular ao mesmo tempo. '
                                 'Fale com o suporte/administrador para liberar o aparelho da plataforma antes de cadastrá-lo.',
    'ps5_device_other_owner': 'Este PS5 já está cadastrado por outro titular ou pela plataforma. '
                              'Fale com o suporte para conferir quem é o dono do aparelho.',
    'ps5_device_other_holder': 'Este PS5 já está cadastrado por outro titular ou pela plataforma. '
                               'Fale com o suporte para conferir quem é o dono do aparelho.',
    'ps5_device_identity_mismatch': 'Este PS5 já foi registrado com outro cadastro físico. '
                                    'Fale com o suporte para conferir se é o mesmo aparelho.',
}


def selection_message(code):
    """Mensagem pública (pt-BR) de um código de diagnóstico da seleção; None se não houver código."""
    return _MESSAGES.get(code) if code else None


def _error(code):
    return conflict(code, _MESSAGES[code])


def diagnose_selection(conn, console_id, account_id, duid):
    """Pré-checagem (mesmas regras do trigger ps5_guard_selection e das EXCLUDE de 075).

    Retorna um código de erro acionável ou None. Só lê; nunca expõe ids/segredos.
    """
    c = one(conn, """select x.id, x.deleted_at, x.owner_user_id, x.physical_device_id, x.owner_requested_psn_account_id,
                            x.owner_onboarding_agent_id, p.code platform_code
                     from consoles x join platforms p on p.id=x.platform_id where x.id=%s""", (console_id,))
    if not c or c['deleted_at'] is not None:
        return 'ps5_console_unavailable'
    if c['platform_code'] != 'PS5':
        return 'ps5_console_not_ps5'
    a = one(conn, 'select owner_user_id, status, account_id, agent_action, agent_id from psn_accounts where id=%s', (account_id,))
    cfg = one(conn, 'select psn_account_id, agent_id from console_connection_configs where console_id=%s', (console_id,))
    if not cfg:
        return 'ps5_config_missing'
    if not a or a['status'] != 'linked' or a['account_id'] is None or a['agent_action'] is not None:
        return 'ps5_account_unavailable'
    if a['owner_user_id'] != c['owner_user_id']:
        return 'ps5_account_owner_mismatch'
    wanted = str(account_id)
    if ((cfg['psn_account_id'] is not None and str(cfg['psn_account_id']) != wanted)
            or (c['owner_requested_psn_account_id'] is not None and str(c['owner_requested_psn_account_id']) != wanted)):
        return 'ps5_account_mismatch'
    expected_agent = c['owner_onboarding_agent_id'] or cfg['agent_id']
    if a['agent_id'] is not None and str(a['agent_id']) != str(expected_agent):
        return 'ps5_agent_mismatch'
    alias = one(conn, """select al.owner_user_id, p.code platform_code from consoles al
                         join platforms p on p.id=al.platform_id
                         where al.physical_device_id=%s and al.deleted_at is null
                           and (al.owner_user_id is distinct from %s or p.code<>'PS5')
                         order by (al.owner_user_id is null) desc limit 1""",
                (c['physical_device_id'], c['owner_user_id']))
    if alias:
        if alias['owner_user_id'] is None and c['owner_user_id'] is not None:
            return 'ps5_device_platform_owned'
        return 'ps5_device_alias_conflict'
    hmac = security.hmac_hex('ps5-remoteplay-device-v1', duid) if duid else None
    other = one(conn, """select owner_user_id, (device_hmac=%s) same_hmac, (physical_device_id=%s) same_physical
                         from ps5_console_selections
                         where invalidated_at is null and console_id<>%s
                           and (device_hmac=%s or physical_device_id=%s)
                         order by (owner_user_id is not distinct from %s) limit 1""",
                (hmac, c['physical_device_id'], console_id, hmac, c['physical_device_id'], c['owner_user_id']))
    if other:
        if other['owner_user_id'] != c['owner_user_id']:
            return 'ps5_device_platform_owned' if other['owner_user_id'] is None else 'ps5_device_other_owner'
        if not (other['same_hmac'] and other['same_physical']):
            return 'ps5_device_identity_mismatch'
    return None


def _db_conflict(exc, conn, console_id, account_id, duid):
    """Traduz erro do banco usando diag.constraint_name e diagnóstico; nunca texto do driver."""
    if isinstance(exc, (DeadlockDetected, SerializationFailure)):
        return conflict(GENERIC_CONFLICT[0], GENERIC_CONFLICT[1])
    try:
        code = diagnose_selection(conn, console_id, account_id, duid)
    except Exception:  # diagnóstico nunca pode mascarar o erro original
        code = None
    if code is None:
        name = getattr(getattr(exc, 'diag', None), 'constraint_name', None)
        code = _CONSTRAINT_CODES.get(name)
    return _error(code) if code else conflict(*GENERIC_CONFLICT)


def persist_selection(option_id, console_id, account_id, *, destination='proposal',
                      owner_user_id=None, conn=None):
    """Persiste e referencia uma opção na mesma transação que a resolve.

    Retorna apenas referência opaca/revisão. Inventário Sony deve ser revalidado
    antes da aplicação (etapa 4); esta função não aplica nem habilita a rota.
    """
    if destination not in ('configuration', 'proposal'):
        raise ValueError('Destino de seleção inválido.')
    if conn is None:
        with tx() as current:
            return persist_selection(option_id, console_id, account_id, destination=destination,
                                     owner_user_id=owner_user_id, conn=current)
    option_duid = None
    try:
        # Savepoint também protege o chamador que captura AppError e continua.
        with conn.transaction():
            option = resolve_option(option_id, console_id, account_id,
                                    owner_user_id=owner_user_id, conn=conn, details=True)
            option_duid = option['duid']
            return persist_resolved_selection(option['duid'], console_id, account_id,
                                              display_name=option['display_name'], destination=destination, conn=conn)
    except (IntegrityError, DeadlockDetected, SerializationFailure) as exc:
        raise _db_conflict(exc, conn, console_id, account_id, option_duid) from None


def persist_resolved_selection(duid, console_id, account_id, *, destination, conn, display_name=None):
    """Interno: identidade resolvida/revalidada na mesma transação pelo serviço.

    Não aceita payload de rota; constraints continuam validando físico/titular/conta.
    """
    if destination not in ('configuration', 'proposal'):
        raise ValueError('Destino de seleção inválido.')
    try:
        with conn.transaction():
            c = one(conn, 'select physical_device_id, owner_user_id from consoles where id=%s for update', (console_id,))
            from .psapp_flow import guard_console_change
            guard_console_change(conn, console_id)
            code = diagnose_selection(conn, console_id, account_id, duid)
            if code:
                raise _error(code)
            conn.execute('''update ps5_console_selections set invalidated_at=clock_timestamp()
                            where console_id=%s and invalidated_at is null''', (console_id,))
            row = one(conn, '''insert into ps5_console_selections
                (console_id, psn_account_id, physical_device_id, owner_user_id,
                 device_identity_enc, device_hmac, display_name, origin, revision)
                values (%s,%s,%s,%s,%s,%s,%s,'psn_discovery_v1',
                        (select coalesce(max(revision),0)+1 from ps5_console_selections where console_id=%s))
                returning id, revision''',
                (console_id, account_id, c['physical_device_id'], c['owner_user_id'],
                 security.encrypt(duid), security.hmac_hex('ps5-remoteplay-device-v1', duid), display_name, console_id))
            if destination == 'configuration':
                conn.execute('update console_connection_configs set ps5_selection_id=%s where console_id=%s',
                             (row['id'], console_id))
            else:
                conn.execute('update consoles set owner_ps5_selection_id=%s where id=%s', (row['id'], console_id))
            from .psapp_inventory import schedule_refresh
            schedule_refresh(conn, account_id, console_id)
    except (IntegrityError, DeadlockDetected, SerializationFailure) as exc:
        raise _db_conflict(exc, conn, console_id, account_id, duid) from None
    return {'selection_id': row['id'], 'revision': row['revision']}


def selection_summary(conn, console_id, selection_id, account_id):
    """Projeção mínima para rotas que já autorizaram o acesso ao cadastro."""
    if not selection_id or not account_id:
        return {}
    row = one(conn, '''select s.id, s.display_name from ps5_console_selections s
        join consoles c on c.id=s.console_id
        join psn_accounts a on a.id=s.psn_account_id
        where s.id=%s and s.console_id=%s and s.psn_account_id=%s
          and s.invalidated_at is null and c.deleted_at is null
          and s.physical_device_id=c.physical_device_id
          and s.owner_user_id is not distinct from c.owner_user_id
          and a.owner_user_id is not distinct from c.owner_user_id
          and a.status='linked' and a.agent_action is null''', (selection_id, console_id, account_id))
    return {'ps5_selection_id': row['id'], 'ps5_display_name': row['display_name']} if row else {}
