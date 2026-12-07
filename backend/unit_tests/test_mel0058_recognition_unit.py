"""MEL-0058: regras de admissão sem banco/console."""
from types import SimpleNamespace as NS
import pytest
from app.routers import launch_scripts as router
from app.core.errors import AppError
from contextlib import nullcontext
from uuid import uuid4
from app.gamebridge import AdapterError


@pytest.fixture
def recovery(monkeypatch):
    from unittest.mock import Mock
    conn = Mock()
    token = uuid4()
    current = dict(ok=False, state='stopped', data={})
    claim = dict(recognition_token=token, recoverable=True)
    adapter = NS(script_status=Mock(side_effect=lambda ref: dict(current)))
    monkeypatch.setattr(router, 'tx', lambda *a: nullcontext(conn))
    monkeypatch.setattr(router, '_console', lambda *a: None)
    monkeypatch.setattr(router, 'console_ref', lambda *a: NS(method='test'))
    monkeypatch.setattr(router, 'get_adapter', lambda *a: adapter)
    monkeypatch.setattr(router, 'one', lambda *a: dict(claim))
    audit = Mock()
    monkeypatch.setattr(router, 'audit_event', audit)
    return conn, token, current, claim, adapter, audit


def test_lost_job_releases_stored_token_with_compare_and_set(recovery):
    conn, token, *_ = recovery
    router._status('console', None)
    sql, args = conn.execute.call_args.args
    assert 'recognition_token=%s' in sql and 'recognition_claimed_at=null' in sql
    assert args == ('console', token)


@pytest.mark.parametrize('state', ['connecting', 'unavailable'])
def test_non_idle_agent_preserves_fence(recovery, state):
    conn, token, current, *_ = recovery
    current['state'] = state
    router._status('console', None)
    conn.execute.assert_not_called()


def test_unreachable_agent_preserves_fence(recovery):
    conn, token, current, claim, adapter, _ = recovery
    adapter.script_status.side_effect = AdapterError('agent_timeout', 'Timeout')
    with pytest.raises(AppError):
        router._status('console', None)
    conn.execute.assert_not_called()


def test_recent_claim_preserves_dispatch_window(recovery):
    conn, token, current, claim, *_ = recovery
    claim['recoverable'] = False
    router._status('console', None)
    conn.execute.assert_not_called()


def test_admin_release_audits_stored_token(recovery):
    conn, token, current, claim, adapter, audit = recovery
    conn.execute.return_value.rowcount = 1
    result = router.admin_release_recognition('console', NS(user_id='operator'))
    assert result == {'ok': True, 'released': True}
    assert audit.call_args.args[1] == 'console.recognition_released'
    assert audit.call_args.kwargs['details']['recognition_token'] == str(token)


@pytest.mark.parametrize('recent,state', [(True, 'stopped'), (False, 'connecting'), (False, 'unavailable')])
def test_admin_release_refuses_unsafe_recovery(recovery, recent, state):
    conn, token, current, claim, adapter, audit = recovery
    claim['recoverable'] = not recent
    current['state'] = state
    with pytest.raises(AppError):
        router.admin_release_recognition('console', NS(user_id='operator'))
    conn.execute.assert_not_called()
    audit.assert_not_called()


def test_admin_release_requires_operator():
    route = next(r for r in router.admin_router.routes if r.path.endswith('/recognition/release'))
    assert 'POST' in route.methods
    assert any(dep.call is router.OPERATOR for dep in route.dependant.dependencies)

class Conn:
    def __init__(self): self.queries = []
    def execute(self, sql, args=()):
        self.queries.append(sql)
        return NS(fetchall=lambda: [])

@pytest.mark.parametrize('busy,code', [('session','session_active'), ('preparation','preparing'), ('reservation','reservation_active'), ('maintenance','maintenance_required')])
def test_linked_recognition_refuses_busy_physical_console(monkeypatch, busy, code):
    def one(conn, sql, args=()):
        if 'game_sessions' in sql: return {'busy':1} if busy == 'session' else None
        if 'console_preparations' in sql: return {'busy':1} if busy == 'preparation' else None
        if 'reservations' in sql: return {'busy':1} if busy == 'reservation' else None
        if "status<>'maintenance'" in sql: return {'busy':1} if busy == 'maintenance' else None
        return None
    monkeypatch.setattr(router, 'one', one)
    with pytest.raises(AppError) as error:
        router._recognition_idle(Conn(), 'console')
    assert error.value.code == code

