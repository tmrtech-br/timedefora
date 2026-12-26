"""Card 539: carga da fila + renovação da autorização das sessões, em banco descartável.

Usa um PostgreSQL de TESTE já ligado em 127.0.0.1 (--pg-port), cria o banco `card539_bench_test`, atrasa cada ida ao
banco em --delay-ms e sobe a API em 127.0.0.1:8539 com pool de --pool conexões (padrão 6, o de produção), 2 delas presas (tarefas automáticas).
N clientes repetem /me/queues e /maintenance; 5 agentes renovam a autorização a cada 10 s com o prazo real de 3 s.
Nunca usa .env, banco real nem as portas 8000/8765.

  python backend/perf_tests/card539_bench.py run --pg-port 55539 --clients 100 --interval 5 --out output/x.json
  --backend <pasta backend> mede outra cópia do código (ex.: a main, via git archive).
"""
import argparse
import asyncio
import hashlib
import json
import os
import random
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve()
API_PORT, PROXY_PORT, DB = 8539, 55540, 'card539_bench_test'
CONSOLES, AGENT_TOKEN, HELD = 5, 'bench-agent-token-card539', 2


def token(i: int) -> str:
    return f'bench-session-card539-{i:05d}'


def setup(users: int) -> None:
    """Cria 5 consoles jogando (com concessão válida) e `users` pessoas na fila, divididas entre eles."""
    from app.core import security
    from app.core.db import insert, one, tx
    from app.services import operational_leases
    from app.services.consoles import console_ref

    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('ps5_psn_enabled','true')")
        agent = insert(conn, 'console_agents', {'name': 'bench', 'host_name': 'bench', 'is_simulated': True,
                                               'status': 'online', 'credential_hash': security.sha256(AGENT_TOKEN)})
        platform = one(conn, "select id from platforms where code='PS5'")
        game = insert(conn, 'games', {'slug': 'bench539', 'title': 'Bench', 'status': 'published',
                                      'min_minutes': 10, 'max_minutes': 120})
        consoles = []
        for i in range(CONSOLES):
            account = insert(conn, 'psn_accounts', {'label': f'bench{i}', 'agent_id': agent['id'],
                                                    'status': 'linked', 'account_id': f'bench-sony-{i}'})
            console = insert(conn, 'consoles', {'code': f'B539-{i}', 'name': f'Console {i}', 'platform_id': platform['id'],
                                                'status': 'online', 'agent_id': agent['id']})
            insert(conn, 'console_connection_configs', {'console_id': console['id'], 'method': 'simulated',
                                                        'agent_id': agent['id'], 'psn_account_id': account['id']})
            assignment = one(conn, '''insert into console_game_assignments(console_id, game_id, starts_at, ends_at)
                values (%s,%s,now()-interval '1 day',now()+interval '3 days') returning id''', (console['id'], game['id']))
            consoles.append((console['id'], assignment['id']))
        for i in range(users + CONSOLES):
            user = insert(conn, 'users', {'username': f'bench{i:05d}', 'full_name': 'Bench', 'status': 'active',
                                          'email': f'bench{i:05d}@example.invalid', 'password_hash': 'x'})
            conn.execute('''insert into auth_sessions(user_id, token_hash, expires_at)
                values (%s,%s,now()+interval '1 day')''', (user['id'], security.sha256(token(i))))
            console_id, assignment_id = consoles[i % CONSOLES]
            slot = i // CONSOLES  # 0 = quem está jogando agora
            reservation = one(conn, '''insert into reservations(code, user_id, game_id, console_id, assignment_id, mode,
                    minutes, starts_at, ends_at, blocked_until, hold_expires_at, price_cents, total_cents, status)
                values (%s,%s,%s,%s,%s,'queue',10, now()-interval '1 minute'+make_interval(mins=>%s),
                    now()+make_interval(mins=>%s), now()+make_interval(mins=>%s), now(), 100, 100, 'confirmed')
                returning id''', (f'B539-{i:05d}', user['id'], game['id'], console_id, assignment_id,
                                  slot * 10, slot * 10 + 9, slot * 10 + 9))
            if slot == 0:
                conn.execute('''insert into game_sessions(reservation_id, user_id, console_id, status, adapter_method,
                        contract_starts_at, contract_ends_at)
                    values (%s,%s,%s,'active','simulated', now()-interval '1 minute', now()+interval '9 minutes')''',
                             (reservation['id'], user['id'], console_id))
    grants = []
    for console_id, _ in consoles:
        with tx() as conn:
            ref = console_ref(conn, console_id)
        grant = operational_leases.acquire(ref)
        with tx() as conn:
            session = one(conn, "select id from game_sessions where console_id=%s and status='active'", (console_id,))
        grants.append({**{k: grant[k] for k in ('generation', 'console_id', 'binding')},
                       'operation': {'session_id': str(session['id'])}})
    print('GRANTS ' + json.dumps(grants))


