"""Card 537: medição local dos endpoints públicos em ambiente descartável.

Sobe um PostgreSQL 16 temporário (porta própria), um proxy TCP que atrasa cada ida ao banco (emula a
distância até o banco real), a API (uvicorn) em 127.0.0.1:8537 com seed demonstrativo, e mede p50/p95
com concorrência 1/5/10/50/100. Nunca usa .env, banco real nem as portas 8000/8765.

  python backend/perf_tests/card537_bench.py --label antes --delay-ms 20 --out output/antes.json
  Requer PG_BIN (pasta bin do PostgreSQL 16). Para medir o "antes":
    git archive HEAD backend | tar -x -C <pasta nova>  e  --backend <pasta nova>/backend
"""
import argparse
import asyncio
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

BACKEND = Path(__file__).resolve().parent.parent
PG_PORT, PROXY_PORT, API_PORT = 55537, 55538, 8537
PATHS = ['/catalog/home', '/catalog/games?sort=popularity', '/catalog/filters', '/features', '/maintenance', '/health']
LOW = getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)


def start_delay_proxy(delay: float) -> None:
    """Atrasa cada bloco cliente->banco em `delay` s (uma ida e volta = `delay`), preservando a ordem."""
    async def pipe(reader, writer, wait):
        queue: asyncio.Queue = asyncio.Queue()

        async def pull():
            while data := await reader.read(65536):
                queue.put_nowait((time.perf_counter() + wait, data))
            queue.put_nowait(None)

        async def push():
            while item := await queue.get():
                while (left := item[0] - time.perf_counter()) > 0:
                    await asyncio.sleep(left)
                writer.write(item[1])
                await writer.drain()
            writer.close()

        await asyncio.gather(pull(), push(), return_exceptions=True)

    async def handle(reader, writer):
        asyncio.get_running_loop().set_exception_handler(lambda *_: None)  # conexões cortadas no encerramento
        up_reader, up_writer = await asyncio.open_connection('127.0.0.1', PG_PORT)
        await asyncio.gather(pipe(reader, up_writer, delay), pipe(up_reader, writer, 0))

    async def serve():
        server = await asyncio.start_server(handle, '127.0.0.1', PROXY_PORT)
        async with server:
            await server.serve_forever()

    threading.Thread(target=lambda: asyncio.run(serve()), daemon=True).start()


def pct(values, p):
    values = sorted(values)
    pos = (p / 100) * (len(values) - 1)
    low = int(pos)
    high = min(low + 1, len(values) - 1)
    return values[low] + (values[high] - values[low]) * (pos - low)


async def _load(path: str, concurrency: int, seconds: float) -> tuple[list[float], int, float]:
    """Gerador de carga assíncrono (leve: não disputa CPU com o servidor como 100 threads)."""
    times, errors = [], 0
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{API_PORT}', timeout=8.0, limits=limits) as client:
        start = time.monotonic()

        async def reader():
            nonlocal errors
            while time.monotonic() < start + seconds:
                began = time.perf_counter()
                try:
                    ok = (await client.get(path)).status_code == 200
                except httpx.HTTPError:
                    ok = False
                times.append((time.perf_counter() - began) * 1000)
                errors += not ok

        await asyncio.gather(*(reader() for _ in range(concurrency)))
        return times, errors, time.monotonic() - start


def drain(path: str) -> float:
    """Espera o servidor responder rápido de novo (fila do degrau anterior) e aquece o endpoint.
    Devolve o tempo do primeiro pedido (frio)."""
    cold = None
    for _ in range(40):
        began = time.perf_counter()
        try:
            httpx.get(f'http://127.0.0.1:{API_PORT}{path}', timeout=60)
        except httpx.HTTPError:
            pass
        elapsed = (time.perf_counter() - began) * 1000
        cold = elapsed if cold is None else cold
        if elapsed < 1500:
            break
        time.sleep(2)
    return cold


def measure_cold(path: str, concurrency: int, rounds: int, idle: float) -> dict:
    """Cache frio: fica `idle` s parado (acima de 2x o TTL) e dispara `concurrency` pedidos juntos, `rounds` vezes."""
    async def burst():
        limits = httpx.Limits(max_connections=concurrency)
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{API_PORT}', timeout=60, limits=limits) as client:
            async def one():
                began = time.perf_counter()
                ok = (await client.get(path)).status_code == 200
                return (time.perf_counter() - began) * 1000, ok
            return await asyncio.gather(*(one() for _ in range(concurrency)))

    times, errors = [], 0
    for _ in range(rounds):
        time.sleep(idle)
        for elapsed, ok in asyncio.run(burst()):
            times.append(elapsed)
            errors += not ok
    return {'path': path, 'concurrency': concurrency, 'cache': 'frio', 'requests': len(times), 'errors': errors,
            'p50': round(pct(times, 50)), 'p95': round(pct(times, 95))}


