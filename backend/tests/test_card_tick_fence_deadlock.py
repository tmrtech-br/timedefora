"""Soltar a trava de tentativa do preparo não pode travar o console quando não há trava a soltar.

Em produção o preparo disparado pelo pagamento e o ciclo do worker entraram em deadlock: o "soltar" fazia um
UPDATE sem efeito numa linha já pronta, e o gatilho do aparelho físico pedia a trava do console com a linha do
preparo presa (ordem inversa da usada por quem prepara).
"""
import threading

import psycopg

from app.core.db import tx
from app.services import operational_leases, preparation

from conftest import TEST_DB, at, login, make_user, pay, reserve


def _ready_preparation(world, freeze):
    api = login(make_user())
    r = reserve(api, world, 30)
    assert r.status_code == 201, r.text
    rid = r.json()['id']
    assert pay(api, rid).status_code == 200
    freeze(at(2, 8, 0))
    assert preparation.ensure_now(rid) == 'ready'
    with tx() as conn:
        p = conn.execute('select * from console_preparations where reservation_id=%s', (rid,)).fetchone()
    assert p['status'] == 'ready' and p['attempt_until'] is None
    return rid, p


def _runs_without_console_lock(console_id, action):
    """Outra transação segura o console (como quem vai preparar) e depois pede a linha do preparo."""
    errors = []

    def run():
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - reportado pelo teste
            errors.append(exc)

    worker = threading.Thread(target=run, daemon=True)
    with psycopg.connect(TEST_DB) as holder:
        holder.execute('select id from consoles where id=%s for update', (console_id,))
        worker.start()
        worker.join(timeout=4)
        blocked = worker.is_alive()
        holder.rollback()
    worker.join(timeout=10)
    assert not blocked, 'ficou esperando a trava do console sem ter trava de tentativa a soltar'
    assert errors == []


def test_fim_da_tentativa_nao_disputa_o_console_de_preparo_pronto(world, freeze, monkeypatch):
    rid, p = _ready_preparation(world, freeze)
    claim = ({'console_id': world['console']['id']}, None, None, None, (p['id'], p['attempts']))
    monkeypatch.setattr(preparation, '_claim', lambda conn, reservation_id, n: claim)
    monkeypatch.setattr(preparation, '_execute_attempt', lambda *a: 'ready')

    _runs_without_console_lock(world['console']['id'], lambda: preparation._ensure_now(rid))


def test_recibo_de_limpeza_nao_disputa_o_console_de_preparo_pronto(world, freeze):
    rid, p = _ready_preparation(world, freeze)
    console_id = world['console']['id']
    with tx() as conn:
        lease = conn.execute('''insert into operational_leases
            (console_id,agent_id,owner_user_id,binding,resources,expires_at)
            values (%s,%s,null,repeat('a',64),array['teste'],clock_timestamp()+interval '1 minute') returning *''',
            (console_id, world['agent']['id'])).fetchone()
    grant = {'generation': lease['generation'], 'console_id': str(console_id), 'agent_id': lease['agent_id'], 'binding': lease['binding']}

    _runs_without_console_lock(console_id, lambda: operational_leases.release(
        grant, confirmed=True, preparation={'reservation_id': rid, 'attempts': p['attempts']}))
