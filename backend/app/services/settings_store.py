"""Leitura de global_settings com valores padrão documentados."""
from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass, field
import os
import threading
import time

# Máximo aceito (mínimo 1) para os limites de leitura de tela do PS5.
PS5_SCREEN_LIMIT_MAX = {'ps5_screen_limit_per_outage': 10, 'ps5_screen_limit_per_day': 1000}

DEFAULTS = {
    'multiplayer_enabled': False,
    'multiplayer_test_users': [],
    'ps5_screen_limit_per_outage': 4,
    'ps5_screen_limit_per_day': 60,
    'ps5_disconnect_ai_enabled': False,  # análise pontual de tela somente em queda registrada
    'psapp_link_enabled': False,               # MEL-0074: ativação explícita após QA
    'ai_ticket_draft_enabled': False,          # MEL-0086 fase 3: botão de rascunho de resposta nos chamados
    'ai_send_ticket_attachments_enabled': False,  # LGPD: não enviar anexos/comprovantes de chamados à IA por padrão
    'ai_incident_analysis_enabled': False,     # MEL-0122: botão "Analisar com a IA" nos incidentes
    'ai_console_review_enabled': False,        # MEL-0086 fase 4: pré-análise de console (IA só recomenda)
    'ai_auto_reply_enabled': False,            # MEL-0086 fase 5: resposta automática a dúvidas simples (geral/sessão/conta)
    'checkout_connection_consent_enabled': False,  # MEL-0015: minuta; ativação somente após revisão do dono
    'checkout_connection_policy_version': 'MEL-0015-v1-minuta',  # trocar para 'MEL-0015-v3' após aprovação (migração 132)
    'owner_terms_v21_enabled': False,         # MEL-0039: candidata privada; ativação explícita após revisão
    'owner_terms_v21_starts_at': '',          # ISO 8601 com fuso, pelo menos 30 dias após o aviso
    'owner_terms_v21_notice_at': '',          # preenchido pelo servidor ao habilitar/reagendar
    'console_error_guard_enabled': False,  # BUG-0042: evidência local do agente, opt-in
    'ps5_psn_enabled': False,                 # MEL-0068: produto; somente True literal libera a guarda PS5 PSN
    'screen_guard_enabled': False,           # F3: exige prova de tela do perfil aprovado (QA, adesão explícita)
    'booking_rate_cents_per_minute': 0,       # 0 mantém os pacotes cadastrados
    'owner_share_bps': 3000,                  # percentual do proprietário em pontos-base
    'hold_minutes': 5,                        # expiração da reserva provisória
    'setup_minutes': 2,                       # preparação/limpeza entre jogadores
    'join_bonus_seconds': 15,                 # tempo extra do jogador (clique → imagem); reservado na agenda e somado ao fim
    'queue_lead_minutes': 0,                  # antecedência mínima do início em modo fila (0 = assim que o console estiver livre)
    'scheduled_lead_minutes': 10,             # antecedência mínima para horário fixo
    'booking_horizon_days': 14,               # até quantos dias à frente é possível reservar
    'max_pending_holds_per_user': 2,
    'max_future_reservations_per_user': 6,
    'cancel_full_refund_min_minutes_before': 120,
    'cancel_late_retention_pct': 50,          # card 657: % retido ao cancelar sem a antecedência, compra > 7 dias
    'no_show_tolerance_minutes': 0,           # 0 = intervalo continua alocado até o fim (sem extensão)
    'reminder_minutes': [15, 10, 5, 1],
    'session_end_warnings_seconds': [600, 300, 60, 30],
    'admin_popup_sticky': False,              # card 501: popup de avisos do admin fica até fechar (desligado: some em 5 s)
    'sales_paused': False,
    'sales_paused_reason': '',
    'featured_window_days': 7,
    'featured_metric': 'minutes_played',      # minutes_played | sessions_sold | revenue
    'console_reconnect_timeout_seconds': 120,  # prazo da queda console-agente; 15 a 300 segundos
    'agent_heartbeat_timeout_seconds': 90,
    'player_video_60fps_enabled': False,      # card 449: 60 FPS só com sobra na placa; ligar após medir no PC real
    'player_video_max_kbps': 4000,            # teto da taxa do vídeo console→navegador por jogador (o navegador regula abaixo)
    'min_download_mbps': 50,                  # download mínimo recomendado para jogar (Mbps)
    'max_rtt_ms': 100,                        # latência máxima provisória para jogar (ms)
    'max_jitter_ms': 30,                      # variação (jitter) máxima provisória para jogar (ms)
    'max_packet_loss_pct': 2,                 # perda máxima provisória de pacotes (%; usada na fase WebRTC)
    'support_hours_text': 'Atendimento por chamado no site. Horário de resposta: 9h às 21h (horário de Brasília).',
    'support_attachment_retention_days': 5,   # dias após fechar o chamado para apagar anexos do suporte
    # ---- Parâmetros liga/desliga (menu "Parâmetros" do painel). Aplicados no servidor, não só na interface.
    'disabled_platforms': [],                 # códigos de plataforma desligados (ex.: ["XBOX_SERIES"]): consoles e jogos somem da venda
    'signup_enabled': True,                   # novos cadastros (e-mail e Google)
    'google_login_enabled': True,             # botão "Entrar com Google"
    'queue_mode_enabled': True,               # compra em modo fila
    'scheduled_mode_enabled': True,           # compra em horário fixo
    'coupons_enabled': True,                  # aplicação de cupons no checkout
    'keyboard_mouse_enabled': True,           # jogar com teclado e mouse (controle sempre permitido)
    'controls_menu_enabled': True,            # personalizar o mapeamento pelo menu do jogador
    'public_streams_enabled': True,           # botão/links "Assistir ao vivo"
    'spectator_mode_enabled': False,          # desabilitado por padrão; exige revisão de direitos de transmissão e privacidade antes de ativar
    'spectator_console_ids': [],             # allowlist por console; vazio = nenhum
    'spectator_requires_screen_guard': True, # desligar pode expor telas sensíveis do jogo à fila
    'spectator_max_per_console': 1,          # padrão 1; aceita de 1 a 50 (acima de 10 sem capacidade validada)
    'streamer_applications_enabled': False,   # card 601: formulário público de candidatura de streamer
    'streamer_partnership_notices_enabled': False,  # card 666: avisos de pausa e encerramento (portal e e-mail)
    'streamer_exit_request_enabled': False,   # card 666: pedido de saída; só com termo 11.2, aviso e novo aceite
    'streamer_confirmation_daily_limit': 30,  # card 601: e-mails de confirmação de candidatura por 24 h
    'streamer_digest_hour': 9,                # card 612: hora do resumo diário de candidaturas, America/Fortaleza
    'support_tickets_enabled': True,          # abertura de novos chamados (mensagens em chamados abertos continuam)
    'share_button_enabled': False,            # botão Share do controle (compartilhar/transmitir pela conta do console)
    'card_payments_enabled': False,            # pagamento com cartão (desligado: só Pix, estorno sem custo)
    'mp_account_money_enabled': False,        # saldo do Mercado Pago no checkout Pix
    'payout_delay_days': 7,                   # dias desde a aprovação, para Pix e Stripe
    'stripe_payout_weekday': 0,                # card 597: dia do repasse semanal (0 = segunda)
    'stripe_payout_hour': 10,                  # hora, America/Sao_Paulo
    'streamer_pix_mfa_cooldown_hours': 24,  # carência após ativar MFA antes de alterar Pix
    'streamer_retained_expiry_days': 0,        # card 656: extinto (nada expira); só aceita 0
    'streamer_review_days': 10,
    'streamer_review_external_days': 30,
    'streamer_review_day_type': 'business',
    'streamer_review_external_day_type': 'calendar',
    'streamer_review_holidays': [],
    'streamer_review_auto_release_enabled': False,
    'streamer_retained_expiry_since': '',     # card 656: sem uso
    'streamer_terms_notice_days': 30,          # card 604: aviso antes de uma versão nova dos Termos do Streamer valer
    'streamer_retained_expiry_test': False,    # card 656: sem uso
    'payment_gateway': 'mercadopago',          # card 597: gateway Pix ('mercadopago' | 'stripe' só teste); um por vez
    'stripe_required_to_publish': False,       # P8: só lista de teste; revisar ao sair do modo teste
    'payments_live': False,
    'payments_real_since': '',
    'payout_provider': 'manual',              # envio do repasse ao proprietário ('manual' = equipe paga e marca como pago)
    # ---- Energia do console (ver services/console_power.py). Valem junto com o cadastro de cada console.
    'console_standby_enabled': True,          # hibernar ao fim da sessão e quando o console ficar ocioso
    'keep_awake_for_next_enabled': True,      # não hibernar se houver reserva começando em breve (keep_awake_minutes do console)
    'prewake_enabled': True,                  # preparar (acordar + abrir o jogo) antes do início
    'prep_lead_minutes': 5,                   # quantos minutos antes do início a preparação começa
    'game_detect_max_tiles': 5,               # abrir o jogo pelo menu: quantos ícones (últimos jogos usados) percorrer no máximo
    # ---- Jogos: direitos de imagem e licença comercial. Desligado (padrão): campos ocultos e a venda não exige licença.
    'game_image_rights_enabled': False,
    # ---- Catálogo: média de avaliações nos cards e na página do jogo.
    'catalog_ratings_enabled': True,
    # ---- Empresa e contato (usados nos termos, na política de privacidade e no rodapé).
    'company_legal_name': 'timedefora',       # razão social ou nome civil exibido nos termos
    'company_document': '',                   # CNPJ ou CPF da operadora (obrigatório antes da operação)
    'company_address': '',                    # endereço completo da sede/fornecedor
    'support_email': '',                      # e-mail monitorado do suporte (nunca nao-responda@)
    'privacy_email': '',                      # canal de privacidade/LGPD (se vazio, usa support_email)
    'dpo_contact': '',                        # identificação e contato do encarregado/DPO (LGPD)
    'instagram_handle': 'timedeforaof',       # Instagram do rodapé (sem @; vazio oculta)
    # ---- Proprietários
    'owner_sale_email_enabled': True,         # e-mail ao proprietário a cada venda concluída e repasse enviado
    'owner_payout_sla_text': 'após o prazo vigente contado da aprovação do pagamento e pelo menos 24 horas após o encerramento da sessão, por Pix manual da equipe',
}

