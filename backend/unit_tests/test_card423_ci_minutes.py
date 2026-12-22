"""Card 423: menos minutos de Actions sem afrouxar o check obrigatório `CI`."""
import importlib.util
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
    (['backend/app/main.py', 'docs/x.md'], {'python': True, 'frontend': False}),
    (['frontend/a.ts', 'backend/app/main.py'], {'python': True, 'frontend': True}),
    (['frontend/a.ts', 'docs/x.md'], {'python': True, 'frontend': True}),
    (['.github/workflows/ci.yml'], {'python': True, 'frontend': True}),
    (['agent/painel/static/index.html'], {'python': True, 'frontend': False}),
    ([], {'python': True, 'frontend': True}),
])
def test_changes_classification(files, expected):
    assert load('ci_changes').classify(files) == expected


def test_truncated_file_list_runs_everything():
    files = ['frontend/a.ts'] * 3000
    assert load('ci_changes').classify(files) == {'python': True, 'frontend': True}


def gate(event='pull_request', changes='success', python='true', frontend='true',
         unit='success', integration='success', fe='success'):
    return load('ci_gate').problems(event, changes, python, frontend,
                                    {'unit': unit, 'integration': integration, 'frontend': fe})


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
    assert "if: github.event_name == 'pull_request'" in workflow.split('\n  changes:\n', 1)[1].split('\n  unit:\n')[0]
    assert workflow.count("!cancelled() && needs.changes.outputs.python != 'false'") == 2
    assert workflow.count("!cancelled() && needs.changes.outputs.frontend != 'false'") == 1
    assert 'tests -p test_mel0133_database.py' in workflow
    assert 'shard: [1, 2, 3]' in workflow


def test_summary_is_green_when_python_jobs_were_skipped_on_purpose(tmp_path):
    summary = load('junit_resumo').build_summary(
        tmp_path, {'unit': 'skipped', 'integration': 'skipped', 'frontend': 'success'}, '')
    assert 'verde' in summary and 'não rodaram' in summary
