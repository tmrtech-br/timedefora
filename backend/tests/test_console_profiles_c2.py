"""C2: prazo inicial, diagnóstico de vencimento e autoria da despublicação."""
from datetime import timedelta

import psycopg
import pytest

from app import seed
from app.core import timeutil
from app.core.db import one, tx
from app.services import console_profiles as profiles, launch_scripts, preparation
from conftest import login, make_user, pay, admin_api
from test_console_profiles import owned, propose, review, activate, owner_api
from test_console_profiles_c1 import material
from test_physical_console import book


@pytest.mark.parametrize('proposal', ['none', 'before', 'during'])
def test_initial_seven_days_keep_offer_publication_booking_and_legacy_preparation(owned, freeze, proposal):
    material(owned)
    with tx() as conn:
        before = launch_scripts.game_payload(conn, owned['console']['id'], owned['game'])
    if proposal == 'before':
        propose(owned)
    activate(owned)
    if proposal == 'during':
        propose(owned)
    with tx() as conn:
        state = profiles.current(conn, owned['console']['id'])
        assert state['requirement_enabled'] and state['initial_adequacy']
        assert one(conn, 'select is_published from consoles')['is_published']
        conn.execute('update consoles set is_published=false')
        conn.execute('update consoles set is_published=true')  # proposta não impede republicação durante o prazo
        assert launch_scripts.game_payload(conn, owned['console']['id'], owned['game']) == before
        assert launch_scripts.for_console(conn, owned['console']['id'], owned['game']['id'])['steps'] == ['cross']
    api = login(make_user('initial_grace'))
    reservation = book(api, owned)
    assert reservation.status_code == 201, reservation.text
    assert pay(api, reservation.json()['id']).status_code == 200
    freeze(timeutil.now().replace(hour=8))
    assert preparation.ensure_now(reservation.json()['id']) == 'ready'


def test_initial_registration_and_review_respect_existing_bookings_without_removing_offer(owned):
    api = login(make_user('initial_commitment'))
    reservation = book(api, owned)
    assert reservation.status_code == 201, reservation.text
    activate(owned)
    profile = propose(owned)
    review(owned, profile)
    with tx() as conn:
        assert one(conn, 'select is_published from consoles')['is_published']
        assert one(conn, 'select status from reservations')['status'] == 'pending_payment'
        assert profiles.current(conn, owned['console']['id'])['profile']['state'] == 'aprovado_para_teste'


@pytest.mark.parametrize('proposal', ['none', 'before', 'during'])
@pytest.mark.parametrize('minutes_before,allowed', [(30, True), (29, False), (0, False)])
def test_new_commitment_must_fit_entirely_before_initial_deadline(owned, freeze, proposal, minutes_before, allowed):
    if proposal == 'before':
        propose(owned)
    activate(owned)
    if proposal == 'during':
        propose(owned)
    with tx() as conn:
        due = profiles.current(conn, owned['console']['id'])['deadline']
        conn.execute("update console_game_assignments set ends_at=ends_at+interval '8 days'")
    # Horário fixo só vale no dia atual: o relógio vai para o dia do prazo.
    freeze(due - timedelta(hours=2))
    api = login(make_user('deadline_boundary'))
    response = book(api, owned, start=due-timedelta(minutes=minutes_before), minutes=30)
    assert response.status_code == (201 if allowed else 409), response.text
    if not allowed:
        assert response.json()['code'] == 'profile_not_enabled'