def serve(stats_path: str) -> None:
    import uvicorn
    from app.core import db
    from app.main import app

    def hold():  # as tarefas automáticas de produção ocupam até 2 das 6 conexões
        with db.get_pool().connection():
            threading.Event().wait()

    def sample():
        with open(stats_path, 'w', buffering=1) as out:
            while True:
                time.sleep(0.1)
                s = db.get_pool().get_stats()
                out.write(f"{time.time()} {s.get('pool_size', 0) - s.get('pool_available', 0)} "
                          f"{s.get('requests_waiting', 0)}\n")

    def start_extras():
        time.sleep(1)
        for _ in range(HELD):
            threading.Thread(target=hold, daemon=True).start()
        threading.Thread(target=sample, daemon=True).start()

    threading.Thread(target=start_extras, daemon=True).start()
    uvicorn.run(app, host='127.0.0.1', port=API_PORT, log_level='critical', access_log=False)


def pct(values, p):
    if not values:
        return None
    values = sorted(values)
    pos = (p / 100) * (len(values) - 1)
    low = int(pos)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (pos - low)


async def load(args, grants) -> dict:
    import httpx
    start = time.monotonic()
    measure_from, end = start + args.warmup, start + args.warmup + args.seconds
    paths = ('/me/queues', '/maintenance', '/features')  # parâmetros: a tela pede a cada 60 s, antes e depois
    polls = {p: [] for p in paths}
    failures = {p: {} for p in paths}
    renewals, renew_failures, gaps = [], {}, []
    limits = httpx.Limits(max_connections=1200, max_keepalive_connections=1200)
    base = f'http://127.0.0.1:{API_PORT}'

    async def one_call(client, bucket, errors, method, url, **kw):
        began = time.monotonic()
        try:
            status = (await client.request(method, url, **kw)).status_code
        except httpx.HTTPError as exc:
            status = type(exc).__name__
        if began >= measure_from:
            bucket.append((time.monotonic() - began) * 1000)
            if status != 200:
                errors[str(status)] = errors.get(str(status), 0) + 1
        return status

    async def poller(client, i, path):
        headers = {'Cookie': f'lp_session={token(i)}'}
        interval = 60 if path == '/features' else args.interval
        jitter = interval * 0.15 if args.jitter else 0
        await asyncio.sleep(random.random() * min(interval, args.warmup))
        while time.monotonic() < end:
            await one_call(client, polls[path], failures[path], 'GET', path, headers=headers)
            await asyncio.sleep(interval + random.uniform(-jitter, jitter))

    async def agent(client, grant, n):
        await asyncio.sleep(n * 2)
        last_ok = time.monotonic()
        while time.monotonic() < end:
            status = await one_call(client, renewals, renew_failures, 'POST', '/agents/operational-leases/renew',
                                    json=grant, headers={'Authorization': f'Bearer {AGENT_TOKEN}'}, timeout=3)
            if status == 200:
                gaps.append(time.monotonic() - last_ok)
                last_ok = time.monotonic()
            await asyncio.sleep(10)
        gaps.append(time.monotonic() - last_ok)

    async with httpx.AsyncClient(base_url=base, timeout=15, limits=limits) as client:
        async with httpx.AsyncClient(base_url=base, timeout=3) as agents:
            await asyncio.gather(*(agent(agents, g, n) for n, g in enumerate(grants)),
                                 *(poller(client, CONSOLES + i, path) for i in range(args.clients) for path in paths))

    def summary(times, errors, seconds):
        return {'requests': len(times), 'per_s': round(len(times) / seconds, 1), 'p50_ms': round(pct(times, 50) or 0),
                'p95_ms': round(pct(times, 95) or 0), 'over_3s': sum(t > 3000 for t in times), 'failures': errors}

    return {'queues': summary(polls['/me/queues'], failures['/me/queues'], args.seconds),
            'maintenance': summary(polls['/maintenance'], failures['/maintenance'], args.seconds),
            'features': summary(polls['/features'], failures['/features'], args.seconds),
            'renewal': {**summary(renewals, renew_failures, args.seconds), 'max_ms': round(max(renewals, default=0)),
                        'max_gap_s': round(max(gaps, default=0), 1)},
            'window': (time.time() - (time.monotonic() - measure_from), time.time() - (time.monotonic() - end))}


