"""Fronteira P1: senha/MFA/autorização sem acesso a Sony, cofre ou agente."""
import ast
from pathlib import Path


def test_security_service_cannot_reach_sony_or_concrete_adapters():
    root = Path(__file__).resolve().parents[1] / 'app'
    tree = ast.parse((root / 'services' / 'ps_app_link.py').read_text(encoding='utf-8'))
    imports = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        if isinstance(node, ast.ImportFrom):
            imports.add(node.module or '')
            imports.update(alias.name for alias in node.names)
    prohibited = {'httpx', 'requests', 'urllib', 'socket', 'subprocess', 'psn_oauth',
                  'agent_client', 'gamebridge', 'consoleagent', 'psn_accounts'}
    assert not {part for name in imports for part in name.split('.')} & prohibited


def test_new_security_routes_use_existing_authentication_dependencies():
    from app.routers import owner, psn_accounts
    for router, dependency in ((owner.router, owner.enrolled_owner),
                               (psn_accounts.router, psn_accounts.ADMIN)):
        routes = [route for route in router.routes if '/app-link/' in route.path]
        assert {route.path.rsplit('/', 1)[-1] for route in routes} == {'start', 'identify', 'confirm', 'revoke', 'state', 'notice'}
        for route in routes:
            assert route.methods == ({'GET'} if route.path.endswith(('/state', '/notice')) else {'POST'})
            assert dependency in [item.call for item in route.dependant.dependencies]
