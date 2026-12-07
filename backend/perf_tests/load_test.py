"""Teste de carga e stress assíncrono (asyncio + httpx) para ambiente LOCAL isolado.

Regras de segurança:
- Aborta imediatamente se o host de destino não for 127.0.0.1 ou localhost.
- Credenciais e tokens de teste apenas via variáveis de ambiente.
- Não requer dependências externas além de httpx (já presente em backend/requirements.txt).
"""
from __future__ import annotations

import argparse
import asyncio
import math
import os
import random
import statistics
import sys
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from urllib.parse import urlparse

import httpx

ALLOWED_HOSTS = {'127.0.0.1', 'localhost'}
FORBIDDEN_DOMAINS = ('timedefora.com.br', 'api.timedefora.com.br')


def assert_local_target(url: str) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    if any(dom in url.lower() for dom in FORBIDDEN_DOMAINS) or host not in ALLOWED_HOSTS:
        raise SystemExit(
            f'[ABORTADO] Alvo proibido: {url!r}. '
            'Este script só pode rodar contra 127.0.0.1 ou localhost.'
        )
    if parsed.scheme not in ('http', 'https'):
        raise SystemExit(f'[ABORTADO] Esquema inválido na URL: {url!r}')
    return url.rstrip('/')


@dataclass
class EndpointStats:
    latencies_ms: list[float] = field(default_factory=list)
    statuses: Counter[int] = field(default_factory=Counter)
    errors: Counter[str] = field(default_factory=Counter)
    pool_timeouts: int = 0

    def record(self, latency_ms: float, status: int | None = None, error: str | None = None, is_pool_timeout: bool = False) -> None:
        self.latencies_ms.append(latency_ms)
        if status is not None:
            self.statuses[status] += 1
        if error is not None:
            self.errors[error] += 1
        if is_pool_timeout:
            self.pool_timeouts += 1


