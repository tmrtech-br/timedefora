"""LocaPlay API — FastAPI + PostgreSQL/Supabase."""
import logging
import uuid
from uvicorn.logging import AccessFormatter
from contextlib import asynccontextmanager
from time import monotonic

from fastapi import Depends, FastAPI, Request
from starlette.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from psycopg import DataError, OperationalError
from psycopg_pool import PoolTimeout
from psycopg.errors import (CheckViolation, ExclusionViolation, IdleInTransactionSessionTimeout, LockNotAvailable,
                            QueryCanceled)

from .config import settings
from .core.context import actor_id_var, actor_ip_var, bind_route_context, client_signed_var, request_id_var, route_var
from .core import polling_gate
from .core.db import audit_event, close_pool, get_pool, is_invalid_text_db_error, tx
from .core.db_egress import EgressMiddleware, flush as flush_egress_metrics
from .core.deps import CSRF_COOKIE, SESSION_COOKIE, client_ip, is_signed_client, load_principal, require_role
from .core.body_limit import BodyLimitMiddleware
from .core.booking_duration import MINIMUM_DURATION_MESSAGE
from .core.errors import AppError
from .core.json_validation import validate_json_text
from .core.text_validation import INVALID_TEXT_MESSAGE, validate_text
from .core.security import consteq, PASSWORD_MAX_LENGTH, PASSWORD_MAX_LENGTH_MESSAGE
from .gamebridge import CONTRACT_VERSION
from .routers import admin, admin_popups, ai_admin, ai_chat as ai_chat_routes, auth, catalog, console_profiles, db_connections as db_connections_routes, launch_scripts, maintenance as maintenance_routes, me, owner, play, psn_accounts, streamer_applications, streamer_portal, title_suggestions
from .routers.me import MEDIA_DIR
from .services import diagnostics, maintenance, payments

log = logging.getLogger('locaplay')

# Uvicorn configura seus handlers antes de importar a aplicação. Preserva os
# handlers e a retenção existentes, acrescentando data e hora ao access log.
def _configure_access_logging():
    for handler in logging.getLogger('uvicorn.access').handlers:
        handler.setFormatter(AccessFormatter(
            '%(asctime)s %(levelprefix)s %(client_addr)s - "%(request_line)s" %(status_code)s',
            datefmt='%Y-%m-%d %H:%M:%S', use_colors=False))


_configure_access_logging()
SLOW_REQUEST_SECONDS = 1.0
CSRF_EXEMPT_PREFIXES = ('/webhooks/', '/agents/')

MAINTENANCE_OPEN = {
    ('POST', '/auth/login'), ('POST', '/auth/logout'), ('POST', '/auth/mfa/verify'),
    ('GET', '/auth/google/status'), ('GET', '/auth/google/start'), ('GET', '/auth/google/callback'),
    ('GET', '/maintenance'), ('GET', '/health'), ('GET', '/net/ping'),
    ('POST', '/webhooks/mercadopago'), ('POST', '/webhooks/stripe'), ('POST', '/agents/heartbeat'), ('POST', '/agents/operational-leases/renew'),
    ('POST', '/agents/multiplayer-gate/signal'),
}


def _maintenance_status():
    # A single read needs neither audit context nor the user lifecycle barrier.
    # Keep it uncached: committed changes from every API process are visible.
    started = monotonic()
    with get_pool().connection() as conn:
        entered = monotonic()
        try:
            return maintenance.status(conn)
        finally:
            log.debug('maintenance_probe connection_enter_ms=%.3f query_ms=%.3f',
                      (entered - started) * 1000, (monotonic() - entered) * 1000)


