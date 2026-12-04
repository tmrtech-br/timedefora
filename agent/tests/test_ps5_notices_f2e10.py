"""Integridade do inventário público de fonte; sem PSN, console ou banco."""
import hashlib
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / 'docs/MEL-0068-f2e10-inventario.json'


@pytest.fixture
def inventory():
    return json.loads(MANIFEST.read_text(encoding='utf-8'))


@pytest.mark.parametrize('folder,key', [
    ('agent/remoteplay', 'remoteplay_modules'),
    ('agent/pyremoteplay', 'pyremoteplay_modules'),
])
def test_inventory_covers_incorporated_modules(inventory, folder, key):
    actual = sorted(p.relative_to(ROOT).as_posix()
                    for p in (ROOT / folder).rglob('*.py'))
    assert actual and actual == inventory[key]
    if key == 'remoteplay_modules':
        for path in actual:
            assert (ROOT / path).read_text(encoding='utf-8').startswith(
                '# SPDX-License-Identifier: AGPL-3.0-only')


def test_integral_license_texts_and_notices_are_preserved(inventory):
    expected = {
        'agent/remoteplay/NOTICE.md',
        'agent/remoteplay/psn/reference/README.md',
        'agent/remoteplay/psn/reference/COPYING.chiaki-ng',
        'agent/pyremoteplay/NOTICE.md',
        'agent/pyremoteplay/LICENSE',
    }
    assert set(inventory['notices_and_licenses']) == expected
    for path, digest in inventory['notices_and_licenses'].items():
        content = (ROOT / path).read_text(encoding='utf-8')
        assert hashlib.sha256(content.encode('utf-8')).hexdigest() == digest, path
    agpl = (ROOT / 'agent/remoteplay/psn/reference/COPYING.chiaki-ng').read_text()
    assert 'GNU AFFERO GENERAL PUBLIC LICENSE' in agpl
    assert 'Additional permission under GNU AGPL version 3 section 7' in agpl
    assert 'source code for the parts of OpenSSL used' in agpl
    reference = (ROOT / 'agent/remoteplay/psn/reference/README.md').read_text(encoding='utf-8')
    assert inventory['chiaki_ng_ps5_revision'] in reference
    assert (ROOT / inventory['reference_fixture']).is_file()


def test_direct_dependency_declarations_are_complete(inventory):
    lines = (ROOT / 'agent/requirements.txt').read_text(encoding='utf-8').splitlines()
    actual = [line.split('#', 1)[0].strip() for line in lines
              if line.split('#', 1)[0].strip()]
    assert actual == inventory['direct_requirements']


def test_document_links_resolve():
    import re

    for name in ['MEL-0068-f2e10-licencas.md', 'MEL-0068-f2e10-piloto.md']:
        doc = ROOT / 'docs' / name
        for target in re.findall(r'\]\(([^)]+)\)', doc.read_text(encoding='utf-8')):
            assert (doc.parent / target).is_file(), target
