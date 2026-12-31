from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]


def test_ci_preserves_pr_push_and_manual_runs_without_weekly_schedule():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    triggers = workflow.split('\nconcurrency:', 1)[0]
    assert re.search(r'(?m)^  pull_request:\s*$', triggers)
    assert re.search(r'(?m)^  push:\s*\n    branches: \[main\]', triggers)
    assert re.search(r'(?m)^  workflow_dispatch:\s*$', triggers)
    assert not re.search(r'(?m)^  schedule:\s*$', triggers)


def test_ci_postgres_comes_from_the_runner_not_from_a_registry():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    # O limite de download do registro de imagens derrubava o job antes de rodar qualquer teste.
    assert 'public.ecr.aws' not in workflow
    assert not re.search(r'(?m)^\s*(services|container):', workflow)
    assert 'local bin=/usr/lib/postgresql/16/bin' in workflow
    jobs = {'unit': ('start_pg 55492 bug261_test', 'start_pg 55439 mel0133_ci_test'),
            'integration': ('start_pg 5432 locaplay_test',)}
    for job, clusters in jobs.items():
        body = re.split(r'(?m)^  [\w-]+:\n', workflow.split(f'\n  {job}:\n', 1)[1], maxsplit=1)[0]
        # O PostgreSQL 16 só vem pronto na imagem 24.04; `ubuntu-latest` muda de versão sozinho.
        assert '    runs-on: ubuntu-24.04\n' in body
        assert all(f'          {cluster}\n' in body for cluster in clusters)