def _timed_maintenance_status(queued_at, probe=None):
    started = monotonic()
    try:
        return (probe or _maintenance_status)()
    finally:
        log.debug('maintenance_dispatch thread_queue_ms=%.3f service_ms=%.3f',
                  (started - queued_at) * 1000, (monotonic() - started) * 1000)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.validate()
    diagnostics.configure_api_log()
    log.warning('Política SSRF estrita para ConsoleAgent: agentes em loopback/LAN exigem '
                'origem e CIDR explícitos em AGENT_ENDPOINT_ALLOWLIST no ambiente do backend; '
                'confirme a configuração antes do rollout. Consulte backend/docs/CONF05_ROLLOUT.md.')
    get_pool()
    from .services import mel0049_gate
    mel0049_gate.api_restarted()
    payments.validate_payment_environment()
    if settings.threadpool_max_threads:
        import anyio.to_thread
        anyio.to_thread.current_default_thread_limiter().total_tokens = settings.threadpool_max_threads
    worker = None
    if settings.run_worker:
        from .worker import WorkerThread
        worker = WorkerThread()
        worker.start()
    try:
        yield
    finally:
        try:
            if worker:
                worker.stop()
        finally:
            close_pool()
            flush_egress_metrics()


def _harden_public_endpoints() -> bool:
    """Expose HTTP documentation only in explicitly local development environments."""
    return settings.env.strip().lower() not in ('development', 'dev', 'local', 'test')


def _public_health_details() -> bool:
    """CONF-07: public health is minimal unless a local test environment opts in.

    Loopback is deliberately not trusted: tunnelled traffic also arrives as 127.0.0.1.
    """
    return settings.health_public_details and settings.env.strip().lower() in (
        'development', 'dev', 'local', 'test', 'qa')


# Só JSON, mídia e downloads saem daqui: nada precisa carregar sub-recurso nem ser emoldurado.
API_CSP = "default-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"


app = FastAPI(title='LocaPlay API', version='1.0.0', lifespan=lifespan,
              dependencies=[Depends(bind_route_context), Depends(validate_json_text)],
              docs_url=None if _harden_public_endpoints() else '/docs',
              openapi_url=None if _harden_public_endpoints() else '/openapi.json', redoc_url=None)
# Teto global do corpo HTTP (SEC: BUG-0109/achado 2). Registrado primeiro = mais interno: o 413 passa pelo CORS e
# pelos cabeçalhos de segurança, e o corpo nunca é lido/parseado além do teto. Exceções: core/body_limit.py.
app.add_middleware(BodyLimitMiddleware, max_body_bytes=settings.max_request_body_bytes)
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_credentials=True,
                   allow_methods=['GET', 'POST', 'PUT', 'PATCH', 'DELETE'],
                   allow_headers=['Content-Type', 'X-CSRF-Token', 'X-Input-Token'])


def pool_unavailable_response(request: Request):
    request.state.video_failure_origin = 'db_pool'
    response = JSONResponse({'code': 'db_pool_exhausted',
                             'detail': 'Banco temporariamente ocupado. Tente novamente em instantes.'},
                            status_code=503, headers={'Retry-After': '1', 'Cache-Control': 'no-store'})
    origin = request.headers.get('origin')
    if origin in settings.cors_origins:
        response.headers['Access-Control-Allow-Origin'] = origin
        response.headers['Access-Control-Allow-Credentials'] = 'true'
        response.headers['Vary'] = 'Origin'
    return response


@app.exception_handler(PoolTimeout)
async def pool_timeout_handler(request: Request, exc: PoolTimeout):
    if settings.db_pool_http_503:
        return pool_unavailable_response(request)
    return await unhandled(request, exc)


def _secure_response(response, rid: str, path: str):
    """Cabeçalhos de toda resposta da API, inclusive as recusas antecipadas do middleware."""
    response.headers['X-Request-ID'] = rid[:64]
    response.headers['X-Content-Type-Options'] = 'nosniff'
    response.headers['X-Frame-Options'] = 'DENY'
    response.headers['Referrer-Policy'] = 'strict-origin-when-cross-origin'
    # A API responde direto (api.*) sem passar pelos cabeçalhos do Next. O Swagger local precisa de scripts.
    response.headers['Permissions-Policy'] = 'camera=(), microphone=(), geolocation=()'
    if not (app.docs_url and path.startswith(app.docs_url)):
        response.headers['Content-Security-Policy'] = API_CSP
    response.headers['Cache-Control'] = response.headers.get('Cache-Control', 'no-store')
    if settings.cookie_secure:
        response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'
    return response