def test_material_payload_uses_verified_row_name(monkeypatch):
    from app.services import launch_scripts as ls, settings_store
    monkeypatch.setattr(settings_store, 'get_settings', lambda c: {'console_reconnect_timeout_seconds':30})
    monkeypatch.setattr(ls, 'guard_material', lambda *a: None)
    monkeypatch.setattr(ls, '_row', lambda *a: dict(title_id='CUSA05904', title_name='Far cry@ 5',
        settle_seconds=None, row_name_verified=True))
    out = ls.game_payload(None, 'console', {'id':'game', 'title':'Far Cry 5'})
    assert out['row_name_verified'] is True and out['title_name'] == 'Far cry@ 5'

@pytest.mark.parametrize('role', ['admin','owner'])
def test_save_uses_confirmed_receipt_exact_name_and_profile(monkeypatch,role):
    from contextlib import nullcontext
    from uuid import UUID
    c=Conn();c.args=[]
    c.execute=lambda sql,args=(): c.args.append((sql,args)) or NS(fetchall=lambda:[],fetchone=lambda:None)
    token=UUID('00000000-0000-4000-8000-000000000001')
    receipt=dict(recognition_token=str(token),game_id='game',title_id='CUSA05904',title_name='Far cry@ 5',closed=True,profile_version=2)
    monkeypatch.setattr(router,'_status',lambda *a:dict(ok=True,state='streaming',data=receipt))
    monkeypatch.setattr(router,'tx',lambda *a:nullcontext(c))
    for name in ('_console','_recognition_idle','_linked_game','_assigned_game','require_connection_tested','audit_event'):
        monkeypatch.setattr(router,name,lambda *a,**k:None)
    versions=[]
    monkeypatch.setattr(router,'lock_material_version',lambda conn,cid,version:versions.append(version) or version)
    body=router.TitleIn(recognition_token=token,title_id='CUSA05904',title_name='Far cry@ 5',from_detection=True)
    assert router._save_title('console','game',body,NS(user_id='user'),None if role=='admin' else 'user')['ok']
    assert versions==[2]
    insert=next(args for sql,args in c.args if 'insert into game_launch_scripts' in sql)
    assert insert[3]=='Far cry@ 5' and insert[7] is None
    assert (insert[-2] is not None)==(role=='admin')
    assert any('row_name_verified' in sql and args[0] is True for sql,args in c.args)

@pytest.mark.parametrize('bad', [{'closed':False},{'game_id':'other'},{'title_id':'CUSA99999'},
    {'title_name':'Far Cry 5'},{'recognition_token':'other'}])
def test_forged_or_stale_receipt_never_writes(monkeypatch,bad):
    from uuid import UUID
    token=UUID('00000000-0000-4000-8000-000000000001')
    data=dict(recognition_token=str(token),game_id='game',title_id='CUSA05904',title_name='Far cry@ 5',closed=True)
    data.update(bad)
    monkeypatch.setattr(router,'_status',lambda *a:dict(ok=True,state='streaming',data=data))
    monkeypatch.setattr(router,'tx',lambda *a:pytest.fail('não pode escrever'))
    with pytest.raises(AppError,match='Resultado'):
        router._save_title('console','game',router.TitleIn(recognition_token=token,title_id='CUSA05904',title_name='Far cry@ 5'),NS(user_id='user'),None)

def test_assignment_required_even_when_old_script_exists(monkeypatch):
    monkeypatch.setattr(router,'one',lambda *a:None)
    with pytest.raises(AppError) as error:
        router._assigned_game(None,'console','game')
    assert error.value.status==404

