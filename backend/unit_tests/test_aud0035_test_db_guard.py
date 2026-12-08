"""AUD-0035: a proteção do banco de testes não pode depender de banco real."""
import pathlib

import pytest


def _guard():
    src = (pathlib.Path(__file__).resolve().parents[1] / 'tests' / 'conftest.py').read_text(encoding='utf-8')
    start = src.index('def assert_safe_test_database')
    end = src.index('assert_safe_test_database(TEST_DB)')
    ns: dict = {}
    exec(src[start:end], ns)
    return ns['assert_safe_test_database']


@pytest.mark.parametrize('url', [
    'postgresql://postgres:postgres@localhost:5432/locaplay_test',
    'postgresql://postgres:postgres@127.0.0.1:5433/locaplay_test',
    'postgresql://postgres@/locaplay_test?host=/tmp',
])
def test_banco_local_de_teste_e_aceito(url):
    _guard()(url)


@pytest.mark.parametrize('url', [
    'postgresql://postgres:x@db.txkqoebezwvseekhbotl.supabase.co:5432/postgres',
    'postgresql://postgres:x@localhost:5432/locaplay',
    'postgresql://postgres:x@aws-0-sa-east-1.pooler.supabase.com:6543/locaplay_test',
])
def test_banco_remoto_ou_sem_nome_de_teste_e_recusado(url):
    with pytest.raises(RuntimeError):
        _guard()(url)