def run(args) -> None:
    import httpx
    sys.path.insert(0, str(HERE.parent))
    import card537_bench as proxy
    from urllib.parse import urlsplit
    backend = args.backend.resolve()
    low = getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)
    pg_bin = Path(os.environ['PG_BIN'])
    with tempfile.TemporaryDirectory(prefix='tdf-card539-', ignore_cleanup_errors=True) as tmp:
        env = {k: v for k, v in os.environ.items() if k.upper() in
               ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'COMSPEC', 'PATHEXT', 'WINDIR')}
        direct = f'postgresql://postgres@127.0.0.1:{args.pg_port}/{DB}?sslmode=disable'
        env.update(TEMP=tmp, TMP=tmp, LOCALAPPDATA=tmp, APPDATA=tmp, PYTHONPATH=str(backend), ENV='test',
                   APP_SECRET_KEY='bench-secret-key-card539-000000000000', RUN_WORKER='false',
                   DELETION_EMAIL_HMAC_KEYS='{"v1":"dedicated-deletion-key-for-tests-0105"}',
                   PAYMENT_PROVIDER='simulated', EMAIL_PROVIDER='dev', PGCLIENTENCODING='UTF8',
                   DB_POOL_MAX_SIZE=str(args.pool), DATABASE_URL=direct)
        pg_args = ['-h', '127.0.0.1', '-p', str(args.pg_port), '-U', 'postgres']
        subprocess.run([str(pg_bin / 'dropdb'), *pg_args, '--if-exists', '--force', DB], check=True)
        subprocess.run([str(pg_bin / 'createdb'), *pg_args, DB], check=True)
        call = lambda *a: subprocess.run([sys.executable, *a], env=env, cwd=tmp, check=True, creationflags=low,
                                         capture_output=True, text=True).stdout
        call('-m', 'app.migrate')
        call('-m', 'app.seed', '--demo')
        out = call(str(HERE), 'setup', '--clients', str(args.clients))
        grants = json.loads(next(x for x in out.splitlines() if x.startswith('GRANTS '))[7:])
        proxy.PG_PORT, proxy.PROXY_PORT = args.pg_port, PROXY_PORT
        proxy.start_delay_proxy(args.delay_ms / 1000)
        env['DATABASE_URL'] = direct.replace(str(urlsplit(direct).port), str(PROXY_PORT))
        stats = Path(tmp) / 'pool.txt'
        api = subprocess.Popen([sys.executable, str(HERE), 'serve', '--stats', str(stats)], env=env, cwd=tmp,
                               creationflags=low, stderr=open(Path(tmp) / 'api.log', 'w'))
        try:
            for _ in range(60):
                try:
                    if httpx.get(f'http://127.0.0.1:{API_PORT}/health', timeout=5).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.5)
            time.sleep(2)
            rtt, stop = [], threading.Event()

            def probe():  # ida real ao banco pelo proxy: acima do atraso pedido = máquina ocupada, rodada inválida
                import psycopg
                with psycopg.connect(env['DATABASE_URL'], autocommit=True) as conn:
                    while not stop.wait(1):
                        began = time.perf_counter()
                        conn.execute('select 1')
                        rtt.append((time.perf_counter() - began) * 1000)

            threading.Thread(target=probe, daemon=True).start()
            result = asyncio.run(load(args, grants))
            stop.set()
            result['db_rtt_ms'] = {'p50': round(pct(rtt, 50)), 'p95': round(pct(rtt, 95))}
            begin, finish = result.pop('window')
            rows = [(int(a), int(b)) for t, a, b in (x.split() for x in stats.read_text().splitlines()
                                                     if len(x.split()) == 3) if begin <= float(t) <= finish]
            busy, waiting = [r[0] for r in rows], [r[1] for r in rows]
            result['pool'] = {'max': args.pool, 'held': HELD, 'busy_avg': round(sum(busy) / len(busy), 1),
                              'busy_p95': pct(busy, 95), 'waiting_avg': round(sum(waiting) / len(waiting), 1),
                              'waiting_max': max(waiting)}
        finally:
            api.terminate()
            api.wait(timeout=30)
    result = {'label': args.label, 'clients': args.clients, 'interval_s': args.interval, **result}
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=1), encoding='utf-8')
    print(json.dumps(result), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('mode', choices=['run', 'setup', 'serve'])
    parser.add_argument('--clients', type=int, default=100)
    parser.add_argument('--interval', type=float, default=30)
    parser.add_argument('--jitter', action='store_true')
    parser.add_argument('--warmup', type=float, default=30)
    parser.add_argument('--seconds', type=float, default=90)
    parser.add_argument('--delay-ms', type=float, default=49)
    parser.add_argument('--pg-port', type=int, default=55539)
    parser.add_argument('--label', default='')
    parser.add_argument('--pool', type=int, default=6, help='DB_POOL_MAX_SIZE da API medida')
    parser.add_argument('--out', default='output/card539.json')
    parser.add_argument('--stats', default='')
    parser.add_argument('--backend', type=Path, default=HERE.parent.parent)
    args = parser.parse_args()
    if args.mode == 'setup':
        setup(args.clients)
    elif args.mode == 'serve':
        serve(args.stats)
    else:
        run(args)


if __name__ == '__main__':
    main()