def percentile(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_vals[int(k)]
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


def _is_pool_timeout(resp: httpx.Response | None, exc: Exception | None) -> bool:
    if isinstance(exc, (httpx.ReadTimeout, httpx.PoolTimeout, httpx.ConnectTimeout)):
        return True
    if resp is not None and resp.status_code >= 500:
        body = resp.text.lower()
        if 'pool' in body or 'timeout' in body or 'connection' in body:
            return True
    return False


async def _timed_request(
    client: httpx.AsyncClient,
    stats: dict[str, EndpointStats],
    label: str,
    method: str,
    path: str,
    **kwargs,
) -> httpx.Response | None:
    t0 = time.perf_counter()
    resp: httpx.Response | None = None
    try:
        resp = await client.request(method, path, **kwargs)
        dt_ms = (time.perf_counter() - t0) * 1000.0
        pool_to = _is_pool_timeout(resp, None)
        stats[label].record(dt_ms, status=resp.status_code, is_pool_timeout=pool_to)
        return resp
    except Exception as exc:  # noqa: BLE001
        dt_ms = (time.perf_counter() - t0) * 1000.0
        pool_to = _is_pool_timeout(None, exc)
        stats[label].record(dt_ms, error=type(exc).__name__, is_pool_timeout=pool_to)
        return None


async def _discover_context(
    base_url: str,
    email: str,
    password: str,
    slug_override: str,
    session_override: str,
) -> tuple[str | None, str | None, dict[str, str]]:
    """Descobre slug de jogo e cookies de autenticação para o perfil autenticado."""
    cookies: dict[str, str] = {}
    slug = slug_override or None
    sid = session_override or None

    async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
        if not slug:
            try:
                r = await client.get('/catalog/games')
                if r.status_code == 200:
                    games = r.json()
                    if isinstance(games, list) and games:
                        slug = games[0].get('slug')
            except Exception:  # noqa: BLE001
                pass

        if email and password:
            try:
                r = await client.post('/auth/login', json={'email': email, 'password': password})
                if r.status_code == 200:
                    cookies = dict(client.cookies)
                    if not sid:
                        mr = await client.get('/me/reservations')
                        if mr.status_code == 200:
                            for item in mr.json():
                                sess = item.get('session') or {}
                                if sess.get('id'):
                                    sid = str(sess['id'])
                                    break
            except Exception:  # noqa: BLE001
                pass

    return slug, sid, cookies


async def _virtual_user(
    vu_id: int,
    stop_at: float,
    base_url: str,
    slug: str | None,
    sid: str | None,
    cookies: dict[str, str],
    stats: dict[str, EndpointStats],
    think_ms: int,
) -> None:
    limits = httpx.Limits(max_connections=20, max_keepalive_connections=10)
    async with httpx.AsyncClient(base_url=base_url, cookies=cookies, timeout=15.0, limits=limits, verify=False) as client:
        while time.perf_counter() < stop_at:
            roll = random.random()
            if roll < 0.35:
                await _timed_request(client, stats, 'GET /catalog/home', 'GET', '/catalog/home')
            elif roll < 0.65:
                await _timed_request(client, stats, 'GET /catalog/games', 'GET', '/catalog/games')
            elif roll < 0.80 and slug:
                await _timed_request(client, stats, 'GET /catalog/games/{slug}', 'GET', f'/catalog/games/{slug}')
            elif roll < 0.93 and cookies:
                await _timed_request(client, stats, 'GET /me/reservations', 'GET', '/me/reservations')
            elif sid and cookies:
                await _timed_request(client, stats, 'GET /sessions/{sid}', 'GET', f'/sessions/{sid}')
            else:
                await _timed_request(client, stats, 'GET /catalog/home', 'GET', '/catalog/home')

            if think_ms > 0:
                await asyncio.sleep(random.uniform(0.5, 1.5) * (think_ms / 1000.0))


async def _heartbeat_worker(
    worker_id: int,
    stop_at: float,
    base_url: str,
    agent_token: str,
    interval_s: float,
    stats: dict[str, EndpointStats],
) -> None:
    headers = {'Authorization': f'Bearer {agent_token}'}
    payload = {'agent_version': 'perf-sim-1.0', 'consoles': []}
    async with httpx.AsyncClient(base_url=base_url, timeout=10.0) as client:
        while time.perf_counter() < stop_at:
            await _timed_request(
                client,
                stats,
                'POST /agents/heartbeat',
                'POST',
                '/agents/heartbeat',
                json=payload,
                headers=headers,
            )
            await asyncio.sleep(interval_s)


async def run_stage(
    vus: int,
    duration_s: int,
    base_url: str,
    slug: str | None,
    sid: str | None,
    cookies: dict[str, str],
    agent_token: str,
    heartbeat_workers: int,
    heartbeat_interval_s: float,
    think_ms: int,
) -> dict[str, EndpointStats]:
    stats: dict[str, EndpointStats] = defaultdict(EndpointStats)
    stop_at = time.perf_counter() + duration_s
    tasks = [
        asyncio.create_task(_virtual_user(i, stop_at, base_url, slug, sid, cookies, stats, think_ms))
        for i in range(vus)
    ]
    if agent_token:
        for h in range(heartbeat_workers):
            tasks.append(
                asyncio.create_task(
                    _heartbeat_worker(h, stop_at, base_url, agent_token, heartbeat_interval_s, stats)
                )
            )
    await asyncio.gather(*tasks)
    return stats


def print_stage_report(vus: int, duration_s: int, stats: dict[str, EndpointStats]) -> tuple[int, int, int]:
    total_reqs = 0
    total_5xx = 0
    total_net_err = 0
    total_pool_to = 0

    print(f'\n=== Estágio {vus} VUs ({duration_s}s) ===')
    header = f"{'Endpoint':30} {'Reqs':>6} {'Err%':>6} {'5xx':>5} {'PoolTO':>6} {'p50(ms)':>8} {'p95(ms)':>8} {'p99(ms)':>8}"
    print(header)
    print('-' * len(header))

    for label in sorted(stats):
        st = stats[label]
        reqs = len(st.latencies_ms)
        if reqs == 0:
            continue
        s_5xx = sum(cnt for code, cnt in st.statuses.items() if code >= 500)
        s_net = sum(st.errors.values())
        errs = s_5xx + s_net
        err_pct = (errs / reqs) * 100.0
        vals = sorted(st.latencies_ms)
        p50 = statistics.median(vals)
        p95 = percentile(vals, 95)
        p99 = percentile(vals, 99)

        total_reqs += reqs
        total_5xx += s_5xx
        total_net_err += s_net
        total_pool_to += st.pool_timeouts

        print(
            f'{label:30} {reqs:6d} {err_pct:5.1f}% {s_5xx:5d} {st.pool_timeouts:6d} '
            f'{p50:8.1f} {p95:8.1f} {p99:8.1f}'
        )
        if st.errors:
            print(f'   exceções: {dict(st.errors)}')

    total_err = total_5xx + total_net_err
    total_pct = (total_err / total_reqs * 100.0) if total_reqs else 0.0
    print(f'TOTAL estágio: reqs={total_reqs} err={total_err} ({total_pct:.2f}%) 5xx={total_5xx} pool_timeouts={total_pool_to}')
    return total_reqs, total_5xx, total_pool_to


async def main_async(args: argparse.Namespace) -> int:
    base_url = assert_local_target(args.url)
    stages = [int(x.strip()) for x in args.stages.split(',') if x.strip()]

    email = os.getenv('PERF_EMAIL', '')
    password = os.getenv('PERF_PASSWORD', '')
    agent_token = os.getenv('PERF_AGENT_TOKEN', '')
    slug_override = os.getenv('PERF_GAME_SLUG', '')
    sid_override = os.getenv('PERF_SESSION_ID', '')

    slug, sid, cookies = await _discover_context(base_url, email, password, slug_override, sid_override)
    print(f'Alvo local: {base_url}')
    print(f'Contexto: slug={slug or "-"} auth={"sim" if cookies else "não"} session={sid or "-"} heartbeat={"sim" if agent_token else "não"}')

    overall_5xx = 0
    overall_pool_to = 0

    for vus in stages:
        st = await run_stage(
            vus=vus,
            duration_s=args.stage_seconds,
            base_url=base_url,
            slug=slug,
            sid=sid,
            cookies=cookies,
            agent_token=agent_token,
            heartbeat_workers=args.heartbeat_workers,
            heartbeat_interval_s=args.heartbeat_interval,
            think_ms=args.think_ms,
        )
        _, s5xx, pool_to = print_stage_report(vus, args.stage_seconds, st)
        overall_5xx += s5xx
        overall_pool_to += pool_to

    if overall_5xx > 0 or overall_pool_to > 0:
        print(f'\n[FALHA] Detectados erros 5xx={overall_5xx} e/ou PoolTimeout/timeouts={overall_pool_to}.')
        return 1
    print('\n[OK] Carga concluída sem erros 5xx ou PoolTimeout.')
    return 0


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description='Carga/stress local para LocaPlay API')
    p.add_argument('--url', default=os.getenv('PERF_API_URL', 'http://127.0.0.1:8010'),
                   help='URL local da API (padrão: http://127.0.0.1:8010)')
    p.add_argument('--stages', default=os.getenv('PERF_STAGES', '5,50,200'),
                   help='Rampa de VUs separada por vírgula (padrão: 5,50,200)')
    p.add_argument('--stage-seconds', type=int, default=int(os.getenv('PERF_STAGE_SECONDS', '15')),
                   help='Duração de cada estágio em segundos (padrão: 15)')
    p.add_argument('--think-ms', type=int, default=int(os.getenv('PERF_THINK_MS', '100')),
                   help='Pausa média entre requisições por VU em ms (padrão: 100)')
    p.add_argument('--heartbeat-workers', type=int, default=int(os.getenv('PERF_HEARTBEAT_WORKERS', '4')),
                   help='Agentes simulados concorrentes enviando POST /agents/heartbeat (padrão: 4)')
    p.add_argument('--heartbeat-interval', type=float, default=float(os.getenv('PERF_HEARTBEAT_INTERVAL', '0.5')),
                   help='Intervalo do heartbeat em segundos durante stress (padrão: 0.5)')
    return p.parse_args()


if __name__ == '__main__':
    raise SystemExit(asyncio.run(main_async(parse_args())))
