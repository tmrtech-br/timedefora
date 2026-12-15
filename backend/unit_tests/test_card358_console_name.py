"""Nome cadastrado deve alcançar o destino PSN sem substituir identidade privada."""
from collections import defaultdict
from types import SimpleNamespace as NS
import sqlite3
import pytest
from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.services import consoles,settings_store


def test_console_ref_carries_name_from_database_to_psn_target(monkeypatch):
    row=defaultdict(lambda:None,console_pk='a857c715-2bf4-4806-a726-7e4c4efd3824',
        console_name='PS5-TDF-0001',console_name_unique=True,platform_code='PS5',method='remote_play_native',
        network_route='internet_psn',console_identifier=None)
    queries=[]
    def execute(query,args):
        queries.append(query)
        return NS(fetchone=lambda:row)
    monkeypatch.setattr(settings_store,'get_settings',lambda _: {})
    ref=consoles.console_ref(NS(execute=execute),row['console_pk'])
    target=NativePsnOrLanRemotePlayAdapter._target(ref)
    assert target['console_name']=='PS5-TDF-0001'
    assert target['console_identifier'] is None
    assert target['console_name_unique'] is True
    assert target['route']=='internet_psn'
    assert 'c.name' in queries[0] and 'console_name' in queries[0]


@pytest.mark.parametrize('second_name,deleted,unique',[
    ('PS5-TDF-0001',False,False),(' PS5-TDF-0001 ',False,False),
    ('PS5-other',False,True),('PS5-TDF-0001',True,True)])
def test_actual_name_uniqueness_query_and_dispatch(monkeypatch,second_name,deleted,unique):
    """Executa a seleção SQL real em banco só de memória, com nomes repetidos.

    SQLite só adapta placeholders/btrim/bool; joins e NOT EXISTS são os do serviço.
    """
    from consoleagent.video_quality import for_console
    db=sqlite3.connect(':memory:')
    db.row_factory=sqlite3.Row
    db.create_function('btrim',1,lambda s:s.strip() if s is not None else None)
    try:
        db.executescript('''
          create table consoles(id text,name text,physical_device_id text,platform_id text,deleted_at text);
          create table platforms(id text,code text);
          create table console_connection_configs(console_id text,agent_id text,capture_device_id text,
            control_adapter_id text,method text,network_route text,console_identifier text);
          create table console_agents(id text,endpoint_url text,outbound_token_enc text);
          create table capture_devices(id text,device_identifier text);
          create table control_adapters(id text,identifier text);
          insert into platforms values('ps5','PS5');
          insert into consoles values('first','PS5-TDF-0001','physical1','ps5',null);
        ''')
        db.execute('insert into consoles values(?,?,?,?,?)',
            ('second',second_name,'physical2','ps5','deleted' if deleted else None))
        def execute(query,args):
            result=db.execute(query.replace('%s','?'),args).fetchone()
            row=defaultdict(lambda:None,dict(result))
            if 'console_name_unique' in row:
                row['console_name_unique']=bool(row['console_name_unique'])
            return NS(fetchone=lambda:row)
        monkeypatch.setattr(settings_store,'get_settings',lambda _: {})
        cfg=NS(consoles={'PS5-TDF-0001':{'video_quality_experiment':{'enabled':True}}})
        for ident in ('first','second') if not unique else ('first',):
            ref=consoles.console_ref(NS(execute=execute),ident)
            target=NativePsnOrLanRemotePlayAdapter._target(ref)
            assert target['console_name_unique'] is unique
            assert for_console(cfg,ident,{'target':target}).enabled is unique
    finally:
        db.close()