@pytest.mark.parametrize('ok', [False,True])
def test_divergent_code_revokes_approval_and_never_marks_ready(monkeypatch,ok):
    from datetime import datetime,timedelta,timezone
    from unittest.mock import Mock
    from app.services import preparation as prep
    n=datetime.now(timezone.utc);conn=Mock();failed=[]
    monkeypatch.setattr(prep.agent_capacity,'for_console',lambda *a:None)
    monkeypatch.setattr(prep,'deadline',lambda *a:n+timedelta(minutes=1))
    monkeypatch.setattr(prep,'console_ref',lambda *a:NS(settings={}))
    monkeypatch.setattr(prep.profile_guard,'enabled',lambda *a:False)
    monkeypatch.setattr(prep,'_fail',lambda *a,**k:failed.append(True))
    monkeypatch.setattr(prep.agent_audit,'record',lambda *a,**k:None)
    monkeypatch.setattr(prep,'_start_clock',lambda *a:pytest.fail('código divergente não pode liberar'))
    res=NS(ok=ok,simulated=False,message='Divergente',data={'review_required':True})
    assert prep._finish(conn,{'id':'reservation','console_id':'console','game_id':'game'},{'id':'prep'},NS(simulated=False),res,None,n)=='failed'
    assert failed==[True]
    assert 'detection_approved_at=null' in conn.execute.call_args.args[0]


def test_detect_without_lease_treats_precheck_as_idle(monkeypatch):
    """PS5/PSN sem concessão não tem trabalho em andamento: a pré-checagem não pode derrubar a fila."""
    from unittest.mock import Mock
    def no_lease(*a):
        raise AppError(409, 'operation_lease_required', 'Leitura indisponível sem concessão operacional PS5 vigente.')
    monkeypatch.setattr(router, '_status', no_lease)
    stop = RuntimeError('chegou depois da pré-checagem')
    monkeypatch.setattr(router, 'tx', Mock(side_effect=stop))
    with pytest.raises(RuntimeError) as reached:
        router._detect('console', uuid4(), None, 'auto', uuid4())
    assert reached.value is stop


def test_detect_other_status_errors_still_stop(monkeypatch):
    def unreachable(*a):
        raise AppError(409, 'agent_unreachable', 'Sem resposta.')
    monkeypatch.setattr(router, '_status', unreachable)
    with pytest.raises(AppError) as error:
        router._detect('console', uuid4(), None, 'auto', uuid4())
    assert error.value.code == 'agent_unreachable'


def test_recognition_failure_is_audited_without_breaking(monkeypatch):
    from unittest.mock import Mock
    conn, audit = Mock(), Mock()
    monkeypatch.setattr(router, 'tx', lambda *a: nullcontext(conn))
    monkeypatch.setattr(router, 'audit_event', audit)
    token = uuid4()
    router._log_recognition_failure('console', dict(ok=False, state='error', message='x' * 900,
        data=dict(game_id='g', safe_to_continue=True)), token)
    action, table, record = audit.call_args.args[1:4]
    details = audit.call_args.kwargs['details']
    assert (action, table, record) == ('console.recognition_failed', 'consoles', 'console')
    assert len(details['message']) == 600 and details['recognition_token'] == str(token)
    monkeypatch.setattr(router, 'tx', Mock(side_effect=RuntimeError('banco fora')))
    router._log_recognition_failure('console', dict(ok=False, data={}), None)   # não propaga


def test_cleanup_pending_tells_user_to_release_console():
    error = router._adapter_conflict(AdapterError('operation_cleanup_pending', 'Console ou conta ocupado.'))
    assert error.code == 'operation_cleanup_pending'
    assert 'Liberar console' in error.message
    other = router._adapter_conflict(AdapterError('agent_error', 'falhou'))
    assert other.message == 'falhou'


def test_no_lease_clears_stale_recognition_claim(monkeypatch):
    from unittest.mock import Mock
    def no_lease(*a):
        raise AppError(409, 'operation_lease_required', 'sem concessão')
    monkeypatch.setattr(router, '_status', no_lease)
    conn = Mock()
    stop = RuntimeError('depois')
    calls = []
    def fake_tx(*a):
        calls.append(1)
        if len(calls) > 1:
            raise stop
        return nullcontext(conn)
    monkeypatch.setattr(router, 'tx', fake_tx)
    with pytest.raises(RuntimeError):
        router._detect('console', uuid4(), None, 'auto', uuid4())
    sql, args = conn.execute.call_args.args
    assert 'recognition_token=null' in sql and "interval '10 seconds'" in sql and args == ('console',)
