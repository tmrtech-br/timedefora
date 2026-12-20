"""Os novos comandos sensíveis recusam requisições entre origens."""
from painel.csrf import valid_mutation


def test_mutation_requires_exact_origin_and_custom_header():
    hosts = {'127.0.0.1:8770', 'localhost:8770'}
    headers = {'Origin': 'http://127.0.0.1:8770', 'Content-Type': 'application/json',
               'X-Painel-Request': '1'}
    assert valid_mutation(headers, hosts)
    for change in ({'Origin': ''}, {'Origin': 'http://127.0.0.1:8770.evil.test'},
                   {'Origin': 'http://localhost:8000'}, {'X-Painel-Request': ''},
                   {'Content-Type': 'text/plain'}):
        assert not valid_mutation({**headers, **change}, hosts)
