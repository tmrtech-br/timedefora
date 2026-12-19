"""Inventário explícito de ações que alimentam audit_logs; sem acesso a banco."""
import ast
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / 'unit_tests/card421_audit_actions.json'


def _values(node, tree):
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.IfExp):
        return _values(node.body, tree) | _values(node.orelse, tree)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return {a + b for a in _values(node.left, tree) for b in _values(node.right, tree)}
    if isinstance(node, ast.JoinedStr):
        return {''.join(x.value if isinstance(x, ast.Constant) and isinstance(x.value, str) else '*'
                        for x in node.values)}
    if isinstance(node, ast.Name) and node.id == 'QUERY_ACTION':
        definitions = [n.value.value for n in ast.walk(tree) if isinstance(n, ast.Assign)
                       and any(isinstance(t, ast.Name) and t.id == 'QUERY_ACTION' for t in n.targets)
                       and isinstance(n.value, ast.Constant) and isinstance(n.value.value, str)]
        return set(definitions) or {'*'}
    if isinstance(node, ast.Name) and node.id == 'action':
        result = set()
        for item in ast.walk(tree):
            if isinstance(item, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'action' for t in item.targets):
                result |= _values(item.value, tree)
        return result or {'*'}
    return {'*'}


def _emitted(tree):
    result = set()
    aliases = {'audit_event'}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            aliases |= {a.asname or a.name for a in n.names if a.name == 'audit_event'}
    for n in ast.walk(tree):
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        is_audit = isinstance(f, ast.Name) and f.id in aliases
        is_audit |= isinstance(f, ast.Attribute) and f.attr == 'audit_event'
        is_audit |= (isinstance(f, ast.Attribute) and f.attr == 'record'
                     and isinstance(f.value, ast.Name) and f.value.id == 'agent_audit')
        if is_audit:
            action = n.args[1] if len(n.args) >= 2 else next(
                (k.value for k in n.keywords if k.arg == 'action'), None)
            result |= _values(action, tree) if action is not None else {'*'}
    return result


def test_all_emitted_actions_have_explicit_retention_class():
    classified = json.loads(MANIFEST.read_text(encoding='utf-8'))['actions']
    seen = set()
    for path in (ROOT / 'app').rglob('*.py'):
        seen |= _emitted(ast.parse(path.read_text(encoding='utf-8')))
    assert '*' not in seen, 'Ação dinâmica sem prefixo verificável; classifique e amplie o inventário.'
    assert not (seen - classified.keys()), f'Ações sem classificação: {sorted(seen - classified.keys())}'
    assert set(classified.values()) <= {0, 3, 7, 90}


def test_new_action_is_detected():
    classified = json.loads(MANIFEST.read_text(encoding='utf-8'))['actions']
    new = _emitted(ast.parse("audit_event(conn, 'admin.action_never_classified', None)"))
    assert new - classified.keys() == {'admin.action_never_classified'}


def test_direct_audit_inserts_and_migration_actions_are_inventoried():
    classified = json.loads(MANIFEST.read_text(encoding='utf-8'))['actions']
    writers = set()
    for path in (ROOT / 'app').rglob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        if any(isinstance(n, ast.Constant) and isinstance(n.value, str)
               and re.search(r'insert\s+into\s+(?:public\.)?audit_logs\b', n.value, re.I)
               for n in ast.walk(tree)):
            writers.add(path.relative_to(ROOT / 'app').as_posix())
    assert writers == {'core/db.py', 'services/agent_audit.py'}, 'Novo escritor direto exige inventário.'
    for path in (ROOT / 'migrations').glob('*.sql'):
        sql = path.read_text(encoding='utf-8')
        for action in re.findall(r"values\s*\(\s*'app'\s*,\s*'([^']+)'", sql, re.I):
            assert action in classified, f'{path.name}: ação SQL sem classificação: {action}'


def test_deduplication_actions_are_preserved():
    classified = json.loads(MANIFEST.read_text(encoding='utf-8'))['actions']
    for path in (ROOT / 'app').rglob('*.py'):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if (node.func.attr != 'record' or not isinstance(node.func.value, ast.Name)
                    or node.func.value.id != 'agent_audit'):
                continue
            once = next((k.value for k in node.keywords if k.arg == 'once'), None)
            if once is not None and not (isinstance(once, ast.Constant) and once.value is False):
                assert len(node.args) >= 2
                for action in _values(node.args[1], tree):
                    assert classified.get(action) == 0, f'{path}: deduplicação exige preservar {action}'
