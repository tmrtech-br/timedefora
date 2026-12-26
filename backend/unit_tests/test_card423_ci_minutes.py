"""Card 423: menos minutos de Actions sem afrouxar o check obrigatório `CI`."""
import importlib.util
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / '.github/scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize('files,expected', [
    (['frontend/src/app/page.tsx', 'frontend/package.json'], {'python': False, 'frontend': True}),
    # A tela lê backend/app (rótulos de auditoria) e o painel do agente: os testes dela rodam junto.
    (['backend/app/main.py', 'docs/x.md'], {'python': True, 'frontend': True}),
    (['backend/unit_tests/test_x.py', 'agent/session.py'], {'python': True, 'frontend': False}),
    (['frontend/a.ts', 'backend/app/main.py'], {'python': True, 'frontend': True}),
    (['frontend/a.ts', 'docs/x.md'], {'python': True, 'frontend': True}),
    (['.github/workflows/ci.yml'], {'python': True, 'frontend': True}),
    (['agent/painel/static/index.html'], {'python': True, 'frontend': True}),
    ([], {'python': True, 'frontend': True}),
])
def test_changes_classification(files, expected):
    assert load('ci_changes').classify(files) == expected


def test_truncated_file_list_runs_everything():
    files = ['frontend/a.ts'] * 3000
    assert load('ci_changes').classify(files) == {'python': True, 'frontend': True}


def gate(event='pull_request', changes='success', python='true', frontend='true',
         unit='success', integration='success', fe='success', reuse=''):
    return load('ci_gate').problems(event, changes, python, frontend,
                                    {'unit': unit, 'integration': integration, 'frontend': fe}, reuse)


def test_gate_accepts_only_justified_skips():
    assert gate() == []
    assert gate(python='false', unit='skipped', integration='skipped') == []
    assert gate(frontend='false', fe='skipped') == []
    assert gate(event='push', changes='skipped', python='', frontend='') == []


@pytest.mark.parametrize('kwargs', [
    {'unit': 'failure'},
    {'integration': 'cancelled'},
    {'fe': 'failure'},
    {'unit': 'skipped'},
    {'fe': 'skipped'},
    {'python': '', 'unit': 'skipped'},
    {'event': 'push', 'changes': 'skipped', 'python': 'false', 'unit': 'skipped'},
    {'changes': 'failure', 'python': 'false', 'unit': 'skipped', 'integration': 'skipped'},
    {'changes': 'failure'},
    {'changes': 'skipped'},
    {'python': 'false', 'frontend': 'false', 'unit': 'skipped', 'integration': 'skipped', 'fe': 'skipped'},
    {'unit': ''},
])
def test_gate_rejects(kwargs):
    assert gate(**kwargs)


def test_python_tests_do_not_depend_on_frontend_files():
    """PR só de tela pula os jobs Python; um teste Python que leia a tela quebraria essa premissa."""
    pattern = re.compile(r"""frontend/(src|tests|public|package|next)|/\s*['"]frontend['"]|['"]frontend['"]\s*/""")
    folders = ['backend/tests', 'backend/unit_tests', 'agent/tests', 'installer/tests', 'tests']
    offenders = []
    for folder in folders:
        for path in (ROOT / folder).glob('test_*.py'):
            if path.name == Path(__file__).name or path.name == 'test_ci_local.py':
                continue
            if pattern.search(path.read_text(encoding='utf-8')):
                offenders.append(path.relative_to(ROOT).as_posix())
    assert not offenders, f'Ajuste .github/scripts/ci_changes.py: {offenders}'


