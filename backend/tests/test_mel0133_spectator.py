"""Real schema and API flow with simulated adapter, only disposable local QA DB."""
from uuid import UUID
from psycopg.types.json import Jsonb

from app.core.db import tx
from app.services import spectator_authority
from app.services.spectators import Denied
from conftest import at, login, make_user, pay, reserve
import pytest


def test_paid_queue_active_session_optout_and_http_gate(world, freeze):
    player, viewer = make_user('spectator_player'), make_user('spectator_viewer')
    playing_api, viewer_api = login(player), login(viewer)
    first = reserve(playing_api, world, 10)
    assert first.status_code == 201, first.text
    first=first.json()
    assert pay(playing_api,first['id']).status_code == 200
    queued = reserve(viewer_api, world, 10)
    assert queued.status_code == 201, queued.text
    queued=queued.json()
    assert pay(viewer_api,queued['id']).status_code == 200
    freeze(at(2,8,0))
    joined=playing_api.post(f'/reservations/{first["id"]}/join',json={'input_device':'gamepad'})
    assert joined.status_code == 200, joined.text
    with tx() as conn:
        conn.execute("insert into global_settings(key,value) values ('spectator_console_ids',%s)",
                     (Jsonb([str(world['console']['id'])]),))
        token,grant=spectator_authority.issue(conn,viewer['id'],UUID(queued['id']))
    with tx() as conn:
        assert spectator_authority.validate(conn,viewer['id'],UUID(queued['id']),token)['id']==grant['id']
    denied=viewer_api.post(f'/reservations/{queued["id"]}/spectator-token',json={'attempt_id':str(grant['id'])})
    assert denied.status_code == 403 and denied.json()['code']=='privacy_not_proven'
    opted=playing_api.put(f'/reservations/{first["id"]}/spectator-preference',json={'allowed':False})
    assert opted.status_code == 200, opted.text
    with tx() as conn:
        with pytest.raises(Denied): spectator_authority.validate(conn,viewer['id'],UUID(queued['id']),token)
    room=viewer_api.get(f'/reservations/{queued["id"]}/waiting-room')
    assert room.status_code == 200, room.text
    assert room.json()['spectator']['state']=='player_opted_out'
    assert room.json()['spectator']['enabled'] is False