@pytest.mark.parametrize('manual', ['none', 'before_expiry', 'after_expiry', 'invalid_validation'])
def test_disable_restores_only_its_own_untouched_publication(owned, freeze, manual):
    activate(owned)
    propose(owned)
    with tx() as conn:
        conn.execute("update console_game_assignments set ends_at=ends_at+interval '8 days'")
        if manual == 'before_expiry':
            conn.execute('update consoles set is_published=false')
        due = profiles.current(conn, owned['console']['id'])['deadline']
    freeze(due)
    with tx() as conn:
        assert profiles.expire_deadlines(conn, timeutil.now(), strict=True) == {'expired': 1, 'failed': 0}
        assert not one(conn, 'select is_published from consoles')['is_published']
        if manual == 'after_expiry':
            conn.execute('update consoles set is_published=false')  # false -> false é intenção manual válida
        elif manual == 'invalid_validation':
            conn.execute('update console_connection_configs set control_validated_at=null')
        profiles.deactivate_requirement(conn, owned['console']['id'])
        assert one(conn, 'select is_published from consoles')['is_published'] is (manual == 'none')
        profiles.deactivate_requirement(conn, owned['console']['id'])
        assert one(conn, 'select is_published from consoles')['is_published'] is (manual == 'none')


def test_changing_previously_enabled_profile_is_immediate_even_before_deadline(owned):
    material(owned)
    first = propose(owned)
    review(owned, first)
    with tx() as conn:
        # Simula somente nesta fixture a prova física que nenhuma API de tela pode emitir.
        conn.execute("""update console_profiles set state='habilitado',verified_at=%s,
                        verification_reference='synthetic-console-proof' where id=%s""", (timeutil.now(), first['id']))
        assert one(conn, 'select profile_first_enabled_at from physical_console_devices')['profile_first_enabled_at']
        conn.execute('update console_connection_configs set profile_version=1')
    activate(owned)
    with tx() as conn:
        due = profiles.current(conn, owned['console']['id'])['deadline']
        assert timeutil.now() < due
        assert not profiles.current(conn, owned['console']['id'])['initial_adequacy']
        conn.execute('update consoles set is_published=false')
        conn.execute('update consoles set is_published=true')
    second = propose(owned, version=1)
    assert second['state'] == 'proposto'
    with tx() as conn:
        assert not one(conn, 'select is_published from consoles')['is_published']
        assert one(conn, 'select profile_first_enabled_at from physical_console_devices')['profile_first_enabled_at']
        with pytest.raises(psycopg.errors.CheckViolation), conn.transaction():
            conn.execute('update consoles set is_published=true')


@pytest.mark.parametrize('actor', ['owner', 'admin'])
def test_manual_withdrawal_during_grace_is_not_undone_by_deactivation(owned, actor):
    activate(owned)
    propose(owned)
    api = owner_api(owned) if actor == 'owner' else admin_api('manual_withdrawal')[0]
    response = api.post(f"/{actor}/consoles/{owned['console']['id']}/unpublish")
    assert response.status_code == 200, response.text
    with tx() as conn:
        profiles.deactivate_requirement(conn, owned['console']['id'])
        assert not one(conn, 'select is_published from consoles')['is_published']
        assert one(conn, 'select agent_capacity_released from consoles')['agent_capacity_released']


def test_deadline_strict_mode_exposes_original_database_error(world, monkeypatch):
    activate(world)
    def fail(conn, device_id, moment):
        conn.execute('select 1/0')
    monkeypatch.setattr(profiles, '_expire_device', fail)
    with tx() as conn, pytest.raises(psycopg.errors.DivisionByZero):
        profiles.expire_deadlines(conn, timeutil.now() + timedelta(days=7), strict=True)


def test_seed_recreates_adequacy_templates_after_cascade_truncation():
    # O clean da suíte trunca users CASCADE e leva notification_templates (updated_by FK).
    with tx() as conn:
        conn.execute("delete from notification_templates where code='profile_adequacy_expired'")
        seed.base(conn)
        templates = conn.execute("select channel,body_text from notification_templates where code='profile_adequacy_expired'").fetchall()
        assert {t['channel'] for t in templates} == {'in_app', 'email'}
        assert all('analisará' in t['body_text'] and 'Iniciamos o reembolso' not in t['body_text'] for t in templates)
