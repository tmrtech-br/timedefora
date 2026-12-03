"""Portão de produto PS5 PSN para reutilização nas próximas etapas MEL-0068.

Ainda não integrado aos cadastros, adapter ou admissões: as recusas existentes
permanecem. Esta guarda verifica apenas chave/capacidade, não autorização,
identidade, piloto ou prontidão operacional do console.
"""
from ..core.errors import AppError
from .settings_store import get_settings

# Versão no nome, como strict_pairing_v1 no anúncio GET / do agente.
# Alterações incompatíveis exigem nova versão; não inferir pelo release do agente.
PS5_PSN_CAPABILITY = 'ps5_psn_v1'


def require_ps5_psn(conn, agent_announcement: object) -> None:
    """Exige True literal e anúncio GET / com a versão exata do contrato.

    O chamador fornece o anúncio do agente selecionado, obtido pelo transporte
    autenticado existente. Ausência ou formato inválido são incompatíveis.
    Não consulta rede, não altera dados e não substitui as demais validações.
    """
    if get_settings(conn).get('ps5_psn_enabled') is not True:
        raise AppError(409, 'ps5_psn_disabled', 'O uso de PS5 pela PSN está desativado.')
    capabilities = agent_announcement.get('capabilities') if isinstance(agent_announcement, dict) else None
    if not isinstance(capabilities, list) or PS5_PSN_CAPABILITY not in capabilities:
        raise AppError(409, 'ps5_psn_agent_incompatible',
                       'O agente não é compatível com o contrato PS5 PSN exigido.')
