"""Operações de backup do painel, usando as validações do instalador."""
from __future__ import annotations

from pathlib import Path
from threading import Lock


class BackupService:
    def __init__(self, installer_factory=None, settings_factory=None):
        self._lock = Lock()
        self._installer_factory = installer_factory
        self._settings_factory = settings_factory

    def _factories(self):
        if self._installer_factory is None or self._settings_factory is None:
            from installer.engine import Installer, Settings
            return Installer, Settings
        return self._installer_factory, self._settings_factory

    def execute(self, operation: str, backup: str, root: str, password: str, scope: str):
        if operation not in ('verify', 'save') or scope not in ('sistema', 'full'):
            return {'ok': False, 'mensagem': 'Operação ou modo inválido.'}
        if not all(isinstance(x, str) for x in (backup, root, password)):
            return {'ok': False, 'mensagem': 'Dados inválidos.'}
        if not self._lock.acquire(blocking=False):
            return {'ok': False, 'mensagem': 'Já existe uma operação de backup em andamento.'}
        try:
            installer_factory, settings_factory = self._factories()
            settings = settings_factory(backup=Path(backup), root=Path(root), password=password,
                                        scope=scope, mode='save' if operation == 'save' else 'restore',
                                        confirmed=operation == 'verify')
            installer = installer_factory(settings)
            installer.preflight()
            if operation == 'save':
                installer.save()
            return {'ok': True, 'mensagem': 'Operação concluída.',
                    'parcial': bool(settings.missing)}
        except Exception:
            # Exceções externas podem conter senha ou caminhos de perfil.
            return {'ok': False, 'mensagem': 'Não foi possível concluir. Confira o backup e as permissões.'}
        finally:
            self._lock.release()
