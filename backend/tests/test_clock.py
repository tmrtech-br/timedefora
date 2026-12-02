"""O relógio congelado deve alcançar também as travas SQL e outras conexões."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest

from app.core import timeutil
from app.core.db import tx


@pytest.mark.parametrize(('hour', 'minute'), [(0, 0), (9, 30), (23, 0)])
def test_freeze_controls_database_leases_across_connections(freeze, hour, minute):
    instant = datetime(2026, 12, 2, hour, minute, tzinfo=timezone.utc)
    freeze(instant)

    def read_clock():
        with tx() as conn:
            return conn.execute("""select clock_timestamp() as instant,
                clock_timestamp() + interval '30 seconds' as lease""").fetchone()

    with ThreadPoolExecutor(1) as pool:
        row = pool.submit(read_clock).result(timeout=5)
    assert timeutil.now() == instant
    assert row['instant'] == instant
    assert row['lease'] == instant + timedelta(seconds=30)

    # Uma conexão já usada também deve enxergar avanços e recuos do freeze.
    with tx() as conn:
        assert conn.execute('select clock_timestamp() as instant').fetchone()['instant'] == instant
        freeze(instant - timedelta(hours=1))
        assert conn.execute('select clock_timestamp() as instant').fetchone()['instant'] == instant - timedelta(hours=1)