@app.middleware('http')
async def security_middleware(request: Request, call_next):
    raw_rid = request.headers.get('x-request-id') or ''
    try:
        validate_text(raw_rid)
    except AppError:
        raw_rid = ''
    rid = raw_rid or uuid.uuid4().hex
    request_id_var.set(rid[:64])
    actor_ip_var.set(client_ip(request))
    client_signed_var.set(is_signed_client(request))
    actor_id_var.set(None)
    route_var.set(None)
    request.state.principal = None
    path = request.url.path
    # Card 539: respostas iguais para todos, que não usam o usuário; consultar a sessão só gastaria conexão.
    skips_principal = request.method == 'GET' and path in ('/net/ping', '/maintenance')
    token = request.cookies.get(SESSION_COOKIE)
    if request.method not in ('GET', 'HEAD', 'OPTIONS') and not path.startswith(CSRF_EXEMPT_PREFIXES):
        origin = request.headers.get('origin')
        if origin and origin not in settings.cors_origins:
            return _secure_response(
                JSONResponse({'detail': 'Origem não permitida.', 'code': 'bad_origin'}, status_code=403), rid, path)
        if token:
            header, cookie = request.headers.get('x-csrf-token'), request.cookies.get(CSRF_COOKIE)
            if not header or not cookie or not consteq(header, cookie):
                return _secure_response(JSONResponse(
                    {'detail': 'Falha na verificação CSRF. Recarregue a página.', 'code': 'csrf'}, status_code=403), rid, path)
    if token and request.method == 'GET' and path == '/features':
        # Sem manutenção ativa o usuário não muda nada nesta resposta (só o superadmin passa pela manutenção).
        skips_principal = (await run_in_threadpool(maintenance.cached_status))['state'] != 'active'
    if token and not skips_principal:
        # Acesso síncrono ao pool: no event loop congelaria o servidor inteiro enquanto espera conexão.
        p = await run_in_threadpool(load_principal, token)
        request.state.principal = p
        if p:
            actor_id_var.set(p.user_id)
    principal = request.state.principal
    superadmin = principal and principal.maintenance_access
    superadmin_mfa_session = principal and principal.has('superadmin') and (
        (request.method, path) == ('GET', '/me/session') or
        (not principal.mfa_enabled and request.method == 'POST' and path in ('/me/mfa/setup', '/me/mfa/confirm'))
    )
    current = None
    if not (superadmin or superadmin_mfa_session) and request.method != 'OPTIONS' and (request.method, path) not in MAINTENANCE_OPEN:
        # Leituras muito consultadas pelas telas aceitam o estado guardado por poucos segundos.
        cheap = request.method == 'GET' and path in ('/me/queues', '/features')
        probe = maintenance.cached_status if cheap else None
        current = await run_in_threadpool(_timed_maintenance_status, monotonic(), probe)
    if current and current['state'] == 'active':
        request.state.video_failure_origin = 'maintenance'
        if request.method == 'GET' and path == '/me/session':
            response = JSONResponse({'authenticated': bool(principal)})
        else:
            response = JSONResponse({
                'code': 'maintenance', 'detail': current['message'],
                'ends_at': current['ends_at'], 'overdue': current['overdue'],
            }, status_code=503)
        # A resposta ? criada fora do middleware CORS do FastAPI.
        origin = request.headers.get('origin')
        if origin in settings.cors_origins:
            response.headers['Access-Control-Allow-Origin'] = origin
            response.headers['Access-Control-Allow-Credentials'] = 'true'
            response.headers['Vary'] = 'Origin'
    else:
        response = await call_next(request)
    _secure_response(response, rid, path)
    return response