# Parâmetros expostos ao público (para a interface esconder o que estiver desligado).
PUBLIC_FLAGS = ('sales_paused', 'sales_paused_reason', 'signup_enabled', 'google_login_enabled', 'queue_mode_enabled',
                'scheduled_mode_enabled', 'coupons_enabled', 'keyboard_mouse_enabled', 'controls_menu_enabled', 'public_streams_enabled',
                'spectator_mode_enabled', 'support_tickets_enabled', 'streamer_applications_enabled', 'share_button_enabled', 'card_payments_enabled', 'disabled_platforms',
                'game_image_rights_enabled', 'catalog_ratings_enabled', 'instagram_handle', 'owner_share_bps', 'support_hours_text',
                'min_download_mbps', 'max_rtt_ms', 'max_jitter_ms', 'max_packet_loss_pct', 'payout_provider', 'owner_payout_sla_text', 'payout_delay_days')


def disabled_platforms(conn) -> list[str]:
    v = get_settings(conn).get('disabled_platforms') or []
    return [str(x) for x in v] if isinstance(v, list) else []


def require_enabled(conn, key: str, message: str) -> None:
    """Bloqueia a ação quando o parâmetro estiver desligado (409 feature_disabled)."""
    from ..core.errors import AppError
    # Action gates always re-read; a caller's public read snapshot is not authority.
    with without_settings_snapshot():
        enabled = get_settings(conn).get(key, True)
    if not enabled:
        raise AppError(409, 'feature_disabled', message)


