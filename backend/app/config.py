"""Configuração por variáveis de ambiente. Nenhum segredo tem valor padrão de produção."""
import ipaddress
import logging
import os
import math
import uuid
from dataclasses import dataclass, field

log = logging.getLogger(__name__)


def _bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    return default if v is None else v.strip().lower() in ('1', 'true', 'yes', 'on')


def _non_negative_int(name: str, default: int) -> int:
    """Inteiro >= 0 (0 desliga o recurso); valor inválido volta ao padrão sem ecoar o conteúdo."""
    try:
        value = int(os.getenv(name, str(default)))
        if value >= 0:
            return value
    except ValueError:
        pass
    log.warning('%s inválido; usando padrão.', name)
    return default


def _uuid_list(name: str) -> tuple[str, ...]:
    """UUIDs separados por vírgula, na forma canônica; item inválido é ignorado sem ecoar o conteúdo."""
    out = []
    for part in os.getenv(name, '').split(','):
        if not part.strip():
            continue
        try:
            out.append(str(uuid.UUID(part.strip())))
        except ValueError:
            log.warning('%s tem item inválido; ignorado.', name)
    return tuple(out)


def _positive_float(name: str, default: str) -> float:
    try:
        value = float(os.getenv(name, default))
        if math.isfinite(value) and value > 0:
            return value
    except ValueError:
        pass
    # Não registrar valor nem exceção: a variável pode conter dados sensíveis.
    log.warning('%s inválido; usando padrão.', name)
    return float(default)


def _json_list(name: str, default: list) -> list:
    import json
    raw = os.getenv(name)
    if not raw:
        return default
    try:
        v = json.loads(raw)
    except ValueError as e:
        raise RuntimeError(f'{name} inválido: esperado JSON (lista de servidores ICE).') from e
    if not isinstance(v, list):
        raise RuntimeError(f'{name} inválido: esperado uma lista.')
    return v


def _trusted_proxy_ips(raw: str) -> list[str]:
    """Extrai IPs/CIDRs explícitos de proxies confiáveis, ignorando curingas e entradas inválidas."""
    result: list[str] = []
    for part in raw.split(','):
        token = part.strip()
        if not token or '*' in token:
            continue
        try:
            net = ipaddress.ip_network(token, strict=False)
        except ValueError:
            continue
        if net.prefixlen == 0:
            continue
        result.append(str(net.network_address) if net.num_addresses == 1 else str(net))
    return result


APP_ENVS = ('development', 'dev', 'local', 'test', 'qa', 'staging', 'production')