def _busy_response(request: Request):
    # 429 e não 5xx: é só excesso de pedidos; a tela tenta de novo no próximo ciclo.
    response = JSONResponse({'detail': 'Muita gente agora. Vamos tentar de novo em instantes.', 'code': 'busy'},
                            status_code=429, headers={'Retry-After': '5'})
    # Criada por fora do security_middleware e do CORS: os cabeçalhos entram aqui.
    origin = request.headers.get('origin')
    if origin in settings.cors_origins:
        response.headers['Access-Control-Allow-Origin'] = origin
        response.headers['Access-Control-Allow-Credentials'] = 'true'
        response.headers['Vary'] = 'Origin'
    _secure_response(response, uuid.uuid4().hex, request.url.path)
    return response


# Card 539: registrado depois do security_middleware para ficar POR FORA dele: quem espera a vez não consultou
# sessão nem manutenção e não segura conexão.
@app.middleware('http')
async def polling_gate_middleware(request: Request, call_next):
    entry = polling_gate.gate_for(request.method, request.url.path)
    if entry is None:
        return await call_next(request)
    gate, urgent = entry
    if not await gate.acquire(urgent, polling_gate.WAIT_SECONDS):
        return _busy_response(request)
    try:
        return await call_next(request)
    finally:
        gate.release(urgent)


# Registrado depois do security_middleware para ficar por fora e medir a requisição inteira.
# Só registra método, modelo da rota, status e duração: nada de URL real, IP ou cabeçalhos.
@app.middleware('http')
async def slow_request_middleware(request: Request, call_next):
    started = monotonic()
    status = 500
    try:
        try:
            response = await call_next(request)
        except PoolTimeout:
            # Autenticação/manutenção também adquirem conexão fora das rotas.
            if not settings.db_pool_http_503:
                raise
            response = pool_unavailable_response(request)
        status = response.status_code
        return response
    finally:
        elapsed = monotonic() - started
        if request.method == 'POST' and request.url.path.startswith('/sessions/') and request.url.path.endswith('/webrtc'):
            origin = getattr(request.state, 'video_failure_origin', 'unknown' if status == 503 else 'none')
            log.info('event=webrtc.request status=%d origin=%s duration_ms=%d',
                     status, origin, round(elapsed * 1000))
        route = getattr(request.scope.get('route'), 'path', None)
        if (request.method, route) in {('GET', '/sessions/{sid}/webrtc-config'),
                                      ('POST', '/sessions/{sid}/video-ready')}:
            log.info('event=video.request etapa=%s status=%d duration_ms=%d',
                     'config' if request.method == 'GET' else 'video_ready', status, round(elapsed * 1000))
        if elapsed >= SLOW_REQUEST_SECONDS:
            route = getattr(request.scope.get('route'), 'path', None) or '<unmatched>'
            log.warning('Requisição lenta: method=%s route=%s status=%d duration_ms=%d',
                        request.method, route, status, round(elapsed * 1000))


def _record_capacity_rejection(path, error):
    with tx() as conn:
        audit_event(conn, 'agent.capacity_rejected', 'console_agents', error.extra.get('agent_id'),
                    details={'path': path, 'code': error.code, **error.extra})


@app.exception_handler(AppError)
async def app_error(request: Request, exc: AppError):
    if exc.status == 503:
        request.state.video_failure_origin = exc.code if exc.code in ('video_unavailable', 'db_pool_exhausted', 'agent_restart_pending') else 'application'
    try:
        validate_text((exc.message, exc.code, exc.extra))
    except AppError:
        return _invalid_text_response()
    if exc.code in ('agent_capacity', 'agent_runtime_capacity') and request.method != 'GET':
        await run_in_threadpool(_record_capacity_rejection, request.url.path, exc)
        if exc.code == 'agent_runtime_capacity':
            log.error('Capacidade garantida indisponível: %s', exc.extra)
    headers = {'Retry-After': str(exc.extra['retry_after'])} if 'retry_after' in exc.extra else None
    return JSONResponse({'detail': exc.message, 'code': exc.code, **exc.extra}, status_code=exc.status, headers=headers)