def test_workflow_keeps_required_check_and_full_push_run():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    final = workflow.split('\n  ci:\n', 1)[1]
    assert '    name: CI\n' in final
    assert '    if: always()\n' in final
    assert 'needs: [changes, unit, integration, frontend]' in final
    assert 'python3 .github/scripts/ci_gate.py' in final
    # No push da main o filtro só roda com a variável ligada; desligada, tudo roda como antes.
    changes = workflow.split('\n  changes:\n', 1)[1].split('\n  unit:\n')[0]
    assert re.search(r"(?m)^    if: github\.event_name == 'pull_request' \|\| "
                     r"\(github\.event_name == 'push' && vars\.CI_REUSE_PR_RESULT == 'true'\)$", changes)
    assert workflow.count("!cancelled() && needs.changes.outputs.python != 'false'") == 2
    assert workflow.count("!cancelled() && needs.changes.outputs.frontend != 'false'") == 1
    assert 'tests -p test_mel0133_database.py' in workflow


def test_integration_runs_every_file_once_in_a_single_parallel_job():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    job = workflow.split('\n  integration:\n', 1)[1].split('\n  frontend:\n', 1)[0]
    # Um job só (um setup e um arredondamento de minuto), em paralelo dentro do runner.
    assert 'matrix' not in job
    command = re.search(r'(?m)^  INTEGRATION_CMD: (.+)$', workflow).group(1)
    # Comando inteiro: filtro, --collect-only ou "|| true" deixariam o `CI` verde sem cobrar os testes.
    # loadfile: testes do mesmo arquivo continuam em sequência no mesmo worker.
    assert command == ('pytest -q --tb=short backend/tests -n logical --dist loadfile '
                       '--durations=15 --junitxml=test-results/integration.xml')
    assert '      - run: eval "$INTEGRATION_CMD"\n' in job
    assert 'continue-on-error' not in job
    # Sem isso o limite é de 6 h: um deadlock prenderia o PR.
    assert re.search(r'(?m)^    timeout-minutes: 30$', job)
    for ini in ('backend/pytest.ini', 'pytest.ini'):
        path = ROOT / ini
        assert not path.exists() or 'addopts' not in path.read_text(encoding='utf-8')
    assert 'PYTEST_ADDOPTS' not in workflow
    assert 'pytest-xdist' in (ROOT / 'backend/requirements-dev.txt').read_text(encoding='utf-8')


