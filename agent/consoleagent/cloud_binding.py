"""Contrato privado ps5_cloud_v1 e higiene de entradas legadas no config.json.

O identificador Cloud nunca vem de campo solto da requisição nem é inferido do
DUID Remote Play: exige envelope autenticado do backend conferido contra o
vault_ref gravado no cofre DPAPI local do PlayStation App.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
import logging
import os
from pathlib import Path
import re
import threading
import uuid
from uuid import UUID

from remoteplay.psn.accounts import shared_store

from .cloud_launch import CloudLaunchError, suspension
from .presence_app import APP_PATH

PS5_CLOUD_CAPABILITY = 'ps5_cloud_v1'
CLOUD_DUID_RE = re.compile(r'^[A-Za-z0-9_-]{1,256}$')
log = logging.getLogger('consoleagent.cloud_binding')
_CONFIG_LOCK = threading.RLock()


class LegacyBindingError(Exception):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status = status


def validate_cloud_binding(console_id: str, target: dict, *, vault=None) -> tuple[str, tuple[str, int, str]]:
    """Valida o envelope ps5_cloud_binding contra contexto e cofre PS App local."""
    try:
        binding = target['ps5_cloud_binding']
        if not isinstance(binding, dict) or binding.get('contract') != PS5_CLOUD_CAPABILITY:
            raise ValueError()
        if binding.get('console_id') != console_id:
            raise ValueError()
        physical_id = str(binding.get('physical_device_id') or '')
        expected_physical = str(target.get('physical_device_id') or '')
        if not physical_id or (expected_physical and physical_id != expected_physical):
            raise ValueError()
        account_id = str(binding.get('psn_account_id') or '')
        expected_account = str(target.get('psn_account_id') or '')
        if not account_id or (expected_account and account_id != expected_account):
            raise ValueError()
        binding_id = str(binding.get('binding_id') or '')
        vault_ref = str(binding.get('vault_ref') or '')
        revision = binding.get('revision')
        cloud_duid = binding.get('cloud_duid')
        if (type(revision) is not int or revision < 1
                or not isinstance(cloud_duid, str)
                or CLOUD_DUID_RE.fullmatch(cloud_duid) is None):
            raise ValueError()
        for uid in (console_id, physical_id, account_id, binding_id, vault_ref):
            UUID(uid)
        store = vault if vault is not None else shared_store(APP_PATH)
        record = store.get(account_id)
        if not record or record.get('status') != 'linked' or record.get('vault_ref') != vault_ref:
            raise ValueError()
        return cloud_duid, (binding_id, revision, vault_ref)
    except (KeyError, TypeError, ValueError, AttributeError):
        raise ValueError('Vínculo Cloud PS5 inválido ou divergente.') from None


def _suspension_active(duid: str, suspension_fn=None) -> bool:
    if not duid:
        return False
    check = suspension_fn or suspension
    try:
        return bool(check(duid).get('active'))
    except CloudLaunchError:
        # Fail closed: se o journal estiver corrompido ou ocupado, trata como protegido.
        return True
    except Exception:
        return True


def legacy_entries(cfg, *, suspension_fn=None) -> list[dict]:
    """Lista somente metadados seguros de entradas com ps5_cloud_duid no config.json."""
    entries = []
    with _CONFIG_LOCK:
        items = list((cfg.consoles or {}).items())
    for key, value in items:
        if not isinstance(value, dict):
            continue
        duid = value.get('ps5_cloud_duid')
        if not isinstance(duid, str) or not duid:
            continue
        other_fields = [k for k, v in value.items() if k != 'ps5_cloud_duid' and v not in ('', None, [], {})]
        entries.append({
            'key': str(key),
            'has_ps5_cloud_duid': True,
            'has_other_fields': bool(other_fields),
            'suspension_active': _suspension_active(duid, suspension_fn=suspension_fn),
        })
    entries.sort(key=lambda item: item['key'])
    return entries


@contextmanager
def _file_lock(path: Path):
    lock_path = path.with_name(path.name + '.lock')
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = lock_path.open('a+b')
    with handle:
        handle.seek(0, 2)
        if handle.tell() == 0:
            handle.write(b'\0')
            handle.flush()
        handle.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise LegacyBindingError('config_busy', 'O config.json está em uso. Tente novamente.', 409) from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == 'nt':
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def remove_legacy_entry(cfg, key: str, confirm_key: str, *, suspension_fn=None, active_keys=()) -> dict:
    """Remove somente ps5_cloud_duid da entrada legada confirmada (e a chave só se ficar vazia)."""
    if not isinstance(key, str) or not key.strip() or key != confirm_key:
        raise LegacyBindingError('confirmation_required', 'Confirme exatamente a chave da entrada antes de remover.', 422)
    if key in set(active_keys):
        raise LegacyBindingError('console_busy', 'Há uma sessão ou preparo em andamento para este console.', 409)

    with _CONFIG_LOCK:
        entry = (cfg.consoles or {}).get(key)
        if not isinstance(entry, dict) or not entry.get('ps5_cloud_duid'):
            raise LegacyBindingError('not_found', 'Entrada legada não encontrada no config.json.', 404)
        duid = str(entry.get('ps5_cloud_duid') or '')
        if _suspension_active(duid, suspension_fn=suspension_fn):
            raise LegacyBindingError(
                'suspension_active',
                'Não é possível remover: existe uma suspensão cloud ativa para este console.',
                409,
            )

        removed_section = False
        path_value = getattr(cfg, 'config_path', None)
        if path_value:
            path = Path(path_value)
            if not path.is_file():
                raise LegacyBindingError('config_unavailable', 'Arquivo config.json não encontrado no disco.', 503)
            with _file_lock(path):
                try:
                    raw = json.loads(path.read_text(encoding='utf-8'))
                except (OSError, ValueError):
                    raise LegacyBindingError('config_invalid', 'Não foi possível ler o config.json.', 503) from None
                if not isinstance(raw, dict) or not isinstance(raw.get('consoles'), dict):
                    raise LegacyBindingError('config_invalid', 'Estrutura de consoles inválida no config.json.', 503)
                disk_entry = raw['consoles'].get(key)
                if not isinstance(disk_entry, dict) or not disk_entry.get('ps5_cloud_duid'):
                    raise LegacyBindingError('not_found', 'Entrada legada não encontrada no config.json.', 404)
                disk_duid = str(disk_entry.get('ps5_cloud_duid') or '')
                if disk_duid != duid and _suspension_active(disk_duid, suspension_fn=suspension_fn):
                    raise LegacyBindingError(
                        'suspension_active',
                        'Não é possível remover: existe uma suspensão cloud ativa para este console.',
                        409,
                    )
                disk_entry.pop('ps5_cloud_duid', None)
                remaining = {k: v for k, v in disk_entry.items() if v not in ('', None, [], {})}
                if not remaining:
                    raw['consoles'].pop(key, None)
                    removed_section = True
                temporary = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
                try:
                    with temporary.open('x', encoding='utf-8') as handle:
                        json.dump(raw, handle, ensure_ascii=False, indent=2)
                        handle.write('\n')
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, path)
                except OSError:
                    raise LegacyBindingError('config_write_failed', 'Não foi possível gravar o config.json.', 503) from None
                finally:
                    temporary.unlink(missing_ok=True)
                cfg.consoles = raw['consoles']
        else:
            entry.pop('ps5_cloud_duid', None)
            remaining = {k: v for k, v in entry.items() if v not in ('', None, [], {})}
            if not remaining:
                cfg.consoles.pop(key, None)
                removed_section = True

    log.info('ps5_cloud_legado_removido chave=%s secao_removida=%s', key, removed_section)
    return {'ok': True, 'key': key, 'removed_section': removed_section}