# Campos de dinheiro e limite de cupom/streamer (card 499): a mensagem diz o que corrigir.
NUMBER_FIELDS = {'commission_bps', 'discount_value', 'max_redemptions', 'per_user_limit', 'expected_amount_cents'}
NUMBER_MESSAGE = 'Use um número inteiro, sem letras, não negativo e dentro do limite.'


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    fields = {}
    for e in exc.errors():
        loc = [str(x) for x in e['loc'] if x not in ('body', 'query', 'path')]
        try:
            validate_text(loc)
        except AppError:
            return _invalid_text_response()
        if (loc and loc[-1] in ('password', 'password_confirm', 'current_password',
                               'new_password', 'new_password_confirm')
                and e['type'] == 'string_too_long'
                and e.get('ctx', {}).get('max_length') == PASSWORD_MAX_LENGTH):
            fields['.'.join(loc)] = PASSWORD_MAX_LENGTH_MESSAGE
            continue
        if (loc and loc[-1] in ('minutes', 'min_minutes')
                and e['type'] == 'greater_than_equal' and e.get('ctx', {}).get('ge') == 10):
            fields['.'.join(loc)] = MINIMUM_DURATION_MESSAGE
            continue
        if loc and loc[-1] in NUMBER_FIELDS and e['type'] != 'missing':
            fields['.'.join(loc)] = NUMBER_MESSAGE
            continue
        fields['.'.join(loc) or 'request'] = 'Valor inválido.' if e['type'] != 'missing' else 'Campo obrigatório.'
    detail = MINIMUM_DURATION_MESSAGE if MINIMUM_DURATION_MESSAGE in fields.values() else 'Verifique os dados enviados.'
    return JSONResponse({'detail': detail, 'code': 'validation_error', 'fields': fields}, status_code=422)


def _invalid_text_response():
    return JSONResponse({'detail': INVALID_TEXT_MESSAGE, 'code': 'validation_error'}, status_code=422)


@app.exception_handler(UnicodeEncodeError)
async def unicode_encode_error(request: Request, exc: UnicodeEncodeError):
    # Transações gerenciadas já foram desfeitas ao propagar a exceção até aqui.
    # Nunca usar str/repr(exc), que podem revelar a entrada original.
    route = getattr(request.scope.get('route'), 'path', None) or '<unmatched>'
    log.warning('Falha de codificação: type=UnicodeEncodeError route=%s', route)
    return _invalid_text_response()


@app.exception_handler(DataError)
async def db_data_error(request: Request, exc: DataError):
    if not is_invalid_text_db_error(exc):
        return await unhandled(request, exc)
    # Transações gerenciadas já foram desfeitas ao propagar a exceção até aqui.
    # Nunca usar str/repr(exc), que podem revelar a entrada original.
    route = getattr(request.scope.get('route'), 'path', None) or '<unmatched>'
    log.warning('Falha de codificação: type=%s route=%s', type(exc).__name__, route)
    return _invalid_text_response()


@app.exception_handler(LockNotAvailable)
@app.exception_handler(IdleInTransactionSessionTimeout)
@app.exception_handler(QueryCanceled)
@app.exception_handler(OperationalError)
async def db_busy_error(request: Request, exc: Exception):
    """lock_timeout, timeout de ociosidade, statement_timeout ou sessão encerrada pelo servidor: o pedido pode
    ser repetido (a transação já foi desfeita). Mesmo contrato do webhook do Mercado Pago. Nunca expõe str(exc)."""
    route = getattr(request.scope.get('route'), 'path', None) or '<unmatched>'
    log.warning('Banco indisponível/ocupado: type=%s sqlstate=%s route=%s request_id=%s', type(exc).__name__,
                getattr(exc, 'sqlstate', None), route, request_id_var.get())
    response = JSONResponse({'detail': 'Banco temporariamente ocupado. Tente novamente em instantes.',
                             'code': 'retry_later'}, status_code=503,
                            headers={'Retry-After': '1', 'Cache-Control': 'no-store'})
    origin = request.headers.get('origin')
    if origin in settings.cors_origins:
        response.headers['Access-Control-Allow-Origin'] = origin
        response.headers['Access-Control-Allow-Credentials'] = 'true'
        response.headers['Vary'] = 'Origin'
    return response


