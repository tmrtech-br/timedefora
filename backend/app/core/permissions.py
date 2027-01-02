"""Permissões administrativas derivadas das rotas e limitadas pelo papel."""

ADMIN_MENUS = {
    'overview turn-budget stripe-balance': ('', 'Visão geral', 'operator'),
    'games platforms': ('jogos', 'Jogos', 'operator'),
    'consoles connection-methods console-onboardings console-now': ('consoles', 'Consoles e conexão', 'operator'),
    'psn-accounts': ('contas-psn', 'Contas PSN', 'admin'),
    'agents capture-devices control-adapters': ('agentes', 'Agentes e dispositivos', 'operator'),
    'assignments blackouts calendar': ('agenda', 'Vínculos e calendário', 'operator'),
    'packages coupons': ('precos', 'Preços e cupons', 'operator'),
    'channels': ('transmissoes', 'Transmissões', 'operator'),
    'queues': ('filas', 'Filas', 'operator'),
    'reservations': ('reservas', 'Reservas', 'operator'),
    'sessions incidents': ('sessoes', 'Sessões e incidentes', 'operator'),
    'payments refunds webhooks reports cancellation-requests streamers stripe-accounts stripe-splits stripe-batches stripe-reconciliation payout-discounts': ('financeiro', 'Financeiro e relatórios', 'admin'),
    'users permission-profiles': ('usuarios', 'Usuários e permissões', 'operator'),
    'notification-templates notification-deliveries': ('notificacoes', 'Notificações', 'admin'),
    'support': ('suporte', 'Suporte', 'operator'),
    'feedback': ('avaliacoes', 'Avaliações', 'operator'),
    'data-requests': ('lgpd', 'Solicitações LGPD', 'admin'),
    'audit': ('auditoria', 'Auditoria', 'admin'),
    'settings': ('parametros', 'Parâmetros', 'admin'),
    'policies': ('configuracoes', 'Políticas', 'admin'),
    'owner-reviews': ('aprovacoes', 'Aprovação de consoles', 'admin'),
    'payouts': ('repasses', 'Repasses a proprietários', 'admin'),
    'owner-payouts': ('repasses', 'Repasses a proprietários', 'admin'),
    'payment-lab': ('simulador-pagamentos', 'Simulador de pagamentos', 'admin'),
    'ai': ('ia', 'Assistente de IA', 'superadmin'),
}
RESOURCE_MENUS = {
    resource: section for resources, (section, _, _) in ADMIN_MENUS.items()
    for resource in resources.split()
}


def menu_key(section: str) -> str:
    return f'menu:{section or "overview"}'


def route_menu(path: str) -> str | None:
    parts = path.split('/')
    if len(parts) >= 3 and parts[1] == 'admin' and parts[2] in RESOURCE_MENUS:
        return menu_key(RESOURCE_MENUS[parts[2]])
    return None


def action_key(method: str, path: str) -> str:
    return f'action:{method}:{path}'


def is_allowed(overrides: dict[str, bool], *keys: str | None) -> bool:
    return all(overrides.get(key, True) for key in keys if key is not None)


def money_visible(p) -> bool:
    """Card 503 (A2): dinheiro para superadmin (sempre) e para admin com o menu Financeiro liberado."""
    return p.has('superadmin') or (p.has('admin') and is_allowed(p.permissions, menu_key('financeiro'), 'level:admin'))


def owner_match_visible(p) -> bool:
    """Card 583 (M1/M2B): motivos de coincidência com proprietário exigem Financeiro e Usuários ou Repasses."""
    if not money_visible(p):
        return False
    if p.has('superadmin'):
        return True
    return is_allowed(p.permissions, menu_key('usuarios')) or is_allowed(p.permissions, menu_key('repasses'))


def effective_permissions_sql(user_id_expr: str) -> str:
    """Permissões efetivas: perfil padrão do maior papel de equipe + perfil atribuído + ajustes individuais."""
    return f"""(coalesce((select pr.overrides from permission_profiles pr
                          join roles r on r.code=pr.role_code
                          join role_assignments ra on ra.role_id=r.id and ra.user_id={user_id_expr} and ra.revoked_at is null
                          order by case pr.role_code when 'superadmin' then 3 when 'admin' then 2 else 1 end desc limit 1), '{{}}'::jsonb)
             || coalesce((select pp.overrides from user_permissions up join permission_profiles pp on pp.id=up.profile_id
                          where up.user_id={user_id_expr}), '{{}}'::jsonb)
             || coalesce((select up.overrides from user_permissions up where up.user_id={user_id_expr}), '{{}}'::jsonb))"""
