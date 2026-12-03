"""MEL-0068: contratos offline; nunca carregar o cofre real."""
from types import SimpleNamespace

import pytest

from consoleagent.config import AgentConfig, ConfigError, load
from consoleagent.links import LinkError, PsnLink


def test_native_ps5_defaults_off():
    assert AgentConfig('unused', 'synthetic', 'synthetic').ps5_psn_native_enabled is False


def test_disabled_link_rejects_before_external_calls(monkeypatch):
    monkeypatch.setattr('consoleagent.links._rp', lambda: pytest.fail('chamada externa'))
    link = PsnLink()
    with pytest.raises(LinkError):
        link.start(SimpleNamespace(platform='PS5', protected_identity=False))


@pytest.mark.parametrize('value', ['true', 1, None])
def test_flag_requires_explicit_boolean(tmp_path, value):
    import json
    path = tmp_path / 'config.json'
    path.write_text(json.dumps(dict(api_url='unused', agent_token='synthetic',
                                   api_to_agent_token='synthetic', ps5_psn_native_enabled=value)))
    with pytest.raises(ConfigError, match='ps5_psn_native_enabled'):
        load(path)
