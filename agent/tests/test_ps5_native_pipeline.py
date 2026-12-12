"""Todas as etapas com sockets/HTTP substituídos, inclusive falhas e cancelamento."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace as Obj

import pytest

from remoteplay.psn import connection as c


@pytest.fixture
def pipeline(monkeypatch):
    # A descoberta de redes agora é uma dependência externa do pipeline PS5.
    @asynccontextmanager
    async def networks(**kwargs):
        yield [(Obj(nat_kind='stable'), ())]
    monkeypatch.setattr('remoteplay.psn.network.open_networks', networks)
    monkeypatch.setattr('remoteplay.psn.network.firewall_diagnostic', lambda: 'Firewall sintético.')
    calls = []
    peer = Obj(duid='ab'*32, session=Obj(account_id='42'), data1=b'', data2=b'')
    req = {'reqId':1, 'connRequest': {'candidate':[{'type':'LOCAL','addr':'192.0.2.10','port':1000}]}}
    offer = Obj(request=req, custom_data=b'')
    @asynccontextmanager
    async def remote(*a, **kw):
        assert a[2] == 'PS5' and kw['duid'] == 'ab'*32
        try:
            calls.append('peer')
            yield peer, None
        finally: calls.append('close_peer')
    async def devices(*a): return [{'duid':'ab'*32, 'platform':'PS5','remoteplay_enabled':True}]
    async def control_offer(*a): return offer
    async def media_offer(*a, **kw):
        assert kw['platform'] == 'PS5'
        return offer
    @asynccontextmanager
    async def candidates(*a, **kw):
        assert a[3] == 'PS5'
        calls.append('udp')
        try: yield Obj(), req
        finally: calls.append('close_udp')
    async def select(*a): return {'type':'STUN','addr':'192.0.2.20','port':1000}
    async def accept(*a): assert a[3] == 'PS5'
    @asynccontextmanager
    async def rudp(*a):
        calls.append('rudp')
        try: yield Obj(), 1
        finally: calls.append('close_rudp')
    async def register(*a, **kw):
        assert kw['platform'] == 'PS5'
        calls.append('register')
        return Obj()
    async def init(*a, **kw):
        assert kw['platform'] == 'PS5'
        return b'n'*16
    async def auth(*a, **kw):
        assert kw['platform'] == 'PS5'
        return None, b''
    class Control:
        identifier = b'id'
        def __init__(self,*a): pass
        async def close(self): calls.append('close_control')
        async def switch_to_media(self): calls.append('switch')
    @asynccontextmanager
    async def media(*a,**kw):
        assert kw['platform'] == 'PS5'
        calls.append('media')
        try: yield Obj()
        finally: calls.append('close_media')
    for name,value in [('open_remote_peer',remote),('confirm_control_offer',control_offer),
                        ('wait_for_media_offer',media_offer),('open_control_candidates',candidates),
                        ('select_control_candidate',select),('accept_control_candidate',accept),
                        ('open_control_rudp',rudp),('register_ps4',register),('initialize_ps4_session',init),
                        ('authenticate_ps4_control',auth),('Ps4Control',Control),('open_ps4_media',media)]:
        monkeypatch.setattr(c,name,value)
    monkeypatch.setattr('remoteplay.psn.devices.list_psn_devices', devices)
    return calls, peer


async def open_pipeline(progress=lambda *a:None):
    receiver = Obj(latest_video=Obj(width=1280,height=720))
    return c.open_psn_connection(None,'SYNTHETIC-TOKEN',receiver,progress,platform='PS5',duid='ab'*32,
                                  enabled=True,expected_account='42')


@pytest.mark.asyncio
async def test_full_platform_pipeline_closes_in_reverse_order(pipeline):
    calls,_ = pipeline
    reports=[]
    async with await open_pipeline(lambda stage,message,*a: reports.append((stage,message,a))):
        assert calls[-1] == 'media'
    assert calls[-6:] == ['close_media','close_udp','close_control','close_rudp','close_udp','close_peer']
    assert all('abab' not in str(x) and '192.0.2' not in str(x) and 'SYNTHETIC-TOKEN' not in str(x) for x in reports)


@pytest.mark.asyncio
@pytest.mark.parametrize('account,duid', [('43','ab'*32),('42','cd'*32)])
async def test_session_divergence_closes_before_control(pipeline,account,duid):
    calls,peer = pipeline
    peer.session.account_id,peer.duid = account,duid
    with pytest.raises(ValueError):
        async with await open_pipeline(): pass
    assert calls == ['peer','close_peer']


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['register_ps4','initialize_ps4_session','authenticate_ps4_control','wait_for_media_offer'])
async def test_timeout_closes_all_acquired_resources(monkeypatch,pipeline,stage):
    calls,_=pipeline
    async def blocked(*a,**kw): await asyncio.Future()
    monkeypatch.setattr(c,stage,blocked)
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(.01):
            async with await open_pipeline(): pass
    assert calls[-1]=='close_peer' and calls.count('udp') == calls.count('close_udp')
    assert 'close_rudp' in calls