@dataclass
class Settings:
    env: str = field(default_factory=lambda: os.getenv('APP_ENV', 'development').strip().lower())
    database_url: str = field(default_factory=lambda: os.getenv('DATABASE_URL', 'postgresql://postgres@localhost:5432/locaplay'))
    # Tamanho máximo do pool de conexões PostgreSQL (psycopg_pool.ConnectionPool).
    # Padrão 10; ajuste via DB_POOL_MAX_SIZE conforme o limite de conexões do banco/pooler.
    db_pool_max_size: int = field(default_factory=lambda: max(2, int(os.getenv('DB_POOL_MAX_SIZE', '10'))))
    # 10 gerais + 2 reservadas por processo: reduzir consultas antes de elevar o total.
    # Dimensionar ambos considerando workers e o limite de conexões do banco/pooler.
    db_heartbeat_pool_max_size: int = field(default_factory=lambda: max(1, int(os.getenv('DB_HEARTBEAT_POOL_MAX_SIZE', '2'))))
    # psycopg não tem overflow: max_size é o teto absoluto por pool/processo.
    db_pool_timeout: float = field(default_factory=lambda: _positive_float('DB_POOL_TIMEOUT', '30'))
    db_heartbeat_pool_timeout: float = field(default_factory=lambda: _positive_float('DB_HEARTBEAT_POOL_TIMEOUT', '30'))
    # Rede de segurança por transação (SET LOCAL no início de tx()): uma thread/cliente parado não pode segurar
    # locks indefinidamente. Valores em ms; 0 desliga. Funciona também atrás do pooler em modo transação.
    db_tx_idle_timeout_ms: int = field(default_factory=lambda: _non_negative_int('DB_TX_IDLE_TIMEOUT_MS', 60000))
    db_tx_lock_timeout_ms: int = field(default_factory=lambda: _non_negative_int('DB_TX_LOCK_TIMEOUT_MS', 15000))
    # Transação aberta há mais de N s gera log com o handler que a abriu (0 desliga).
    db_tx_slow_log_seconds: int = field(default_factory=lambda: _non_negative_int('DB_TX_SLOW_LOG_SECONDS', 20))
    # Opcional: teto de threads do anyio (0 = padrão da biblioteca). Mantê-lo próximo do pool evita fila de threads
    # esperando conexão; só ligar após medir (afeta também rotas sem banco).
    threadpool_max_threads: int = field(default_factory=lambda: _non_negative_int('THREADPOOL_MAX_THREADS', 0))
    db_pool_http_503: bool = field(default_factory=lambda: _bool('DB_POOL_HTTP_503', False))
    db_pool_metrics: bool = field(default_factory=lambda: _bool('DB_POOL_METRICS', False))
    # Agregação local opt-in; não envia métricas/consultas ao Supabase.
    db_egress_metrics: bool = field(default_factory=lambda: _bool('DB_EGRESS_METRICS', False))
    # Chave usada para HMAC de códigos e criptografia AES-GCM de segredos (32+ bytes, base64 ou texto).
    secret_key: str = field(default_factory=lambda: os.getenv('APP_SECRET_KEY', ''))
    # Chaves dedicadas: manter versões antigas enquanto existirem bloqueios nessa versão.
    deletion_email_hmac_keys: str = field(default_factory=lambda: os.getenv('DELETION_EMAIL_HMAC_KEYS', ''), repr=False)
    deletion_email_hmac_version: str = field(default_factory=lambda: os.getenv('DELETION_EMAIL_HMAC_VERSION', 'v1'))
    frontend_url: str = field(default_factory=lambda: os.getenv('FRONTEND_URL', 'http://localhost:3000'))
    api_public_url: str = field(default_factory=lambda: os.getenv('API_PUBLIC_URL', 'http://localhost:8000'))
    cors_origins: list[str] = field(default_factory=lambda: [o.strip() for o in os.getenv('CORS_ORIGINS', 'http://localhost:3000').split(',') if o.strip()])
    # Teto padrão (bytes) do corpo de qualquer requisição HTTP; acima disso a API responde 413 sem ler o resto.
    # Rotas de upload têm tetos próprios em app/core/body_limit.py (BODY_LIMIT_EXCEPTIONS). Mínimo de 1 KiB.
    max_request_body_bytes: int = field(default_factory=lambda: max(1024, int(os.getenv('MAX_REQUEST_BODY_BYTES') or '65536')))
    trusted_proxy_ips: list[str] = field(default_factory=lambda: _trusted_proxy_ips(os.getenv('TRUSTED_PROXY_IPS', '')))
    tdf_client_ip_secret: str = field(default_factory=lambda: os.getenv('TDF_CLIENT_IP_SECRET', ''), repr=False)
    tdf_client_ip_secret_prev: str = field(default_factory=lambda: os.getenv('TDF_CLIENT_IP_SECRET_PREV', ''), repr=False)
    cookie_secure: bool = field(default_factory=lambda: _bool('COOKIE_SECURE', False))
    cookie_domain: str | None = field(default_factory=lambda: os.getenv('COOKIE_DOMAIN') or None)
    session_days: int = field(default_factory=lambda: int(os.getenv('SESSION_DAYS', '14')))
    # E-mail: dev (grava em dev_mailbox), smtp ou resend
    email_provider: str = field(default_factory=lambda: os.getenv('EMAIL_PROVIDER', 'dev'))
    # Só ambientes locais de teste: os guardas E2E/carga leem o diagnóstico no /health.
    health_public_details: bool = field(default_factory=lambda: os.getenv('HEALTH_PUBLIC_DETAILS', '') == '1')
    email_from: str = field(default_factory=lambda: os.getenv('EMAIL_FROM', 'timedefora <nao-responda@locaplay.local>'))
    smtp_host: str = field(default_factory=lambda: os.getenv('SMTP_HOST', ''))
    smtp_port: int = field(default_factory=lambda: int(os.getenv('SMTP_PORT', '587')))
    smtp_user: str = field(default_factory=lambda: os.getenv('SMTP_USER', ''))
    smtp_password: str = field(default_factory=lambda: os.getenv('SMTP_PASSWORD', ''))
    # Destino do aviso de cota de e-mail (80% da Brevo); vazio = superadmin mais antigo.
    alert_email: str = field(default_factory=lambda: os.getenv('ALERT_EMAIL', '').strip())
    resend_api_key: str = field(default_factory=lambda: os.getenv('RESEND_API_KEY', ''))
    # Pagamentos: simulated (somente desenvolvimento) ou mercadopago (sandbox/produção)
    payment_provider: str = field(default_factory=lambda: os.getenv('PAYMENT_PROVIDER', 'simulated'))
    mp_env: str = field(default_factory=lambda: os.getenv('MP_ENV', 'test'))
    payment_secrets_keys: str = field(default_factory=lambda: os.getenv('PAYMENT_SECRETS_KEYS', ''), repr=False)
    payment_secrets_key_version: str = field(default_factory=lambda: os.getenv('PAYMENT_SECRETS_KEY_VERSION', ''), repr=False)
    mp_access_token: str = field(default_factory=lambda: os.getenv('MP_ACCESS_TOKEN', ''))
    mp_webhook_secret: str = field(default_factory=lambda: os.getenv('MP_WEBHOOK_SECRET', ''))
    # Card 597: Stripe SOMENTE em modo teste (sk_test_). Vazio = desligado. A lista de teste nunca vem do banco.
    stripe_secret_key: str = field(default_factory=lambda: os.getenv('STRIPE_SECRET_KEY', ''), repr=False)
    stripe_webhook_secret: str = field(default_factory=lambda: os.getenv('STRIPE_WEBHOOK_SECRET', ''), repr=False)
    # Card 597 (pacote 2): segredo do endpoint de avisos das contas conectadas. Opcional: sem ele, o worker consulta.
    stripe_connect_webhook_secret: str = field(default_factory=lambda: os.getenv('STRIPE_CONNECT_WEBHOOK_SECRET', ''), repr=False)
    stripe_test_user_ids: tuple[str, ...] = field(default_factory=lambda: _uuid_list('STRIPE_TEST_USER_IDS'))
    # Google OAuth
    google_client_id: str = field(default_factory=lambda: os.getenv('GOOGLE_CLIENT_ID', ''))
    google_client_secret: str = field(default_factory=lambda: os.getenv('GOOGLE_CLIENT_SECRET', ''))
    # Worker de agendamento embutido (avisos, expiração de holds e sessões)
    run_worker: bool = field(default_factory=lambda: _bool('RUN_WORKER', True))
    psn_chiaki_import_enabled: bool = field(default_factory=lambda: _bool('PSN_CHIAKI_IMPORT_ENABLED', False))
    worker_interval_seconds: int = field(default_factory=lambda: int(os.getenv('WORKER_INTERVAL_SECONDS', '15')))
    audit_retention_enabled: bool = field(default_factory=lambda: _bool('AUDIT_RETENTION_ENABLED', False))
    # Permite vender jogos is_demo sem licença comercial (somente desenvolvimento)
    allow_demo_sales: bool = field(default_factory=lambda: _bool('ALLOW_DEMO_SALES', True))
    # Card 584: repasse de TESTE (sem Pix). Só fora de produção e só para os IDs listados; nunca vem do banco.
    test_payouts_enabled: bool = field(default_factory=lambda: _bool('TEST_PAYOUTS_ENABLED', False)
                                      # APP_ENV omitido vira development: exige que o ambiente tenha sido declarado.
                                      and bool(os.getenv('APP_ENV', '').strip()))
    test_payout_ids: tuple[str, ...] = field(default_factory=lambda: _uuid_list('TEST_PAYOUT_IDS'))
    require_admin_mfa: bool = field(default_factory=lambda: _bool('REQUIRE_ADMIN_MFA', True))
    # Vídeo do console no navegador (WebRTC): servidores STUN/TURN entregues ao navegador do jogador (JSON no formato
    # RTCIceServer[]). Em produção, inclua um TURN (ex.: coturn) para jogadores/agentes atrás de NAT restritivo.
    webrtc_ice_servers: list = field(default_factory=lambda: _json_list('WEBRTC_ICE_SERVERS', [{'urls': 'stun:stun.l.google.com:19302'}]))
    turn_enabled: bool = field(default_factory=lambda: _bool('TURN_ENABLED', False))
    cloudflare_turn_key_id: str = field(default_factory=lambda: os.getenv('CLOUDFLARE_TURN_KEY_ID', '').strip(), repr=False)
    cloudflare_turn_api_token: str = field(default_factory=lambda: os.getenv('CLOUDFLARE_TURN_API_TOKEN', '').strip(), repr=False)
    cloudflare_account_id: str = field(default_factory=lambda: os.getenv('CLOUDFLARE_ACCOUNT_ID', '').strip(), repr=False)
    cloudflare_analytics_api_token: str = field(default_factory=lambda: os.getenv('CLOUDFLARE_ANALYTICS_API_TOKEN', '').strip(), repr=False)
    turn_credential_ttl_s: int = field(default_factory=lambda: max(60, min(3600, int(os.getenv('TURN_CREDENTIAL_TTL_S') or '300'))))
    turn_monthly_limit_gb: int = field(default_factory=lambda: max(0, int(os.getenv('TURN_MONTHLY_LIMIT_GB') or '800')))
    turn_cred_rate_per_min: int = field(default_factory=lambda: max(1, int(os.getenv('TURN_CRED_RATE_PER_MIN') or '30')))
    turn_reserve_gb_per_hour: int = field(default_factory=lambda: max(1, min(48, int(os.getenv('TURN_RESERVE_GB_PER_HOUR') or '6'))))
    # Armazenamento privado de anexos do suporte (Supabase Storage, bucket privado; nunca expor no frontend/logs)
    supabase_url: str = field(default_factory=lambda: os.getenv('SUPABASE_URL', '').rstrip('/'))
    supabase_service_role_key: str = field(default_factory=lambda: os.getenv('SUPABASE_SERVICE_ROLE_KEY', ''))
    supabase_support_bucket: str = field(default_factory=lambda: os.getenv('SUPABASE_SUPPORT_BUCKET', 'support-attachments').strip() or 'support-attachments')
    support_attachments_dir: str = field(default_factory=lambda: os.getenv('SUPPORT_ATTACHMENTS_DIR', ''))

    @property
    def is_production(self) -> bool:
        return self.env == 'production'

    def validate(self) -> None:
        # CONF-01: um valor digitado errado (ex.: APP_ENV=prod) não pode cair calado no modo de testes.
        if self.env not in APP_ENVS:
            raise RuntimeError(f'APP_ENV inválido. Use um destes: {", ".join(APP_ENVS)}.')
        if self.payment_provider not in ('simulated', 'mercadopago'):
            raise RuntimeError('PAYMENT_PROVIDER inválido. Use simulated ou mercadopago.')
        if self.mp_env not in ('test', 'live'):
            raise RuntimeError('MP_ENV deve ser test ou live.')
        if len(self.secret_key) < 32:
            raise RuntimeError('APP_SECRET_KEY ausente ou curta (mínimo 32 caracteres). Veja .env.example.')
        if self.is_production:
            if self.payment_provider == 'simulated':
                raise RuntimeError('PAYMENT_PROVIDER=simulated não é permitido em produção.')
            if self.email_provider == 'dev':
                raise RuntimeError('EMAIL_PROVIDER=dev não é permitido em produção.')
            if self.allow_demo_sales:
                raise RuntimeError('ALLOW_DEMO_SALES deve ser false em produção.')
            if not self.cookie_secure:
                raise RuntimeError('COOKIE_SECURE deve ser true em produção (HTTPS).')


settings = Settings()