def load_xdist_db():
    spec = importlib.util.spec_from_file_location('xdist_db', ROOT / 'backend/tests/xdist_db.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_each_xdist_worker_gets_its_own_database():
    worker_url = load_xdist_db().worker_database_url
    base = 'postgresql://postgres:postgres@localhost:5432/locaplay_test'
    assert worker_url(base, None) == base
    first, second = worker_url(base, 'gw0'), worker_url(base, 'gw1')
    assert 'dbname=locaplay_test_gw0' in first and 'dbname=locaplay_test_gw1' in second
    assert 'host=localhost' in first and 'port=5432' in first


def test_queries_on_cluster_wide_views_are_limited_to_the_current_database():
    """pg_locks e pg_stat_activity enxergam os bancos dos outros workers."""
    tests = ROOT / 'backend/tests'
    locks = (tests / 'test_card485_idas_ao_banco.py').read_text(encoding='utf-8')
    assert 'database=(select oid from pg_database where datname=current_database())' in locks
    activity = (tests / 'test_card475_estorno_reserva.py').read_text(encoding='utf-8')
    assert 'datname=current_database()' in activity


def test_lock_wait_loop_refreshes_the_activity_snapshot():
    """Sem pg_stat_clear_snapshot o laço relê o mesmo retrato e falha quando a espera demora a aparecer."""
    source = (ROOT / 'backend/tests/test_aud0014_payout_identity.py').read_text(encoding='utf-8')
    body = source.split('def test_reset_password_also_locks_user_before_token', 1)[1].split('\ndef ', 1)[0]
    assert 'pg_stat_clear_snapshot()' in body


def test_workflow_keeps_filter_and_gate_protections():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    changes = workflow.split('\n  changes:\n', 1)[1].split('\n  unit:\n', 1)[0]
    # Sem previous_filename, renomear do backend para a tela pularia os testes Python.
    assert '.filename, (.previous_filename // empty)' in changes
    # Sem pipefail, erro no script do filtro seria escondido pelo `tee`.
    assert re.search(r'(?m)^          set -o pipefail$', changes)

    final = workflow.split('\n  ci:\n', 1)[1]
    job_header, steps = final.split('\n    steps:\n', 1)
    assert 'continue-on-error' not in job_header
    gate_step = steps.split('      - name: Conferir resultado dos jobs\n', 1)[1]
    gate_step = re.split(r'(?m)^      [-#] ', gate_step, maxsplit=1)[0]
    # Nada pode ignorar, pular ou engolir o resultado do gate: senão `CI` fica sempre verde.
    assert re.search(r'(?m)^        run: python3 \.github/scripts/ci_gate\.py$', gate_step)
    assert 'continue-on-error' not in gate_step
    assert not re.search(r'(?m)^        if:', gate_step)


def test_summary_is_green_when_python_jobs_were_skipped_on_purpose(tmp_path):
    summary = load('junit_resumo').build_summary(
        tmp_path, {'unit': 'skipped', 'integration': 'skipped', 'frontend': 'success'}, '')
    assert 'verde' in summary and 'não rodaram' in summary


# --- Fase 3: reaproveitar o resultado do PR no push da main ---

TREE = 'a' * 40
REPO = 'dono/repo'


def reuse_api(artifacts=None, run=None, jobs=None):
    """API falsa do GitHub com um PR verde que testou exatamente a árvore TREE."""
    artifacts = [{'expired': False, 'workflow_run': {'id': 7}}] if artifacts is None else artifacts
    base_run = {'event': 'pull_request', 'status': 'completed', 'conclusion': 'success',
                'path': '.github/workflows/ci.yml', 'head_repository': {'full_name': REPO}}
    base_jobs = {'Testes unitários': 'success', 'Testes de integração': 'success',
                 'Lint e build da tela': 'success'}
    base_run.update(run or {})
    base_jobs.update(jobs or {})

    def api(path):
        if path == f'actions/artifacts?name=ci-tree-{TREE}&per_page=20':
            return {'artifacts': artifacts}
        if path == 'actions/runs/7':
            return base_run
        if path == 'actions/runs/7/jobs?per_page=100':
            return {'jobs': [{'name': n, 'conclusion': c} for n, c in base_jobs.items()]}
        raise AssertionError(path)
    return api


ALL = {'python': True, 'frontend': True}


def test_reuse_skips_only_what_a_green_pr_run_covered_on_the_same_tree():
    reuse = load('ci_reuse').decide
    assert reuse(TREE, REPO, reuse_api()) == {'python': False, 'frontend': False}
    assert reuse(TREE, REPO, reuse_api(jobs={'Testes unitários': 'skipped', 'Testes de integração': 'skipped'})) \
        == {'python': True, 'frontend': False}
    assert reuse(TREE, REPO, reuse_api(jobs={'Lint e build da tela': 'skipped'})) \
        == {'python': False, 'frontend': True}
    # Python só é dispensado com unitários E integração verdes.
    assert reuse(TREE, REPO, reuse_api(jobs={'Testes de integração': 'skipped'}))['python'] is True


@pytest.mark.parametrize('kwargs', [
    {'artifacts': []},
    {'artifacts': [{'expired': True, 'workflow_run': {'id': 7}}]},
    {'run': {'conclusion': 'failure'}},
    {'run': {'conclusion': 'cancelled'}},
    {'run': {'status': 'in_progress', 'conclusion': None}},
    {'run': {'event': 'workflow_dispatch'}},
    {'run': {'path': '.github/workflows/outro.yml'}},
    {'run': {'head_repository': {'full_name': 'fork/repo'}}},
    {'run': {'head_repository': None}},
])
def test_reuse_runs_everything_without_proof(kwargs):
    assert load('ci_reuse').decide(TREE, REPO, reuse_api(**kwargs)) == ALL


def test_reuse_runs_everything_when_the_api_fails(monkeypatch, capsys):
    module = load('ci_reuse')

    def broken(*_):
        raise OSError('sem rede')
    monkeypatch.setattr(module, 'tested_tree', broken)
    assert module.main() == 0
    assert capsys.readouterr().out.split() == ['python=true', 'frontend=true']


def test_gate_accepts_push_skips_only_with_reuse_turned_on():
    skipped = {'event': 'push', 'python': 'false', 'frontend': 'false',
               'unit': 'skipped', 'integration': 'skipped', 'fe': 'skipped'}
    assert gate(**skipped, reuse='true') == []
    assert gate(event='push', reuse='true') == []
    assert gate(**skipped)
    assert gate(**skipped, reuse='false')
    assert gate(event='push', changes='failure', reuse='true')
    assert gate(event='push', changes='skipped', python='', frontend='', reuse='true')
    assert gate(event='push', reuse='true', python='true', unit='skipped')
    assert gate(event='workflow_dispatch', changes='skipped', python='false', unit='skipped', reuse='true')


def test_pr_run_records_the_tested_tree_only_after_the_gate_passed():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    final = workflow.split('\n  ci:\n', 1)[1]
    gate_at = final.index('run: python3 .github/scripts/ci_gate.py')
    record = final.split('      - name: Registrar a arvore testada\n', 1)[1]
    assert final.index('- name: Registrar a arvore testada') > gate_at
    # `success()` implícito: sem always(), gate vermelho não registra nada.
    assert re.search(r"(?m)^        if: github\.event_name == 'pull_request'$", record)
    assert 'git rev-parse HEAD^{tree}' in final
    assert 'name: ci-tree-${{ steps.tree.outputs.sha }}' in record
    assert 'REUSE: ${{ vars.CI_REUSE_PR_RESULT }}' in final


def test_frontend_job_runs_the_whole_node_suite():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    assert re.search(r'(?m)^  FRONTEND_TEST_CMD: npm test$', workflow)
    job = workflow.split('\n  frontend:\n', 1)[1].split('\n  ci:\n', 1)[0]
    assert '      - run: eval "$FRONTEND_TEST_CMD"\n' in job
    assert 'continue-on-error' not in job
    package = json.loads((ROOT / 'frontend/package.json').read_text(encoding='utf-8'))
    assert package['scripts']['test'] == 'node --test tests/*.test.cjs'


def test_folders_read_by_frontend_tests_trigger_the_frontend_job():
    """Teste da tela que passe a ler outra pasta precisa entrar em FRONTEND_INPUTS."""
    inputs = load('ci_changes').FRONTEND_INPUTS
    literal = re.compile(r"""['"](backend|agent|installer|scripts|docs)['"]\s*,\s*['"]([\w.-]+)['"](?:\s*,\s*['"]([\w.-]+)['"])?""")
    found = set()
    for path in (ROOT / 'frontend/tests').glob('*.cjs'):
        for parts in literal.findall(path.read_text(encoding='utf-8')):
            found.add('/'.join(p for p in parts if p) + '/')
    assert found, 'o padrão deixou de achar as leituras conhecidas'
    assert not [f for f in found if not f.startswith(inputs)], f'Ajuste FRONTEND_INPUTS: {found}'


def test_unit_tests_run_in_parallel_without_dropping_any_path():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    command = re.search(r'(?m)^  UNIT_CMD: (.+)$', workflow).group(1)
    # Comando inteiro: pasta a menos, filtro ou "|| true" deixariam o `CI` verde sem cobrar os testes.
    assert command == ('pytest -q --tb=short backend/unit_tests agent/tests '
                       'installer/tests/test_media_requirements.py -n logical --dist loadfile '
                       '--durations=15 --junitxml=test-results/unit.xml')
    job = workflow.split('\n  unit:\n', 1)[1].split('\n  integration:\n', 1)[0]
    assert '      - run: eval "$UNIT_CMD"\n' in job
    assert 'continue-on-error' not in job


@pytest.mark.parametrize('job', ['changes', 'unit', 'integration', 'frontend', 'ci'])
def test_every_ci_job_has_a_timeout(job):
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    body = re.split(r'(?m)^  [\w-]+:\n', workflow.split(f'\n  {job}:\n', 1)[1], maxsplit=1)[0]
    assert re.search(r'(?m)^    timeout-minutes: \d+$', body)