def measure(path: str, concurrency: int, seconds: float) -> dict:
    cold = drain(path)
    times, errors, total = asyncio.run(_load(path, concurrency, seconds))
    return {'path': path, 'concurrency': concurrency, 'requests': len(times), 'errors': errors,
            'rps': round(len(times) / total, 1), 'p50': round(pct(times, 50)), 'p95': round(pct(times, 95)),
            'first_ms': round(cold)}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--label', required=True)
    parser.add_argument('--out', required=True)
    parser.add_argument('--delay-ms', type=float, default=20)
    parser.add_argument('--seconds', type=float, default=8)
    parser.add_argument('--levels', default='1,5,10,50,100')
    parser.add_argument('--backend', type=Path, default=BACKEND, help='pasta backend a medir (ex.: cópia da main)')
    parser.add_argument('--normal-priority', action='store_true', help='somente com o PC sem sessão de jogo')
    parser.add_argument('--paths', default=','.join(PATHS))
    parser.add_argument('--port-base', type=int, default=55537, help='PG; proxy = +1; API = base % 10000 + 3000')
    parser.add_argument('--cold-rounds', type=int, default=0, help='mede também com cache frio (N rodadas por degrau)')
    parser.add_argument('--cold-idle', type=float, default=21)
    args = parser.parse_args()
    global PG_PORT, PROXY_PORT, API_PORT
    PG_PORT, PROXY_PORT, API_PORT = args.port_base, args.port_base + 1, args.port_base % 10000 + 3000
    backend = args.backend.resolve()
    priority = 0 if args.normal_priority else LOW
    pg_bin = Path(os.environ['PG_BIN'])
    for port in (PG_PORT, PROXY_PORT, API_PORT):
        with socket.socket() as s:
            if s.connect_ex(('127.0.0.1', port)) == 0:
                raise SystemExit(f'porta {port} ocupada; recusando')
    with tempfile.TemporaryDirectory(prefix='tdf-card537-', ignore_cleanup_errors=True) as tmp:
        data = Path(tmp) / 'pg'
        run = lambda *a, **k: subprocess.run(a, check=True, creationflags=priority, stdout=subprocess.DEVNULL, **k)
        run(str(pg_bin / 'initdb'), '-D', str(data), '-U', 'postgres', '-A', 'trust', '-E', 'UTF8', '--no-locale')
        pg = subprocess.Popen([str(pg_bin / 'postgres'), '-D', str(data), '-p', str(PG_PORT), '-h', '127.0.0.1'],
                              creationflags=priority, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        api = None
        try:
            for _ in range(60):
                if subprocess.run([str(pg_bin / 'pg_isready'), '-h', '127.0.0.1', '-p', str(PG_PORT)],
                                  stdout=subprocess.DEVNULL).returncode == 0:
                    break
                time.sleep(0.5)
            run(str(pg_bin / 'createdb'), '-h', '127.0.0.1', '-p', str(PG_PORT), '-U', 'postgres', 'card537_test')
            env = {k: v for k, v in os.environ.items() if k.upper() in
                   ('PATH', 'SYSTEMROOT', 'SYSTEMDRIVE', 'COMSPEC', 'PATHEXT', 'WINDIR')}
            env.update(TEMP=tmp, TMP=tmp, LOCALAPPDATA=tmp, APPDATA=tmp, PYTHONPATH=str(backend), ENV='test',
                       APP_SECRET_KEY='bench-secret-key-card537-000000000000', RUN_WORKER='false',
                       DELETION_EMAIL_HMAC_KEYS='{"v1":"dedicated-deletion-key-for-tests-0105"}',
                       PAYMENT_PROVIDER='simulated', EMAIL_PROVIDER='dev', PGCLIENTENCODING='UTF8',
                       DATABASE_URL=f'postgresql://postgres@127.0.0.1:{PG_PORT}/card537_test?sslmode=disable')
            run(sys.executable, '-m', 'app.migrate', env=env, cwd=tmp)
            run(sys.executable, '-m', 'app.seed', '--demo', '--demo-queue', env=env, cwd=tmp)
            start_delay_proxy(args.delay_ms / 1000)
            env['DATABASE_URL'] = f'postgresql://postgres@127.0.0.1:{PROXY_PORT}/card537_test?sslmode=disable'
            api = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1',
                                    '--port', str(API_PORT), '--log-level', 'error', '--no-access-log'],
                                   env=env, cwd=tmp, creationflags=priority,
                                   stderr=open(Path(tmp) / 'api.log', 'w'))
            for _ in range(60):
                try:
                    if httpx.get(f'http://127.0.0.1:{API_PORT}/health', timeout=5).status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.5)
            results = []
            for path in args.paths.split(','):
                for level in (int(x) for x in args.levels.split(',')):
                    results.append(measure(path, level, args.seconds))
                    print(args.label, results[-1], flush=True)
                    if args.cold_rounds:
                        results.append(measure_cold(path, level, args.cold_rounds, args.cold_idle))
                        print(args.label, results[-1], flush=True)
            Path(args.out).parent.mkdir(parents=True, exist_ok=True)
            Path(args.out).write_text(json.dumps({'label': args.label, 'delay_ms': args.delay_ms,
                                                  'results': results}, indent=1), encoding='utf-8')
        finally:
            for proc in (api, pg):
                if proc:
                    proc.terminate() if proc is api else subprocess.run(
                        [str(pg_bin / 'pg_ctl'), '-D', str(data), '-m', 'fast', '-w', 'stop'], stdout=subprocess.DEVNULL)
                    proc.wait(timeout=30)


if __name__ == '__main__':
    main()
