"""Card 423: cada worker do pytest-xdist usa um banco próprio (a suíte apaga o schema public)."""
import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo


def worker_database_url(url: str, worker: str | None) -> str:
    if not worker:
        return url
    return make_conninfo(url, dbname=f"{conninfo_to_dict(url)['dbname']}_{worker}")


def create_worker_database(base_url: str, worker_url: str) -> None:
    if worker_url == base_url:
        return
    dbname = conninfo_to_dict(worker_url)['dbname']
    with psycopg.connect(base_url, autocommit=True) as c:
        if not c.execute('select 1 from pg_database where datname=%s', (dbname,)).fetchone():
            c.execute(sql.SQL('create database {}').format(sql.Identifier(dbname)))
