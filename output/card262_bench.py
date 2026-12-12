"""Reproducible, local-only preparation/API/load for card 262. No production targets."""
import asyncio
from contextlib import asynccontextmanager, contextmanager
import json
import logging
import os
from pathlib import Path
import random
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'output' / 'card262-data'
OUT.mkdir(exist_ok=True)
sys.path[:0] = [str(ROOT / 'backend'), str(ROOT / 'tests/performance')]
from helpers import safety

for key in (*safety.FORBIDDEN_CREDENTIAL_ENV_VARS, *safety.PROXY_ENV_VARS, *safety.SECRET_KEY_ENV_VARS):
    os.environ.pop(key, None)
os.environ.update(APP_ENV='test', PAYMENT_PROVIDER='simulated', EMAIL_PROVIDER='dev',
                  DATABASE_URL='postgresql://postgres@127.0.0.1:5449/locaplay262_test',
                  PERF_DATABASE_URL='postgresql://postgres@127.0.0.1:5449/locaplay262_test',
                  APP_SECRET_KEY='card262-test-only-secret-000000000000',
                  DELETION_EMAIL_HMAC_KEYS='{"v1":"card262-test-only-deletion-000000000"}',
                  RUN_WORKER='false', COOKIE_SECURE='false', PERF_QA_OPT_IN='1')


def ensure_window():
    import psutil
    data = json.loads(Path('E:/LocadoraOnline/_orchestrator/logs/telemetry.jsonl').read_text().splitlines()[-1])
    if (time.time() - data['measured_at'] > 180 or data['pressure_level'] != 'normal'
            or data['production']['active_game_sessions'] != 0 or psutil.virtual_memory().percent > 75):
        raise safety.SafetyError('Window closed: telemetry stale/non-normal, active games or RAM >75%')


def serve(label):
    import anyio
    import uvicorn
    from app import main
    from app.core import db
    logging.basicConfig(level=logging.WARNING)
    handler = logging.FileHandler(OUT / f'{label}-probe.log', mode='w', encoding='utf8')
    handler.setFormatter(logging.Formatter('%(message)s'))
    main.log.addHandler(handler)
    main.log.propagate = False
    main.log.setLevel(logging.DEBUG)
    if label.startswith('base'):
        # Original transaction/query path, with the same diagnostic timers.
        def baseline_status():
            started = main.monotonic()
            with main.tx() as conn:
                entered = main.monotonic()
                try:
                    return main.maintenance.status(conn)
                finally:
                    main.log.debug('maintenance_probe tx_enter_ms=%.3f query_ms=%.3f',
                                   (entered - started) * 1000, (main.monotonic() - entered) * 1000)
        main._maintenance_status = baseline_status
    pool = db.get_pool()
    acquire = pool.connection

    @contextmanager
    def measured_connection(*args, **kwargs):
        start = time.perf_counter()
        with acquire(*args, **kwargs) as conn:
            main.log.debug('pool_acquire wait_ms=%.3f', (time.perf_counter() - start) * 1000)
            yield conn

    pool.connection = measured_connection
    original = main.app.router.lifespan_context

    async def sample():
        with (OUT / f'{label}-pool.jsonl').open('w') as f:
            while True:
                limiter = anyio.to_thread.current_default_thread_limiter().statistics()
                f.write(json.dumps({'ts': time.time(), **pool.get_stats(),
                                    'threads_borrowed': limiter.borrowed_tokens,
                                    'threads_waiting': limiter.tasks_waiting}) + '\n')
                f.flush()
                await asyncio.sleep(.25)

    @asynccontextmanager
    async def lifespan(app):
        async with original(app):
            task = asyncio.create_task(sample())
            try:
                yield
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    main.app.router.lifespan_context = lifespan
    uvicorn.run(main.app, host='127.0.0.1', port=8029, access_log=False, log_level='warning', log_config=None)


async def load(label):
    import ssl
    import re
    from config.settings import PerfConfig
    from helpers import load_engine as engine
    ensure_window()
    server_log = Path(os.environ['TEMP']) / 'pg262/server.log'
    log_offset = server_log.stat().st_size
    # httpx otherwise loads 100 trust stores synchronously inside the timed loop.
    # All targets are HTTP loopback; keep default verification, share its context.
    ssl_context = ssl.create_default_context()
    safe_client = engine.create_safe_async_client

    def shared_context_client(*args, **kwargs):
        return safe_client(*args, verify=ssl_context, **kwargs)

    engine.create_safe_async_client = shared_context_client
    original_monitor = engine._monitor_loop

    async def guarded_monitor(stop_at, db_mon, sys_mon, stop_event, interval_s=2):
        async def guard():
            while not stop_event.is_set() and time.perf_counter() < stop_at:
                ensure_window()
                await asyncio.sleep(.5)
        await asyncio.gather(original_monitor(stop_at, db_mon, sys_mon, stop_event, interval_s), guard())

    engine._monitor_loop = guarded_monitor
    random.seed(262)
    cfg = PerfConfig(base_url='http://127.0.0.1:8029', frontend_url='http://127.0.0.1:8029',
                     database_url=os.environ['DATABASE_URL'], max_vus_limit=100,
                     max_rps_limit=200, max_duration_s_limit=90, max_requests_limit=18000,
                     max_vu_seconds_limit=9000, stop_ram_pct=75)
    await engine.run_suite(label, [dict(name='warmup', vus=5, duration_s=10),
                                  dict(name='load_100', vus=100, duration_s=40)], cfg,
                           OUT / 'reports/seed_manifest.json', OUT, think_ms=300)
    with server_log.open('rb') as f:
        f.seek(log_offset)
        text = f.read().decode('utf8', errors='replace')
    slow = [float(v) for v in re.findall(r'duration: ([\d.]+) ms', text)]
    (OUT / f'{label}-sql.json').write_text(json.dumps({
        'slow_threshold_ms': 100, 'slow_count': len(slow), 'slow_max_ms': max(slow, default=0),
        'lock_wait_messages': text.count('still waiting for'),
        'deadlock_messages': text.count('deadlock detected'),
    }))


if __name__ == '__main__':
    mode = sys.argv[1]
    label = sys.argv[2] if len(sys.argv) > 2 else 'baseline'
    if mode == 'seed':
        ensure_window()
        from fixtures import seed_perf
        seed_perf.PERF_DIR = OUT
        seed_perf.seed_performance_db(os.environ['DATABASE_URL'])
        manifest = OUT / 'reports/seed_manifest.json'
        data = json.loads(manifest.read_text())
        data['agent_token'] = ''  # no synthetic heartbeat load in this experiment
        manifest.write_text(json.dumps(data))
        print('seed complete (local 5449)')
    elif mode == 'api':
        serve(label)
    elif mode == 'load':
        asyncio.run(load(label))
    else:
        raise SystemExit('use seed|api|load')
