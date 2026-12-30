"""Dependências FastAPI: usuário autenticado, papéis (RBAC), MFA administrativo, CSRF."""
import hashlib
import hmac
import ipaddress
import time
from dataclasses import dataclass, field

from fastapi import Depends, Request

from ..config import settings
from . import timeutil
from .context import actor_id_var
from .db import get_pool
from .errors import AppError, forbidden, unauthorized
from .permissions import action_key, effective_permissions_sql, is_allowed, route_menu
from .security import sha256

SESSION_COOKIE = 'lp_session'
CSRF_COOKIE = 'lp_csrf'
STAFF_ROLES = {'operator', 'admin', 'superadmin'}
ROLE_RANK = {'client': 0, 'operator': 1, 'admin': 2, 'superadmin': 3}


@dataclass
class Principal:
    user_id: str
    session_id: str
    username: str
    full_name: str
    email: str
    status: str
    email_verified: bool
    roles: set[str] = field(default_factory=set)
    mfa_enabled: bool = False
    mfa_verified: bool = False
    permissions: dict[str, bool] = field(default_factory=dict)

    @property
    def is_staff(self) -> bool:
        return bool(self.roles & STAFF_ROLES)

    def has(self, minimum: str) -> bool:
        return any(ROLE_RANK.get(r, -1) >= ROLE_RANK[minimum] for r in self.roles)

    @property
    def maintenance_access(self) -> bool:
        return self.has('superadmin') and (
            not settings.require_admin_mfa or (self.mfa_enabled and self.mfa_verified)
        )


def load_principal(token: str | None) -> Principal | None:
    if not token:
        return None
    with get_pool().connection() as conn:
        row = conn.execute(
            """select s.id sid, s.mfa_verified_at, s.last_seen_at, u.*,
                      """ + effective_permissions_sql('u.id') + """ permissions,
                      exists(select 1 from mfa_factors f where f.user_id=u.id and f.confirmed_at is not null and f.disabled_at is null) mfa_enabled,
                      coalesce((select array_agg(r.code) from role_assignments ra join roles r on r.id=ra.role_id
                                where ra.user_id=u.id and ra.revoked_at is null), '{}') roles
               from auth_sessions s join users u on u.id=s.user_id
               where s.token_hash=%s and s.revoked_at is null and s.expires_at > %s and u.deleted_at is null""",
            (sha256(token), timeutil.now())).fetchone()
        if not row or row['status'] in ('suspended', 'deleted'):
            return None
        if (timeutil.now() - row['last_seen_at']).total_seconds() > 300:
            conn.execute('update auth_sessions set last_seen_at=%s where id=%s', (timeutil.now(), row['sid']))
    return Principal(user_id=str(row['id']), session_id=str(row['sid']), username=row['username'],
                     full_name=row['full_name'], email=row['email'], status=row['status'],
                     email_verified=row['email_verified_at'] is not None, roles=set(row['roles']),
                     mfa_enabled=row['mfa_enabled'], mfa_verified=row['mfa_verified_at'] is not None,
                     permissions=row['permissions'])


def optional_user(request: Request) -> Principal | None:
    p = getattr(request.state, 'principal', None)
    if p:
        actor_id_var.set(p.user_id)
    return p


def current_user(p: Principal | None = Depends(optional_user)) -> Principal:
    if not p:
        raise unauthorized()
    return p


def verified_user(p: Principal = Depends(current_user)) -> Principal:
    if not p.email_verified or p.status != 'active':
        raise AppError(403, 'email_not_verified', 'Confirme seu e-mail para usar recursos pagos.')
    return p


def authorize_staff(p: Principal, minimum: str, method: str, path: str, *, require_mfa: bool = False) -> Principal:
    """Autoridade única para rotas administrativas e acessos transversais equivalentes."""
    if not p.has(minimum):
        raise forbidden()
    menu = None if p.has('superadmin') else route_menu(path)
    if not is_allowed(p.permissions, f'level:{minimum}', menu, action_key(method, path)):
        raise forbidden()
    if (settings.require_admin_mfa or require_mfa) and minimum in STAFF_ROLES:
        if not p.mfa_enabled:
            raise AppError(403, 'mfa_setup_required', 'Ative a autenticação em dois fatores para acessar o painel.')
        if not p.mfa_verified:
            raise AppError(403, 'mfa_required', 'Confirme o código de autenticação em dois fatores.')
    return p


def require_role(minimum: str):
    def dep(request: Request, p: Principal = Depends(current_user)) -> Principal:
        return authorize_staff(p, minimum, request.method, request.scope['route'].path)
    dep.minimum_role = minimum
    return dep


def _trusted_networks() -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for raw in settings.trusted_proxy_ips:
        token = str(raw).strip()
        if not token or '*' in token:
            continue
        try:
            net = ipaddress.ip_network(token, strict=False)
        except ValueError:
            continue
        if net.prefixlen == 0:
            continue
        nets.append(net)
    return nets


def _parse_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        return ipaddress.ip_address(raw.strip())
    except ValueError:
        return None


def _in_networks(addr: ipaddress.IPv4Address | ipaddress.IPv6Address,
                 networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network]) -> bool:
    return any(addr in net for net in networks)


def _signed_client_ip(request: Request) -> str | None:
    """Valida a origem assinada pelo Next; rejeição mantém o fallback legado."""
    if not settings.tdf_client_ip_secret:
        return None
    values = []
    for name in ('x-tdf-client-ip', 'x-tdf-client-ts', 'x-tdf-client-sig'):
        items = request.headers.getlist(name)
        if len(items) != 1:
            return None
        values.append(items[0])
    ip, ts, signature = values
    if (len(ip) > 45 or '%' in ip or ip != ip.strip()
            or not ts.isascii() or not ts.isdigit() or len(ts) > 12
            or len(signature) != 64 or any(c not in '0123456789abcdef' for c in signature)):
        return None
    addr = _parse_ip(ip)
    if addr is None or abs(int(time.time()) - int(ts)) > 60:
        return None
    message = f'{ip}|{ts}'.encode('utf-8')
    for secret in (settings.tdf_client_ip_secret, settings.tdf_client_ip_secret_prev):
        if secret:
            expected = hmac.new(secret.encode('utf-8'), message, hashlib.sha256).hexdigest()
            if hmac.compare_digest(expected, signature):
                return str(addr)
    return None


def is_signed_client(request: Request) -> bool:
    return _signed_client_ip(request) is not None


def client_ip(request: Request) -> str:
    """Prioriza HMAC válido; fallback XFF só percorre pares/proxies confiáveis."""
    signed_ip = _signed_client_ip(request)
    if signed_ip is not None:
        return signed_ip
    if not request.client or not request.client.host:
        return 'unknown'
    peer = request.client.host.strip()
    if not peer:
        return 'unknown'
    networks = _trusted_networks()
    if not networks:
        return peer
    peer_addr = _parse_ip(peer)
    if peer_addr is None or not _in_networks(peer_addr, networks):
        return peer
    if hasattr(request.headers, 'getlist'):
        xff = ','.join(request.headers.getlist('x-forwarded-for'))
    else:
        xff = request.headers.get('x-forwarded-for') or ''
    if not xff.strip():
        return peer
    for raw_hop in reversed(xff.split(',')):
        hop = raw_hop.strip()
        if not hop:
            continue
        addr = _parse_ip(hop)
        if addr is None:
            return peer
        if not _in_networks(addr, networks):
            return str(addr)
    return peer