@dataclass
class _SettingsSnapshot:
    conn: object = None
    values: dict | None = None
    generation: int = -1
    ttl: float = 0.0      # >0: cache de thread de worker, independente da conexão (use_worker_settings_cache)
    stamp: float = 0.0
    lock: object = field(default_factory=threading.RLock)


_snapshot: ContextVar[_SettingsSnapshot | None] = ContextVar('settings_snapshot', default=None)
_generation = 0
_generation_lock = threading.Lock()


def settings_generation() -> int:
    """Epoca local de salvamentos de parametros; caches derivados incluem-na na chave."""
    return _generation


def invalidate_settings_snapshots() -> None:
    """Invalidate process-local in-flight read snapshots after a committed save.

    Only an epoch is global, never settings data. In other processes, request snapshots
    start each read operation afresh, and worker-thread caches (use_worker_settings_cache)
    see the save after at most their TTL.
    """
    global _generation
    with _generation_lock:
        _generation += 1


@contextmanager
def without_settings_snapshot():
    """Writes and action gates must see the current transaction's settings."""
    token = _snapshot.set(None)
    try:
        yield
    finally:
        _snapshot.reset(token)


@contextmanager
def settings_snapshot():
    """Lê os parâmetros uma vez só dentro do bloco, para trechos que consultam o mesmo valor
    várias vezes (catálogo, validação de cupom). O bloco só pode ler parâmetros: nunca envolva
    quem os grava."""
    # Nested read helpers reuse the outer read operation, never extend its lifetime.
    if _snapshot.get() is not None:
        yield
        return
    token = _snapshot.set(_SettingsSnapshot())
    try:
        yield
    finally:
        _snapshot.reset(token)


