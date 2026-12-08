"""MEL-0125: a listagem do catálogo não repete consultas iguais ao banco."""
from app.core.db import tx
from app.services.settings_store import get_settings, settings_snapshot


def test_snapshot_reads_settings_once_and_ends_with_the_block():
    class Counting:
        def __init__(self, conn):
            self.conn, self.calls = conn, 0

        def execute(self, *args):
            self.calls += 1
            return self.conn.execute(*args)

    with tx() as conn:
        counting = Counting(conn)
        with settings_snapshot():
            first = get_settings(counting)
            first['sales_paused'] = 'alterado pelo chamador'
            second = get_settings(counting)
        assert counting.calls == 1
        assert second['sales_paused'] != 'alterado pelo chamador'
        get_settings(counting)
        get_settings(counting)
        assert counting.calls == 3
