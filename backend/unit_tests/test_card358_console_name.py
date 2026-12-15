"""Nome cadastrado deve alcançar o destino PSN sem substituir identidade privada."""
from collections import defaultdict
from types import SimpleNamespace as NS
from app.gamebridge.agent_client import NativePsnOrLanRemotePlayAdapter
from app.services import consoles,settings_store


def test_console_ref_carries_name_from_database_to_psn_target(monkeypatch):
    row=defaultdict(lambda:None,console_pk='a857c715-2bf4-4806-a726-7e4c4efd3824',
        console_name='PS5-TDF-0001',platform_code='PS5',method='remote_play_native',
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
    assert target['route']=='internet_psn'
    assert 'c.name' in queries[0] and 'console_name' in queries[0]
