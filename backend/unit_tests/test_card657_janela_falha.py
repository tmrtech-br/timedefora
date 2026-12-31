import inspect
import re
import sqlite3

import pytest

from app.services import sessions


@pytest.mark.parametrize(('inicio', 'fim', 'esperado'), [
    ('2026-12-02 07:59:00', None, 1),
    ('2026-12-02 08:00:30', None, 0),
    ('2026-12-02 08:00:30', '2026-12-02 08:19:30', 0),
    ('2026-12-02 08:08:00', '2026-12-02 08:09:00', 0),
    ('2026-12-02 07:59:00', '2026-12-02 08:19:30', 0),
    ('2026-12-02 08:21:00', None, None),
])
def test_sobreposicao_da_falha_na_janela(inicio, fim, esperado):
    db = sqlite3.connect(':memory:')
    db.execute('create table service_incidents (console_id text, reservation_id text, kind text, started_at text, resolved_at text)')
    db.execute('create table console_preparations (reservation_id text, status text, ready_at text)')
    db.execute("insert into console_preparations values ('reserva', 'ready', '2026-12-02 07:58:00')")
    db.execute("insert into service_incidents values ('console', null, 'agent_offline', ?, ?)", (inicio, fim))
    source = inspect.getsource(sessions.end_session)
    query = re.search(r"outage = conn\.execute\('''(.*?)'''", source, re.S).group(1).replace('%s', '?')
    start, end = '2026-12-02 08:00:00', '2026-12-02 08:20:00'
    values = (start, end, 'console', end, start, 'reserva', 'reserva', end)
    outage = db.execute(query, values).fetchone()
    assert (outage[0] if outage else None) == esperado
