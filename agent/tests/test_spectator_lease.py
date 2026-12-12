"""Relative monotonic leases, including slow negotiation; no media/network."""
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from consoleagent.spectators import PeerLease, lease_seconds


def test_wall_clock_skew_does_not_change_lease_or_allow_media_during_negotiation():
    now=[10.]
    with patch('time.time',return_value=-10**12):
        lease=PeerLease(clock=lambda:now[0])
    now[0]+=5
    assert lease.valid() and not lease.media_allowed()
    with patch('time.time',return_value=10**12): lease.renew_ms(2000)
    assert lease.media_allowed()
    now[0]+=2.001
    assert not lease.valid() and not lease.media_allowed()
    with pytest.raises(PermissionError): lease.renew_ms(2000)


def test_hard_negotiation_ceiling_cannot_be_extended():
    now=[0.]
    lease=PeerLease(clock=lambda:now[0])
    now[0]=10.001
    assert not lease.valid()
    with pytest.raises(PermissionError): lease.renew_ms(2000)


@pytest.mark.parametrize('value',[0,-1,2001,10000,True,2.5,float('nan'),'2000',None])
def test_relative_lease_rejects_invalid_or_excessive_values(value):
    with pytest.raises(ValueError): lease_seconds(value)
