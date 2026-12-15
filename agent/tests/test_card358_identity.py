"""Regressão da projeção não secreta do connect real de 15/12/2026."""
from types import SimpleNamespace as NS
import pytest
from consoleagent.video_quality import for_console

CONSOLE_ID='a857c715-2bf4-4806-a726-7e4c4efd3824'
NAME='PS5-TDF-0001'
REAL_CONNECT={'method':'remote_play_native','target':{
    'route':'internet_psn','platform_code':'PS5','console_identifier':None}}


def config(entries=None):
    return NS(consoles=entries if entries is not None else {
        NAME:{'video_quality_experiment':{'enabled':True}}})


def test_original_connect_has_no_information_to_match_local_name():
    assert not for_console(config(),CONSOLE_ID,REAL_CONNECT).enabled


def test_backend_console_name_resolves_real_connect_after_fix():
    body={**REAL_CONNECT,'target':{**REAL_CONNECT['target'],'console_name':NAME,'console_name_unique':True}}
    assert for_console(config(),CONSOLE_ID,body).enabled


@pytest.mark.parametrize('source', ['target','settings','top'])
def test_name_resolution_accepts_existing_envelopes(source):
    values={'console_name':NAME,'console_name_unique':True}
    body={source:values} if source!='top' else values
    assert for_console(config(),CONSOLE_ID,body).enabled


def test_uuid_disable_has_priority_over_identifier_and_name():
    cfg=config({CONSOLE_ID:{'video_quality_experiment':{'enabled':False}},
        'alias':{'video_quality_experiment':{'enabled':True}},
        NAME:{'video_quality_experiment':{'enabled':True}}})
    assert not for_console(cfg,CONSOLE_ID,{'target':{
        'console_identifier':'alias','console_name':NAME,'console_name_unique':True}}).enabled


def test_identifier_without_flag_does_not_hide_named_experiment():
    cfg=config({'alias':{'nickname':'console'},NAME:{'video_quality_experiment':{'enabled':True}}})
    assert for_console(cfg,CONSOLE_ID,{'target':{
        'console_identifier':'alias','console_name':NAME,'console_name_unique':True}}).enabled


def test_unconfigured_console_and_offer_do_not_enable_experiment():
    assert not for_console(config(),'other',{'target':{'console_name':'PS5-other'},
        'offer':{'console_name':NAME,'video_quality_experiment':{'enabled':True}}}).enabled


def test_explicit_identifier_disable_has_priority_over_name():
    cfg=config({'alias':{'video_quality_experiment':{'enabled':False}},
                NAME:{'video_quality_experiment':{'enabled':True}}})
    assert not for_console(cfg,CONSOLE_ID,{'target':{
        'console_identifier':'alias','console_name':NAME}}).enabled


def test_opaque_selected_identifier_is_not_written_to_log(caplog):
    from consoleagent.video_quality import resolve_for_console,log_experiment
    secret='ab'*32
    cfg=config({secret:{'video_quality_experiment':{'enabled':True}}})
    quality,key,source=resolve_for_console(cfg,CONSOLE_ID,{'target':{'console_identifier':secret}})
    with caplog.at_level('INFO'):
        log_experiment(CONSOLE_ID,quality,key,source)
    assert secret not in caplog.text and 'chave_local_opaca' in caplog.text


def test_applied_log_reports_selected_key_without_remote_identity(caplog):
    from consoleagent.video_quality import resolve_for_console,log_experiment
    body={**REAL_CONNECT,'target':{**REAL_CONNECT['target'],'console_name':NAME,'console_name_unique':True,
          'psn_device_uid':'SECRET-DUID','psn_account_id':'SECRET-ACCOUNT'}}
    quality,key,source=resolve_for_console(config(),CONSOLE_ID,body)
    with caplog.at_level('INFO'):
        log_experiment(CONSOLE_ID,quality,key,source)
        log_experiment(CONSOLE_ID,for_console(config(),'other',{}),None,'none')
    assert 'aplicado=true' in caplog.text and 'aplicado=false' in caplog.text
    assert 'chave_config=PS5-TDF-0001' in caplog.text and 'origem=console_name' in caplog.text
    assert 'SECRET' not in caplog.text


@pytest.mark.parametrize('enabled',[True,False])
def test_psn_connect_applies_and_logs_named_flag_even_when_reusing_runtime(monkeypatch,caplog,enabled):
    from fastapi.testclient import TestClient
    from consoleagent.config import AgentConfig
    from consoleagent import server
    cfg=AgentConfig('unused','synthetic','synthetic',ps5_psn_native_enabled=True,
        consoles={NAME:{'video_quality_experiment':{'enabled':enabled}}})
    calls=[]
    class Runtime:
        def __init__(self,cfg,deps):
            self.link,self.job,self.cfg=deps.link,None,cfg
        def start_job(self,*args):
            calls.append(args)
            return NS(state='ok',message='offline',step='done',data={})
    monkeypatch.setattr(server,'ConsoleRuntime',Runtime)
    monkeypatch.setattr(server,'PsnLink',lambda **kw:NS(kind='psn'))
    monkeypatch.setattr(server,'target_from',lambda *a:NS())
    body={**REAL_CONNECT,'target':{**REAL_CONNECT['target'],'console_name':NAME,'console_name_unique':True,
        'ps5_association':{'contract':'synthetic'},'psn_account_id':'synthetic'}}
    app=server.create_app(cfg)
    with caplog.at_level('INFO'),TestClient(app) as client:
        for attempt in range(2):
            response=client.post(f'/v1/consoles/{CONSOLE_ID}/connect',json=body,
                headers={'Authorization':'Bearer synthetic'})
            assert response.status_code==200 and response.json()['ok']
            if attempt==0:
                cfg.consoles[NAME]['video_quality_experiment']['enabled']=not enabled
        runtime=app.state.runtimes[CONSOLE_ID]
        assert runtime.link.video_quality_experiment.enabled is enabled
        assert runtime.link.video_quality_config_key==NAME
    messages=[r.message for r in caplog.records if r.message.startswith('video_quality_experiment ')]
    assert len(calls)==2 and len(messages)==2
    assert all(f'aplicado={str(enabled).lower()}' in m and f'chave_config={NAME}' in m for m in messages)


@pytest.mark.parametrize('unique',[False,None,'true',1])
def test_ambiguous_or_unverified_name_never_enables_experiment(caplog,unique):
    from consoleagent.video_quality import resolve_for_console,log_experiment
    for ident in (CONSOLE_ID,'b857c715-2bf4-4806-a726-7e4c4efd3824'):
        body={'target':{'console_name':NAME,'console_name_unique':unique},
              'settings':{'console_name':NAME,'console_name_unique':True}}
        quality,key,source=resolve_for_console(config(),ident,body)
        assert not quality.enabled
        with caplog.at_level('INFO'):
            log_experiment(ident,quality,key,source)
    assert 'aplicado=false' in caplog.text
    assert ('motivo=nome_ambiguo' if unique is False else 'motivo=unicidade_nao_confirmada') in caplog.text


@pytest.mark.parametrize('field', ['console_id','console_identifier'])
def test_unique_name_requirement_does_not_override_uuid_or_identifier(field):
    key=CONSOLE_ID if field=='console_id' else 'alias'
    cfg=config({key:{'video_quality_experiment':{'enabled':True}}})
    assert for_console(cfg,CONSOLE_ID,{'target':{'console_identifier':'alias',
        'console_name':NAME,'console_name_unique':False}}).enabled
