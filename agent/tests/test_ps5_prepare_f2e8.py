"""Etapa 8: preparo isolado, sem Sony, banco ou console fÃ­sico."""
import time

import pytest

from test_cloud_launch import rig, runtime_rig, posts, good, TITLE
from consoleagent.runtime import Fail


@pytest.mark.parametrize('route', ['lan', 'psn'])
@pytest.mark.parametrize('profile', ['Perfil correto', 'Perfil errado'])
def test_guarded_cloud_is_explicitly_unavailable(runtime_rig, rig, monkeypatch, route, profile):
    r = runtime_rig
    r.target.route = 'internet_psn' if route == 'psn' else 'lan'
    r.runtime.cfg.screen_guard_enabled = True
    r.target.profile_version = 1
    r.target.expected_profile_name = profile
    r.target.profile_name_unique = True
    monkeypatch.setattr(r.runtime, '_verify_menu_profile', lambda *a: True)
    monkeypatch.setattr(r.flow, 'open_game', lambda *a, **k: pytest.fail('NÃ£o navegar sem prova PS5'))
    with pytest.raises(Fail, match='profile_proof_unavailable'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['ps5_readiness']['profile_proof'] == 'unavailable'
    assert not rig.calls
    assert r.runtime.ready_game is None


def test_ps5_never_uses_ps4_menu_as_profile_proof(runtime_rig, monkeypatch):
    r = runtime_rig
    r.target.expected_profile_name = 'Perfil'
    r.target.profile_name_unique = True
    monkeypatch.setattr(r.runtime, '_fresh_screen', lambda: True)
    monkeypatch.setattr(r.runtime, '_focused_name', lambda *a: 'Jogo')
    monkeypatch.setattr(r.runtime, '_screen_text', lambda *a: ['Jogos', 'Novidades'])
    monkeypatch.setattr(r.vision, 'ps4_home_screen', lambda *a: True)
    monkeypatch.setattr(r.vision, 'read_text', lambda *a: ['Perfil'])
    assert r.runtime._verify_menu_profile(r.target) is False


@pytest.mark.parametrize('enabled', [False, 'true', 1])
def test_cloud_key_requires_true(runtime_rig, enabled):
    r = runtime_rig
    r.runtime.cfg.ps5_cloud_launch_enabled = enabled
    assert r.runtime._cloud_enabled(r.target) is False


@pytest.mark.parametrize('enabled', [False, 'true', 1])
@pytest.mark.parametrize('platform', ['PS4', 'PS5'])
def test_disabled_or_ps4_preserves_existing_launch(runtime_rig, monkeypatch, enabled, platform):
    r = runtime_rig
    r.target.platform = platform
    r.runtime.cfg.ps5_cloud_launch_enabled = enabled if platform == 'PS5' else True
    monkeypatch.setattr(r.runtime, '_cloud_launcher', lambda *a: pytest.fail('Cloud não permitido'))
    monkeypatch.setattr(r.runtime, 'ensure_pad', lambda: 'pad existente')
    monkeypatch.setattr(r.flow, 'open_game', lambda *a, **k:
                        r.flow.FlowResult(TITLE, 'Original', 'menu original', 1, 'original'))
    assert 'menu original' in r.runtime._open_game(r.target, r.job, r.game)


def test_old_presence_and_old_profile_proof_do_not_authorize_ps5(runtime_rig, rig, monkeypatch):
    r = runtime_rig
    r.runtime.cfg.screen_guard_enabled = True
    r.runtime._profile_confirmed = True
    r.runtime._profile_proof_at = time.monotonic() - 60
    r.runtime._profile_check = {'status': 'confirmado', 'generation': 0, 'profile_version': 1}
    from consoleagent import presence_app
    # Mesmo título conhecido na presença não prova conta/aparelho/perfil atuais.
    monkeypatch.setattr(presence_app, 'AppPresence', lambda *a: pytest.fail('Não consultar presença como prova'))
    with pytest.raises(Fail, match='profile_proof_unavailable'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert not rig.calls
    assert r.runtime.ready_game is None


def test_readiness_separates_presence_cloud_and_profile(runtime_rig):
    r = runtime_rig
    status = r.runtime.ps5_launch_readiness(r.target)
    assert status == {'presence': 'disabled', 'cloud': 'configured', 'profile_proof': 'disabled'}
    r.runtime.cfg.ps5_app_presence_enabled = True
    r.runtime.cfg.screen_guard_enabled = True
    r.target.ps5_cloud_duid = ''
    status = r.runtime.ps5_launch_readiness(r.target)
    assert status == {'presence': 'configured', 'cloud': 'unavailable', 'profile_proof': 'unavailable'}
    r.target.platform = 'PS4'
    assert r.runtime.ps5_launch_readiness(r.target) == {
        'presence': 'unsupported', 'cloud': 'unsupported', 'profile_proof': 'unsupported'}


@pytest.mark.parametrize('failure', ['old', 'frozen'])
def test_presence_cannot_release_stale_video(runtime_rig, rig, failure):
    r = runtime_rig
    r.runtime.link.last_video_at = time.monotonic() - (10 if failure == 'old' else 0)
    r.runtime.link.frame = lambda: r.frame
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'unconfirmed'
    assert len(posts(rig)) == 1
    assert r.runtime.ready_game is None
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'pending'
    assert len(posts(rig)) == 1


@pytest.mark.parametrize('change', ['generation', 'profile_version', 'lease'])
def test_changed_generation_or_profile_revokes_cloud(runtime_rig, rig, monkeypatch, change):
    r = runtime_rig
    def read():
        if change == 'generation':
            r.runtime.video_generation += 1
        elif change == 'profile_version':
            r.target.profile_version += 1
        else:
            r.runtime.operational_lease_valid = lambda: False
        return good()
    from consoleagent import presence_app
    monkeypatch.setattr(presence_app, 'AppPresence', lambda *a: type('App', (), {'read': staticmethod(read)})())
    with pytest.raises(Fail, match='tentativas automáticas estão suspensas'):
        r.runtime._open_game(r.target, r.job, r.game)
    assert r.job.data['cloud_launch'] == 'unauthorized'
    assert len(posts(rig)) == 1
    assert r.runtime.ready_game is None


@pytest.mark.parametrize('route', ['lan', 'psn'])
def test_cloud_available_in_both_routes(runtime_rig, rig, route):
    r = runtime_rig
    r.target.route = 'internet_psn' if route == 'psn' else 'lan'
    assert 'cloud PS5' in r.runtime._open_game(r.target, r.job, r.game)
    assert len(posts(rig)) == 1
    assert r.job.data['title_id'] == TITLE

