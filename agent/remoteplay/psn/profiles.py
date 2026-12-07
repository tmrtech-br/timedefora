# SPDX-License-Identifier: AGPL-3.0-only
"""Perfis de protocolo explícitos; referência fixada em reference/README.md."""
from dataclasses import dataclass

from pyremoteplay.const import RP_VERSION_PS4, RP_VERSION_PS5
from pyremoteplay.keys import REG_KEY_0_PS4, REG_KEY_1_PS4, REG_KEY_0_PS5, REG_KEY_1_PS5


@dataclass(frozen=True)
class Profile:
    platform: str
    version: str
    key0: bytes
    key1: bytes
    psn_offset: int

    def path(self, action):
        return f'/sie/{self.platform.lower()}/rp/sess/{action}'


def profile_for(platform):
    if platform == 'PS4':
        return Profile('PS4', RP_VERSION_PS4, REG_KEY_0_PS4, REG_KEY_1_PS4, -0x29)
    if platform == 'PS5':
        return Profile('PS5', RP_VERSION_PS5, REG_KEY_0_PS5, REG_KEY_1_PS5, 0x2b)
    raise ValueError('Plataforma Remote Play inválida.')