def worker_settings_ttl() -> float:
    """WORKER_SETTINGS_CACHE_SECONDS (padrão 10; 0 desliga). Só threads de worker usam; ver use_worker_settings_cache."""
    try:
        value = float(os.getenv('WORKER_SETTINGS_CACHE_SECONDS', '10'))
    except ValueError:
        return 10.0
    return value if value == value and 0 <= value <= 60 else 10.0


def use_worker_settings_cache(ttl: float | None = None) -> None:
    """Chamar no início da thread de um worker de segundo plano: leituras repetidas dos parâmetros por ciclo
    (a cada 2-15 s) passam a reutilizar o valor por até `ttl` s. Salvar parâmetros neste processo invalida na hora
    (invalidate_settings_snapshots); em outro processo o atraso máximo é o ttl. Portões de ação usam
    without_settings_snapshot e continuam lendo o banco. O contexto é da thread: não afeta requisições HTTP."""
    ttl = worker_settings_ttl() if ttl is None else ttl
    if ttl > 0:
        _snapshot.set(_SettingsSnapshot(ttl=ttl))


def get_settings(conn) -> dict:
    cache = _snapshot.get()
    if cache is None:
        return _read_settings(conn)
    with cache.lock:
        generation = _generation
        if cache.ttl:
            if cache.values is not None and cache.generation == generation and time.monotonic() - cache.stamp < cache.ttl:
                return deepcopy(cache.values)
            out = _read_settings(conn)
            # Chaves internas ('_...', ex.: geração das concessões operacionais) mudam por outros processos/threads
            # e sustentam exclusão mútua: nunca ficam no cache temporal; use get_internal_setting().
            cache.generation, cache.stamp = generation, time.monotonic()
            cache.values = {k: v for k, v in deepcopy(out).items() if not k.startswith('_')}
            return out
        if cache.conn is conn and cache.generation == generation and cache.values is not None:
            return deepcopy(cache.values)
        out = _read_settings(conn)
        # Capture epoch before SELECT: a concurrent save during the query must
        # not make an older result valid for the new generation.
        cache.conn, cache.generation, cache.values = conn, generation, deepcopy(out)
        return out


def get_internal_setting(conn, key: str, default=None):
    """Valor de chave interna ('_...') sempre atual: em thread com cache temporal de worker lê o banco
    (uma linha); nos demais casos segue get_settings (snapshot da requisição ou leitura direta)."""
    cache = _snapshot.get()
    if cache is not None and cache.ttl:
        row = conn.execute('select value from global_settings where key=%s', (key,)).fetchone()
        return row['value'] if row else default
    return get_settings(conn).get(key, default)


def _read_settings(conn) -> dict:
    out = deepcopy(DEFAULTS)
    for r in conn.execute('select key, value from global_settings').fetchall():
        if r['key'] != 'wake_on_reservation_enabled':  # legado sem efeito e sem exposição
            out[r['key']] = r['value']
    return out
