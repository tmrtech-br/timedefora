"""Card #466: pins corrigidos, tetos compatíveis e primitivas usadas pelo agente."""
from pathlib import Path

import pytest
from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
MINIMUM = {'cryptography': Version('50.0.0'), 'pyopenssl': Version('26.0.0')}


def declared(relative):
    result = {}
    for line in (ROOT / relative).read_text(encoding='utf-8').splitlines():
        text = line.split('#', 1)[0].strip()
        if text and not text.startswith('-'):
            requirement = Requirement(text)
            result[requirement.name.lower()] = requirement.specifier
    return result


def pinned(name):
    spec, = declared('agent/requirements.txt')[name]
    assert spec.operator == '=='
    return Version(spec.version)


@pytest.mark.parametrize('name', sorted(MINIMUM))
def test_agent_pin_is_not_below_fixed_version(name):
    assert pinned(name) >= MINIMUM[name]


@pytest.mark.parametrize('relative', ['backend/requirements.txt', 'installer/requirements-installer.txt'])
def test_shared_caps_accept_the_agent_pin(relative):
    # A CI e o instalador resolvem estes arquivos com os do agente.
    assert pinned('cryptography') in declared(relative)['cryptography']


def test_ps_remote_play_ecdh_still_agrees_on_secp256k1():
    from cryptography.hazmat.primitives.asymmetric import ec

    ours, theirs = (ec.generate_private_key(ec.SECP256K1()) for _ in range(2))
    assert ours.exchange(ec.ECDH(), theirs.public_key()) == theirs.exchange(ec.ECDH(), ours.public_key())
