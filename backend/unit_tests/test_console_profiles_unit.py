"""Decisões de identidade sem banco, rede ou serviços."""
from datetime import datetime, timedelta, timezone

import pytest

from app.core.errors import AppError
from app.services.profile_policy import normalize_account, deadline, require_testable, public_profile, require_current_material, requirement_enforced, validate_profile_name, psn_name_warning


@pytest.mark.parametrize('raw', ['0', '-1', 'abc', str(2**64), '', None])
def test_reject_invalid_identity_without_echo(raw):
    with pytest.raises(AppError) as error:
        normalize_account(raw)
    assert error.value.code == 'invalid_profile_account'
    assert error.value.message == 'Conta Sony inválida. Refaça o vínculo PSN.'


def test_account_normalization_and_seven_days():
    assert normalize_account('00042') == '42'
    assert normalize_account('KgAAAAAAAAA=') == '42'
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert deadline(start) == start + timedelta(days=7)


@pytest.mark.parametrize('state', ['proposto', 'suspenso', 'retirado', None])
def test_stale_or_unapproved_profile_cannot_consume_local_script(state):
    with pytest.raises(AppError):
        require_testable({'profile_requirement_enabled': True, 'profile_version': 2, 'version': 1, 'state': state, 'is_current': True})


def test_approved_current_profile_can_test_but_legacy_is_unchanged():
    require_testable({'profile_version': 0})
    require_testable({'profile_requirement_enabled': True, 'profile_version': 2, 'version': 2, 'state': 'aprovado_para_teste', 'is_current': True})


@pytest.mark.parametrize('state', ['proposto', 'aprovado_para_teste', 'suspenso', 'retirado', None])
def test_disabled_requirement_never_restricts_profile_history(state):
    require_testable({'profile_requirement_enabled': False, 'profile_version': 9,
                      'version': 1, 'state': state, 'is_current': False})


def test_public_projection_never_exposes_account_secret():
    data = public_profile({'id': 'synthetic', 'version': 2, 'expected_account_enc': 'secret',
                           'expected_account_hash': 'digest', 'display_name': 'QA', 'psn_online_id': 'QA_PSN', 'state': 'proposto'})
    assert data['display_name'] == 'QA'
    assert data['psn_online_id'] == 'QA_PSN'
    assert not any('account' in key for key in data)


@pytest.mark.parametrize('material', [None, {}, {'profile_version': 2},
    {'profile_version': 2, 'steps': []}, {'profile_version': 1, 'steps': ['cross']},
    {'profile_version': 1, 'title_id': 'CUSA00001'}])
def test_a16_no_missing_stale_or_empty_material_can_fall_back_to_local_config(material):
    with pytest.raises(AppError) as error:
        require_current_material(2, material)
    assert error.value.code == 'stale_profile_material'


@pytest.mark.parametrize('material', [{'profile_version': 2, 'steps': ['cross']},
                                     {'profile_version': 2, 'title_id': 'CUSA00001'}])
def test_current_explicit_material_is_usable(material):
    require_current_material(2, material)


def test_off_still_allows_missing_material():
    require_current_material(0, None)


@pytest.mark.parametrize('value', ['AAAAAAAAAAA=', 'KgAAAAAAAAA', 'KgAAAAAAAAA=\n', 'YWJj', '18446744073709551616'])
def test_malformed_or_zero_encoded_identity_is_refused(value):
    with pytest.raises(AppError):
        normalize_account(value)


@pytest.mark.parametrize('version', [0, 1, 7])
def test_initial_grace_is_independent_of_proposals(version):
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    row = {'profile_requirement_enabled': True, 'profile_first_enabled_at': None,
           'profile_deadline': deadline(start), 'profile_version': version, 'state': 'proposto'}
    assert not requirement_enforced(row, start)
    assert not requirement_enforced(row, deadline(start) - timedelta(microseconds=1))
    require_testable(row, start)
    assert requirement_enforced(row, deadline(start))
    with pytest.raises(AppError):
        require_testable(row, deadline(start))


def test_once_enabled_a_profile_never_gets_initial_grace_again():
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    row = {'profile_requirement_enabled': True, 'profile_first_enabled_at': start,
           'profile_deadline': deadline(start)}
    assert requirement_enforced(row, start)
    row['profile_requirement_enabled'] = False
    assert not requirement_enforced(row, start)


@pytest.mark.parametrize('value', [None, '', '   ', '\t\n', 'X' * 81])
def test_required_psn_name_is_validated_without_echo(value):
    with pytest.raises(AppError) as error:
        validate_profile_name(value, 'psn_online_id')
    assert error.value.code == 'invalid_psn_online_id'


def test_psn_name_is_a_separate_snapshot_with_generic_warning():
    assert validate_profile_name(' QA_PSN ', 'psn_online_id') == 'QA_PSN'
    assert psn_name_warning('QA_PSN', 'QA_PSN') is None
    assert psn_name_warning('QA_PSN', None) is None
    assert psn_name_warning('QA_PSN', '') is None
    assert psn_name_warning('OUTRO_PSN', 'QA_PSN') == 'psn_online_id_mismatch'
    public = public_profile({'display_name': 'Barra QA', 'psn_online_id': 'OUTRO_PSN',
                             'warning_code': 'psn_online_id_mismatch', 'state': 'proposto'})
    assert public['state'] == 'proposto' and public['warning']
    assert 'QA_PSN' not in public['warning'] and 'OUTRO_PSN' not in public['warning']


@pytest.mark.parametrize('field,code', [('display_name', 'invalid_profile_name'),
                                        ('psn_online_id', 'invalid_psn_online_id')])
@pytest.mark.parametrize('value', [None, '', '   ', '\t\n', 'X' * 81, 'QA\nPSN'])
def test_both_required_names_reject_invalid_input_without_echo(field, code, value):
    with pytest.raises(AppError) as error:
        validate_profile_name(value, field)
    assert error.value.code == code
    assert 'QA' not in error.value.message and 'X' * 81 not in error.value.message


@pytest.mark.parametrize('field', ['display_name', 'psn_online_id'])
def test_both_names_accept_limit_and_trim(field):
    assert validate_profile_name(' X ', field) == 'X'
    assert validate_profile_name('X' * 80, field) == 'X' * 80