@app.exception_handler(CheckViolation)
@app.exception_handler(ExclusionViolation)
@app.exception_handler(Exception)
async def unhandled(request: Request, exc: Exception):
    profile_errors = {
        'recognition_in_progress': 'Aguarde o reconhecimento terminar antes de retirar o aparelho da manutenção.',
        'profile_device_busy': 'Resolva as reservas e aguarde o aparelho ficar ocioso.',
        'profile_not_enabled': 'O perfil deste aparelho ainda não está habilitado.',
        'stale_profile_material': 'O perfil mudou. Reconheça e teste o jogo novamente.',
        'profile_reassociation_requires_review': 'A associação física deste aparelho exige revisão da equipe.',
    }
    if isinstance(exc, (CheckViolation, ExclusionViolation)) and exc.diag.message_primary in profile_errors:
        code = exc.diag.message_primary
        return JSONResponse({'detail': profile_errors[code], 'code': code}, status_code=409)
    if isinstance(exc, CheckViolation) and exc.diag.message_primary == 'Existe uma operação pendente para a conta PSN.':
        return JSONResponse({'detail': 'Retome a operação pendente em Contas PSN antes de vincular esta conta.',
                             'code': 'psn_operation_pending'}, status_code=409)
    log.exception('Erro não tratado (request_id=%s)', request_id_var.get())
    return JSONResponse({'detail': 'Erro interno. Tente novamente.', 'code': 'internal_error', 'request_id': request_id_var.get()},
                        status_code=500)


def _health_diagnostics():
    db_ok = True
    try:
        with get_pool().connection() as c:
            c.execute('select 1')
    except Exception:  # noqa: BLE001
        db_ok = False
    live = db_ok and payments.live_mode_now()
    return {'status': 'ok' if db_ok else 'degraded', 'database': db_ok, 'env': settings.env,
            'payment_provider': 'mercadopago' if live else 'simulated', 'payments_simulated': not live,
            'email_provider': settings.email_provider, 'gamebridge_contract': CONTRACT_VERSION,
            'real_consoles_validated': False}


@app.get('/health')
def health():
    details = _health_diagnostics()
    if _public_health_details():
        return details
    # Keep probe state and the frontend's simulated-payment warning accurate.
    return {key: details[key] for key in ('status', 'database', 'payments_simulated')}


@app.get('/admin/health', dependencies=[Depends(require_role('admin'))])
def admin_health():
    return _health_diagnostics()


for r in (auth.router, me.router, catalog.router, play.router, streamer_portal.router, streamer_applications.public, streamer_applications.admin, streamer_applications.reasons, admin.router, ai_admin.router, ai_chat_routes.router, psn_accounts.router, owner.router,
          launch_scripts.owner_router, launch_scripts.admin_router, console_profiles.owner_router,
          console_profiles.admin_router, maintenance_routes.router, db_connections_routes.router, title_suggestions.router, admin_popups.router):
    app.include_router(r)

class _MediaStaticFiles(StaticFiles):
    """Serve mídia estática com cache privado em 200/304 (UUID imutável) e sem cache em erros."""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers.setdefault('Cache-Control', 'private, max-age=3600')
        return response


MEDIA_DIR.mkdir(parents=True, exist_ok=True)
app.mount('/media', _MediaStaticFiles(directory=str(MEDIA_DIR)), name='media')

# Outer ASGI layer includes security/maintenance queries and sync threadpool work.
app.add_middleware(EgressMiddleware)
